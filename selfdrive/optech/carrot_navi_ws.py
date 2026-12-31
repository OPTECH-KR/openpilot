"""당근내비 (CarrotNavi 11.x) link: a small WebSocket server on TCP 7714.

optech 2026-12-31 (copy of optech-hkg's selfdrive/carrot/carrot_navi_ws.py, 062902fae). The 당근내비 app never sends
UDP 7706. It listens to the 7705 announcement (reads only "ip") and connects to ws://<ip>:7714 ("Carrot Navi v2":
carrotpilot carrot_navi.py + carrot_navi_api.md). NEOS python 3.8 has no aiohttp / websockets, so this is a plain socket
server, one thread, which asks the app for text only:

  control/<app version>      app -> requirements_query (its list of streams), C2 -> subscription_manifest (the same whole
                             list, only WANTED enabled: no map video, no pictures)
  json/<session>/<name>      one socket for each wanted item; a message comes only when its value changes

road_speed_limiter gets one dict per phone with the Tmap key names of a 7706 packet (nSdiType, nTBTDist ...), so its
rules (one phone only, cameras, rear cameras, turns) are the same for both links. It is started only in
내비 연동 방식 2 (당근내비).
"""
import base64
import hashlib
import json
import math
import os
import selectors
import socket
import struct
import time
from collections import deque
from threading import Thread
from urllib.parse import unquote

PORT = 7714
WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_PATH = "/api/navi/ws/v2/"
PROTOCOL = 2

# what road_speed_limiter can use: road name, turn, road limit + cameras + bumps + sections, off route
WANTED = ("vehicle", "guidance_current", "speed", "navigation_status")

SEND_MIN_S = 0.2           # changes that arrive together become one packet
SEND_REPEAT_S = 1.0        # and the last one is repeated (road_speed_limiter forgets values after 2 s without a packet)
HTTP_TIMEOUT_S = 5.0
CONTROL_PING_S, CONTROL_DEAD_S = 2.5, 8.0
ITEM_PING_S, ITEM_DEAD_S = 5.0, 15.0
ITEM_LOST_S = 6.0          # an item whose socket is gone this long is dropped (the app reopens it after 2 s)
FIRST_ITEM_S = 15.0        # no item at all after the manifest: ask the app to connect again (carrot does the same)
FAR_M = 30000.0            # roadLimitSpeed.xSpdDist is an Int16
PASSED_M = 50.0            # a camera / turn the car has driven this far past is dropped
MAX_CONNS = 24
MAX_HTTP = 8 * 1024
MAX_MESSAGE = 256 * 1024
MAX_OUT = 256 * 1024

CAMERA_TYPES = (0, 1, 2, 3, 4, 7, 8, 75, 76)


def diag(text):
  try:
    from openpilot.selfdrive.optech.drivelog import diag_write
    diag_write("carrot navi 7714: " + text)
  except Exception:  # noqa: BLE001
    pass


def num(obj, key, default=0.):
  """obj[key] as a finite number, else default (missing, null, text)."""
  v = obj.get(key) if isinstance(obj, dict) else None
  if isinstance(v, bool):
    return default
  try:
    v = float(v)
  except (TypeError, ValueError):
    return default
  return v if math.isfinite(v) else default


def code(obj, key):
  """A Tmap type number, -1 without one. (Out of range numbers would not fit roadLimitSpeed and stop the main loop.)"""
  v = num(obj, key, -1)
  return int(v) if 0 <= v < 1000 else -1


def kph(obj, key):
  v = num(obj, key)
  return int(v) if 0 < v <= 200 else 0


def metres(obj, key):
  v = num(obj, key)
  return v if 0 < v < 2000000 else 0.


def near(dist):
  return min(dist, FAR_M)


def stream_params(kind, name):
  """Values for one entry of the manifest, the ones carrot_navi.py sends. Those of disabled entries are only there
  because the list must be whole."""
  if kind == "json":
    return {"delivery_mode": "on_change", "interval_ms": 1000, "stale_timeout_ms": 10000}
  if kind == "image":
    params = {"format": "png", "max_fps": 5, "stale_timeout_ms": 15000}
    if name.startswith("crossroad_"):
      params["theme"] = "auto"
    return params
  return {"composition": "map_route_vehicle", "width": 960, "height": 540, "dpi": 360, "fps": 5, "jpeg_quality": 75,
          "codec": "h264", "h264_bitrate_kbps": 1500, "h264_keyframe_interval_sec": 2, "camera_mode": "app_sync",
          "map_theme": "auto", "map_type": "normal", "zoom": 11.0, "tilt": 50.0, "bearing": 0.0,
          "follow_vehicle_bearing": True, "fov": 40.0, "screen_center_y_ratio": 0.8, "follow_vehicle": True,
          "center_latitude": None, "center_longitude": None, "stale_timeout_ms": 5000}


def build_manifest(session_id, offered):
  """The app refuses a list that is not whole, so it is made from the app's own list: a newer app with more streams
  still works. ValueError: not a list we can answer."""
  if not isinstance(offered, list) or not 0 < len(offered) <= 200:
    raise ValueError("no stream list")
  streams, seen = [], set()
  for handle, s in enumerate(offered, start=1):
    if not isinstance(s, dict) or not isinstance(s.get("kind"), str) or not isinstance(s.get("name"), str):
      raise ValueError("invalid stream list")
    kind, name = s["kind"], s["name"]
    if (kind, name) in seen:
      raise ValueError("stream listed twice")
    seen.add((kind, name))
    streams.append({"kind": kind, "name": name, "schema_version": int(num(s, "schema_version", 1)),
                    "stream_handle": handle, "enabled": kind == "json" and name in WANTED,
                    "params": stream_params(kind, name)})
  if ("json", "speed") not in seen:
    raise ValueError("the app offers no speed stream")
  return {"type": "subscription_manifest", "protocol_version": PROTOCOL, "session_id": session_id, "revision": 1,
          "metrics_enabled": False, "limit_adjustments": [], "streams": streams}


class Session:
  """One connected phone: its last items, and the distance the car has driven since each of them."""
  def __init__(self, sid, ip, version, now):
    self.id, self.ip, self.version = sid, ip, version
    self.start = now
    self.items = {}          # name -> value (dict); no entry: the app has nothing for it
    self.sockets = {}        # name -> sockets open now
    self.opened = set()      # names whose socket was open once
    self.closed = {}         # name -> time its last socket went away
    self.marks = {}          # what -> [the app's own value, odometer when it came]
    self.count = 0
    self.dirty = False
    self.sent = 0.

  def put(self, name, value, odo):
    self.count += 1
    self.dirty = True
    if value is None:
      self.items.pop(name, None)
      return
    self.items[name] = value
    if name == "guidance_current":
      self.mark("turn", (code(value, "turn_type"), metres(value, "distance_m")), odo)
    elif name == "speed":
      for key in ("sdi", "sdi_secondary", "section"):
        s = value.get(key)
        ident = code(s, "type")
        self.mark(key, (ident, metres(s, "remaining_distance_m" if key == "section" else "distance_m")), odo)
        self.mark(key + " block", (ident, metres(s, "block_distance_m")), odo)

  def mark(self, what, value, odo):
    # A message also comes when only another field changed (the speed ...). The distance counts as new only when it is
    # another one, else a repeated old distance would put the camera further away than it is.
    m = self.marks.get(what)
    if m is None or m[0] != value:
      self.marks[what] = [value, odo]

  def left(self, what, odo):
    """Metres left: the app's last distance minus what the car has driven since then."""
    m = self.marks.get(what)
    if m is None:
      return 0.
    driven = odo - m[1]
    return m[0][1] - driven if 0 <= driven < 100000 else m[0][1]   # the odometer starts over with controlsd

  def packet(self, odo):
    """The items as one 7706 packet. A camera / turn that is not there is sent as 'nothing', so it goes away at once."""
    out = {"nSdiType": -1, "nSdiSpeedLimit": 0, "nSdiDist": 0, "nSdiBlockType": -1, "nSdiBlockSpeed": 0,
           "nSdiBlockDist": 0, "nSdiPlusType": -1, "nSdiPlusSpeedLimit": 0, "nSdiPlusDist": 0,
           "nTBTTurnType": 0, "nTBTDist": 0}
    speed, turn = self.items.get("speed") or {}, self.items.get("guidance_current") or {}
    off_route = (self.items.get("navigation_status") or {}).get("off_route") is True
    if kph(speed, "road_limit_kph") > 0:
      out["nRoadLimitSpeed"] = kph(speed, "road_limit_kph")
    name = (self.items.get("vehicle") or {}).get("road_name")
    out["szPosRoadName"] = name[:60].encode("utf-8", "ignore").decode() if isinstance(name, str) else ""
    if off_route:             # carrot: no camera and no turn of a route the car has left
      return out

    sdi, plus, section = speed.get("sdi"), speed.get("sdi_secondary"), speed.get("section")
    section = section if isinstance(section, dict) else {}
    limit = kph(section, "speed_limit_kph")
    section_left = self.left("section", odo)
    in_section = section.get("active") is True and section.get("suspended") is not True and \
      section.get("off_route") is not True
    if in_section and limit > 0 and section_left > -PASSED_M:
      out.update(nSdiType=4, nSdiSpeedLimit=limit, nSdiDist=near(section_left), nSdiBlockType=2, nSdiBlockSpeed=limit,
                 nSdiBlockDist=near(section_left))
    elif code(sdi, "type") >= 0:
      kind, dist = code(sdi, "type"), self.left("sdi", odo)
      block, block_dist = code(sdi, "block_type"), self.left("sdi block", odo)
      has_block = metres(sdi, "block_distance_m") > 0
      if block in (2, 3) and has_block and kind in CAMERA_TYPES:
        kind = 4              # inside a section (2) / at its end (3): hold the limit to the end, like carrot _update_sdi
      if (block_dist if kind == 4 and has_block else dist) > -PASSED_M:
        out.update(nSdiType=kind, nSdiSpeedLimit=kph(sdi, "speed_limit_kph"), nSdiDist=near(dist),
                   nSdiBlockType=block, nSdiBlockSpeed=kph(sdi, "block_speed_kph"), nSdiBlockDist=near(block_dist))
    if code(plus, "type") >= 0 and self.left("sdi_secondary", odo) > -PASSED_M:
      out.update(nSdiPlusType=code(plus, "type"), nSdiPlusSpeedLimit=kph(plus, "speed_limit_kph"),
                 nSdiPlusDist=near(self.left("sdi_secondary", odo)))
    if code(turn, "turn_type") > 0 and self.left("turn", odo) > -PASSED_M:
      out.update(nTBTTurnType=code(turn, "turn_type"), nTBTDist=self.left("turn", odo))
    return out


class Conn:
  def __init__(self, sock, ip, now):
    self.sock, self.ip = sock, ip
    self.start = self.rx = self.ping = now
    self.buf, self.out = bytearray(), bytearray()
    self.parts, self.parts_op = None, 0      # a message in fragments
    self.kind = None                         # None: HTTP request not read yet, then "control" / "json"
    self.name = self.version = ""
    self.session = None
    self.closing = None                      # time the close frame was queued


def unmask(data, key):
  n = len(data)
  if n == 0:
    return b""
  mask = (key * (n // 4 + 1))[:n]
  return (int.from_bytes(data, "big") ^ int.from_bytes(mask, "big")).to_bytes(n, "big")


def frame(op, payload=b""):
  n = len(payload)
  head = bytes((0x80 | op, n)) if n < 126 else struct.pack(">BBH", 0x80 | op, 126, n) if n < 65536 else \
    struct.pack(">BBQ", 0x80 | op, 127, n)
  return head + payload


class CarrotNaviWs:
  def __init__(self, get_odo, port=PORT):
    self.get_odo = get_odo
    self.port = port
    self.conns = {}
    self.sessions = {}
    self.inbox = deque(maxlen=16)            # (packet, phone ip) for road_speed_limiter
    self.wake, self.wake_w = socket.socketpair()   # readable: something is in inbox (for its select)
    self.wake.setblocking(False)
    self.wake_w.setblocking(False)
    self.sel = None
    self.notes = deque(maxlen=20)            # times of diag lines, see note()

  # --- road_speed_limiter side ---------------------------------------------------------------------------------------
  def start(self):
    t = Thread(target=self.run, args=[])
    t.setDaemon(True)
    t.start()

  def receive(self):
    """All waiting packets, only the newest one of each phone."""
    try:
      while len(self.wake.recv(256)) == 256:
        pass
    except OSError:
      pass
    latest = {}
    while True:
      try:
        obj, ip = self.inbox.popleft()
      except IndexError:
        return [(o, i) for i, o in latest.items()]
      latest[ip] = obj

  # --- the server thread ---------------------------------------------------------------------------------------------
  def run(self):
    while True:
      try:
        self.serve()
      except Exception as e:  # noqa: BLE001
        print("carrot navi 7714:", e)
      time.sleep(5.)

  def serve(self):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sel = self.sel = selectors.DefaultSelector()
    try:
      if os.name != "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      listener.bind(("0.0.0.0", self.port))
      listener.listen(8)
      listener.setblocking(False)
      sel.register(listener, selectors.EVENT_READ, None)
      print("carrot navi 7714: waiting for the app")
      last = 0.
      while True:
        wait = 0.1 if any(s.dirty for s in self.sessions.values()) else 0.5 if self.conns else 5.
        for key, mask in sel.select(wait):
          if key.data is None:
            self.accept(listener)
          else:
            self.guard(key.data, self.service, mask)
        now = time.monotonic()
        self.publish(now)
        if now - last >= 0.5:
          last = now
          self.housekeeping(now)
    finally:
      for c in list(self.conns.values()):
        self.drop(c)
      self.sessions.clear()
      listener.close()
      sel.close()

  def guard(self, c, func, *args):
    """One connection's error closes that connection only."""
    if c.sock not in self.conns:
      return
    try:
      func(c, *args)
    except Exception as e:  # noqa: BLE001
      if not isinstance(e, OSError):
        self.note("%s %s closed: %s" % (c.kind or "http", c.ip, str(e)[:120]))
      self.drop(c)

  def note(self, text):
    now = time.monotonic()
    print("carrot navi 7714:", text)
    if len(self.notes) < self.notes.maxlen or now - self.notes[0] > 600.:   # at most 20 lines in 10 minutes
      self.notes.append(now)
      diag(text)

  def accept(self, listener):
    try:
      sock, addr = listener.accept()
    except OSError:
      return
    if len(self.conns) >= MAX_CONNS:
      sock.close()
      return
    sock.setblocking(False)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    self.conns[sock] = c = Conn(sock, addr[0], time.monotonic())
    self.sel.register(sock, selectors.EVENT_READ, c)

  def drop(self, c):
    if self.conns.pop(c.sock, None) is None:
      return
    try:
      self.sel.unregister(c.sock)
    except (KeyError, ValueError, OSError):
      pass
    try:
      c.sock.close()
    except OSError:
      pass
    s = c.session
    if s is None:
      return
    if c.kind == "control":
      self.end_session(s, "app disconnected")
    elif c.name in s.sockets:
      s.sockets[c.name].discard(c)
      if not s.sockets[c.name]:
        s.closed[c.name] = time.monotonic()

  def end_session(self, s, why):
    if self.sessions.pop(s.id, None) is None:
      return
    self.note("phone %s: %s after %d s, %d items" % (s.ip, why, time.monotonic() - s.start, s.count))
    for c in list(self.conns.values()):
      if c.session is s:
        c.session = None
        if c.kind == "json":
          self.guard(c, self.close, 1012, "session replaced")

  # sending
  def write(self, c, data):
    if len(c.out) + len(data) > MAX_OUT:
      raise ValueError("the app does not read")
    c.out += data
    self.flush(c)

  def flush(self, c):
    while c.out:
      try:
        n = c.sock.send(c.out)
      except (BlockingIOError, InterruptedError):
        break
      del c.out[:n]
    self.sel.modify(c.sock, selectors.EVENT_READ | (selectors.EVENT_WRITE if c.out else 0), c)

  def send_json(self, c, obj):
    self.write(c, frame(1, json.dumps(obj, separators=(",", ":")).encode()))

  def error(self, c, code, text, name=None):
    msg = {"type": "protocol_error", "protocol_version": PROTOCOL, "code": code, "recoverable": True,
           "message": text[:256]}
    if name is not None:
      msg.update(kind="json", name=name)
    self.send_json(c, msg)

  def close(self, c, code, text=""):
    if c.closing is None:
      c.closing = time.monotonic()
      self.write(c, frame(8, struct.pack(">H", code) + text.encode()[:100]))

  # receiving
  def service(self, c, mask):
    if mask & selectors.EVENT_WRITE:
      self.flush(c)
    if not mask & selectors.EVENT_READ:
      return
    try:
      data = c.sock.recv(65536)
    except (BlockingIOError, InterruptedError):
      return
    if not data:
      self.drop(c)
      return
    c.rx = time.monotonic()
    c.buf += data
    if c.kind is None and not self.handshake(c):
      return
    while c.sock in self.conns and self.next_frame(c):
      pass

  def handshake(self, c):
    end = c.buf.find(b"\r\n\r\n")
    if end < 0:
      if len(c.buf) > MAX_HTTP:
        raise ValueError("request too long")
      return False
    lines = bytes(c.buf[:end]).decode("latin-1").split("\r\n")
    del c.buf[:end + 4]
    head = {}
    for line in lines[1:]:
      k, _, v = line.partition(":")
      head[k.strip().lower()] = v.strip()
    request = lines[0].split(" ")
    path = request[1].split("?")[0] if len(request) == 3 and request[0] == "GET" else ""
    parts = [unquote(p) for p in path[len(WS_PATH):].split("/")] if path.startswith(WS_PATH) else []
    key = head.get("sec-websocket-key", "")
    # A web page in a browser on this Wi-Fi may open WebSockets to any address, and always says "Origin". The app never.
    if head.get("upgrade", "").lower() != "websocket" or not key or "origin" in head or \
       not (len(parts) == 2 and parts[0] == "control" or len(parts) == 3 and parts[0] == "json"):
      c.sock.send(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
      self.drop(c)
      return False
    accept = base64.b64encode(hashlib.sha1(key.encode() + WS_GUID).digest())
    c.kind = parts[0]
    self.write(c, b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
    if c.kind == "control":
      c.version = parts[1][:40]
      return True
    c.name = parts[2][:40]
    s = self.sessions.get(parts[1])
    if s is None or s.ip != c.ip or c.name not in WANTED:
      # e.g. this program was started again: the app forgets its old session only after this message
      self.error(c, "json_stream_error", "stale v2 session" if s is None else "v2 stream is not enabled", c.name)
      self.close(c, 1008, "invalid JSON stream")
      return True
    c.session = s
    s.sockets.setdefault(c.name, set()).add(c)
    s.closed.pop(c.name, None)
    if c.name in s.opened:   # opened again: ask for the value, it is sent only when it changes
      for o in self.conns.values():
        if o.kind == "control" and o.session is s:
          self.guard(o, self.send_json, {"type": "resync_request", "protocol_version": PROTOCOL,
                                         "request_id": "%s-%d" % (c.name, s.count), "names": [c.name]})
          break
    s.opened.add(c.name)
    return True

  def next_frame(self, c):
    """Handle one frame of c.buf. False: not complete yet."""
    b = c.buf
    if len(b) < 2:
      return False
    op, n, at = b[0] & 15, b[1] & 127, 2
    if b[0] & 0x70 or not b[1] & 0x80:
      raise ValueError("invalid WebSocket frame")
    if n == 126:
      if len(b) < 4:
        return False
      n, at = struct.unpack_from(">H", b, 2)[0], 4
    elif n == 127:
      if len(b) < 10:
        return False
      n, at = struct.unpack_from(">Q", b, 2)[0], 10
    if n > MAX_MESSAGE or op >= 8 and n > 125:
      raise ValueError("message too long")
    if len(b) < at + 4 + n:
      return False
    fin = b[0] & 0x80
    data = unmask(bytes(b[at + 4:at + 4 + n]), bytes(b[at:at + 4]))
    del b[:at + 4 + n]

    if op == 8:
      if c.closing is None:
        self.write(c, frame(8, data[:2]))
      self.drop(c)
      return False
    if op == 9:
      self.write(c, frame(10, data))
      return True
    if op == 10:
      return True
    if op in (1, 2):
      if c.parts is not None:
        raise ValueError("invalid fragments")
      c.parts, c.parts_op = bytearray(), op
    elif op != 0 or c.parts is None:
      raise ValueError("invalid WebSocket frame")
    c.parts += data
    if len(c.parts) > MAX_MESSAGE:
      raise ValueError("message too long")
    if fin:
      data, c.parts = bytes(c.parts), None
      if c.closing is None:
        if c.parts_op != 1:
          raise ValueError("not text")
        obj = json.loads(data.decode("utf-8"))
        if not isinstance(obj, dict):
          raise ValueError("not a JSON object")
        (self.control_message if c.kind == "control" else self.item_message)(c, obj)
    return True

  def control_message(self, c, obj):
    kind = obj.get("type")
    if kind == "requirements_query":
      if obj.get("protocol_version") != PROTOCOL:
        self.error(c, "invalid_control_message", "unsupported v2 protocol")
        raise ValueError("app %s speaks protocol %s" % (c.version, obj.get("protocol_version")))
      sid = os.urandom(8).hex()
      try:
        manifest = build_manifest(sid, obj.get("streams"))
      except ValueError as e:
        self.error(c, "invalid_control_message", str(e))
        raise ValueError("app %s: %s" % (c.version, e))
      # one session per phone: a second one from it means the first is dead (Wi-Fi was lost, app restarted) or refused
      for s in [s for s in self.sessions.values() if s.ip == c.ip]:
        self.end_session(s, "new session")
      for o in list(self.conns.values()):
        if o is not c and o.kind == "control" and o.ip == c.ip:
          self.guard(o, self.close, 1012, "session replaced")
      c.session = self.sessions[sid] = Session(sid, c.ip, c.version, time.monotonic())
      self.send_json(c, manifest)
      self.note("phone %s connected, app %s, %d streams" % (c.ip, c.version, len(manifest["streams"])))
    elif kind in ("manifest_rejected", "protocol_error"):
      self.note("app %s says %s: %s" % (c.version, kind, str(obj.get("error") or obj.get("message"))[:160]))

  def item_message(self, c, obj):
    s = c.session
    if s is None or self.sessions.get(s.id) is not s:
      return
    if obj.get("type") != "item_update" or obj.get("session_id") != s.id or obj.get("name") != c.name:
      raise ValueError("unexpected %s message" % c.name)
    value = obj.get("value") if obj.get("present") is True else None
    s.put(c.name, value if isinstance(value, dict) else None, self.get_odo())

  # packets for road_speed_limiter
  def publish(self, now):
    for s in self.sessions.values():
      if s.count and now - s.sent >= (SEND_MIN_S if s.dirty else SEND_REPEAT_S):
        s.sent, s.dirty = now, False
        self.inbox.append((s.packet(self.get_odo()), s.ip))
        try:
          self.wake_w.send(b"1")
        except OSError:
          pass

  def housekeeping(self, now):
    for c in list(self.conns.values()):
      if c.closing is not None:
        if now - c.closing > 2.:
          self.drop(c)
      elif c.kind is None:
        if now - c.start > HTTP_TIMEOUT_S:
          self.drop(c)
      else:
        control = c.kind == "control"
        if now - c.rx > (CONTROL_DEAD_S if control else ITEM_DEAD_S):
          self.drop(c)
        elif now - c.ping >= (CONTROL_PING_S if control else ITEM_PING_S):
          c.ping = now
          self.guard(c, self.write, frame(9, b"c2"))
        if control and c.session is None and now - c.start > FIRST_ITEM_S:
          self.drop(c)          # never asked for a session
    for s in list(self.sessions.values()):
      for name, at in list(s.closed.items()):
        if now - at > ITEM_LOST_S:
          del s.closed[name]
          if s.items.pop(name, None) is not None:
            s.dirty = True
      if s.count == 0 and now - s.start > FIRST_ITEM_S:
        for c in list(self.conns.values()):
          if c.kind == "control" and c.session is s:
            self.guard(c, self.close, 1012, "no navigation data after manifest")
        self.end_session(s, "no data")
