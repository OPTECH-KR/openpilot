import os

from cereal import car
from openpilot.common.params import Params
from openpilot.system.hardware import PC, TICI, EON
from openpilot.selfdrive.manager.process import PythonProcess, NativeProcess, DaemonProcess

# optech: driver monitoring off (OPTECH > 화면 > 운전자 모니터링 '기능 끄기' = dp_device_no_ir_ctrl) stops its processes too
NO_IR_CTRL = os.path.isfile('/data/media/0/no_ir_ctrl') or Params().get_bool('dp_device_no_ir_ctrl')
# optech 토글 > 운전자 모니터링 '경도 사용' (OptechDmMode 1): no camera, dragonpilot's steering / pedal check instead
DM_LITE = NO_IR_CTRL and Params().get("OptechDmMode", encoding="utf8") == "1"
# the processes started by manager inherit this: controlsd (events.py) shows the warning texts of the monitor that
# really runs, even when the menu was changed after boot (applies only at reboot) - optech-hkg 443f76784
os.environ["OPTECH_DM_LIGHT"] = "1" if DM_LITE else "0"

WEBCAM = os.getenv("USE_WEBCAM") is not None

def driverview(started: bool, params: Params, CP: car.CarParams) -> bool:
  return params.get_bool("IsDriverViewEnabled")  # type: ignore

def optech_navi_link(params: Params) -> int:
  try:
    return int(params.get("OptechNaviLinkMode", encoding="utf8") or 0)
  except (TypeError, ValueError):
    return 0

def optech_speedcam(started: bool, params: Params, CP: car.CarParams) -> bool:
  # built-in camera DB, the navigation app's cameras (주행 > 과속카메라) or HKG '순정 내비 사용' (the car's navigation)
  return started and (params.get_bool("OptechSpeedCam") or optech_navi_link(params) > 0 or
                      (CP.carName == "hyundai" and params.get_bool("OptechStockNavi")))

def optech_road_speed_limiter(started: bool, params: Params, CP: car.CarParams) -> bool:
  # 내비 연동 방식 1 RusiWay / 2 당근내비: listen for the phone navigation app, also with the car off so it can pair
  return optech_navi_link(params) > 0

def notcar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return CP.notCar  # type: ignore

def iscar(started: bool, params: Params, CP: car.CarParams) -> bool:
  return not CP.notCar

def logging(started, params, CP: car.CarParams) -> bool:
  run = (not CP.notCar) or not params.get_bool("DisableLogging")
  return started and run

def ublox_available() -> bool:
  if EON:
    return True
  return os.path.exists('/dev/ttyHS0') and not os.path.exists('/persist/comma/use-quectel-gps')

def optech_gps_active(params: Params) -> str:
  # optech 2026-12-06 GPS 자동 / 고급 > 'GPS 종류': the receiver in use ("panda" uBlox or "phone" built-in GPS), written
  # by selfdrive/optech/optech_gps.py (it may switch during a drive); "" until it decided (up to 15 s), then neither runs
  try:
    return params.get("OptechGpsActive", encoding="utf8") or ""
  except Exception:  # noqa: BLE001  (an old params build without the key)
    return ""

def ublox(started, params, CP: car.CarParams) -> bool:
  use_ublox = ublox_available()
  if use_ublox != params.get_bool("UbloxAvailable"):
    params.put_bool("UbloxAvailable", use_ublox)
  # optech 2026-12-06: on EON / C2 only while the panda uBlox is the chosen GPS; otherwise the phone built-in GPS (gpsd
  # below) publishes the same gpsLocationExternal / ubloxGnss, so only one of them may run. UbloxAvailable stays set
  # above either way, so locationd keeps reading gpsLocationExternal.
  if EON and optech_gps_active(params) != "panda":
    return False
  # optech 고급 > 'GPS 확인' runs it with the car off too
  return (started or params.get_bool("GpsCheck")) and use_ublox

def phone_gps(started, params, CP: car.CarParams) -> bool:
  # optech 2026-12-06: the phone built-in GPS (system/sensord/gpsd.cc) while it is the chosen GPS; it then keeps
  # running with the car off too and starts the GPS engine itself only onroad or with GpsCheck
  return EON and optech_gps_active(params) == "phone"

def qcomgps(started, params, CP: car.CarParams) -> bool:
  return started and not ublox_available()

procs = [
  NativeProcess("camerad", "selfdrive/camerad", ["./camerad"], callback=driverview),
  NativeProcess("clocksd", "system/clocksd", ["./clocksd"]),
  NativeProcess("logcatd", "system/logcatd", ["./logcatd"]),
  NativeProcess("proclogd", "system/proclogd", ["./proclogd"]),
  PythonProcess("logmessaged", "system.logmessaged", offroad=True),
  # PythonProcess("micd", "system.micd", callback=iscar),
  # PythonProcess("timezoned", "system.timezoned", enabled=not PC, offroad=True),

  DaemonProcess("manage_athenad", "selfdrive.athena.manage_athenad", "AthenadPid"),
  NativeProcess("dmonitoringmodeld", "selfdrive/hybrid_modeld", ["./dmonitoringmodeld"], enabled=(not PC or WEBCAM) and not NO_IR_CTRL, callback=driverview),
  # NativeProcess("encoderd", "system/loggerd", ["./encoderd"]),
  # NativeProcess("stream_encoderd", "system/loggerd", ["./encoderd", "--stream"], onroad=False, callback=notcar),
  NativeProcess("loggerd", "selfdrive/loggerd", ["./loggerd"], onroad=False, callback=logging),
  NativeProcess("modeld", "selfdrive/hybrid_modeld" if not Params().get_bool("dp_0813") else "selfdrive/legacy_modeld", ["./modeld"]),
  # NativeProcess("mapsd", "selfdrive/navd", ["./mapsd"]),
  # NativeProcess("navmodeld", "selfdrive/modeld", ["./navmodeld"]),
  NativeProcess("sensord", "system/sensord", ["./sensord"], enabled=not PC, offroad=EON),
  NativeProcess("ui", "selfdrive/ui", ["./ui"], offroad=True, watchdog_max_dt=(5 if not PC else None)),
  NativeProcess("soundd", "selfdrive/ui/soundd", ["./soundd"]),
  NativeProcess("locationd", "selfdrive/locationd", ["./locationd"]),
  NativeProcess("boardd", "selfdrive/boardd", ["./boardd"], enabled=False),
  PythonProcess("calibrationd", "selfdrive.locationd.calibrationd"),
  PythonProcess("torqued", "selfdrive.locationd.torqued"),
  PythonProcess("controlsd", "selfdrive.controls.controlsd"),
  PythonProcess("deleter", "selfdrive.loggerd.deleter", offroad=True),
  PythonProcess("dmonitoringd", "selfdrive.legacy_monitoring.dmonitoringd", enabled=(not PC or WEBCAM) and not NO_IR_CTRL, callback=driverview),
  PythonProcess("dpmonitoringd", "selfdrive.dragonpilot.dpmonitoringd", enabled=DM_LITE),
  # PythonProcess("laikad", "selfdrive.locationd.laikad"),
  # PythonProcess("rawgpsd", "system.sensord.rawgps.rawgpsd", enabled=TICI, onroad=False, callback=qcomgps),
  # PythonProcess("navd", "selfdrive.navd.navd"),
  PythonProcess("pandad", "selfdrive.boardd.pandad", offroad=True),
  PythonProcess("paramsd", "selfdrive.locationd.paramsd"),
  NativeProcess("ubloxd", "system/ubloxd", ["./ubloxd"], enabled=not PC, onroad=False, callback=ublox),
  # optech 2026-12-05 (optech-hkg): phone built-in GPS on EON / C2, 2026-12-06 only while it is the chosen GPS (phone_gps);
  # it starts the GPS engine itself only onroad or with GpsCheck (system/sensord/gpsd.cc)
  NativeProcess("gpsd", "system/sensord", ["./gpsd"], enabled=EON, onroad=False, callback=phone_gps),
  # optech 2026-12-06 GPS 자동 (optech-hkg way + 'GPS 종류' menu): picks the phone GPS or the panda uBlox, whichever
  # gets a fix, and writes OptechGpsActive (selfdrive/optech/optech_gps.py)
  PythonProcess("optech_gps", "selfdrive.optech.optech_gps", enabled=EON, offroad=True),
  # PythonProcess("pigeond", "system.sensord.pigeond", enabled=TICI, onroad=False, callback=ublox),
  PythonProcess("plannerd", "selfdrive.controls.plannerd"),
  PythonProcess("radard", "selfdrive.controls.radard"),
  PythonProcess("thermald", "selfdrive.thermald.thermald", offroad=True),
  PythonProcess("tombstoned", "selfdrive.tombstoned", enabled=not PC, offroad=True),
  # optech: comma's updater is off on C2; the software page checks and pulls with git (selfdrive/assets/addon/sh)
  PythonProcess("updated", "selfdrive.updated", enabled=False, onroad=False, offroad=True),
  # PythonProcess("uploader", "selfdrive.loggerd.uploader", offroad=True),
  # PythonProcess("statsd", "selfdrive.statsd", offroad=True),

  # debug procs
  NativeProcess("bridge", "cereal/messaging", ["./bridge"], onroad=False, callback=notcar),
  # rick - webjoystick needs aiohttp, install additional modules manually: pip install aiohttp aiortc
  # PythonProcess("webjoystick", "tools.bodyteleop.web", onroad=False, callback=notcar),

  # EON only
  PythonProcess("rtshield", "selfdrive.rtshield", enabled=EON),
  PythonProcess("shutdownd", "system.hardware.eon.shutdownd", enabled=EON),
  PythonProcess("androidd", "system.hardware.eon.androidd", enabled=EON, offroad=True),

  # mapd
  PythonProcess("mapd", "selfdrive.mapd.mapd"),
  # optech - built-in speed camera DB
  PythonProcess("speedcamd", "selfdrive.optech.speedcamd", onroad=False, callback=optech_speedcam),
  PythonProcess("road_speed_limiter", "selfdrive.optech.road_speed_limiter", onroad=False, callback=optech_road_speed_limiter),
  PythonProcess("drivelog", "selfdrive.optech.drivelog"),  # optech 고급 > 주행 기록: small text log while onroad
  PythonProcess("logserver", "selfdrive.optech.logserver", offroad=True),  # 주행 기록 내려받기 (QR page, 15 min)
  # OPTECH web page on the same wifi, http://<device IP>:7000 (고급 > 웹 접속, optech-hkg 2026-11-27)
  PythonProcess("optech_web", "selfdrive.optech_web.server", offroad=True),
  # gpxd
  # PythonProcess("gpxd", "selfdrive.dragonpilot.gpxd"),
  # PythonProcess("gpx_uploader", "selfdrive.dragonpilot.gpx_uploader", offroad=True),
]

managed_processes = {p.name: p for p in procs}
