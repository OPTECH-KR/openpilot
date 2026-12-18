import os
from typing import List

from cereal import car
from common.params import Params
from selfdrive.hardware import EON, TICI, PC
from selfdrive.manager.process import PythonProcess, NativeProcess, DaemonProcess

WEBCAM = os.getenv("USE_WEBCAM") is not None

#dp_dm = Params().get_bool('ShowDmInfo')
dp_dm_str = Params().get("ShowDmInfo", encoding="utf8")
if dp_dm_str:
  dp_dm = int(dp_dm_str) >= 0
else:
  dp_dm = True
  Params().put("ShowDmInfo", "1")
# the processes started by manager inherit this: controlsd (events.py) shows the warning texts of the monitor that
# really runs, even when the menu was changed after boot (applies only at reboot)
os.environ["OPTECH_DM_LIGHT"] = "0" if dp_dm else "1"

# GPS on the C2 / EON (2026-12-06, user: GPS는 주행에 영향을 주면 안 되고 알아서 자동으로 바뀌어야 함): the panda
# uBlox (boardd pigeon_thread -> ubloxd) or the phone built-in GPS (gpsd). Only one of them may run, since both publish
# gpsLocationExternal and ubloxGnss: manager_thread passes the other one in not_run (gps_not_run below).
# selfdrive/optech_gps.py picks (OptechGpsActive "panda" / "phone"); anything else = the phone GPS, as on every
# C2 / EON since 11-18, so one of them always runs. controlsd never counts ubloxd / gpsd / optech_gps as stopped.
def gps_active(params: Params) -> str:
  try:
    return "panda" if params.get("OptechGpsActive", encoding="utf8") == "panda" else "phone"
  except Exception:  # noqa: BLE001
    return "phone"

def gps_not_run(params: Params) -> List[str]:
  if not EON:
    return []
  return ["gpsd"] if gps_active(params) == "panda" else ["ubloxd"]

def isdriverview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return dp_dm and params.get_bool("IsDriverViewEnabled")  # type: ignore

procs = [
  #DaemonProcess("manage_athenad", "selfdrive.athena.manage_athenad", "AthenadPid"),
  # due to qualcomm kernel bugs SIGKILLing camerad sometimes causes page table corruption
  NativeProcess("camerad", "selfdrive/camerad", ["./camerad"], unkillable=True, driverview=dp_dm),
  NativeProcess("clocksd", "selfdrive/clocksd", ["./clocksd"]),
  #NativeProcess("logcatd", "selfdrive/logcatd", ["./logcatd"]),
  #NativeProcess("loggerd", "selfdrive/loggerd", ["./loggerd"]),
  NativeProcess("modeld", "selfdrive/modeld", ["./modeld"]),
  NativeProcess("navd", "selfdrive/ui/navd", ["./navd"], enabled=(PC or TICI), persistent=True),
  NativeProcess("proclogd", "selfdrive/proclogd", ["./proclogd"]),
  NativeProcess("sensord", "selfdrive/sensord", ["./sensord"], enabled=not PC, persistent=EON, sigkill=EON),
  # persistent: also parses offroad, for the GPS check screen (it idles when boardd publishes no ubloxRaw)
  # ubloxd / gpsd: only the one optech_gps picked runs on EON (gps_not_run above)
  NativeProcess("ubloxd", "selfdrive/locationd", ["./ubloxd"], enabled=(not PC or WEBCAM), persistent=True),
  # phone GPS; it starts the GPS engine only onroad or during the GPS check
  NativeProcess("gpsd", "selfdrive/sensord", ["./_gpsd"], enabled=EON, persistent=True),
  NativeProcess("ui", "selfdrive/ui", ["./ui"], persistent=True, watchdog_max_dt=(5 if TICI else None)),
  NativeProcess("soundd", "selfdrive/ui/soundd", ["./soundd"], persistent=True),
  NativeProcess("locationd", "selfdrive/locationd", ["./locationd"]),
  NativeProcess("boardd", "selfdrive/boardd", ["./boardd"], enabled=False),
  PythonProcess("calibrationd", "selfdrive.locationd.calibrationd"),
  PythonProcess("torqued", "selfdrive.locationd.torqued"),
  PythonProcess("controlsd", "selfdrive.controls.controlsd"),
  PythonProcess("deleter", "selfdrive.loggerd.deleter", persistent=True),
  PythonProcess("drivelog", "selfdrive.carrot.tools.drivelog"),  # small text log in /data/drivelog while onroad
  # persistent: works only offroad - shows what CAN the panda hears when the car is on but no ignition is seen
  PythonProcess("can_diag", "selfdrive.carrot.tools.can_diag", persistent=True),
  # start-up CAN record (2026-12-01): MDPS 저속개조 cars only (else it only sleeps), same file as the OPKR fork's
  PythonProcess("optech_canlog", "selfdrive.optech_canlog", persistent=True),
  # OPTECH web page on the same wifi, http://<device IP>:7000 (고급 > 웹 접속, user 2026-11-27: like carrot)
  PythonProcess("optech_web", "selfdrive.optech_web.server", persistent=True),
  # GPS 자동 선택 (2026-12-06): phone GPS or panda uBlox, whichever gets a fix (selfdrive/optech_gps.py)
  PythonProcess("optech_gps", "selfdrive.optech_gps", enabled=EON, persistent=True),
  #PythonProcess("logmessaged", "selfdrive.logmessaged", persistent=True),
  PythonProcess("pandad", "selfdrive.boardd.pandad", persistent=True),
  PythonProcess("paramsd", "selfdrive.locationd.paramsd"),
  PythonProcess("plannerd", "selfdrive.controls.plannerd"),
  PythonProcess("radard", "selfdrive.controls.radard"),
  PythonProcess("thermald", "selfdrive.thermald.thermald", persistent=True),
  PythonProcess("timezoned", "selfdrive.timezoned", enabled=TICI, persistent=True),
  #PythonProcess("tombstoned", "selfdrive.tombstoned", enabled=not PC, persistent=True),
  #PythonProcess("updated", "selfdrive.updated", enabled=not PC, persistent=True),
  #PythonProcess("uploader", "selfdrive.loggerd.uploader", persistent=True),
  #PythonProcess("statsd", "selfdrive.statsd", persistent=True),
  #PythonProcess("gpxd", "selfdrive.gpxd.gpxd"),
  #PythonProcess("otisserv", "selfdrive.navd.otisserv", persistent=True),

  # EON only
  # rtshield (comma: core 3 kept busy at the lowest RT priority so kernel threads stay off controlsd's core) - KEEP IT ON.
  # 2026-12-18 it was turned off for the screen CPU number (a desk device showed 46 -> 22 %) and put back the same day:
  # on a real car (DN8 HEV 19:11 drive) the CPU governor then lowered the cores 2-3 clock (core 3 no longer at 100 %):
  # every controlsd stage ~1.6x slower, plannerd 38 -> 62 %, screen CPU 69 -> 77, and radard (core 2 with plannerd)
  # missed cycles - radar lag up to 20 s, radarFault 4x ('레이더 오류' while engaged). OPKR C2's menu (default off) is
  # not a reason to drop it; judge CPU changes only on car logs.
  PythonProcess("rtshield", "selfdrive.rtshield", enabled=EON),
  PythonProcess("shutdownd", "selfdrive.hardware.eon.shutdownd", enabled=EON),
  PythonProcess("androidd", "selfdrive.hardware.eon.androidd", enabled=EON, persistent=True),

  # Experimental
  PythonProcess("rawgpsd", "selfdrive.sensord.rawgps.rawgpsd", enabled=os.path.isfile("/persist/comma/use-quectel-rawgps")),
  NativeProcess("dmonitoringmodeld", "selfdrive/modeld", ["./dmonitoringmodeld"], enabled=dp_dm, driverview=dp_dm),
  PythonProcess("dmonitoringd", "selfdrive.monitoring.dmonitoringd", enabled=dp_dm, driverview=dp_dm),
  PythonProcess("dpmonitoringd", "selfdrive.dragonpilot.dpmonitoringd", enabled=not dp_dm),
]

managed_processes = {p.name: p for p in procs}
