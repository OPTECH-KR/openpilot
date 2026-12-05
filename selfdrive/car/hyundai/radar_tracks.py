"""optech 토글 '레이더 트랙 사용' (optech-hkg / carrot EnableRadarTracks, 2026-12-03).

Mando front radars send their tracks on bus 1 (0x500-0x51F) once their setting 0x0142 says so (comma
selfdrive/debug/hyundai_enable_radar_points.py: Sonata DN8 / Hybrid, Palisade, Santa Fe TM, G70 2020, ...). The setting
stays in the radar over restarts. optech-hkg and carrot write it at every start without looking; here it is read first
and only the two known values are touched (factory 00 00 00 01 00 00 <-> tracks 00 00 00 01 00 01). Anything else, or
a radar that does not answer, is left alone. Switched off again, the factory value goes back if spst had changed it.
Runs from CarInterface.init: the panda is still in its diagnostic mode then (relay open), so the radar answers on
either bus."""
from openpilot.common.params import Params
# optech 2026-12-05: spst (0.9.5) keeps swaglog in system/, not common/ (that was optech-hkg's path). The wrong path made
# CarInterface.init raise ModuleNotFoundError, so controlsd crashed 3 s after start on every HKG CAN car with SCC
# ('제어 프로그램 응답 없음', user's K5 2021 12-05), whatever '레이더 트랙 사용' was set to
from openpilot.system.swaglog import cloudlog
from openpilot.selfdrive.car.isotp_parallel_query import IsoTpParallelQuery
from openpilot.selfdrive.car.hyundai.values import HyundaiFlags, RADAR_TRACKS_PARAM, RADAR_TRACKS_SET_PARAM, \
                                                   RADAR_TRACKS_RESULT_PARAM, is_camera_scc

RADAR_ADDR = 0x7d0
CONFIG_DID = b"\x01\x42"
FACTORY = b"\x00\x00\x00\x01\x00\x00"
TRACKS = b"\x00\x00\x00\x01\x00\x01"


def _query(logcan, sendcan, bus, request, response, timeout=0.1, retry=5):
  for _ in range(retry):
    try:
      data = IsoTpParallelQuery(sendcan, logcan, bus, [RADAR_ADDR], [request], [response]).get_data(timeout)
      if data:
        return list(data.values())[0]
    except Exception:
      cloudlog.exception("optech radar tracks: query failed")
  return None


def set_radar_tracks(logcan, sendcan, bus, on):
  """-> (what happened, in Korean for the menu; whether the setting was written)"""
  if _query(logcan, sendcan, bus, b"\x10\x07", b"\x50\x07") is None:
    return "레이더가 대답하지 않음 (이 차는 지원 안 함)", False
  current = _query(logcan, sendcan, bus, b"\x22" + CONFIG_DID, b"\x62" + CONFIG_DID)
  if current is None:
    return "레이더가 설정값을 알려 주지 않음 (지원 안 함)", False
  want = TRACKS if on else FACTORY
  if current == want:
    return ("이미 켜져 있음" if on else "이미 공장값"), False
  if current not in (FACTORY, TRACKS):
    return f"처음 보는 설정값이라 그대로 둠 ({current.hex()})", False
  written = _query(logcan, sendcan, bus, b"\x2e" + CONFIG_DID + want, b"\x6e" + CONFIG_DID, timeout=0.2, retry=3)
  if written is None:
    return "레이더 설정을 바꾸지 못함", False
  return ("켰어요 (다음 시동부터 씀)" if on else "공장값으로 되돌렸어요"), True


def radar_tracks_init(CP, logcan, sendcan):
  params = Params()
  on = params.get_bool(RADAR_TRACKS_PARAM)
  changed_before = params.get_bool(RADAR_TRACKS_SET_PARAM)
  if on and not CP.openpilotLongitudinalControl:
    return  # the tracks are only used with openpilot long; the radar keeps whatever it has
  if not on and not changed_before:
    return
  bus = 2 if is_camera_scc(CP) else 0
  text, written = set_radar_tracks(logcan, sendcan, bus, on)
  if on:
    if written:
      params.put_bool(RADAR_TRACKS_SET_PARAM, True)
    if text == "이미 켜져 있음":
      text = "사용 중" if CP.flags & HyundaiFlags.RADAR_TRACKS else "켜져 있지만 트랙이 안 들어옴 (bus 1 배선 확인)"
  elif written or text == "이미 공장값":
    params.remove(RADAR_TRACKS_SET_PARAM)
  if CP.flags & HyundaiFlags.SCC2_LONG:
    _query(logcan, sendcan, bus, b"\x10\x01", b"\x50\x01", retry=2)  # '롱컨': the radar back to its normal running
  cloudlog.warning(f"optech radar tracks ({'on' if on else 'off'}, bus {bus}): {text}")
  params.put(RADAR_TRACKS_RESULT_PARAM, text)
