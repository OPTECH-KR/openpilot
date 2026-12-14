"""optech 상세 기록 (2026-11-29, user: "모든 것을 기록하고 한 번에 분석" - which settings were on, which road, what the
car and openpilot did, e.g. why it crossed a line in a curve).

Written by drivelog (same drive, same name): /data/drivelog/<date>-<time>.bb.gz, gzip text:
  #meta {json}   once at the start: software version, then car params (when controlsd has written them), then every
                 OPTECH setting with its menu tab / title / value (settings_meta.json from the UI + the param keys of
                 manager.py, no ids / keys / tokens)
  #cols a,b,...  column names of the rows below
  <row>          10 times a second: car, openpilot control (target vs achieved curve, torque terms), plan, model lane
                 lines and road edges, lead, learned values (steer ratio, torque), calibration, GPS position, navi
  #ev {json}     right away: alert, car events, setting changes, road name, clock (wall time of the monotonic t)
The PC tool tools/drive_report.py reads it (a cut-off file at a power cut is read up to the last flush, every 5 s).
GPS coordinates are in it (user 2026-11-29: always; the download page says so).
"""
import datetime
import gzip
import json
import math
import os
import re
import time

import cereal.messaging as messaging
from selfdrive.carrot.tools.drivelog import device_max_temp, fan_percent, fan_unknown, parse_opt

LOG_DIR = "/data/drivelog"
SUFFIX = ".bb.gz"
KEEP_FILES = 30
MAX_TOTAL_BYTES = 1_000_000_000  # all detail records together; the oldest go first
FLUSH_S = 5.
SETTINGS_CHECK_S = 5.
CLOCK_EVENT_S = 60.
META_FILE = "/data/optech_web/settings_meta.json"
MANAGER_PY = "/data/openpilot/selfdrive/manager/manager.py"
# stock / car keys that are not OPTECH menu items but change how it drives
EXTRA_KEYS = ("IsMetric", "IsLdwEnabled", "EndToEndToggle", "ExperimentalMode", "IsRHD", "SelectedCar", "LanguageSetting",
              "DisengageOnAccelerator", "SccConnectedBus2", "EnableRadarTracks", "OptechStockNavi", "OpkrBattLess",
              "CarrotCruiseLong", "GitBranch", "GitCommit")
# never written, whatever the lists above say
SECRET = re.compile(r"(key|token|ssh|serial|imei|dongle|passw|secret|account|email|github|remote|ssid|wifi|cookie|"
                    r"athena|username|userid|login|vin$)", re.I)

SERVICES = ("carState", "controlsState", "carControl", "lateralPlan", "longitudinalPlan", "modelV2", "radarState",
            "liveParameters", "liveTorqueParameters", "liveCalibration", "liveLocationKalman", "gpsLocationExternal",
            "roadLimitSpeed", "deviceState", "carEvents", "peripheralState")

# model indexes: lane lines / road edges at X_IDXS 0, 8, 15 = 0, 12, 42 m; path at T_IDXS 10, 15 = 1.0, 2.2 s
X_I = (0, 8, 15)
T_I = (10, 15)

COLS = (
  # time since this record started (s)
  "t",
  # carState
  "v", "a", "gasP", "brkP", "brkL", "ang", "angR", "tqD", "tqE", "strP", "strF", "yaw", "blk", "gear", "ss",
  "cAv", "cOn", "cSpd",
  # controlsState: state, set speed, curvature achieved (vehicle model from the angle) and wanted, lateral control
  "en", "act", "st", "vC", "curv", "dCurv", "lat", "le", "lp", "li", "lf", "lo", "lsat", "laA", "ldA", "angD", "lag",
  "cvS", "lau", "dm",
  # carControl: commands, and what the car controller sent after its limits
  "latA", "lonA", "sCmd", "aCmd", "sOut", "aOut",
  # lateralPlan
  "lw", "ll", "des", "lcs", "lcd", "pc0", "pcMax", "mpcOk",
  # modelV2: lane line probabilities, lane lines 0..3 and road edges y (m, + right) at 0 / 12 / 42 m, path y at 1 / 2.2 s
  "p0", "p1", "p2", "p3",
  "l0a", "l1a", "l2a", "l3a", "l1b", "l2b", "l1c", "l2c", "r0a", "r1a", "r0b", "r1b", "pyb", "pyc", "fd", "mlp", "mlx",
  # longitudinalPlan
  "src", "xs", "ts", "mm", "vTgt", "aTgt", "xStop", "tFol", "hasL", "fcw", "xCr",
  # radarState lead
  "ld", "dR", "vR", "yR", "aL", "lR", "lMp", "ld2", "dR2",
  # liveParameters (learned steer ratio, stiffness, angle offset, road roll)
  "sr", "sf", "ao", "aoA", "roll", "pYaw", "pV",
  # liveTorqueParameters (learned torque values)
  "tF", "tFr", "tO", "tV", "tU", "tPts",
  # liveCalibration
  "cal", "calP", "calR", "calPi", "calY",
  # liveLocationKalman: how fast the car really turns (rad/s, + left) and its side acceleration, from the device sensors
  # (every car: CAN FD Hyundai carState has no yaw rate)
  "kYaw", "kAy", "kOk",
  # GPS
  "gf", "lat_", "lon_", "gs", "gb", "ga",
  # navigation link (road_speed_limiter)
  "na", "nsrc", "rl", "camL", "camD", "turn", "turnD", "hw",
  # device; fan (2026-12-01, Ray tester 'sudden loud noise while driving'): fan % thermald asks for, the fan's rpm
  # from the panda, and the hottest of CPU / memory / GPU (what the fan follows; tmp is the CPU only)
  "cpu", "tmp", "fan", "rpm", "tmax",
  # Soul EV (SK3) openpilot long only (2026-12-08, drivelog ESC_NAMES): the ESC's view of openpilot's speed control -
  # ACC_REQ, DriverBraking, SCCReqLim, DriverOverride, DCEnable, ACC equipment, VSM, engine torque asked (%), accel
  # reference / base (m/s2), and ACC_REQ drops while engaged so far (blank on other cars)
  "xReq", "xBrk", "xLim", "xOvr", "xDc", "xEq", "xVsm", "xTq", "xRef", "xBas", "xN",
)


def f(x, n):
  return f"{x:.{n}f}"


def b(x):
  return "1" if x else "0"


def at(lst, i):
  try:
    return lst[i] if len(lst) > i else None
  except Exception:  # noqa: BLE001
    return None


def fo(x, n):
  return "" if x is None else f"{x:.{n}f}"


def blanks(n):
  return [""] * n


class BlackBox:
  def __init__(self, path):
    self.path = path
    self.socks = {s: messaging.sub_sock(s, conflate=True) for s in SERVICES}
    self.last = {}
    self.fan_mode = ""  # OptechFanMode (uno / eon / none), set by drivelog.main
    self.t0 = time.monotonic()
    self.raw = gzip.GzipFile(path, "ab", compresslevel=5)
    self.next_flush = self.t0 + FLUSH_S
    self.next_settings = self.t0
    self.next_clock = self.t0
    self.settings = None
    self.titles = None
    self.keys = None
    self.defaults = {}
    self.car_params_done = False
    self.prev_alert = None
    self.prev_events = None
    self.prev_road = None
    self.errors = 0
    self.write_meta({"type": "start", "file": os.path.basename(path), "wall": datetime.datetime.now().isoformat(),
                     "version": self.version(), "cols": len(COLS)})
    self.write("#cols " + ",".join(COLS))

  # ---------------- output ----------------
  def write(self, line):
    self.raw.write((line + "\n").encode("utf8"))

  def write_meta(self, obj):
    self.write("#meta " + json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))

  def event(self, obj):
    obj["t"] = round(time.monotonic() - self.t0, 2)
    self.write("#ev " + json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))

  def rename(self, new_path):
    try:
      os.rename(self.path, new_path)
      self.path = new_path
    except OSError:
      pass

  def flush(self):
    try:
      self.raw.flush()  # zlib sync flush: what is written so far can be read even if power goes now
      os.fsync(self.raw.fileobj.fileno())
    except (OSError, ValueError, AttributeError):
      pass

  def close(self):
    try:
      self.raw.close()
    except Exception:  # noqa: BLE001
      pass

  # ---------------- meta ----------------
  @staticmethod
  def version():
    out = {}
    try:
      from common.params import Params
      p = Params()
      for k in ("GitBranch", "GitCommit", "Version"):
        v = p.get(k)
        if v is not None:
          out[k] = v.decode("utf8", "replace")[:80]
    except Exception:  # noqa: BLE001
      pass
    return out

  def setting_keys(self):
    """OPTECH menu items (with their tab / title / choice names) + every param key manager.py sets a default for or
    pins + EXTRA_KEYS. Nothing that looks like an id, key or token. Also the defaults manager.py gives (the report
    lists what differs from them)."""
    titles = {}
    try:
      with open(META_FILE, encoding="utf8") as fh:
        for it in json.load(fh):
          k = it.get("key")
          if k:
            titles[k] = {kk: it[kk] for kk in ("tab", "section", "title", "type", "names", "values", "showIf")
                         if kk in it}
    except Exception:  # noqa: BLE001
      pass
    keys = set(titles) | set(EXTRA_KEYS)
    self.defaults = {}
    try:
      with open(MANAGER_PY, encoding="utf8") as fh:
        src = fh.read()
      keys |= set(re.findall(r'\(\s*"([A-Za-z][A-Za-z0-9_]*)"\s*,\s*["\[]', src))
      # the last one: manager.py pins some keys on every start after giving their first default
      for k, v in re.findall(r'\(\s*"([A-Za-z][A-Za-z0-9_]*)"\s*,\s*"([^"]*)"\s*\)', src):
        self.defaults[k] = v
    except OSError:
      pass
    keys = sorted(k for k in keys if not SECRET.search(k))
    self.defaults = {k: v for k, v in self.defaults.items() if k in keys}
    return keys, titles

  def read_settings(self):
    from common.params import Params
    p = Params()
    vals = {}
    for k in self.keys:
      try:
        v = p.get(k)
      except Exception:  # noqa: BLE001  (a key this build does not know)
        continue
      if v is not None:
        vals[k] = v.decode("utf8", "replace")[:100]
    return vals

  def settings_step(self, now):
    if now < self.next_settings:
      return
    self.next_settings = now + SETTINGS_CHECK_S
    if self.keys is None:
      self.keys, self.titles = self.setting_keys()
    vals = self.read_settings()
    if self.settings is None:
      self.write_meta({"type": "settings", "values": vals, "titles": self.titles, "defaults": self.defaults})
    else:
      for k in sorted(set(vals) | set(self.settings)):
        if vals.get(k) != self.settings.get(k):
          self.event({"ev": "set", "k": k, "old": self.settings.get(k), "new": vals.get(k)})
    self.settings = vals

  def car_params_step(self):
    if self.car_params_done:
      return
    try:
      from common.params import Params
      from cereal import car
      raw = Params().get("CarParams")
      if raw is None:
        return
      d = car.CarParams.from_bytes(raw).to_dict()  # pycapnp 1.1.0 on the device: no 'with' for from_bytes
    except Exception as e:  # noqa: BLE001
      self.car_params_done = True
      self.write_meta({"type": "carParams", "error": f"{type(e).__name__}: {e}"})
      return
    for k in ("carVin", "carFw"):  # the VIN identifies the car; the firmware list is long
      d.pop(k, None)
    self.car_params_done = True
    self.write_meta({"type": "carParams", "params": d})

  # ---------------- rows ----------------
  def recv(self):
    for s, sock in self.socks.items():
      msg = messaging.recv_one_or_none(sock)
      if msg is not None:
        self.last[s] = getattr(msg, s)

  def row(self, now):
    L = self.last
    out = [f(now - self.t0, 2)]

    cs = L.get("carState")
    if cs is not None:
      blk = (1 if cs.leftBlinker else 0) + (2 if cs.rightBlinker else 0)
      fault = 2 if cs.steerFaultPermanent else (1 if cs.steerFaultTemporary else 0)
      out += [f(cs.vEgo * 3.6, 2), f(cs.aEgo, 2), b(cs.gasPressed), b(cs.brakePressed), b(cs.brakeLights),
              f(cs.steeringAngleDeg, 2), f(cs.steeringRateDeg, 1), f(cs.steeringTorque, 0), f(cs.steeringTorqueEps, 0),
              b(cs.steeringPressed), str(fault), f(cs.yawRate, 4), str(blk), str(cs.gearShifter.raw), b(cs.standstill),
              b(cs.cruiseState.available), b(cs.cruiseState.enabled), f(cs.cruiseState.speed * 3.6, 0)]
    else:
      out += blanks(18)

    ctl = L.get("controlsState")
    if ctl is not None:
      lcs = ctl.lateralControlState
      which = lcs.which()
      st = getattr(lcs, which)
      if which == "torqueState":
        lat = ["T", f(st.error, 3), f(st.p, 3), f(st.i, 3), f(st.f, 3), f(st.output, 3), b(st.saturated),
               f(st.actualLateralAccel, 3), f(st.desiredLateralAccel, 3), ""]
      else:
        p = getattr(st, "p", None)
        i = getattr(st, "i", None)
        ff = getattr(st, "f", None)
        lat = [which[0].upper(), "", fo(p, 3), fo(i, 3), fo(ff, 3), fo(getattr(st, "output", None), 3),
               b(getattr(st, "saturated", False)), "", "", fo(getattr(st, "steeringAngleDesiredDeg", None), 2)]
      out += [b(ctl.enabled), b(ctl.active), str(ctl.state.raw), f(ctl.vCruise, 0), f(ctl.curvature, 5),
              f(ctl.desiredCurvature, 5)] + lat + [f(ctl.cumLagMs, 0), f(ctl.curveSpeed, 0), str(ctl.longActiveUser),
                                                   str(ctl.myDrivingMode)]
      alert = f"{ctl.alertText1} / {ctl.alertText2}".strip(" /")
      if alert != self.prev_alert:
        self.event({"ev": "alert", "text": alert, "status": str(ctl.alertStatus)})
        self.prev_alert = alert
    else:
      out += blanks(20)

    cc = L.get("carControl")
    if cc is not None:
      out += [b(cc.latActive), b(cc.longActive), f(cc.actuators.steer, 3), f(cc.actuators.accel, 2),
              f(cc.actuatorsOutput.steer, 3), f(cc.actuatorsOutput.accel, 2)]
    else:
      out += blanks(6)

    lp = L.get("lateralPlan")
    if lp is not None:
      curvs = list(lp.curvatures)
      peak = max(curvs, key=abs) if curvs else None
      out += [f(lp.laneWidth, 2), b(lp.useLaneLines), str(lp.desire.raw), str(lp.laneChangeState.raw),
              str(lp.laneChangeDirection.raw), fo(at(curvs, 0), 5), fo(peak, 5), b(lp.mpcSolutionValid)]
    else:
      out += blanks(8)

    md = L.get("modelV2")
    if md is not None and len(md.laneLines) >= 4:
      probs = list(md.laneLineProbs)
      ly = [list(ln.y) for ln in md.laneLines]
      ey = [list(e.y) for e in md.roadEdges]
      py = list(md.position.y)
      e0 = ey[0] if len(ey) > 0 else []
      e1 = ey[1] if len(ey) > 1 else []
      lead = md.leadsV3[0] if len(md.leadsV3) else None
      out += [fo(at(probs, i), 2) for i in range(4)]
      out += [fo(at(ly[i], X_I[0]), 2) for i in range(4)]
      out += [fo(at(ly[1], X_I[1]), 2), fo(at(ly[2], X_I[1]), 2), fo(at(ly[1], X_I[2]), 2), fo(at(ly[2], X_I[2]), 2)]
      out += [fo(at(e0, X_I[0]), 2), fo(at(e1, X_I[0]), 2), fo(at(e0, X_I[1]), 2), fo(at(e1, X_I[1]), 2)]
      out += [fo(at(py, T_I[0]), 2), fo(at(py, T_I[1]), 2), f(md.frameDropPerc, 1),
              fo(lead.prob if lead is not None else None, 2), fo(at(list(lead.x), 0) if lead is not None else None, 1)]
    else:
      out += blanks(21)

    lgp = L.get("longitudinalPlan")
    if lgp is not None:
      out += [str(lgp.longitudinalPlanSource.raw), str(lgp.xState.raw), str(lgp.trafficState), str(lgp.mpcMode),
              fo(at(list(lgp.speeds), 0) * 3.6 if len(lgp.speeds) else None, 1), fo(at(list(lgp.accels), 0), 2),
              f(lgp.xStop, 1), f(lgp.tFollow, 2), b(lgp.hasLead), b(lgp.fcw), f(lgp.xCruiseTarget * 3.6, 1)]
    else:
      out += blanks(11)

    rs = L.get("radarState")
    if rs is not None:
      l1, l2 = rs.leadOne, rs.leadTwo
      if l1.status:
        out += ["1", f(l1.dRel, 1), f(l1.vRel, 2), f(l1.yRel, 2), f(l1.aLeadK, 2), b(l1.radar), f(l1.modelProb, 2)]
      else:
        out += ["0"] + blanks(6)
      out += [b(l2.status), f(l2.dRel, 1) if l2.status else ""]
    else:
      out += blanks(9)

    pm = L.get("liveParameters")
    if pm is not None:
      out += [f(pm.steerRatio, 3), f(pm.stiffnessFactor, 3), f(pm.angleOffsetDeg, 2), f(pm.angleOffsetAverageDeg, 2),
              f(math.degrees(pm.roll), 2), f(pm.yawRate, 4), b(pm.valid)]
    else:
      out += blanks(7)

    tp = L.get("liveTorqueParameters")
    if tp is not None:
      out += [f(tp.latAccelFactorFiltered, 3), f(tp.frictionCoefficientFiltered, 3), f(tp.latAccelOffsetFiltered, 3),
              b(tp.liveValid), b(tp.useParams), f(tp.totalBucketPoints, 0)]
    else:
      out += blanks(6)

    lc = L.get("liveCalibration")
    if lc is not None:
      rpy = [math.degrees(x) for x in lc.rpyCalib] if len(lc.rpyCalib) == 3 else [None] * 3
      out += [str(lc.calStatus), str(lc.calPerc)] + [fo(x, 2) for x in rpy]
    else:
      out += blanks(5)

    k = L.get("liveLocationKalman")
    if k is not None and len(k.angularVelocityCalibrated.value) == 3:
      out += [f(k.angularVelocityCalibrated.value[2], 4),
              fo(at(list(k.accelerationCalibrated.value), 1), 2), b(k.angularVelocityCalibrated.valid)]
    else:
      out += blanks(3)

    g = L.get("gpsLocationExternal")
    if g is not None and g.flags & 1:
      out += ["1", f(g.latitude, 6), f(g.longitude, 6), f(g.speed * 3.6, 1), f(g.bearingDeg, 0), f(g.accuracy, 0)]
    else:
      out += ["0"] + blanks(5)

    r = L.get("roadLimitSpeed")
    if r is not None:
      out += [str(r.active), str(r.naviSource), str(r.roadLimitSpeed), str(r.xSpdLimit), str(r.xSpdDist),
              str(r.xTurnInfo), str(r.xDistToTurn), b(r.isHighway)]
      # optech 2026-12-02 (Santa Fe TM tester record): road_speed_limiter adds its debug values after a ':' (":T-51/9999"
      # with a distance counting down), so the name changed 3 times a second and filled the record with road events
      # (3175 in 15 min). Only the part before the ':' (as paint.cc shows it); a new event when it or the limit changes
      road = r.xRoadName.split(':', 1)[0].rstrip()
      if (road, r.roadLimitSpeed) != self.prev_road:
        self.event({"ev": "road", "name": road, "limit": r.roadLimitSpeed})
        self.prev_road = (road, r.roadLimitSpeed)
    else:
      out += blanks(8)

    ds = L.get("deviceState")
    # optech 2026-12-14: what this device cannot know stays blank, not 0 (EON fan board: no rpm, no fan board: neither)
    no_pct, no_rpm = fan_unknown(self.fan_mode)
    if ds is not None:
      cpu = sum(ds.cpuUsagePercent) // len(ds.cpuUsagePercent) if len(ds.cpuUsagePercent) else 0
      out += [str(cpu), f(max(ds.cpuTempC), 0) if len(ds.cpuTempC) else ""]
      out += [str(fan_percent(ds)) if not no_pct else ""]
    else:
      out += blanks(3)
    per = L.get("peripheralState")
    out += [str(per.fanSpeedRpm)] if per is not None and not no_rpm else blanks(1)
    out += [f(device_max_temp(ds), 0)] if ds is not None else blanks(1)

    opt = parse_opt(cc.debugTextCC) if cc is not None else None
    esc = opt["xe"] if opt is not None else None
    if esc is not None:
      out += [str(x) for x in esc[:8]] + [f(esc[8] / 100, 2), f(esc[9] / 100, 2), str(opt["xn"])]
    else:
      out += blanks(11)

    ev = L.get("carEvents")
    if ev is not None:
      names = sorted({str(e.name) for e in ev})
      if names != self.prev_events:
        old = set(self.prev_events or [])
        self.event({"ev": "events", "add": sorted(set(names) - old), "clear": sorted(old - set(names))})
        self.prev_events = names
    return out

  def step(self):
    now = time.monotonic()
    self.recv()
    try:
      if now >= self.next_settings:  # every SETTINGS_CHECK_S: settings, and car params until controlsd wrote them
        self.car_params_step()
      self.settings_step(now)
    except Exception as e:  # noqa: BLE001
      self.error(e)
    if now >= self.next_clock:
      self.next_clock = now + CLOCK_EVENT_S
      self.event({"ev": "clock", "wall": datetime.datetime.now().isoformat(timespec="seconds")})
    if "carState" in self.last:
      try:
        out = self.row(now)
        if len(out) == len(COLS):
          self.write(",".join(out))
        else:
          self.error(ValueError(f"row has {len(out)} values for {len(COLS)} columns"))
      except Exception as e:  # noqa: BLE001
        self.error(e)
    if now >= self.next_flush:
      self.next_flush = now + FLUSH_S
      self.flush()

  def error(self, e):
    self.errors += 1
    if self.errors <= 5:
      self.event({"ev": "error", "text": f"{type(e).__name__}: {e}"})


def cleanup():
  """Newest KEEP_FILES detail records, and together at most MAX_TOTAL_BYTES."""
  try:
    names = [n for n in os.listdir(LOG_DIR) if n.endswith(SUFFIX)]
  except OSError:
    return
  paths = sorted((os.path.join(LOG_DIR, n) for n in names), key=os.path.getmtime, reverse=True)
  total = 0
  for i, p in enumerate(paths):
    try:
      total += os.path.getsize(p)
      if i >= KEEP_FILES or total > MAX_TOTAL_BYTES:
        os.remove(p)
    except OSError:
      pass
