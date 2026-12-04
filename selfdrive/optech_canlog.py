#!/usr/bin/env python3
"""OPTECH 통신 기록 (2026-12-01, 니로 하이브리드 MDPS 저속개조 시험자: 시동 직후 전방 충돌 경고).

The same file runs in optech-hkg and in the OPKR fork (branch opkr-optech-log), so both cars' starts can be compared
line by line. When the car's CAN starts (after the phone booted), the first WINDOW_S seconds of every bus are kept
(0 = car, 1 = harness bus 1 / OBD-II lines = the MDPS of a 저속개조, 2 = camera, 128+ = what openpilot sent): a frame
whenever its data changes (at most MAX_PER_S a second per bus / address), the number of frames per address every
second, and the panda's state (its uptime: did it just boot with the car?) every second. After that only the KEY
addresses, from one CAN batch a second, written when they change, and the counts every 60 s.

File: <LOG_DIR>/canlog-<date>-<time>.txt.gz (newest KEEP_FILES, MAX_TOTAL_BYTES together); a new file when
the CAN comes back after CAN_GAP_S without (car off and on again with the phone still on). gzip text, one line each:
  #meta {...}                    start: version, wall clock, phone uptime
  P <t> {...}                    panda state (uptime s = since the panda booted)
  C <t> <bus> <addr> <hex>       a CAN frame (addr decimal)
  R <t> <s> <bus>:<addr>:<n> ... frames per bus / address in the last <s> seconds (after the window: 1 batch a second)
  E <t> <text>                   CAN on / off, errors
t = seconds since the first CAN batch of this file (the batches' logMonoTime).

Top level imports stay light: the OPKR manager imports every process module at start (prepare).
"""
import gzip
import json
import os
import time

KEEP_FILES = 30
MAX_TOTAL_BYTES = 300 * 1024 * 1024
WINDOW_S = 120.
MAX_PER_S = 20
CAN_GAP_S = 10.
FLUSH_S = 2.
LIGHT_EVERY_S = 1.
LIGHT_RATES_S = 60.
PANDA_LIGHT_S = 60.
# Hyundai / Kia classic CAN: MDPS12 / MDPS11 / SAS11, FCA11 / FCA12, SCC11-14, TCS13 / ESP12 / VSM11, LKAS11 / LKAS12,
# LFAHDA_MFC, CLU11 / CLU15, WHL_SPD11, E_EMS11 / EMS16 and a few cluster messages
KEY_ADDRS = {593, 897, 688, 909, 1155, 1056, 1057, 1290, 905, 916, 544, 356, 832, 1342, 1157, 1265, 1322, 902, 881, 608,
             1345, 1363}
# the OPKR fork records every drive; optech-hkg only MDPS 저속개조 cars (recording_wanted) or param OptechCanLog = 1
RECORD_ALWAYS = False
# OPKR fork: its own folder and page (optech_logweb.py); optech-hkg: next to the drive records, so the web page's
# '모두 받기' and one drive's zip take it along (carrot/tools/logserver.py canlog_files)
LOG_DIR = "/data/optech_canlog" if RECORD_ALWAYS else "/data/drivelog"
HKG_MDPS_FLAGS = 1048576 | 8388608  # values.HyundaiFlags.MDPS_BUS1 | MDPS_OBD (not imported: keep this file light)
PANDA_FIELDS = ("uptime", "safetyModel", "safetyParam", "controlsAllowed", "ignitionLine", "ignitionCan", "heartbeatLost",
                "faultStatus", "harnessStatus", "pandaType", "powerSaveEnabled", "usbPowerMode", "canSendErrs",
                "canFwdErrs", "canRxErrs", "safetyRxInvalid", "safetyTxBlocked", "gmlanSendErrs")
PANDA_COUNTERS = ("uptime", "canSendErrs", "canFwdErrs", "canRxErrs", "safetyRxInvalid", "safetyTxBlocked")
MDPS_JOIN_HOW = {0: "none", 1: "fast", 2: "obd-after-ems", 3: "harness-bus1"}


def mdps_join(v):
  """12-04: the panda's own MDPS 저속개조 report (panda safety_mdps_probe.h mdps_probe_report, sent in
  pandaState.gmlanSendErrs - a comma two has no GMLAN). None for an older panda / a GMLAN error count."""
  if not isinstance(v, int) or not (v >> 31) & 1:
    return None
  first, delay = (v >> 12) & 4095, v & 4095
  flags = [n for b, n in ((27, "car"), (26, "obdCarbus"), (25, "obdOther"), (24, "obdLines")) if (v >> b) & 1]
  return {"how": MDPS_JOIN_HOW.get((v >> 28) & 7, "?"), "firstMdps_s": None if first == 0 else first / 100.,
          "joinAfter_s": None if delay == 4095 else delay / 100., "flags": flags}


def phone_uptime():
  try:
    with open("/proc/uptime") as f:
      return float(f.read().split()[0])
  except (OSError, ValueError, IndexError):
    return -1.


def recording_wanted():
  if RECORD_ALWAYS:
    return True
  try:
    from common.params import Params
    p = Params()
  except Exception:  # noqa: BLE001
    return False
  try:
    if (p.get("OptechCanLog", encoding="utf8") or "") == "1":  # not in every params list: its own try
      return True
  except Exception:  # noqa: BLE001
    pass
  try:
    raw = p.get("CarParamsPersistent")
    if not raw:
      return False
    from cereal import car
    cp = car.CarParams.from_bytes(raw)
    return cp.carName == "hyundai" and bool(cp.flags & HKG_MDPS_FLAGS)
  except Exception:  # noqa: BLE001
    return False


def version_info():
  out = {}
  try:
    from common.params import Params
    p = Params()
    for k in ("GitBranch", "GitCommit", "GitRemote"):
      try:
        out[k] = p.get(k, encoding="utf8")
      except Exception:  # noqa: BLE001  (an older params list may not know a key)
        pass
  except Exception:  # noqa: BLE001
    pass
  return out


def cleanup():
  try:
    names = [n for n in os.listdir(LOG_DIR) if n.startswith("canlog-")]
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


def panda_dict(ps):
  d = {}
  for k in PANDA_FIELDS:
    try:
      v = getattr(ps, k)
    except Exception:  # noqa: BLE001  (a field this cereal does not have)
      continue
    d[k] = v if isinstance(v, (bool, int, float)) else str(v)
  try:
    d["faults"] = [str(x) for x in ps.faults]
  except Exception:  # noqa: BLE001
    pass
  join = mdps_join(d.get("gmlanSendErrs"))
  if join is not None:
    d["mdpsJoin"] = join
  return d


class CanLog:
  def __init__(self):
    import cereal.messaging as messaging
    self.messaging = messaging
    self.can_sock = messaging.sub_sock("can")
    self.panda_sock = messaging.sub_sock("pandaStates", conflate=True)
    self.f = None
    self.path = None
    self.reset()

  def reset(self):
    self.t0_ns = None
    self.last_ns = 0
    self.last_can_mono = 0.
    self.last_data = {}
    self.sent_sec = -1
    self.sent = {}
    self.counts = {}
    self.rates_from = 0.
    self.next_light = 0.
    self.prev_panda = None
    self.next_panda = 0.
    self.next_flush = 0.

  # ---------------- file ----------------
  def open(self):
    os.makedirs(LOG_DIR, exist_ok=True)
    cleanup()
    base = time.strftime("canlog-%Y%m%d-%H%M%S")
    path = os.path.join(LOG_DIR, base + ".txt.gz")
    n = 1
    while os.path.exists(path):
      path = os.path.join(LOG_DIR, f"{base}-{n}.txt.gz")
      n += 1
    self.path = path
    self.f = gzip.open(path, "wb", compresslevel=5)
    self.w("#meta " + json.dumps({"type": "start", "file": os.path.basename(path),
                                  "wall": time.strftime("%Y-%m-%dT%H:%M:%S"), "phone_uptime": round(phone_uptime(), 1),
                                  "version": version_info(), "window_s": WINDOW_S, "key_addrs": sorted(KEY_ADDRS)},
                                 ensure_ascii=False))

  def close(self):
    if self.f is not None:
      try:
        self.f.close()
      except OSError:
        pass
    self.f = None
    self.reset()

  def w(self, line):
    self.f.write((line + "\n").encode("utf8"))

  def t(self, ns):
    return f"{(ns - self.t0_ns) / 1e9:.3f}"

  # ---------------- CAN ----------------
  def batch(self, raw, full):
    ev = self.messaging.log_from_bytes(raw)
    ns = ev.logMonoTime
    if self.t0_ns is None:
      self.t0_ns = ns
      self.rates_from = 0.
    self.last_ns = ns
    rel = (ns - self.t0_ns) / 1e9
    sec = int(rel)
    if sec != self.sent_sec:
      self.sent_sec = sec
      self.sent = {}
    limit = MAX_PER_S if full else 1
    tt = None
    n_car = 0
    for m in ev.can:
      key = (m.src, m.address)
      self.counts[key] = self.counts.get(key, 0) + 1
      if m.src < 128:
        n_car += 1
      if not full and m.address not in KEY_ADDRS:
        continue
      dat = bytes(m.dat)
      if self.last_data.get(key) == dat:
        continue
      n = self.sent.get(key, 0)
      if n >= limit:
        continue
      self.sent[key] = n + 1
      self.last_data[key] = dat
      if tt is None:
        tt = self.t(ns)
      self.w(f"C {tt} {m.src} {m.address} {dat.hex()}")
    return rel, n_car

  def has_car_frames(self, raw):
    return any(m.src < 128 for m in self.messaging.log_from_bytes(raw).can)

  def rates(self, rel):
    span = rel - self.rates_from
    items = " ".join(f"{b}:{a}:{n}" for (b, a), n in sorted(self.counts.items()))
    self.w(f"R {rel:.3f} {span:.1f} {items}")
    self.counts = {}
    self.rates_from = rel

  # ---------------- panda ----------------
  def panda(self, rel, in_window):
    msg = self.messaging.recv_one_or_none(self.panda_sock)
    if msg is None or len(msg.pandaStates) == 0:
      return
    d = panda_dict(msg.pandaStates[0])
    same = {k: v for k, v in d.items() if k not in PANDA_COUNTERS}
    changed = same != self.prev_panda
    if changed or rel >= self.next_panda:
      self.w(f"P {rel:.3f} " + json.dumps(d, ensure_ascii=False, separators=(",", ":")))
      self.prev_panda = same
      self.next_panda = rel + (1. if in_window else PANDA_LIGHT_S)

  # ---------------- loop ----------------
  def step(self):
    mono = time.monotonic()
    raws = self.messaging.drain_sock_raw(self.can_sock)
    if self.f is None:
      # wait for the car's CAN (boardd also sends batches without frames while the car is off)
      start = next((i for i, raw in enumerate(raws) if self.has_car_frames(raw)), None)
      if start is None:
        return
      self.open()
      raws = raws[start:]
      self.last_can_mono = mono
    if raws:
      rel = (self.last_ns - self.t0_ns) / 1e9 if self.t0_ns is not None else 0.
      in_window = self.t0_ns is None or rel < WINDOW_S
      if in_window:
        first = self.t0_ns is None
        for raw in raws:
          rel, n_car = self.batch(raw, True)
          if n_car:
            self.last_can_mono = mono
        if first:
          self.w(f"E {rel:.3f} CAN on (phone up {phone_uptime():.0f} s)")
        if rel - self.rates_from >= 1.:
          self.rates(rel)
        if rel >= WINDOW_S:
          self.w(f"E {rel:.3f} window over: key addresses only, one batch a second")
      elif mono >= self.next_light:
        self.next_light = mono + LIGHT_EVERY_S
        rel, n_car = self.batch(raws[-1], False)
        if n_car:
          self.last_can_mono = mono
        if rel - self.rates_from >= LIGHT_RATES_S:
          self.rates(rel)
      self.panda(rel, in_window)
    if mono - self.last_can_mono > CAN_GAP_S:
      rel = (self.last_ns - self.t0_ns) / 1e9 if self.t0_ns is not None else 0.
      self.w(f"E {rel:.3f} CAN off for {CAN_GAP_S:.0f} s (car off): file closed")
      self.close()
      return
    if self.f is not None and mono >= self.next_flush:
      self.next_flush = mono + FLUSH_S
      self.f.flush()


def main():
  while not recording_wanted():
    time.sleep(60.)
  cl = CanLog()
  errors = 0
  while True:
    try:
      cl.step()
    except Exception as e:  # noqa: BLE001  (never stop: a stopped process would raise 'process not running')
      errors += 1
      if errors <= 5 and cl.f is not None:
        try:
          cl.w(f"E 0 error {type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
          pass
      time.sleep(1.)
    time.sleep(0.02)


if __name__ == "__main__":
  main()
