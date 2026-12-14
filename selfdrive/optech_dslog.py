#!/usr/bin/env python3
"""OPTECH 볼트 감속 기록 (ds5ajd 0814 기록판 ds5ajd-optech-log, 2026-12-14).

Why: a Bolt EV tester (comma pedal, gear D) remembers this branch slowing down well in D, while optech-spst in D
slows only ~-0.4 m/s^2. This records how ds5ajd really drives in D so both can be compared on the same car / roads.
Nothing here sends anything to the car; ds5ajd itself is unchanged.

Every ignition (carState starts after >= 10 s of silence) opens /data/optech_dslog/dslog-YYYYmmdd-HHMMSS.txt.gz:
  '#' header lines (version, car), then one CSV row every 0.1 s:
  speed / accel / gear / pedals, openpilot's accel ask, comma pedal command, regen icon wish, plan, lead car,
  and per 0.1 s counts of the CAN frames that matter:
    bd_tx   = regen paddle frames (189 = 0xBD) openpilot handed to the panda (sendcan)
    bd_echo = regen paddle frames the panda REALLY put on the bus (TX echo, src 128 + bus)
    bd_car  = the car's own regen paddle frames + last byte 0 (0x20 = paddle pulled)
  plus the last raw bytes of the gear frames (309 ECMPRDNL, 501 ECMPRDNL2 incl. ManualMode) and the pedal (512 / 513).
'#alert' lines when the alert text changes. Light on purpose (no full CAN dump): one pass over each CAN batch,
only 5 addresses decoded.
"""
import gzip
import os
import time

import cereal.messaging as messaging
from common.realtime import sec_since_boot   # same clock as SubMaster.rcv_time

LOG_DIR = "/data/optech_dslog"
MAX_TOTAL = 300 * 1024 * 1024    # keep the newest files under this size
ROW_DT = 0.1                     # one row every 0.1 s
GAP_NEW_FILE = 10.0              # no carState this long -> close the file (car off)
FLUSH_DT = 5.0

A_REGEN = 189      # 0xBD EBCMRegenPaddle (car EBCM; ds5ajd also sends it)
A_PRNDL = 309      # 0x135 ECMPRDNL (gear ds5ajd reads)
A_PRNDL2 = 501     # 0x1F5 ECMPRDNL2 (ManualMode = paddle pulled in D)
A_GAS_CMD = 512    # 0x200 GAS_COMMAND (to the comma pedal)
A_GAS_SENSOR = 513  # 0x201 GAS_SENSOR (from the comma pedal)
WATCH = {A_REGEN, A_PRNDL, A_PRNDL2, A_GAS_CMD, A_GAS_SENSOR}

COLS = ("t,vEgo,aEgo,gpsSpeed,gear,gas,gasPressed,brakePressed,regenPressed,mainOn,adaptiveCruise,standstill,"
        "enabled,active,longState,vCruise,aTarget,upAccel,uiAccel,ufAccel,"
        "accel,commaPedal,commaPedalOrigin,regenPaddle,"
        "hasLead,planSource,planA0,planA1s,planAmin2s,planV2s,fcw,"
        "leadStatus,dRel,vRel,vLead,aLeadK,leadProb,"
        "controlsAllowed,bd_tx,bd_echo,bd_car,bd_car_b0,prndl,prndl2,gasCmd,gasSensor")


def _f(x, nd=3):
  try:
    return f"{float(x):.{nd}f}"
  except Exception:  # noqa: BLE001
    return ""


def _b(x):
  return "1" if x else "0"


def _hex(dat):
  try:
    return bytes(dat).hex()
  except Exception:  # noqa: BLE001
    return ""


def cleanup():
  try:
    names = [os.path.join(LOG_DIR, n) for n in os.listdir(LOG_DIR) if n.startswith("dslog-")]
    names.sort(key=os.path.getmtime, reverse=True)
    total = 0
    for p in names:
      total += os.path.getsize(p)
      if total > MAX_TOTAL:
        os.remove(p)
  except OSError:
    pass


def header_lines():
  out = [f"#optech_dslog 1 start {time.strftime('%Y-%m-%d %H:%M:%S')}"]
  try:
    from common.params import Params
    p = Params()
    for k in ("GitBranch", "GitCommit", "GitRemote"):
      try:
        out.append(f"#{k} {(p.get(k, encoding='utf8') or '').strip()}")
      except Exception:  # noqa: BLE001
        pass
    try:
      from cereal import car
      raw = p.get("CarParams")
      if raw:
        cp = car.CarParams.from_bytes(raw)
        out.append(f"#car {cp.carFingerprint} gasInterceptor={int(cp.enableGasInterceptor)} "
                   f"opLong={int(cp.openpilotLongitudinalControl)} minEnableSpeed={cp.minEnableSpeed:.2f} "
                   f"minSteerSpeed={cp.minSteerSpeed:.2f} radarOffCan={int(cp.radarOffCan)}")
    except Exception as e:  # noqa: BLE001
      out.append(f"#car ? {e}")
  except Exception as e:  # noqa: BLE001
    out.append(f"#params ? {e}")
  out.append("#" + COLS)
  return out


class CanCounter:
  def __init__(self):
    self.can = messaging.sub_sock("can", conflate=False)
    self.sendcan = messaging.sub_sock("sendcan", conflate=False)
    self.last = {}   # (addr, src) -> raw hex
    self.reset()

  def reset(self):
    self.bd_tx = 0
    self.bd_echo = 0
    self.bd_car = 0

  def drain(self):
    for m in messaging.drain_sock(self.sendcan):
      for f in m.sendcan:
        if f.address == A_REGEN:
          self.bd_tx += 1
        elif f.address == A_GAS_CMD:
          self.last[(A_GAS_CMD, "tx")] = _hex(f.dat)
    for m in messaging.drain_sock(self.can):
      for f in m.can:
        a = f.address
        if a not in WATCH:
          continue
        src = f.src
        if a == A_REGEN:
          if src >= 128:
            self.bd_echo += 1
          else:
            self.bd_car += 1
            self.last[(A_REGEN, "car")] = _hex(f.dat)[:2]
        elif src < 128:
          self.last[(a, "car")] = _hex(f.dat)

  def cols(self):
    return [str(self.bd_tx), str(self.bd_echo), str(self.bd_car),
            self.last.get((A_REGEN, "car"), ""),
            self.last.get((A_PRNDL, "car"), ""), self.last.get((A_PRNDL2, "car"), ""),
            self.last.get((A_GAS_CMD, "tx"), ""), self.last.get((A_GAS_SENSOR, "car"), "")]


T_IDXS = [10.0 * (i / 32.0) ** 2 for i in range(33)]   # selfdrive/modeld/constants.py (0.8.14)


def plan_cols(lp):
  try:
    accels = list(lp.accels)
    speeds = list(lp.speeds)
  except Exception:  # noqa: BLE001
    accels, speeds = [], []
  # the plan holds CONTROL_N = 17 points on T_IDXS[:17] = 0 .. 2.5 s
  def idx(n, t):
    return min(range(min(n, len(T_IDXS))), key=lambda i: abs(T_IDXS[i] - t)) if n else 0

  def at(arr, t):
    return _f(arr[idx(len(arr), t)]) if arr else ""
  amin = _f(min(accels[:idx(len(accels), 2.0) + 1])) if accels else ""
  try:
    src = str(lp.longitudinalPlanSource)
  except Exception:  # noqa: BLE001
    src = ""
  return [_b(lp.hasLead), src, at(accels, 0.0), at(accels, 1.0), amin, at(speeds, 2.0), _b(lp.fcw)]


def main():
  os.makedirs(LOG_DIR, exist_ok=True)
  sm = messaging.SubMaster(["carState", "carControl", "controlsState", "longitudinalPlan", "radarState",
                            "gpsLocationExternal", "pandaStates"])
  cc = CanCounter()
  gz = None
  t0 = 0.
  last_cs = 0.
  last_flush = 0.
  last_alert = None
  header_done = False
  next_row = sec_since_boot()

  while True:
    sm.update(0)
    cc.drain()
    now = sec_since_boot()

    if sm.updated["carState"]:
      last_cs = now
      if gz is None:
        cleanup()
        name = time.strftime("dslog-%Y%m%d-%H%M%S.txt.gz")
        path = os.path.join(LOG_DIR, name)
        k = 1
        while os.path.exists(path):
          path = os.path.join(LOG_DIR, name.replace(".txt.gz", f"-{k}.txt.gz"))
          k += 1
        gz = gzip.open(path, "wt", compresslevel=6)
        t0 = now
        last_flush = now
        last_alert = None
        header_done = False

    if gz is not None and now - last_cs > GAP_NEW_FILE:
      try:
        gz.write(f"#end {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        gz.close()
      except Exception:  # noqa: BLE001
        pass
      gz = None

    if gz is not None and now >= next_row and not header_done and now - t0 > 3.0:
      try:   # CarParams is written by controlsd a moment after start; rows start after the header
        gz.write("\n".join(header_lines()) + "\n")
      except Exception:  # noqa: BLE001
        pass
      header_done = True

    # rows only while carState is fresh: after the car goes off the file stays open GAP_NEW_FILE s without
    # copying the last values (desk test 12-14: 10 s of stale rows at every stop)
    if gz is not None and now >= next_row and header_done and now - last_cs < 0.5:
      try:
        cs = sm["carState"]
        c = sm["carControl"]
        a = c.actuators
        ctl = sm["controlsState"]
        lead = sm["radarState"].leadOne
        try:
          allowed = _b(sm["pandaStates"][0].controlsAllowed) if len(sm["pandaStates"]) else ""
        except Exception:  # noqa: BLE001
          allowed = ""
        gps = sm["gpsLocationExternal"]
        gps_speed = _f(gps.speed, 2) if now - sm.rcv_time["gpsLocationExternal"] < 2.0 else ""

        txt = (ctl.alertText1, ctl.alertText2)
        if txt != last_alert and (txt[0] or txt[1] or last_alert is not None):
          gz.write(f"#alert {now - t0:.1f} {txt[0]} | {txt[1]}\n")
          last_alert = txt

        row = [f"{now - t0:.1f}", _f(cs.vEgo), _f(cs.aEgo), gps_speed, str(cs.gearShifter), _f(cs.gas),
               _b(cs.gasPressed), _b(cs.brakePressed), _b(cs.regenPressed), _b(cs.mainOn), _b(cs.adaptiveCruise),
               _b(cs.standstill),
               _b(ctl.enabled), _b(ctl.active), str(ctl.longControlState), _f(ctl.vCruise, 1), _f(ctl.aTarget),
               _f(ctl.upAccelCmd), _f(ctl.uiAccelCmd), _f(ctl.ufAccelCmd),
               _f(a.accel), _f(a.commaPedal, 4), _f(a.commaPedalOrigin, 4), _b(a.regenPaddle)]
        row += plan_cols(sm["longitudinalPlan"])
        row += [_b(lead.status), _f(lead.dRel, 1), _f(lead.vRel, 2), _f(lead.vLead, 2), _f(lead.aLeadK, 2),
                _f(lead.modelProb, 2), allowed]
        row += cc.cols()
        gz.write(",".join(row) + "\n")
        if now - last_flush > FLUSH_DT:
          gz.flush()   # sync flush: a file downloaded while driving is readable up to here
          last_flush = now
      except Exception as e:  # noqa: BLE001  (never stop recording because of one bad row)
        try:
          gz.write(f"#err {now - t0:.1f} {type(e).__name__} {e}\n")
        except Exception:  # noqa: BLE001
          gz = None
      cc.reset()

    if now >= next_row:
      next_row += ROW_DT
      if next_row < now:
        next_row = now + ROW_DT
      if gz is None or not header_done or now - last_cs >= 0.5:
        cc.reset()
    time.sleep(0.02 if gz is not None else 0.1)


if __name__ == "__main__":
  main()
