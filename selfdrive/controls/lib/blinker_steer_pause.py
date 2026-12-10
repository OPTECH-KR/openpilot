"""optech 2026-12-10: '깜빡이 켜면 조향 잠시 멈춤' (OptechBlinkerSteerPause, 조향 탭, 기본 꺼짐).

켜 두면, '차선변경 최소 속도'(AutoLaneChangeSpeed, 30 km/h 부터)보다 느릴 때 방향지시등 하나가 켜져 있는 동안
오픈파일럿 조향을 멈춘다 (교차로에서 운전자가 직접 돌 때 같이 돌거나 버티지 않게). 가속·감속은 그대로.
방향지시등이 꺼지거나 그 속도 + 3 km/h 를 넘으면 0.5초 뒤 다시 조향한다. 비상등(양쪽)은 해당 없음.
커브길에서 깜빡이를 켜고 들어갈 때도 멈추므로 기본은 꺼짐 (사용자 2026-12-10).

다른 브랜치: sunnypilot BlinkerPauseLateral (기본 꺼짐, 20 km/h, 다시 잡기 0초), OPKR OpkrTurnSteeringDisable
(기본 꺼짐, 차선변경 속도 아래, 0.5초), StarPilot LateralPause (기본 꺼짐, 0~5초). 당근 carrot-wip 은 없음.
"""
from common.conversions import Conversions as CV

RESUME_DELAY = 0.5             # 초: 깜빡이가 꺼진 뒤 다시 조향하기까지 (OPKR 50 프레임)
MIN_SPEED_KPH = 30             # '차선변경 최소 속도'의 가장 낮은 값 (desire_helper 와 같음)
RESUME_HYST = 3 * CV.KPH_TO_MS  # 깜빡이를 켠 채 빨라질 때 경계에서 켰다 껐다 하지 않게


class BlinkerSteerPause:
  def __init__(self, params):
    self.params = params
    self.enabled = False
    self.min_speed = MIN_SPEED_KPH * CV.KPH_TO_MS
    self.paused = False
    self.timer = 0.0
    self.read_params()

  def read_params(self):
    """controlsd 가 1초에 한 번 부른다."""
    self.enabled = self.params.get_bool("OptechBlinkerSteerPause")
    try:
      kph = max(MIN_SPEED_KPH, int(self.params.get("AutoLaneChangeSpeed", encoding="utf8") or MIN_SPEED_KPH))
    except ValueError:
      kph = MIN_SPEED_KPH
    self.min_speed = kph * CV.KPH_TO_MS

  def update(self, CS, dt):
    """조향을 멈춰야 하면 True."""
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
