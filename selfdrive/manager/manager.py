#!/usr/bin/env python3
import datetime
import os
import signal
import subprocess
import sys
import traceback
from typing import List, Tuple, Union

from cereal import log
import cereal.messaging as messaging
import openpilot.selfdrive.sentry as sentry
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params, ParamKeyType
from openpilot.common.text_window import TextWindow
from openpilot.selfdrive.boardd.set_time import set_time
from openpilot.system.hardware import HARDWARE, PC
from openpilot.selfdrive.manager.helpers import unblock_stdout, write_onroad_params
from openpilot.selfdrive.manager.process import ensure_running
from openpilot.selfdrive.manager.process_config import managed_processes
from openpilot.selfdrive.athena.registration import register, UNREGISTERED_DONGLE_ID
from openpilot.system.swaglog import cloudlog, add_file_handler
from openpilot.system.version import is_dirty, get_commit, get_version, get_origin, get_short_branch, \
                           get_normalized_origin, terms_version, training_version, \
                           is_tested_branch, is_release_branch
import json

# optech 빠른 부팅 (optech-hkg 2026-11-17): True when this start came right after a build (new code), set by main()
OPTECH_JUST_BUILT = True


def optech_mark_built() -> bool:
  """optech 빠른 부팅: the manager runs only after build.py succeeded (launch_chffrplus.sh), so a start without the
  'prebuilt' mark has just built this commit: mark it. launch_chffrplus.sh skips the build check while HEAD is still
  .prebuilt_commit and drops the mark when the code changed. Returns True when this start came right after a build."""
  mark = os.path.join(BASEDIR, "prebuilt")
  if os.path.isfile(mark):
    return False
  try:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=BASEDIR, encoding="utf8",
                                     stderr=subprocess.DEVNULL).strip()
    if commit:
      with open(os.path.join(BASEDIR, ".prebuilt_commit"), "w") as f:
        f.write(commit + "\n")
      with open(mark, "w"):
        pass
  except Exception:
    cloudlog.exception("optech: could not mark the build (빠른 부팅)")
  return True


# settings every optech-hkg device has (hkg writes them at each start) and optech-spst did not have: a device with one
# of them came from optech-hkg. Checked once, before optech-spst writes any of them itself (AutoSyncCruiseSpeedMax since
# 2026-12-04), and kept in OptechFromHkg
OPTECH_HKG_ONLY_KEYS = ("OptechBrakeResumeMode", "AutoResumeFromGas", "CruiseSpeedUnit", "AutoSyncCruiseSpeedMax")
# HKG tab settings for what optech-hkg does, with the value a device from optech-hkg starts with (spst devices: "0",
# off): 오토홀드 때 오픈파일럿 유지, 순정 SCC 자동 감속 (camera / curve through the car's SET- / RES+), and hkg's own
# 가속페달 속도 맞춤 상한 (km/h) / 제한속도까지 자동 올림 (%) with hkg's defaults (a device from hkg keeps its own value)
OPTECH_HKG_LIKE_KEYS = {"OptechAutoHoldKeep": "1", "OptechStockSccSpeed": "1",
                        "AutoSyncCruiseSpeedMax": "120", "AutoSpeedUptoRoadSpeedLimit": "100",
                        "OptechBrakeResumeMode": "1", "OptechHudBlink": "0"}
# ... and spst's own value where its 'off' is not "0": 브레이크 후 다시 켜기 2 = 다시 켜지 않음 (hkg's 1 = 현재 속도로;
# OptechBrakeResumeMode is also one of OPTECH_HKG_ONLY_KEYS, which is why OptechFromHkg is looked up before this),
# 카메라 구간 HUD 깜박임 3 = 사용 안 함 (spst only; hkg's 0 = 'AUTO' and the lane icon blink)
OPTECH_SPST_VALUES = {"OptechBrakeResumeMode": "2", "OptechHudBlink": "3"}


def optech_from_hkg(params) -> bool:
  """True for a device that came from optech-hkg (its settings stay since the params fix of 2026-12-03). Looked up
  once - the first start with this code, before the defaults and optech_hkg_like_defaults write anything - and kept."""
  mark = params.get("OptechFromHkg", encoding="utf8")
  if mark not in ("0", "1"):
    mark = "1" if any(os.path.exists(params.get_param_path(k)) for k in OPTECH_HKG_ONLY_KEYS) else "0"
    params.put("OptechFromHkg", mark)
  return mark == "1"


def optech_hkg_like_defaults(params) -> None:
  """The HKG tab settings in OPTECH_HKG_LIKE_KEYS, each set once: off ("0") on spst devices (as before); hkg's value on
  a device that comes from optech-hkg, as hkg behaved. A value already there (the user's, or hkg's own) is never
  changed. Call it before the defaults are written."""
  from_hkg = optech_from_hkg(params)
  for key, hkg_value in OPTECH_HKG_LIKE_KEYS.items():
    if params.get(key) is None:
      params.put(key, hkg_value if from_hkg else OPTECH_SPST_VALUES.get(key, "0"))


def optech_lane_change_speed_floor(params) -> None:
  """optech 2026-12-11: 조향 > '차선변경 최소 속도'(dp_lat_lane_change_assist_speed, mph)는 끄기(0)가 아니면
  20 mph(32 km/h)부터 (desire_helper.lane_change_speed_mph). 예전 메뉴는 5 mph 까지 내려갔으므로, 0 과 20 사이
  (또는 숫자가 아닌 값)로 저장된 것은 켤 때 20 으로 올려 메뉴에도 실제로 쓰는 값이 보이게 함. 기본값을 쓴 뒤 부름."""
  raw = params.get("dp_lat_lane_change_assist_speed", encoding="utf8")
  try:
    mph = int(raw)
  except (TypeError, ValueError):
    mph = -1
  if mph < 0 or 0 < mph < 20:
    params.put("dp_lat_lane_change_assist_speed", "20")


def optech_navi_link_migrate(params) -> None:
  """optech 2026-11-25 (same as optech-hkg): 내비 연동 방식 (OptechNaviLinkMode) names the phone app now: 0 사용 안 함,
  1 RusiWay (NDA 843 + carrot 7706), 2 당근내비 (carrot 7706). It was 0 내비 안 씀 / 1 APM / 2 APM + 순정 / 3 NDA, and
  APM (APilotMan + Mappy) is no longer received. Old values move once, like optech-hkg's: 3 NDA -> 1, 1 APM and
  2 APM + 순정 -> 2, 0 stays. spst has no AutoNaviSpeedCtrl to tell an old 1 from a new 1, so OptechNaviLinkVer "2"
  marks a device that has the new meaning (a new install gets it before the defaults are written: nothing to move)."""
  if params.get("OptechNaviLinkVer", encoding="utf8") == "2":
    return
  old = params.get("OptechNaviLinkMode", encoding="utf8")
  if old is not None:
    try:
      new = {0: 0, 1: 2, 2: 2, 3: 1}.get(int(old), 1)
    except ValueError:
      new = 1  # a broken value: RusiWay
    params.put("OptechNaviLinkMode", str(new))
  params.put("OptechNaviLinkVer", "2")


def manager_init() -> None:
  # update system time from panda
  set_time(cloudlog)

  # save boot log
  subprocess.call("./bootlog", cwd=os.path.join(BASEDIR, "selfdrive/loggerd"))

  params = Params()
  params.clear_all(ParamKeyType.CLEAR_ON_MANAGER_START)
  params.clear_all(ParamKeyType.CLEAR_ON_ONROAD_TRANSITION)
  params.clear_all(ParamKeyType.CLEAR_ON_OFFROAD_TRANSITION)

  # optech 2026-12-25 (user): a new install starts with only 'openpilot 사용' (and km/h, below) on; the OPTECH menu
  # switches start off and the driver turns them on one by one. Only written when there is no value yet, so a device in
  # use keeps its settings. Still on: 주행 기록 저장 (dp_logging), needed to find the cause of a problem
  default_params: List[Tuple[str, Union[str, bytes]]] = [
    ("CompletedTrainingVersion", "0"),
    ("DisengageOnAccelerator", "0"),
    ("GsmMetered", "1"),
    ("HasAcceptedTerms", "0"),
    ("LanguageSetting", "main_ko"),
    ("OpenpilotEnabledToggle", "1"),
    ("LongitudinalPersonality", str(log.LongitudinalPersonality.standard)),
    ("DisableUpdates", "1"),
    ("dp_no_gps_ctrl", "0"),
    ("dp_no_fan_ctrl", "0"),
    ("dp_logging", "1"),
    ("dp_0813", "0"),  # optech 2026-11-23: new 0.8.16 model by default (실험 모드, openpilot 가감속, 카메라 감속 need it)
    ("dp_lat_controller", "0"),

    # dp addition
    ("dp_alka", "0"),
    ("dp_mapd", "0"),
    ("dp_lat_lane_priority_mode", "0"),
    ("dp_device_auto_shutdown", "0"),
    ("dp_device_auto_shutdown_in", "30"),
    ("dp_toyota_sng", "0"),
    ("dp_toyota_enhanced_bsm", "0"),
    ("dp_toyota_auto_lock", "0"),
    ("dp_toyota_auto_unlock", "0"),
    ("dp_device_audible_alert_mode", "0"),
    ("dp_device_disable_temp_check", "0"),
    ("dp_car_dashcam_mode_removal", "0"),
    ("dp_device_enable_comma_registration", "0"),
    ("dp_long_accel_profile", "0"),
    ("OptechHud", "1"),
    ("OptechShowDeviceState", "0"),
    ("OptechSpeedCam", "0"),
    ("OptechSpeedCamDecel", "0"),
    ("OptechCamDecelStart", "22"),
    ("OptechCamDecelEnd", "6"),
    ("OptechCamSafetyFactor", "105"),
    ("BoltPedal", "0"),
    ("BoltPedalMax", "100"),
    ("BoltPedalDrive", "0"),       # 2026-12-11 'D 모드에서도 사용' (Bolt EV pedal), off = L only as before
    ("BoltYear2017", "0"),
    ("ShowDmInfo", "0"),
    ("dp_long_use_df_tune", "0"),
    ("dp_long_de2e", "0"),
    ("dp_mapd_vision_turn_control", "0"),
    ("dp_hkg_min_steer_speed_bypass", "0"),
    ("OptechCruiseSetCurrent", "0"),
    ("OptechGasResume", "0"),        # HKG > 악셀로 다시 켜기 (optech-hkg name and default, 2026-12-04)
    ("OptechGasResumeSpeed", "30"),  # HKG > 악셀로 켜지는 속도 (km/h)
    ("OptechGasResumeTarget", "0"),  # HKG > 악셀로 켜질 때 속도 (0 그때 속도, 1 브레이크 전 설정 속도)
    ("dp_lat_lane_priority_mode_speed_based", "0"),
    ("dp_long_use_krkeegen_tune", "0"),
    ("dp_toyota_zss", "0"),
    ("dp_long_accel_btn", "0"),
    ("dp_long_personality_btn", "0"),
    ("dp_lat_lane_change_assist_speed", "20"),
    ("OptechBlinkerSteerPause", "0"),   # 조향 > 깜빡이 켜면 조향 잠시 멈춤 (optech-hkg 12-10), 기본 꺼짐
    ("LaneChangeNeedTorque", "1"),      # 조향 > 차선변경 방식 (2026-12-17): 1 넛지 = spst 예전 그대로 (hkg 처음 값은 0 즉시)
    ("LaneChangeDelay", "0"),           # 조향 > 차선변경 지연 시간 (x0.1 s), 없음
    ("SoundVolumeAdjust", "100"),       # 화면 > 소리 > 전체 음량 % (2026-12-17, 100 = 예전 크기)
    ("SoundVolumeAdjustEngage", "100"), # 화면 > 소리 > 켜짐·꺼짐 알림음 음량 % (100 = 예전 크기)
    ("OptechSteerButton", "0"),   # HKG > 조향 버튼으로 조향 켜기 (optech-hkg 12-13, optech_steer_engage.py), 기본 꺼짐
    ("OptechAutoSteer", "0"),     # HKG > 자동 조향 (optech-hkg 12-13), 기본 꺼짐
    # optech-hkg menu items (same keys and first values as optech-hkg)
    ("OptechLdwsCar", "0"),             # 토글 > LDWS 차량 (LKAS11 CF_Lkas_LdwsOpt_USM = 3)
    ("OptechSettingsTimeout", "180"),   # 화면 > 화면 유지 시간 (seconds, -1 항상)
    ("OptechDriveDim", "0"),            # 화면 > 주행 중 밝기 (%, 0 off)
    ("OpkrHotspotOnBoot", "0"),         # 고급 > 부팅 시 핫스팟 켜기
    ("OptechLatMethod", "0"),           # 조향 > 조향 방식 (0 기본, 1 PID, 2 INDI, 3 LQR) and their values
    ("OptechStockNavi", "0"),           # HKG > 순정 내비 사용 (the car navigation's camera limit, as optech-hkg)
    ("OptechSteerMax", "0"),            # HKG > 최대 조향 힘: 0 = the car's own STEER_MAX (same values as optech-hkg)
    ("OptechPidKp", "25"),
    ("OptechPidKi", "40"),
    ("OptechPidKf", "7"),
    ("OptechIndiInner", "35"),
    ("OptechIndiOuter", "20"),
    ("OptechIndiTime", "14"),
    ("OptechIndiAct", "20"),
    ("OptechLqrScale", "1500"),
    ("OptechLqrKi", "16"),
    ("OptechLqrDcGain", "265"),
    ("SteerRatioApply", "0"),           # 조향 > 조향 세부 (0.1 units, 0 = learned value)
    ("LiveSteerRatioApply", "100"),     # % of the learned steer ratio
    ("SteerActuatorDelay", "0"),        # 0.01 s, 0 = the car's own value
    ("LateralTorqueCustom", "0"),
    ("LateralTorqueAccelFactor", "2500"),
    ("LateralTorqueFriction", "100"),
    # optech-hkg stage 2 (same first values as optech-hkg)
    ("OptechNaviLinkMode", "0"),            # 주행 > 과속카메라 > 내비 연동 방식 (0 사용 안 함, 1 RusiWay, 2 당근내비)
    ("HapticFeedbackWhenSpeedCamera", "0"), # 과속 단속 알림 (0 off, 1 핸들 진동, 2 계기판, 3 화면)
    ("OptechSignalEnable", "0"),            # 주행 > 신호등 > 신호등 사용
    ("OptechGreenAlert", "0"),              # 주행 > 신호등 > 초록불 알림
    ("ShowTpms", "0"),
    ("ShowGpsInfo", "0"),
    ("ShowBlindSpot", "0"),
    ("ShowRadarInfo", "0"),
    ("ShowConnInfo", "0"),
    ("OptechShowRecordBtn", "0"),
    ("OptechWebServer", "0"),  # 고급 > 웹 접속 (selfdrive/optech_web/server.py, port 7000)
    ("OptechShowGpsSpeed", "0"),  # 화면 > GPS 속도 (설정 속도 칸 아래, optech-hkg: 처음 값 꺼짐)
    ("OptechShowGapBox", "0"),  # 화면 > 차간 거리 표시 (기어 칸 위 단계, optech-hkg 2026-12-02)
    ("OptechLeadSource", "0"),  # 화면 > 앞차 인식 표시 (앞차 위 레이더 / 카메라, optech-hkg 2026-12-04: 처음 값 꺼짐)
    ("OptechCamTargetBlink", "0"),  # 주행 > 과속카메라 > 감속목표 깜박임 (카메라 감속 중 화면 '감속목표' 칸, 2026-12-04: 처음 값 꺼짐)
    ("OpkrBattLess", "0"),  # 화면 > 배터리리스 사용 (optech-hkg 2026-11-28; OPKR same name: a value left from OPKR carries over)
    ("OptechGitPullOnBoot", "0"),  # 소프트웨어 > 켤 때마다 자동 업데이트 (launch_chffrplus.sh, optech_git.sh bootpull)
    ("PathOffset", "0"),
    ("OptechLaneCentering", "0"),  # 조향 > 차선 가운데 맞추기 (StarPilot lane centering, 2026-12-05: 처음 값 꺼짐)
    ("OptechLaneCenteringStrength", "15"),  # 조향 > 차선 가운데 맞추기 세기 (0.1 단위, StarPilot 기본 1.5)
    ("OptechGpsSource", "0"),  # 고급 > GPS 종류: 0 자동 (위치를 잡는 쪽을 알아서, selfdrive/optech/optech_gps.py), 1 판다, 2 폰 (2026-12-06)
    ("NNFF", "0"),
    ("NNFFLite", "0"),
    ("JerkStartLimit", "10"),
    ("StartAccelApply", "0"),
    ("StopAccelApply", "0"),
    ("StopDistance", "600"),
    ("OptechFollowExtra", "0"),  # 속도 > 앞차와의 거리 더하기 (1/100 s, 2026-12-22, optech_follow.py, 0 = as before)
    ("OptechE2EStopPull", "0"),  # 속도 > E2E 정지선 앞 여유 (cm, optech-hkg 2026-12-07, spst 2026-12-21, 0 = as before)
    # optech: Ray EV / Porter II EV (no SCC) comma pedal, under 차종 선택 when that car is chosen (optech-hkg)
    ("RayPedal", "0"),
    ("RayPedalMax", "70"),
    ("RayPedalStrong", "0"),       # (no longer read: the Ray always uses carrot's pedal scaling)
    ("RayPedalKi", "50"),          # (no longer read: RayPedalKiV)
    ("RayPedalKiV", "0"),          # speed error integral gain x0.001 with the pedal (carrot LongTuningKiV default 0)
    ("RayAutoEngage", "0"),        # carrot 오토인게이지 with the Ray pedal: steering on by itself at the start
    ("PorterPedal", "0"),
    ("PorterPedalMax", "40"),
  ]
  if not PC:
    default_params.append(("LastUpdateTime", datetime.datetime.utcnow().isoformat().encode('utf8')))

  # optech: settings that replaced dragonpilot ones keep the old choice the first time
  if params.get("OptechDmMode") is None:  # 토글 > 운전자 모니터링: 0 기본 사용, 1 경도 사용, 2 사용 안 함
    params.put("OptechDmMode", "2" if params.get_bool("dp_device_no_ir_ctrl") else "0")
  if params.get("OptechOffShutdown") is None:  # 고급 > 시동 끈 뒤 꺼짐 (seconds, 0 off)
    off_s = 0
    if params.get_bool("dp_device_auto_shutdown"):
      try:
        mins = int(params.get("dp_device_auto_shutdown_in", encoding="utf8") or 0)
      except ValueError:
        mins = 0
      off_s = min((30, 60, 180, 300, 600, 1800, 3600), key=lambda s: abs(s - mins * 60))
    params.put("OptechOffShutdown", str(off_s))
  # optech 2026-12-25 (user): the first start of optech-spst (OptechHud is written at every start) shows km/h; without a
  # value it showed mph. A device in use keeps what it has, also when nothing was ever chosen
  if params.get("OptechHud") is None and params.get("IsMetric") is None:
    params.put_bool("IsMetric", True)
  params.put_bool("OptechHud", True)  # the OPTECH 주행 화면 is always on, as on optech-hkg (no menu item)
  optech_navi_link_migrate(params)  # before the defaults: a new install has no old 내비 연동 방식 to move
  optech_hkg_like_defaults(params)  # before the defaults: a new install (no keys at all) is off

  # optech 빠른 부팅 (optech-hkg): the car list imports every car brand's code - seconds on the phone, and the screen
  # waits for it - so it is made again only after a build (new code) or when it is missing
  if OPTECH_JUST_BUILT or not params.get("dp_car_list"):
    params.put("dp_car_list", get_support_car_list())

  if params.get_bool("RecordFrontLock"):
    params.put_bool("RecordFront", True)

  # set unset params
  for k, v in default_params:
    if params.get(k) is None:
      params.put(k, v)

  optech_lane_change_speed_floor(params)

  # is this dashcam?
  if os.getenv("PASSIVE") is not None:
    params.put_bool("Passive", bool(int(os.getenv("PASSIVE", "0"))))

  if params.get("Passive") is None:
    raise Exception("Passive must be set to continue")

  # Create folders needed for msgq
  try:
    os.mkdir("/dev/shm")
  except FileExistsError:
    pass
  except PermissionError:
    print("WARNING: failed to make /dev/shm")

  # set version params
  params.put("Version", get_version())
  params.put("TermsVersion", terms_version)
  params.put("TrainingVersion", training_version)
  params.put("GitCommit", get_commit(default=""))
  # optech: release date of the code (Korea time), shown as 브랜치 커밋 on the software page
  try:
    commit_date = subprocess.check_output(["git", "log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%d %H:%M:%S"],
                                          cwd=BASEDIR, encoding="utf8", stderr=subprocess.DEVNULL,
                                          env=dict(os.environ, TZ="KST-9")).strip()
  except Exception:
    commit_date = ""
  params.put("GitCommitDate", commit_date)
  params.put("GitBranch", get_short_branch(default=""))
  params.put("GitRemote", get_origin(default=""))
  params.put_bool("IsTestedBranch", is_tested_branch())
  params.put_bool("IsReleaseBranch", is_release_branch())

  # set dongle id
  reg_res = register(show_spinner=True)
  if reg_res:
    dongle_id = reg_res
  else:
    serial = params.get("HardwareSerial")
    raise Exception(f"Registration failed for device {serial}")
  os.environ['DONGLE_ID'] = dongle_id  # Needed for swaglog

  if not is_dirty():
    os.environ['CLEAN'] = '1'

  # init logging
  sentry.init(sentry.SentryProject.SELFDRIVE)
  cloudlog.bind_global(dongle_id=dongle_id,
                       version=get_version(),
                       origin=get_normalized_origin(),
                       branch=get_short_branch(),
                       commit=get_commit(),
                       dirty=is_dirty(),
                       device=HARDWARE.get_device_type())


def manager_prepare() -> None:
  for p in managed_processes.values():
    p.prepare()


def manager_cleanup() -> None:
  # send signals to kill all procs
  for p in managed_processes.values():
    p.stop(block=False)

  # ensure all are killed
  for p in managed_processes.values():
    p.stop(block=True)

  cloudlog.info("everything is dead")


def manager_thread() -> None:
  cloudlog.bind(daemon="manager")
  cloudlog.info("manager start")
  cloudlog.info({"environ": os.environ})

  params = Params()

  ignore: List[str] = []
  # optech 2026-12-05: an all-zero id ('000000', left by other forks; dp keeps the old id while
  # dp_device_enable_comma_registration is off) is no comma registration either. comma closed athena's connection at once
  # and athenad reconnected about 50 times a minute (12-15 % CPU, mobile data), so it does not run, as when unregistered
  dongle_id = params.get("DongleId", encoding='utf8')
  if dongle_id in (None, UNREGISTERED_DONGLE_ID) or set(dongle_id) <= {"0"}:
    ignore += ["manage_athenad", "uploader"]
  if os.getenv("NOBOARD") is not None:
    ignore.append("pandad")

  if not params.get_bool("dp_logging"):
    ignore += ["logcatd", "proclogd", "loggerd"]
  ignore += [x for x in os.getenv("BLOCK", "").split(",") if len(x) > 0]

  if not params.get_bool("dp_mapd"):
    ignore += ["mapd", "gpxd"]

  if params.get_bool("dp_no_gps_ctrl"):
    ignore += ["ubloxd", "gpx_uploader", "gpxd", "mapd"]

  sm = messaging.SubMaster(['deviceState', 'carParams'], poll=['deviceState'])
  pm = messaging.PubMaster(['managerState'])

  write_onroad_params(False, params)
  ensure_running(managed_processes.values(), False, params=params, CP=sm['carParams'], not_run=ignore)

  started_prev = False

  while True:
    sm.update()

    started = sm['deviceState'].started

    if started and not started_prev:
      params.clear_all(ParamKeyType.CLEAR_ON_ONROAD_TRANSITION)
    elif not started and started_prev:
      params.clear_all(ParamKeyType.CLEAR_ON_OFFROAD_TRANSITION)

    # update onroad params, which drives boardd's safety setter thread
    if started != started_prev:
      write_onroad_params(started, params)

    started_prev = started

    ensure_running(managed_processes.values(), started, params=params, CP=sm['carParams'], not_run=ignore)

    running = ' '.join("%s%s\u001b[0m" % ("\u001b[32m" if p.proc.is_alive() else "\u001b[31m", p.name)
                       for p in managed_processes.values() if p.proc)
    print(running)
    cloudlog.debug(running)

    # send managerState
    msg = messaging.new_message('managerState')
    msg.managerState.processes = [p.get_process_state_msg() for p in managed_processes.values()]
    pm.send('managerState', msg)

    # Exit main loop when uninstall/shutdown/reboot is needed
    shutdown = False
    for param in ("DoUninstall", "DoShutdown", "DoReboot", "dp_reset_conf"):
      if params.get_bool(param):
        if param == "dp_reset_conf":
          os.system("rm -fr /data/params/d/dp_*")
        shutdown = True
        params.put("LastManagerExitReason", f"{param} {datetime.datetime.now()}")
        cloudlog.warning(f"Shutting down manager - {param} set")

    if shutdown:
      break


def main() -> None:
  global OPTECH_JUST_BUILT
  prepare_only = os.getenv("PREPAREONLY") is not None

  if not PC:
    OPTECH_JUST_BUILT = optech_mark_built()
  manager_init()

  # Start UI early so prepare can happen in the background
  if not prepare_only:
    managed_processes['ui'].start()

  manager_prepare()

  if prepare_only:
    return

  # SystemExit on sigterm
  signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(1))

  try:
    manager_thread()
  except Exception:
    traceback.print_exc()
    sentry.capture_exception()
  finally:
    manager_cleanup()

  params = Params()
  if params.get_bool("DoUninstall"):
    cloudlog.warning("uninstalling")
    HARDWARE.uninstall()
  elif params.get_bool("DoReboot"):
    cloudlog.warning("reboot")
    HARDWARE.reboot()
  elif params.get_bool("DoShutdown"):
    cloudlog.warning("shutdown")
    HARDWARE.shutdown()


def get_support_car_list():
  # imported here, not at the top: every car brand's code, only needed when the list is made (optech 빠른 부팅)
  from openpilot.selfdrive.car.fingerprints import all_known_cars, all_legacy_fingerprint_cars
  cars = dict({"cars": []})
  list = []
  for car in all_known_cars():
    list.append(str(car))

  for car in all_legacy_fingerprint_cars():
    name = str(car)
    if name not in list:
      list.append(name)

  # optech: also the cars without fingerprints (only chosen by hand, e.g. GM ... NO ACC, Trax 2024, Suburban 2016)
  try:
    from openpilot.selfdrive.car.interfaces import get_interface_attr
    for brand_models in get_interface_attr("CAR").values():
      if brand_models is None:
        continue
      for model in brand_models:
        name = str(model.value if hasattr(model, "value") else model)
        if name not in list:
          list.append(name)
  except Exception:
    cloudlog.exception("optech: could not list every car model")
  cars["cars"] = sorted(list)

  # optech: Hyundai / Kia / Genesis menu (normal CAN cars only) = brand, then model family, then year, names like optech-hkg
  try:
    from openpilot.selfdrive.car.hyundai.car_menu import hkg_menu
    cars["hkg_menu"] = hkg_menu()
  except Exception:
    cloudlog.exception("optech: could not make the Hyundai / Kia / Genesis menu")
  return json.dumps(cars)


if __name__ == "__main__":
  unblock_stdout()

  try:
    main()
  except Exception:
    add_file_handler(cloudlog)
    cloudlog.exception("Manager failed to start")

    try:
      managed_processes['ui'].stop()
    except Exception:
      pass

    # Show last 3 lines of traceback
    error = traceback.format_exc(-3)
    error = "Manager failed to start\n\n" + error
    with TextWindow(error) as t:
      t.wait_for_exit()

    raise

  # manual exit because we are forked
  sys.exit(0)
