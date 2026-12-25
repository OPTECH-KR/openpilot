"""optech 2026-12-25 (user: 우리 브랜치를 처음 까는 기기는 책상 위 시험 기기처럼 시작): the menu values of a device that
runs an optech branch for the first time. manager.py runs this before it reads process_config (ShowDmInfo is read there
at import: camera or light driver monitoring).

First time = no optech setting has ever been saved on the device. A device that already ran optech-hkg / optech-hkg-fd /
optech-spst has them, so an update or a change between our branches never touches the user's own settings: its missing
values still come from manager.py default_params as before.

A device that ran another fork (carrot, OPKR, dragonpilot, ...) keeps that fork's files in /data/params, some under the
same names, so everything in default_params is written too (manager.py), not only the values that are missing."""
import os

# written by every optech branch since its first days (CarrotCutIn* is ours too, not carrot's)
OWN_PREFIXES = ("Optech", "CarrotCutIn")

# never written over: the agreement / training the user already passed
KEEP = ("HasAcceptedTerms", "CompletedTrainingVersion")

# only where the first install differs from manager.py default_params (or is not listed there).
# The optech names come last: they are what marks the device as 'not the first time' from the next start on
FIRST_INSTALL = (
  # 토글: only openpilot itself and the units (km/h; unset = mph) are on, + '배터리리스 사용' as on the test device
  ("OpenpilotEnabledToggle", "1"),
  ("IsMetric", "1"),
  ("OpkrBattLess", "1"),
  ("SccConnectedBus2", "0"),
  ("EnableRadarTracks", "0"),
  ("IsLdwEnabled", "0"),
  ("RecordFront", "0"),
  ("ExperimentalMode", "0"),
  ("ExperimentalLongitudinalEnabled", "0"),
  ("ShowDmInfo", "-1"),              # with OptechDmMode 1: 운전자 모니터링 '경도 사용' (no camera)
  # OPTECH 메뉴
  ("LaneChangeDelay", "10"),         # 차선변경 지연 시간 1초
  ("ShowConnInfo", "1"),
  ("ShowGpsInfo", "0"),
  ("ShowRadarInfo", "0"),
  ("SoundVolumeAdjust", "40"),
  ("SoundVolumeAdjustEngage", "60"),
  ("OptechDmMode", "1"),
  ("OptechSignalEnable", "0"),
  ("OptechSettingsTimeout", "300"),  # 화면 유지 시간 5분
  ("OptechOffShutdown", "30"),       # 시동 끈 뒤 꺼짐 30초
)


def is_first_install(params_dir: str = "/data/params/d") -> bool:
  try:
    names = os.listdir(params_dir)
  except OSError:
    return False  # can't tell: leave everything as it is
  return not any(n.startswith(OWN_PREFIXES) for n in names)


def apply_first_install(params, params_dir: str = "/data/params/d") -> bool:
  """True when this start is the first one on an optech branch (the values above are written then)"""
  if not is_first_install(params_dir):
    return False
  for k, v in FIRST_INSTALL:
    params.put(k, v)
  return True
