"""'깜빡이 켜면 조향 잠시 멈춤' (OptechBlinkerSteerPause, 조향 탭, 기본 꺼짐). optech-hkg 2026-12-10 cd472cf06 에서 옮김.

교차로에서 방향지시등을 켜고 직접 돌 때, 오픈파일럿이 핸들을 같이 돌리거나 반대로 버티지 않도록
'차선변경 최소 속도'보다 느린 동안 조향만 잠시 멈춘다 (가속·감속은 그대로).
  - 한쪽 방향지시등만 켜져 있을 때 (비상등 = 양쪽은 제외)
  - 멈춘 뒤에는 그 속도 + 3 km/h 를 넘어야 풀린다 (경계 속도에서 켰다 껐다 하지 않게)
  - 방향지시등이 꺼지거나 빨라진 뒤 0.5초 더 기다렸다가 다시 조향
비슷한 기능: sunnypilot BlinkerPauseLateral (BlinkerMinLateralControlSpeed 20 mph, 다시 조향 지연 0~10초),
OPKR OpkrTurnSteeringDisable. carrot / StarPilot 에는 없음.

spst 에서 '차선변경 최소 속도'(dp_lat_lane_change_assist_speed)는 mph. 끄기(0)이면 20 mph(32 km/h)를 쓴다.
"""
from openpilot.common.conversions import Conversions as CV
from openpilot.selfdrive.controls.lib.desire_helper import LANE_CHANGE_MIN_MPH, lane_change_speed_mph

RESUME_DELAY = 0.5             # s, 방향지시등이 꺼진 뒤 다시 조향할 때까지
RESUME_HYST = 3 * CV.KPH_TO_MS  # 멈춘 뒤에는 이만큼 더 빨라져야 풀림


class BlinkerSteerPause:
  def __init__(self, params):
    self.params = params
    self.enabled = False
    self.min_speed = LANE_CHANGE_MIN_MPH * CV.MPH_TO_MS
    self.paused = False
    self.timer = 0.0
    self.read_params()

  def read_params(self):
    self.enabled = self.params.get_bool("OptechBlinkerSteerPause")
    mph = lane_change_speed_mph(self.params.get("dp_lat_lane_change_assist_speed", encoding="utf8"))
    self.min_speed = (mph if mph > 0 else LANE_CHANGE_MIN_MPH) * CV.MPH_TO_MS

  def update(self, CS, dt):
    """True 이면 이번 주기에 조향을 멈춤 (controlsd 가 CC.latActive 를 끔)."""
    if not self.enabled:
      self.paused = False
      self.timer = 0.0
      return False

    one_blinker = CS.leftBlinker != CS.rightBlinker
    limit = self.min_speed + (RESUME_HYST if self.paused else 0.0)
    if one_blinker and CS.vEgo < limit:
      self.paused = True
      self.timer = RESUME_DELAY
    elif self.timer > 0.0:
      self.timer = max(0.0, self.timer - dt)
    else:
      self.paused = False
    return self.paused
