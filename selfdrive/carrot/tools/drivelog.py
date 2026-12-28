#!/usr/bin/env python3
"""Small text drive log for road tests without a laptop.

Runs while onroad (started by manager) and writes /data/drivelog/<date>-<time>.txt:
  * one status line per second (speed, set speed, engage state, pedals, steering, lead,
    average CPU %, max CPU temp, memory %, free storage GB, fan % / rpm / hottest device temp)
  * an event line right away when engage state or the alert text changes, a fault event appears or clears
    (canError, steerUnavailable, commIssue, radarFault, ...), controlsd lags, or a process stops
  * python process crashes write their traceback to crash-<time>-<name>.txt (selfdrive/manager/process.py)
  * next to it the detail record <date>-<time>.bb.gz (blackbox.py, 2026-11-29): 10 rows a second of everything the
    report tool (tools/drive_report.py on the PC) needs, the settings, the car params and the GPS position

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
            "gpsLocationExternal", "pandaStates", "peripheralState")

# events that happen in normal driving (buttons, pedals, lane change prompts): not written as faults
NORMAL_EVENTS = {
  "buttonCancel", "buttonEnable", "pcmEnable", "pcmDisable", "pedalPressed", "gasPressedOverride", "steerOverride",
  "preEnableStandstill", "preLaneChangeLeft", "preLaneChangeRight", "laneChange", "resumeRequired",
  "cruisePaused", "cruiseResume", "trafficSignGreen", "trafficSignChanged", "autoHold", "trafficStopping",
  "speedDown", "audioPrompt", "audioRefuse", "stopStop", "audioLaneChange", "audioTurn", "brakeHold",
}
LAG_EVENT_MS = 100  # controlsd frame late by more than this -> event (at most every 10 s)

HEADER = ("# time | v km/h | set | en act lat lon | gas brk str | angle torque | steerCmd accel | "
          "lead d/vrel | cpu% temp mem% freeGB | lag ms | gps fix sats strong cno accm | fdrop% radarlag | "
          "carSCC main on mode | cluster info alert fail | lane L R cam camWarn | brakeLight | btn/s RESoff RESon SET GAP CANCEL | "
          "FCA fail status camFCW fusion | leadSrc | fan% rpm maxT")
# fan (2026-12-01, Ray tester 'sudden loud noise while driving'): fan % thermald asks for, the fan's rpm (panda), the
# hottest of CPU / memory / GPU (what the fan follows). An event when it jumps within FAN_JUMP_S: the % thermald asks
# for (temperature) or only the rpm (the panda's own 50 % when it loses boardd's heartbeat)
FAN_JUMP_S = 3.
FAN_JUMP_PCT = 15
FAN_JUMP_RPM = 800  # .246 (C2, uno): 31 % ~ 1820 rpm, so the panda's own 50 % from 30 % is about +1100 rpm
FAN_EVENT_S = 10.  # at most one fan event this often


def fan_percent(ds):
  """fan % thermald asks for. EON (white / grey panda, EonFanController) gives the raw fan level 0 / 16384 / 32768 /
  65535 instead of a % (K7 HEV tester 2026-12-02: 'fan up 0% -> 16384%') -> 0 / 25 / 50 / 100 %"""
  v = int(ds.fanSpeedPercentDesired)
  return round(v * 100 / 65535) if v > 100 else v


# optech 2026-12-14: the fan kinds thermald reports in OptechFanMode (fan_controller.mode)
FAN_MODE_TEXT = {
  "uno": "팬: C2 보드(uno) - 온도로 속도 조절, 회전수(rpm) 기록",
  "eon": "팬: EON 케이스 팬 보드 - 온도로 4단계 조절, 회전수는 읽을 수 없음 (rpm 칸 -)",
  "none": "팬: 제어할 팬 없음 (팬 보드 없음, 케이스 팬 직결 등) - 팬 %, rpm 칸 -, 온도만 기록",
  "tici": "팬: tici",
}


def fan_unknown(mode):
  """(fan % unknown, rpm unknown) for the fan kind: uno and not yet known -> both shown as before"""
  return mode == "none", mode in ("eon", "none")


def device_max_temp(ds):
  """the hottest of CPU / memory / GPU (°C): what thermald's fan controller follows (before its filter)"""
  temps = list(ds.cpuTempC) + list(ds.gpuTempC) + [ds.memoryTempC]
  return max(temps) if temps else 0.

# carControl.debugTextCC from the Hyundai carcontroller (drive_record_text): SCC radar -> cluster codes, the stock
# camera's lane state and the cruise buttons openpilot sent (counts since start)
OPT_KEYS = ("i", "a", "f", "m", "cl", "cw", "r0", "r1", "s", "g", "c")
BTN_KEYS = ("r0", "r1", "s", "g", "c")
# added 2026-11-23 (-1 when the car / an older carcontroller does not give them): the forward collision-avoidance
# fault (FCA_Failinfo / AEB_Failinfo, non-zero = the cluster's '전방 충돌방지 보조 시스템을 점검하세요') and state,
# and the stock camera's FCW state and radar fusion state from LKAS11
FCA_KEYS = ("fi", "fs", "cf", "cu")
# added 2026-12-06, K5 JF only (-1 on other cars): the engine's own cruise main / set lamps (EMS16), the SCC radar's
# own main (SCC11 MainMode_ACC) and the ESC's ACC_REQ / ACCEnable (TCS13)
ENGINE_KEYS = ("em", "es", "rm", "ar", "ae")
# added 2026-12-08, Soul EV (SK3) openpilot long only (carcontroller EscAccWatch, selfdrive/car/hyundai/esc_acc_watch.py):
# xe = the ESC's view of openpilot's speed control now (ESC_NAMES), xn = ACC_REQ drops while engaged so far, and for 1 s
# after each drop: xs its number, xb / xd the ESC values the frame before / at the drop, xa the accel openpilot last sent
# (x100), xh the frames 0.5 s before to 0.2 s after (10 ms each: ACC_REQ, DriverBraking, SCCReqLim, DriverOverride, the
# ACCMode openpilot sent or '-' for none, '~ms' a late frame, '|' the drop frame)
ESC_NAMES = ("req", "brk", "lim", "ovr", "dc", "equip", "vsm", "tq", "ref", "base")
ESC_STATE_EVENT_S = 2.  # at most one 'ESC state' event this often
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
    opt.update({k: int(d.get(k, -1)) for k in FCA_KEYS + ENGINE_KEYS})
    opt.update({k: int(d.get(k, -1)) for k in ("xn", "xs")})
    opt["xa"] = int(d.get("xa", 0))
    opt.update({k: esc_values(d.get(k)) for k in ("xe", "xb", "xd")})
    opt["xh"] = d.get("xh", "")
    return opt
  except (ValueError, KeyError):
    return None


def esc_values(s):
  """'1,0,0,0,1,1,1,12,35,30' -> tuple of ESC_NAMES values, None when not given (other cars) or malformed"""
  try:
    v = tuple(int(x) for x in s.split(","))
  except (AttributeError, ValueError):
    return None
  return v if len(v) == len(ESC_NAMES) else None


def esc_text(v):
  if v is None:
    return "-"
  return (f"ACC_REQ {v[0]} brake {v[1]} reqLim {v[2]} override {v[3]} DCEnable {v[4]} equip {v[5]} VSM {v[6]} "
          f"torque {v[7]}% ref {v[8] / 100:.2f} base {v[9] / 100:.2f}")


def esc_frames_summary(frames):
  """The 0.5 s before an ACC_REQ drop in numbers (see ESC_NAMES for the frame format)."""
  toks = frames.split(".") if frames else []
  drop = next((i for i, t in enumerate(toks) if t.startswith("|")), len(toks))
  before = [t for t in toks[:drop] if len(t) >= 5]
  brk = sum(1 for t in before if t[1] == "1")
  lim = sum(1 for t in before if t[2] != "0")
  ovr = sum(1 for t in before if t[3] != "0")
  modes = {}
  for t in before:
    if t[4] != "-":
      modes[t[4]] = modes.get(t[4], 0) + 1
  late = []
  for t in toks:
    if "~" in t:
      try:
        late.append(int(t.split("~", 1)[1]))
      except ValueError:
        pass
  sent = " ".join(f"{m}:{n}" for m, n in sorted(modes.items())) or "-"
  return (f"0.5 s before: brake {brk} frames, reqLim {lim}, override {ovr}, ACCMode sent {sent}; "
          f"late frames {len(late)} (max {max(late) if late else 0} ms)")


DIAG_FILE = os.path.join(LOG_DIR, "diag.txt")
DIAG_MAX_BYTES = 2_000_000
DIAG_QUEUE_MAX = 1000  # lines waiting for the storage in one process; more are dropped (and counted in the file)

# diag lines are written by a helper thread (one per process, started by the first line), 2026-12-12: Soul EV
# 15:38:48 and 12-08 07:58:32 '레이더 오류' = radard waited ~0.45 s inside its own diag file write (the storage was
# slow for a moment; the drive record stopped at the same instant), radarState came > 0.5 s late -> radarFault.
# controlsd (100 Hz), the planners and radard now only queue the line and go on; comma / StarPilot radard write no
# files at all (cloudlog -> logmessaged). File I/O releases the Python lock, so the waiting helper holds nobody up.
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
    self.fan_mode = ""  # OptechFanMode from thermald (uno / eon / none), set in main()
    self.prev_engage = None
    self.prev_alert = ""
    self.dead = set()
    self.events = set()
    self.next_line = time.monotonic()
    self.next_lag_event = 0.
    # GPS (uno uBlox or phone, see selfdrive/optech_gps.py): satellites from ubloxGnss.measurementReport, which shares the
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
    self.prev_engine = None    # (engine main lamp, engine set lamp, radar main), K5 JF only
    self.prev_esc_snap = None  # number of the last ACC_REQ drop written (Soul EV SK3 openpilot long)
    self.prev_esc_state = None  # (reqLim, DCEnable, equip, VSM) last written
    self.next_esc_event = 0.
    # panda: safety mode (the moment openpilot takes the car's messages over), faults, CAN errors
    self.prev_panda = None
    self.prev_mdps_join = None
    self.prev_panda_errs = None
    self.next_panda_err_event = 0.
    # '주행 중 밝기' (screen_events)
    self.drive_dim = 0
    self.next_dim_read = 0.
    self.prev_screen = None
    # fan (fan_events): (time, desired %, rpm) of the last FAN_JUMP_S seconds
    self.fan_hist = []
    self.next_fan_event = 0.

  def fan_events(self, now):
    """'fan up' event when the fan % thermald asks for or the fan's rpm jumps within FAN_JUMP_S (at most every
    FAN_EVENT_S): with the temperatures, so a loud moment the driver noticed can be matched to the cause."""
    ds, per = self.last.get("deviceState"), self.last.get("peripheralState")
    if ds is None or per is None:
      return
    pct, rpm = fan_percent(ds), int(per.fanSpeedRpm)
    self.fan_hist = [h for h in self.fan_hist if now - h[0] <= FAN_JUMP_S] + [(now, pct, rpm)]
    lo_pct = min(h[1] for h in self.fan_hist)
    lo_rpm = min(h[2] for h in self.fan_hist)
    if now >= self.next_fan_event and (pct - lo_pct >= FAN_JUMP_PCT or rpm - lo_rpm >= FAN_JUMP_RPM):
      cpu = max(ds.cpuTempC) if len(ds.cpuTempC) else 0
      gpu = max(ds.gpuTempC) if len(ds.gpuTempC) else 0
      self.event(f"fan up {lo_pct}% -> {pct}%, rpm {lo_rpm} -> {rpm} in {FAN_JUMP_S:.0f} s "
                 f"(cpu {cpu:.0f} mem {ds.memoryTempC:.0f} gpu {gpu:.0f} C, thermal {ds.thermalStatus})")
      self.next_fan_event = now + FAN_EVENT_S

  def context(self, cs, cc, ctl):
    """Short state for an event line: what the driver and openpilot were doing at that moment."""
    hud = cc.hudControl
    rs = self.last.get("radarState")
    lead = f"{rs.leadOne.dRel:.0f}m" if rs is not None and rs.leadOne.status else "-"
    vset = f"{ctl.vCruise:.0f}" if ctl is not None else "-"
    return (f"[v {cs.vEgo * 3.6:.0f} set {vset} oplong {b(cc.longActive)} brk {b(cs.brakePressed)} "
            f"brkLight {b(cs.brakeLights)} gas {b(cs.gasPressed)} lane {b(hud.leftLaneVisible)}{b(hud.rightLaneVisible)} "
            f"lead {lead} angle {cs.steeringAngleDeg:.0f}]")

  def scc_events(self, cs, cc, ctl, opt, now):
    ctx = self.context(cs, cc, ctl)
    car_scc = (cs.cruiseState.available, cs.cruiseState.enabled)
    eng = ""
    if opt["em"] >= 0:
      eng = (f"engine lamp main {opt['em']} set {opt['es']}, radar main {opt['rm']}, "
             f"ESC ACC_REQ {opt['ar']} ACCEnable {opt['ae']} ")
    esc = f"ESC {esc_text(opt['xe'])} " if opt["xe"] is not None else ""
    if self.prev_car_scc is not None and car_scc != self.prev_car_scc:
      what = "on" if car_scc[1] else ("off" if car_scc[0] else "main off")
      self.event(f"car SCC {what} (mode {opt['m']}, cluster info {opt['i']}) {eng}{esc}{ctx}")
    self.prev_car_scc = car_scc

    # Soul EV SK3 openpilot long (2026-12-08): every ACC_REQ drop while engaged, 0.5 s before it frame by frame
    if opt["xs"] > 0 and opt["xs"] != self.prev_esc_snap:
      self.prev_esc_snap = opt["xs"]
      self.event(f"ESC ACC_REQ drop #{opt['xs']} ({opt['xn']} so far): {esc_frames_summary(opt['xh'])}; frame before "
                 f"[{esc_text(opt['xb'])}], at the drop [{esc_text(opt['xd'])}], openpilot accel {opt['xa'] / 100:.2f} {ctx}")
      self.event(f"ESC ACC_REQ drop #{opt['xs']} frames (10 ms each: ACC_REQ brake reqLim override sentMode, "
                 f"~ms late, | drop): {opt['xh']}")
    # ... and the ESC's own state, at the start and on a change
    if opt["xe"] is not None:
      v = opt["xe"]
      state = (v[2], v[4], v[5], v[6])
      if state != self.prev_esc_state and (self.prev_esc_state is None or now >= self.next_esc_event):
        start = " (start)" if self.prev_esc_state is None else ""
        self.event(f"ESC state{start}: reqLim {state[0]} DCEnable {state[1]} equip {state[2]} VSM {state[3]} {ctx}")
        self.prev_esc_state = state
        self.next_esc_event = now + ESC_STATE_EVENT_S

    # K5 JF (2026-12-06): the engine's own cruise lamps and the radar's main, written at the start and on every change
    if opt["em"] >= 0:
      engine = (opt["em"], opt["es"], opt["rm"])
      if engine != self.prev_engine:
        start = " (start)" if self.prev_engine is None else ""
        self.event(f"engine cruise{start}: {eng}{ctx}")
      self.prev_engine = engine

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
    """What the navigation link delivers (Soul EV tester 2026-11-25: connected but no turn arrows). active (see
    road_speed_limiter): 200+ route guidance / Tmap SDI data, 1-99 an NDA app linked (its cameras come in the NDA
    fields). naviSource: the port it came in on (the screen's NAVI CARROT / NAVI NDA badge). A line on every change of
    link, turn or camera, at most every 2 s."""
    msg = messaging.recv_one_or_none(self.navi_sock)
    if msg is None:
      return
    r = msg.roadLimitSpeed
    src = {1: "CARROT", 2: "RusiWay(NDA)", 4: "RusiWay(7706)"}.get(r.naviSource, "-")  # 2/4: RusiWay NDA / carrot way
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
      self.screen_events(ctl, now)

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
    self.fan_events(now)

    ev = self.last.get("carEvents")
    if ev is not None:
      names = {str(e.name) for e in ev} - NORMAL_EVENTS
      added, cleared = names - self.events, self.events - names
      if added or cleared:
        self.event("events " + " ".join([f"+{n}" for n in sorted(added)] + [f"-{n}" for n in sorted(cleared)]))
      self.events = names

    now = time.monotonic()
    opt = parse_opt(cc.debugTextCC) if cc is not None else None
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
    # optech (2026-11-26): free storage measured here, so it is in the log even when thermald (deviceState) is down
    try:
      st = os.statvfs("/data")
      free_gb = f"{st.f_bavail * st.f_frsize / 1e9:5.1f}"
    except OSError:
      free_gb = "-"
    if ds is not None:
      cpu = sum(ds.cpuUsagePercent) // len(ds.cpuUsagePercent) if len(ds.cpuUsagePercent) else 0
      temp = max(ds.cpuTempC) if len(ds.cpuTempC) else 0
      parts.append(f"{cpu:3d} {temp:4.0f} {ds.memoryUsagePercent:3d} {free_gb}")
    else:
      parts.append(f"- - - {free_gb}")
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
    parts.append(b(cs.brakeLights))
    btn = [opt[k] for k in BTN_KEYS] if opt is not None else None
    if btn is not None and self.line_btn is not None:
      parts.append(" ".join(str(n - o) for n, o in zip(btn, self.line_btn)))
    else:
      parts.append("- - - - -")
    self.line_btn = btn
    parts.append(" ".join(str(opt[k]) for k in FCA_KEYS) if opt is not None else "- - - -")
    # where leadOne came from: R = a radar point (camera-matched or the low-speed rule), V = camera only (added 2026-11-24)
    parts.append(("R" if rs.leadOne.radar else "V") if rs is not None and rs.leadOne.status else "-")
    per = self.last.get("peripheralState")
    # optech 2026-12-14: what this device cannot know is '-', not 0 (EON fan board: no rpm, no fan board: neither)
    no_pct, no_rpm = fan_unknown(self.fan_mode)
    parts.append((f"{fan_percent(ds):3d}" if ds is not None and not no_pct else "  -") + " "
                 + (f"{per.fanSpeedRpm:5d}" if per is not None and not no_rpm else "    -") + " "
                 + (f"{device_max_temp(ds):4.0f}" if ds is not None else "   -"))
    self.out.write(" | ".join(parts) + "\n")
    self.cpu_top(now)

  def screen_events(self, ctl, now):
    """'주행 중 밝기' (OptechDriveDim, ui.cc Device::updateBrightness) set: which warning brings a dimmed screen back.
    Only a warning drawn on the screen does (status not normal, size not none); a prompt without a box only changes
    the status (Soul EV tester 2026-11-27: 0.5 s flashes at '화면 밝기 0%'). Touches are not visible here."""
    if now >= self.next_dim_read:
      self.next_dim_read = now + 10.
      try:
        from common.params import Params
        self.drive_dim = int(Params().get("OptechDriveDim", encoding="utf8") or 0)
      except Exception:  # noqa: BLE001
        self.drive_dim = 0
    reason = None
    if self.drive_dim != 0 and str(ctl.alertStatus) != "normal":
      text = f"{ctl.alertText1} {ctl.alertText2}".strip()
      if str(ctl.alertSize) != "none":
        reason = f"screen bright: {ctl.alertStatus} warning '{text}'"
      else:
        reason = f"screen stays dark: {ctl.alertStatus} prompt without a box '{text}'"
    if reason != self.prev_screen:
      if reason is not None:
        self.event(reason)
      elif self.prev_screen.startswith("screen bright"):
        self.event("screen: warning over, dimming rules again")
      self.prev_screen = reason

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
    # 12-04: MDPS 저속개조 - when the panda joined the MDPS after its power-on (panda safety_mdps_probe.h report in
    # gmlanSendErrs; a comma two has no GMLAN). Only when an MDPS talked on bus 1; ordinary cars get no line.
    rep = getattr(p, "gmlanSendErrs", 0)
    if rep != self.prev_mdps_join and (rep >> 31) & 1 and (rep >> 12) & 4095:
      how = {0: "not joined by the panda", 1: "fast (MDPS-only line)", 2: "after CLU11+WHL+EMS", 3: "harness bus 1"}
      delay = rep & 4095
      flags = [n for bit, n in ((27, "MDPS on bus 0"), (26, "car msgs on OBD"), (25, "other ids on OBD")) if (rep >> bit) & 1]
      self.event(f"panda MDPS join: {how.get((rep >> 28) & 7, '?')}, first MDPS frame {((rep >> 12) & 4095) / 100:.2f} s "
                 f"after the panda's power-on, joined " + ("-" if delay == 4095 else f"{delay / 100:.2f} s later")
                 + (f" [{', '.join(flags)}]" if flags else ""))
    self.prev_mdps_join = rep
    errs = (p.canSendErrs, p.canFwdErrs, p.canRxErrs)
    now = time.monotonic()
    if self.prev_panda_errs is None:
      self.prev_panda_errs = errs
    elif now >= self.next_panda_err_event and errs != self.prev_panda_errs:
      d = [n - o for n, o in zip(errs, self.prev_panda_errs)]
      self.event(f"panda CAN errors send +{d[0]} fwd +{d[1]} rx +{d[2]} (total {errs[0]} {errs[1]} {errs[2]})")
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


def drive_log_enabled():
  """optech 2026-12-18 (Soul EV tester, for CPU: where is the switch to stop the drive records?): 고급 > 주행 기록 남기기
  (OptechDriveLog, default on). Read once when the drive starts, so a change applies from the next drive. Off: no drive
  log, detail record or freeze watch this drive (about 7-9 % of one core). diag.txt lines of other processes stay."""
  try:
    from common.params import Params
    return Params().get("OptechDriveLog", encoding="utf8") != "0"
  except Exception:  # noqa: BLE001
    return True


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

  # imported here, not at the top: controlsd / radard / planners import diag_write from this file
  from selfdrive.carrot.tools import blackbox
  blackbox.cleanup()

  if not drive_log_enabled():
    while True:  # idle until manager stops it offroad (it is in controlsd IGNORE_PROCESSES, exiting would also do)
      time.sleep(60.)

  start_mono = time.monotonic()
  path = free_path(datetime.datetime.now())
  name_unset = not clock_ok()  # named 1970...: renamed once the clock is set (DriveLog.gps_clock or network time)
  with open(path, "a", buffering=1, encoding="utf8") as out:
    out.write(HEADER + "\n")
    log = DriveLog(out)
    # optech 2026-12-06: the GPS in use (OptechGpsActive, picked by selfdrive/optech_gps.py, which may switch during the
    # drive: re-read every 5 s below) and the one that last had a fix (OptechGpsLearned)
    gps_params = gps_active = None
    try:
      from common.params import Params
      gps_params = Params()
      learned = gps_params.get("OptechGpsLearned", encoding="utf8") or "none"
      gps_active = gps_params.get("OptechGpsActive", encoding="utf8") or "phone"
      log.event(f"gps source: {gps_active} (auto, last fix with {learned})")
    except Exception:  # noqa: BLE001
      gps_params = None
    # optech 2026-12-14: the fan kind (OptechFanMode, written by thermald once the panda is seen: re-read every 5 s below)
    fan_params = gps_params
    # optech 2026-11-29: the detail record of the same drive (blackbox.py, 10 rows a second), next to this file
    try:
      bb = blackbox.BlackBox(path[:-4] + blackbox.SUFFIX)
    except Exception as e:  # noqa: BLE001
      bb = None
      log.event(f"detail record not started: {type(e).__name__}: {e}")
    # optech 2026-12-06: device freeze watch (stallwatch.py, its own thread, /proc only) -> one diag line per freeze
    watch = None
    try:
      from selfdrive.carrot.tools.stallwatch import StallWatch
      watch = StallWatch(diag_write)
      watch.start()
    except Exception as e:  # noqa: BLE001
      watch = None
      log.event(f"freeze watch not started: {type(e).__name__}: {e}")
    # optech 2026-12-29: the car's own navigation signals as they come in, only with '순정 내비 사용' on (stock_navi_log.py)
    navi_log = None
    try:
      from selfdrive.carrot.tools.stock_navi_log import StockNaviLog, stock_navi_wanted
      if stock_navi_wanted():
        navi_log = StockNaviLog(log.event)
    except Exception as e:  # noqa: BLE001
      log.event(f"stock navi record not started: {type(e).__name__}: {e}")
    errors = bb_errors = 0
    next_sync = time.monotonic() + 5.
    next_tick = time.monotonic()
    next_slow_line = 0.
    cpu_after_at = cpu_after_from = None  # 2026-12-18: one 'CPU after the storage stall' line 10 s after a long one
    while True:
      t0 = time.monotonic()
      if watch is not None:
        watch.loop_t0 = t0
      try:
        log.step()
      except Exception as e:  # noqa: BLE001  (one bad message must not stop the log)
        errors += 1
        if errors <= 5:
          log.event(f"drivelog error: {type(e).__name__}: {e}")
      if navi_log is not None:
        try:
          navi_log.step()
        except Exception as e:  # noqa: BLE001  (off for this drive, the drive log goes on)
          navi_log = None
          log.event(f"stock navi record stopped: {type(e).__name__}: {e}")
      t1 = time.monotonic()
      if bb is not None:
        try:
          bb.step()
        except Exception as e:  # noqa: BLE001  (the detail record must never stop the drive log)
          bb_errors += 1
          if bb_errors <= 5:
            log.event(f"detail record error: {type(e).__name__}: {e}")
      t2 = t3 = time.monotonic()
      if t2 >= next_sync:  # a power cut at ignition off otherwise leaves the last minutes as zeros
        next_sync = t2 + 5.
        try:
          os.fsync(out.fileno())
        except OSError:
          pass
        t3 = time.monotonic()
        if name_unset and clock_ok():
          name_unset = False
          path = rename_for_clock(log, path, start_mono)
          if bb is not None:
            bb.rename(path[:-4] + blackbox.SUFFIX)
        if gps_params is not None:
          try:
            now_gps = gps_params.get("OptechGpsActive", encoding="utf8") or "phone"
            if now_gps != gps_active:
              log.event(f"gps source: {now_gps} (was {gps_active})")
              gps_active = now_gps
          except Exception:  # noqa: BLE001
            gps_params = None
        if fan_params is not None:
          try:
            now_fan = fan_params.get("OptechFanMode", encoding="utf8") or ""
            if now_fan != log.fan_mode:
              if now_fan:
                log.event(FAN_MODE_TEXT.get(now_fan, f"팬: {now_fan}"))
              log.fan_mode = now_fan
              if bb is not None:
                bb.fan_mode = now_fan
          except Exception:  # noqa: BLE001
            fan_params = None
      # optech 2026-12-06: which part of this loop took long (the freeze watch says what the device did meanwhile):
      # only the file sync slow = storage, every part slow = the whole device
      if watch is not None:
        watch.loop_t0 = None
      if t3 - t0 >= 2. and t3 >= next_slow_line:
        diag_write(f"주행 기록 한 번에 {t3 - t0:.1f}초 걸림 (읽기 {t1 - t0:.1f}초, 상세 기록 {t2 - t1:.1f}초, "
                   f"파일 저장 {t3 - t2:.1f}초)")
        next_slow_line = t3 + 10.
        # 2026-12-18 (DN8 HEV: storage stuck up to 40 s, 19 % of a drive, once followed by '기기 내부 통신 느림'): what the
        # storage and the other processes did meanwhile (stallwatch.py), and 10 s later who used the CPU after it
        if t3 - t0 >= 5. and watch is not None:
          try:
            diag_write(watch.storage_line(t0, t3))
          except Exception as e:  # noqa: BLE001
            diag_write(f"저장 멈춤 기록 오류: {type(e).__name__}: {e}")
          cpu_after_at, cpu_after_from = t3 + 10., t3
      if cpu_after_at is not None and time.monotonic() >= cpu_after_at:
        try:
          diag_write(watch.cpu_after_line(cpu_after_from))
        except Exception as e:  # noqa: BLE001
          diag_write(f"저장 멈춤 기록 오류: {type(e).__name__}: {e}")
        cpu_after_at = cpu_after_from = None
      # 10 times a second, whatever the work above took (the detail record has one row per tick)
      next_tick = max(next_tick + 0.1, time.monotonic() - 0.05)
      time.sleep(max(0., next_tick - time.monotonic()))


if __name__ == "__main__":
  main()
