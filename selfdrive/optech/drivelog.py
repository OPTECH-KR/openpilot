#!/usr/bin/env python3
"""Small text drive log for road tests without a laptop (copy of optech-hkg selfdrive/carrot/tools/drivelog.py).

Runs while onroad (started by manager) and writes /data/drivelog/<date>-<time>.txt:
  * one status line per second (speed, set speed, engage state, pedals, steering, lead,
    average CPU %, max CPU temp, memory %, free storage GB)
  * an event line right away when engage state or the alert text changes, a fault event appears or clears
    (canError, steerUnavailable, commIssue, radarFault, ...), controlsd lags, or a process stops
  * python process crashes write their traceback to crash-<time>-<name>.txt (selfdrive/manager/process.py)
  * next to it the detail record <date>-<time>.bb.gz (blackbox.py, optech-hkg 2026-11-29 -> spst 2026-12-04): 10 rows a
    second of everything the report tool (tools/drive_report.py on the PC) needs, the settings, the car params and the
    GPS position

Only the newest message of each service is read (conflated sockets, 10 checks per second),
so the CPU cost stays small. The newest KEEP_FILES files are kept.

Read later over SSH:  ls /data/drivelog  /  cat /data/drivelog/<file>
"""
import atexit
import datetime
import os
import queue
import threading
import time

import cereal.messaging as messaging

LOG_DIR = "/data/drivelog"
KEEP_FILES = 30
SERVICES = ("carState", "controlsState", "carControl", "radarState", "deviceState", "managerState", "carEvents",
            "gpsLocationExternal", "pandaStates")

# events that happen in normal driving (buttons, pedals, lane change prompts): not written as faults
NORMAL_EVENTS = {
  "buttonCancel", "buttonEnable", "pcmEnable", "pcmDisable", "pedalPressed", "gasPressedOverride", "steerOverride",
  "preEnableStandstill", "preLaneChangeLeft", "preLaneChangeRight", "laneChange", "resumeRequired",
  "cruisePaused", "cruiseResume", "trafficSignGreen", "trafficSignChanged", "autoHold", "trafficStopping",
  "speedDown", "audioPrompt", "audioRefuse", "stopStop", "audioLaneChange", "audioTurn",
}
# brakeHold is written: with openpilot long the car's auto hold turns openpilot off without any alert text (2026-12-03
# Ray EV log showed only "engage 11 -> 00 ( )")
LAG_EVENT_MS = 100  # controlsd frame late by more than this -> event (at most every 10 s)

HEADER = ("# time | v km/h | set | en act lat lon | gas brk str | angle torque | steerCmd accel | "
          "lead d/vrel | cpu% temp mem% freeGB | lag ms | gps fix sats strong cno accm | fdrop% radarlag | "
          "carSCC main on mode | cluster info alert fail | lane L R cam camWarn | brakeLight | btn/s RESoff RESon SET GAP CANCEL | "
          "FCA fail status camFCW fusion")

# carControl.debugTextCC from the Hyundai carcontroller (drive_record_text): SCC radar -> cluster codes, the stock
# camera's lane state and the cruise buttons openpilot sent (counts since start)
OPT_KEYS = ("i", "a", "f", "m", "cl", "cw", "r0", "r1", "s", "g", "c")
BTN_KEYS = ("r0", "r1", "s", "g", "c")
# added 2026-11-23 (-1 when the car / an older carcontroller does not give them): the forward collision-avoidance
# fault (FCA_Failinfo / AEB_Failinfo, non-zero = the cluster's '전방 충돌방지 보조 시스템을 점검하세요') and state,
# and the stock camera's FCW state and radar fusion state from LKAS11
FCA_KEYS = ("fi", "fs", "cf", "cu")
PANDA_ERR_EVENT_S = 10.  # at most one 'panda CAN errors' event this often
# In the car the clock often starts at 1970-01-01 09:00: no network time yet and no panda RTC. From this year on the
# clock (or a GPS time) is taken as right.
CLOCK_OK_YEAR = 2024


def clock_ok(t=None):
  return datetime.datetime.fromtimestamp(time.time() if t is None else t).year >= CLOCK_OK_YEAR


def parse_opt(text):
  if not text.startswith("OPT "):
    return None
  try:
    d = dict(kv.split("=") for kv in text[4:].split())
    opt = {k: int(d[k]) for k in OPT_KEYS}
    opt.update({k: int(d.get(k, -1)) for k in FCA_KEYS})
    return opt
  except (ValueError, KeyError):
    return None


# optech 2026-12-15 (optech-hkg 2026-12-14): the fan kinds thermald reports in OptechFanMode (fan_controller.mode)
FAN_MODE_TEXT = {
  "uno": "팬: C2 보드(uno) - 온도로 속도 조절, 회전수(rpm) 기록",
  "eon": "팬: EON 케이스 팬 보드 - 온도로 4단계 조절, 회전수는 읽을 수 없음 (상세 기록 rpm 칸 비움)",
  "none": "팬: 제어할 팬 없음 (팬 보드 없음, 케이스 팬 직결 등) - 상세 기록 팬 %, rpm 칸 비움, 온도만 기록",
  "tici": "팬: tici",
}

DIAG_FILE = os.path.join(LOG_DIR, "diag.txt")
DIAG_MAX_BYTES = 2_000_000
DIAG_QUEUE_MAX = 1000  # lines waiting for the storage in one process; more are dropped (and counted in the file)

# diag lines are written by a helper thread (one per process, started by the first line), 2026-12-22 (optech-hkg
# b4e4d06ad): on a Soul EV radard waited ~0.45 s inside its own diag file write (the storage was slow for a moment) ->
# '레이더 오류'. Here controlsd (100 Hz), the planner and carstate wrote the file themselves; now they only queue the
# line and go on. File I/O releases the Python lock, so the waiting helper holds nobody up.
_diag_lock = threading.Lock()
_diag_queue = None
_diag_pid = None
_diag_dropped = 0


def _diag_stamp():
  return f"{datetime.datetime.now():%m-%d %H:%M:%S.%f}"[:-3]


def _diag_writer(q):
  global _diag_dropped
  while True:
    lines = [q.get()]
    try:
      while True:  # everything already waiting goes into the same open / close
        try:
          lines.append(q.get_nowait())
        except queue.Empty:
          break
      with _diag_lock:
        dropped, _diag_dropped = _diag_dropped, 0
      text = "".join(lines)
      if dropped:
        text += f"{_diag_stamp()} diag: {dropped} lines dropped (storage slow, {DIAG_QUEUE_MAX} were waiting)\n"
      os.makedirs(LOG_DIR, exist_ok=True)
      mode = "w" if os.path.isfile(DIAG_FILE) and os.path.getsize(DIAG_FILE) > DIAG_MAX_BYTES else "a"
      with open(DIAG_FILE, mode, encoding="utf8") as f:
        f.write(text)
    except Exception:  # noqa: BLE001
      pass
    finally:
      for _ in lines:
        q.task_done()


def _diag_start():
  """This process's queue; a new one (and helper thread) after a fork, as threads do not survive it."""
  global _diag_queue, _diag_pid
  pid = os.getpid()
  if _diag_queue is None or _diag_pid != pid:
    with _diag_lock:
      if _diag_queue is None or _diag_pid != pid:
        q = queue.Queue(maxsize=DIAG_QUEUE_MAX)
        threading.Thread(target=_diag_writer, args=(q,), name="diag_write", daemon=True).start()
        _diag_queue, _diag_pid = q, pid
  return _diag_queue


def diag_write(text):
  """Queue one diagnostic line for diag.txt and return at once (controlsd: which services made commIssue /
  radarFault, ...). The time stamp is taken here, when it happened; the helper thread writes it. Never raises; the
  file starts over when it passes DIAG_MAX_BYTES."""
  global _diag_dropped
  try:
    line = f"{_diag_stamp()} {text}\n"
    try:
      _diag_start().put_nowait(line)
    except queue.Full:
      with _diag_lock:
        _diag_dropped += 1
  except Exception:  # noqa: BLE001
    pass


def diag_flush(timeout=1.0):
  """Wait up to timeout s until this process's queued lines are in the file. Called when a process ends
  (selfdrive/manager/process.py launcher: multiprocessing ends a child with os._exit, so atexit does not run there)."""
  try:
    q = _diag_queue
    if q is None or _diag_pid != os.getpid():
      return
    end = time.monotonic() + timeout
    while q.unfinished_tasks and time.monotonic() < end:
      time.sleep(0.01)
  except Exception:  # noqa: BLE001
    pass


atexit.register(diag_flush)


def b(x):
  return "1" if x else "0"


class DriveLog:
  def __init__(self, out):
    self.out = out
    self.socks = {s: messaging.sub_sock(s, conflate=True) for s in SERVICES}
    self.last = {}
    self.prev_engage = None
    self.prev_alert = ""
    self.dead = set()
    self.events = set()
    self.next_line = time.monotonic()
    self.next_lag_event = 0.
    # GPS (uno uBlox or phone, see GpsSource): satellites from ubloxGnss.measurementReport, which shares the
    # service with other uBlox messages, so it is drained instead of conflated
    self.gnss_sock = messaging.sub_sock("ubloxGnss")
    self.gps_sats = self.gps_strong = self.gps_cno = 0
    self.gnss_t = self.loc_t = -100.
    self.prev_fix = None
    self.clock_tried = False  # gps_clock: done (or not needed) for this drive
    self.gps_ant = None
    # read once a second (not in SERVICES: modelV2 is big, procLog only comes every 2 s)
    self.model_sock = messaging.sub_sock("modelV2", conflate=True)
    self.proc_sock = messaging.sub_sock("procLog", conflate=True)
    # navigation link (road_speed_limiter): written when the link, the turn or the camera changes (navi_events)
    self.navi_sock = messaging.sub_sock("roadLimitSpeed", conflate=True)
    self.prev_navi = None
    self.next_navi_event = 0.
    self.proc_prev = None  # (time, {pid: (name, cpu seconds)})
    self.next_cpu_event = time.monotonic() + 30.
    # car SCC / cluster / buttons (parse_opt)
    self.prev_car_scc = None
    self.prev_disp = None
    self.prev_cw = None
    self.prev_btn = None       # button counts at the last check
    self.line_btn = None       # button counts at the last status line
    self.res_off_n = 0         # RES sent while the car's SCC was off, in the current run
    self.res_off_last = None   # time of the last such RES
    self.prev_fca = None
    self.prev_vset = None      # set speed as the screen shows it, while on (set_speed_events)
    # panda: safety mode (the moment openpilot takes the car's messages over), faults, CAN errors
    self.prev_panda = None
    self.prev_mdps_join = None
    self.prev_panda_errs = None
    self.next_panda_err_event = 0.

  def context(self, cs, cc, ctl):
    """Short state for an event line: what the driver and openpilot were doing at that moment."""
    hud = cc.hudControl
    rs = self.last.get("radarState")
    lead = f"{rs.leadOne.dRel:.0f}m" if rs is not None and rs.leadOne.status else "-"
    vset = f"{ctl.vCruise:.0f}" if ctl is not None else "-"
    return (f"[v {cs.vEgo * 3.6:.0f} set {vset} oplong {b(cc.longActive)} brk {b(cs.brakePressed)} "
            f"gas {b(cs.gasPressed)} lane {b(hud.leftLaneVisible)}{b(hud.rightLaneVisible)} "
            f"lead {lead} angle {cs.steeringAngleDeg:.0f}]")

  def scc_events(self, cs, cc, ctl, opt, now):
    ctx = self.context(cs, cc, ctl)
    car_scc = (cs.cruiseState.available, cs.cruiseState.enabled)
    if self.prev_car_scc is not None and car_scc != self.prev_car_scc:
      what = "on" if car_scc[1] else ("off" if car_scc[0] else "main off")
      self.event(f"car SCC {what} (mode {opt['m']}, cluster info {opt['i']}) {ctx}")
    self.prev_car_scc = car_scc

    disp = (opt["i"], opt["a"], opt["f"])
    if self.prev_disp is not None and disp != self.prev_disp:
      p = self.prev_disp
      self.event(f"cluster SCC info {p[0]}->{disp[0]} alert {p[1]}->{disp[1]} fail {p[2]}->{disp[2]} {ctx}")
    self.prev_disp = disp

    fca = tuple(opt[k] for k in FCA_KEYS)
    if self.prev_fca is not None and fca != self.prev_fca:
      p = self.prev_fca
      self.event(f"car FCA fail {p[0]}->{fca[0]} status {p[1]}->{fca[1]} (camera FCW {p[2]}->{fca[2]} "
                 f"fusion {p[3]}->{fca[3]}) {ctx}")
    self.prev_fca = fca

    if self.prev_cw is not None and opt["cw"] != self.prev_cw:
      self.event(f"stock camera warning {self.prev_cw}->{opt['cw']} (camera lane state {opt['cl']}) {ctx}")
    self.prev_cw = opt["cw"]

    btn = [opt[k] for k in BTN_KEYS]
    if self.prev_btn is not None and all(n >= o for n, o in zip(btn, self.prev_btn)):
      d = [n - o for n, o in zip(btn, self.prev_btn)]
      if d[0] > 0:  # RES while the car's SCC is off: the car may answer with 'SCC 작동조건이 아님'
        if self.res_off_last is None:
          self.event(f"RES sent while car SCC off: start {ctx}")
          self.res_off_n = 0
        self.res_off_n += d[0]
        self.res_off_last = now
      if d[4] > 0:
        self.event(f"CANCEL sent {ctx}")
    elif self.prev_btn is not None:  # counts went back: controlsd restarted
      self.line_btn = None
    self.prev_btn = btn
    if self.res_off_last is not None and now - self.res_off_last > 2.:
      self.event(f"RES sent while car SCC off: stop ({self.res_off_n} sent, car SCC {'on' if car_scc[1] else 'off'}) {ctx}")
      self.res_off_last = None

  def event(self, text):
    self.out.write(f"{datetime.datetime.now():%H:%M:%S} ** {text}\n")

  def set_speed_events(self, cs, ctl):
    """optech 2026-12-01 (Bolt EUV tester: '+' goes 52 -> 54, no 53 on the screen, while the 1 s status lines had 53):
    one line for every change of the set speed while openpilot is on, checked about 10 times a second, with the same
    number the screen draws (vCruiseCluster, rounded like nearbyint). One press counted twice shows as one '52 -> 54'
    line; the milliseconds show how far apart the steps were."""
    v = ctl.vCruiseCluster if ctl.vCruiseCluster > 0 else ctl.vCruise
    vset = round(v) if ctl.enabled and 0 < v < 250 else None
    if vset is not None and self.prev_vset is not None and vset != self.prev_vset:
      ms = f"{datetime.datetime.now():%f}"[:3]
      ego = f"v {cs.vEgo * 3.6:.1f} gas {b(cs.gasPressed)}" if cs is not None else "v -"
      self.event(f"set {self.prev_vset} -> {vset} (.{ms} s, raw {v:.2f}, {ego})")
    self.prev_vset = vset

  def gps_clock(self, loc):
    """Clock still at 1970 (no network time, no panda RTC): set it once from the GPS fix, like upstream openpilot's
    timed. Then the drive file gets its real name (main) and crash files their real time. Only forward from 1970,
    and only when the GPS time itself looks right."""
    if clock_ok():
      self.clock_tried = True
      return
    gps_s = loc.unixTimestampMillis / 1000.
    if not clock_ok(gps_s):
      return  # no GPS time in this message yet: try again on the next one
    self.clock_tried = True
    before = datetime.datetime.now()
    try:
      time.clock_settime(time.CLOCK_REALTIME, gps_s)
      self.event(f"clock set from GPS: {before:%Y-%m-%d %H:%M:%S} -> {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
    except (OSError, AttributeError) as e:
      self.event(f"clock not set from GPS: {type(e).__name__}: {e}")

  def navi_events(self, now):
    """What the navigation link delivers (optech-hkg 2026-11-25). active (see road_speed_limiter): 200+ route guidance /
    Tmap SDI data, 1-99 an NDA app linked (its cameras come in the NDA fields). naviSource: the port it came in on (the
    screen's NAVI CARROT / NAVI NDA badge). A line on every change of link, turn or camera, at most every 2 s."""
    msg = messaging.recv_one_or_none(self.navi_sock)
    if msg is None:
      return
    r = msg.roadLimitSpeed
    src = {1: "CARROT", 2: "RusiWay(NDA)", 4: "RusiWay(7706)"}.get(r.naviSource, "-")  # 4: RusiWay in carrot mode
    link = ("guidance" if r.active >= 200 else "linked" if r.active > 0 or r.naviSource > 0 else "none") + " via " + src
    turn = r.xTurnInfo if r.xDistToTurn > 0 else -1
    cam = (r.xSpdLimit, r.camType) if r.xSpdLimit > 0 and r.xSpdDist > 0 else None
    key = (link, turn, cam, r.roadLimitSpeed)
    if key != self.prev_navi and now >= self.next_navi_event:
      self.prev_navi = key
      self.next_navi_event = now + 2.
      self.event(f"navi {link} (active {r.active}): turn {turn} in {r.xDistToTurn} m, camera {r.xSpdLimit} km/h in "
                 f"{r.xSpdDist} m (type {r.camType}, sign {r.xSignType}), road limit {r.roadLimitSpeed}, "
                 f"NDA camera {r.camLimitSpeed} in {r.camLimitSpeedLeftDist} m [{r.xRoadName[:40]}]")

  def step(self):
    for s, sock in self.socks.items():
      msg = messaging.recv_one_or_none(sock)
      if msg is not None:
        self.last[s] = getattr(msg, s)

    cs, ctl, cc = self.last.get("carState"), self.last.get("controlsState"), self.last.get("carControl")

    now = time.monotonic()
    for msg in messaging.drain_sock(self.gnss_sock):
      if msg.ubloxGnss.which() == "measurementReport":
        cnos = sorted((m.cno for m in msg.ubloxGnss.measurementReport.measurements if m.cno > 0), reverse=True)
        self.gps_sats, self.gps_strong = len(cnos), sum(c >= 30 for c in cnos)
        self.gps_cno = sum(cnos[:4]) // len(cnos[:4]) if cnos else 0
        self.gnss_t = now
      elif msg.ubloxGnss.which() == "hwStatus":
        hw = msg.ubloxGnss.hwStatus
        ant = (str(hw.aStatus), str(hw.aPower))
        if ant != self.gps_ant:  # uBlox antenna supervisor: ok / short / open / dontknow
          self.event(f"gps antenna {ant[0]} power {ant[1]} (noise {hw.noisePerMS}, agc {hw.agcCnt}, jam {hw.jamInd})")
          self.gps_ant = ant
    loc = self.last.get("gpsLocationExternal")
    if "gpsLocationExternal" in self.last and loc is not self.last.get("_loc_seen"):
      self.last["_loc_seen"] = loc
      self.loc_t = now
    loc_alive = loc is not None and now - self.loc_t < 3.
    fix = loc_alive and bool(loc.flags & 1)
    if self.prev_fix is not None and fix != self.prev_fix:
      self.event(f"gps fix {'on' if fix else 'lost'} (sats {self.gps_sats}, strong {self.gps_strong}"
                 + (f", acc {loc.accuracy:.0f} m)" if fix else ")"))
    self.prev_fix = fix
    if fix and not self.clock_tried:
      self.gps_clock(loc)

    if ctl is not None:
      engage = (ctl.enabled, ctl.active)
      if self.prev_engage is not None and engage != self.prev_engage:
        p = self.prev_engage
        self.event(f"engage {b(p[0])}{b(p[1])} -> {b(engage[0])}{b(engage[1])} ({ctl.alertText1} {ctl.alertText2})")
      self.prev_engage = engage
      alert = f"{ctl.alertText1} {ctl.alertText2}".strip()
      if alert and alert != self.prev_alert:
        self.event(f"alert: {alert}")
      self.prev_alert = alert
      self.set_speed_events(cs, ctl)

    ms = self.last.get("managerState")
    if ms is not None:
      for p in ms.processes:
        down = p.shouldBeRunning and not p.running
        if down and p.name not in self.dead:
          self.event(f"process stopped: {p.name} (exit {p.exitCode})")
          self.dead.add(p.name)
        elif not down and p.name in self.dead:
          self.event(f"process back: {p.name}")
          self.dead.discard(p.name)

    self.panda_events()
    self.navi_events(now)

    ev = self.last.get("carEvents")
    if ev is not None:
      names = {str(e.name) for e in ev} - NORMAL_EVENTS
      added, cleared = names - self.events, self.events - names
      if added or cleared:
        self.event("events " + " ".join([f"+{n}" for n in sorted(added)] + [f"-{n}" for n in sorted(cleared)]))
      self.events = names

    now = time.monotonic()
    opt = None  # spst: no carControl.debugTextCC (optech-hkg's Hyundai SCC / cluster codes)
    if opt is not None and cs is not None:
      self.scc_events(cs, cc, ctl, opt, now)

    if ctl is not None and ctl.cumLagMs > LAG_EVENT_MS and now >= self.next_lag_event:
      self.event(f"controlsd lag {ctl.cumLagMs:.0f} ms")
      self.next_lag_event = now + 10.

    now = time.monotonic()
    if now < self.next_line or cs is None:
      return
    self.next_line = now + 1.0

    parts = [f"{datetime.datetime.now():%H:%M:%S}", f"{cs.vEgo * 3.6:5.1f}"]
    parts.append(f"{ctl.vCruise:3.0f}" if ctl is not None else "-")
    if ctl is not None and cc is not None:
      parts.append(f"{b(ctl.enabled)} {b(ctl.active)} {b(cc.latActive)} {b(cc.longActive)}")
    else:
      parts.append("- - - -")
    parts.append(f"{b(cs.gasPressed)} {b(cs.brakePressed)} {b(cs.steeringPressed)}")
    parts.append(f"{cs.steeringAngleDeg:6.1f} {cs.steeringTorque:6.0f}")
    parts.append(f"{cc.actuators.steer:5.2f} {cc.actuators.accel:5.2f}" if cc is not None else "- -")
    rs = self.last.get("radarState")
    if rs is not None and rs.leadOne.status:
      parts.append(f"{rs.leadOne.dRel:5.1f} {rs.leadOne.vRel * 3.6:5.1f}")
    else:
      parts.append("- -")
    ds = self.last.get("deviceState")
    if ds is not None:
      cpu = sum(ds.cpuUsagePercent) // len(ds.cpuUsagePercent) if len(ds.cpuUsagePercent) else 0
      temp = max(ds.cpuTempC) if len(ds.cpuTempC) else 0
      st = os.statvfs("/data")
      free_gb = st.f_bavail * st.f_frsize / 1e9
      parts.append(f"{cpu:3d} {temp:4.0f} {ds.memoryUsagePercent:3d} {free_gb:5.1f}")
    else:
      parts.append("- - - -")
    parts.append(f"{ctl.cumLagMs:5.0f}" if ctl is not None else "-")
    if now - self.gnss_t < 3. or loc_alive:
      acc = f"{loc.accuracy:5.0f}" if fix else "    -"
      parts.append(f"{b(fix)} {self.gps_sats:2d} {self.gps_strong:2d} {self.gps_cno:2d} {acc}")
    else:
      parts.append("- - - - -")
    md = messaging.recv_one_or_none(self.model_sock)
    rs_lag = f"{rs.cumLagMs:5.0f}" if rs is not None else "-"
    parts.append((f"{md.modelV2.frameDropPerc:4.1f} " if md is not None else "- ") + rs_lag)
    parts.append(f"{b(cs.cruiseState.available)} {b(cs.cruiseState.enabled)} {opt['m']}" if opt is not None else
                 f"{b(cs.cruiseState.available)} {b(cs.cruiseState.enabled)} -")
    if opt is not None:
      hud = cc.hudControl
      parts.append(f"{opt['i']} {opt['a']} {opt['f']}")
      parts.append(f"{b(hud.leftLaneVisible)} {b(hud.rightLaneVisible)} {opt['cl']} {opt['cw']}")
    else:
      parts += ["- - -", "- - - -"]
    parts.append("-")  # spst carState has no brakeLights (optech-hkg Hyundai only)
    btn = [opt[k] for k in BTN_KEYS] if opt is not None else None
    if btn is not None and self.line_btn is not None:
      parts.append(" ".join(str(n - o) for n, o in zip(btn, self.line_btn)))
    else:
      parts.append("- - - - -")
    self.line_btn = btn
    parts.append(" ".join(str(opt[k]) for k in FCA_KEYS) if opt is not None else "- - - -")
    self.out.write(" | ".join(parts) + "\n")
    self.cpu_top(now)

  def panda_events(self):
    """Panda safety mode / controls allowed / faults / harness changes right away (the switch to the car's safety mode
    is when openpilot starts replacing the car's messages), and CAN send / forward / receive errors when they grow."""
    ps = self.last.get("pandaStates")
    if ps is None or len(ps) == 0:
      return
    p = ps[0]
    state = (str(p.safetyModel), p.safetyParam, b(p.controlsAllowed), str(p.faultStatus),
             ",".join(str(f) for f in p.faults), str(p.harnessStatus), b(p.heartbeatLost), b(p.ignitionLine))
    if state != self.prev_panda:
      self.event("panda safety {} ({}) allowed {} fault {} [{}] harness {} heartbeatLost {} ign {}".format(*state)
                 + (f" (was {self.prev_panda[0]})" if self.prev_panda is not None else ""))
    self.prev_panda = state
    # optech 2026-12-06 MDPS 저속개조 (from optech-hkg): when the panda joined the MDPS after its power-on (panda
    # safety_mdps_probe.h report in gmlanSendErrs; a comma two has no GMLAN). Only when an MDPS talked on bus 1;
    # ordinary cars get no line.
    rep = getattr(p, "gmlanSendErrs", 0)
    if rep != self.prev_mdps_join and (rep >> 31) & 1 and (rep >> 12) & 4095:
      how = {0: "not joined by the panda", 1: "fast (MDPS-only line)", 2: "after CLU11+WHL+EMS", 3: "harness bus 1"}
      delay = rep & 4095
      flags = [n for bit, n in ((27, "MDPS on bus 0"), (26, "car msgs on OBD"), (25, "other ids on OBD")) if (rep >> bit) & 1]
      self.event(f"panda MDPS join: {how.get((rep >> 28) & 7, '?')}, first MDPS frame {((rep >> 12) & 4095) / 100:.2f} s "
                 f"after the panda's power-on, joined " + ("-" if delay == 4095 else f"{delay / 100:.2f} s later")
                 + (f" [{', '.join(flags)}]" if flags else ""))
    self.prev_mdps_join = rep
    # spst's pandaState (legacypilot) has no CAN error counters (and the C2 boardd fills no canState): count
    # controlsd's CAN receive errors (controlsState.canErrorCounter) and the panda's rx / tx buffer overflows.
    # (It read pandaState.canErrorCounter, which does not exist: every step stopped here, so the drive file had
    # only event lines and no status lines.)
    ctl = self.last.get("controlsState")
    errs = (ctl.canErrorCounter if ctl is not None else 0, p.rxBufferOverflow + p.txBufferOverflow)
    now = time.monotonic()
    if self.prev_panda_errs is None:
      self.prev_panda_errs = errs
    elif now >= self.next_panda_err_event and errs != self.prev_panda_errs:
      o = self.prev_panda_errs
      self.event(f"CAN errors +{errs[0] - o[0]} (total {errs[0]}), panda buffer overflow +{errs[1] - o[1]} "
                 f"(total {errs[1]})")
      self.next_panda_err_event = now + PANDA_ERR_EVENT_S
      self.prev_panda_errs = errs

  def cpu_top(self, now):
    """Every 60 s: the processes using the most CPU since the last snapshot (percent of one core)."""
    pl = messaging.recv_one_or_none(self.proc_sock)
    if pl is None:
      return
    snap = {p.pid: (p.name, p.cpuUser + p.cpuSystem) for p in pl.procLog.procs}
    if self.proc_prev is None:
      self.proc_prev = (now, snap)
      return
    if now >= self.next_cpu_event:
      dt = now - self.proc_prev[0]
      old = self.proc_prev[1]
      use = [(name, (t - old[pid][1]) / dt * 100.) for pid, (name, t) in snap.items() if pid in old and dt > 0]
      top = sorted(use, key=lambda x: -x[1])[:6]
      self.event("cpu top: " + ", ".join(f"{n} {u:.0f}%" for n, u in top))
      self.next_cpu_event = now + 60.
      self.proc_prev = (now, snap)


def free_path(start):
  """<date>-<time>.txt for a drive that started at `start`, -1, -2 ... when that name is taken: with the clock at
  1970 the same name comes back, and a drive is never appended to an older one."""
  base = os.path.join(LOG_DIR, start.strftime("%Y%m%d-%H%M%S"))
  path, n = base + ".txt", 1
  while os.path.exists(path):
    path, n = f"{base}-{n}.txt", n + 1
  return path


def rename_for_clock(log, path, start_mono):
  """The drive started with the clock at 1970 and now it is set (GPS or network time): give the file its real start
  time, so the phone page and the zip show the right date."""
  start = datetime.datetime.now() - datetime.timedelta(seconds=time.monotonic() - start_mono)
  new = free_path(start)
  try:
    os.rename(path, new)  # the open file keeps being written under the new name
  except OSError as e:
    log.event(f"drive file not renamed: {e}")
    return path
  log.event(f"clock set: this drive started {start:%Y-%m-%d %H:%M:%S}, the times above are the unset clock "
            f"(file {os.path.basename(path)} -> {os.path.basename(new)})")
  return new


def main():
  os.makedirs(LOG_DIR, exist_ok=True)
  # drive logs (<date>-<time>[-n].txt, also 1970... when the clock was not set yet) and crash tracebacks are kept
  # separately, newest KEEP_FILES of each by modification time
  names = [f for f in os.listdir(LOG_DIR) if f.endswith(".txt")]
  groups = ([f for f in names if f[:1].isdigit()], [f for f in names if f.startswith("crash-")])
  for group in groups:
    for f in sorted(group, key=lambda x: os.path.getmtime(os.path.join(LOG_DIR, x)))[:-KEEP_FILES]:
      try:
        os.remove(os.path.join(LOG_DIR, f))
      except OSError:
        pass

  # imported here, not at the top: a problem in the detail record must never stop the drive log itself
  try:
    from selfdrive.optech import blackbox
    blackbox.cleanup()
  except Exception:  # noqa: BLE001
    blackbox = None

  start_mono = time.monotonic()
  path = free_path(datetime.datetime.now())
  name_unset = not clock_ok()  # named 1970...: renamed once the clock is set (DriveLog.gps_clock or network time)
  with open(path, "a", buffering=1, encoding="utf8") as out:
    out.write(HEADER + "\n")
    log = DriveLog(out)
    # spst 2026-12-06: 고급 > 'GPS 종류' (OptechGpsSource 0 자동 / 1 판다 / 2 폰), the GPS in use (OptechGpsActive,
    # selfdrive/optech/optech_gps.py, which may switch during the drive: re-read every 5 s below) and the one that last
    # had a fix (OptechGpsLearned). optech-hkg's GpsSource key does not exist here.
    gps_params = gps_active = None
    try:
      from openpilot.common.params import Params
      gps_params = Params()
      choice = {"1": "panda", "2": "phone"}.get(gps_params.get("OptechGpsSource", encoding="utf8") or "0", "auto")
      learned = gps_params.get("OptechGpsLearned", encoding="utf8") or "none"
      gps_active = gps_params.get("OptechGpsActive", encoding="utf8") or "none yet"
      log.event(f"gps source: {gps_active} (menu {choice}, last fix with {learned})")
    except Exception:  # noqa: BLE001
      gps_params = None
    # optech 2026-12-15: the fan kind (OptechFanMode, written by thermald once the panda is seen: re-read every 5 s)
    fan_params = gps_params
    fan_mode = ""
    # the detail record of the same drive (blackbox.py, 10 rows a second), next to this file
    try:
      bb = blackbox.BlackBox(path[:-4] + blackbox.SUFFIX) if blackbox is not None else None
      if bb is None:
        log.event("detail record not started: blackbox.py could not be loaded")
    except Exception as e:  # noqa: BLE001
      bb = None
      log.event(f"detail record not started: {type(e).__name__}: {e}")
    errors = bb_errors = 0
    next_sync = time.monotonic() + 5.
    next_tick = time.monotonic()
    while True:
      try:
        log.step()
      except Exception as e:  # noqa: BLE001  (one bad message must not stop the log)
        errors += 1
        if errors <= 5:
          log.event(f"drivelog error: {type(e).__name__}: {e}")
      if bb is not None:
        try:
          bb.step()
        except Exception as e:  # noqa: BLE001  (the detail record must never stop the drive log)
          bb_errors += 1
          if bb_errors <= 5:
            log.event(f"detail record error: {type(e).__name__}: {e}")
      if time.monotonic() >= next_sync:  # a power cut at ignition off otherwise leaves the last minutes as zeros
        next_sync = time.monotonic() + 5.
        try:
          os.fsync(out.fileno())
        except OSError:
          pass
        if name_unset and clock_ok():
          name_unset = False
          path = rename_for_clock(log, path, start_mono)
          if bb is not None:
            bb.rename(path[:-4] + blackbox.SUFFIX)
        if gps_params is not None:
          try:
            now_gps = gps_params.get("OptechGpsActive", encoding="utf8") or "none yet"
            if now_gps != gps_active:
              log.event(f"gps source: {now_gps} (was {gps_active})")
              gps_active = now_gps
          except Exception:  # noqa: BLE001
            gps_params = None
        if fan_params is not None:
          try:
            now_fan = fan_params.get("OptechFanMode", encoding="utf8") or ""
            if now_fan != fan_mode:
              if now_fan:
                log.event(FAN_MODE_TEXT.get(now_fan, f"팬: {now_fan}"))
              fan_mode = now_fan
              if bb is not None:
                bb.fan_mode = now_fan
          except Exception:  # noqa: BLE001
            fan_params = None
      # 10 times a second, whatever the work above took (the detail record has one row per tick)
      next_tick = max(next_tick + 0.1, time.monotonic() - 0.05)
      time.sleep(max(0., next_tick - time.monotonic()))


if __name__ == "__main__":
  main()
