from cereal import log
# from openpilot.common.conversions import Conversions as CV
from openpilot.common.realtime import DT_MDL

LaneChangeState = log.LateralPlan.LaneChangeState
LaneChangeDirection = log.LateralPlan.LaneChangeDirection

# LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.

# optech 2026-12-11: '차선변경 최소 속도'(dp_lat_lane_change_assist_speed, mph)는 0(끄기)이 아니면 20 mph(32 km/h)부터.
# 더 느리면 교차로에서 깜박이 켜고 도는 것을 차선변경으로 받을 수 있음 (optech-hkg 12-10 K7 2020 과 같은 문제,
# hkg 는 30 km/h 부터). comma 기본값도 20 mph. 예전에 5~15 로 낮춰 둔 값은 20 으로 본다.
LANE_CHANGE_MIN_MPH = 20


def lane_change_speed_mph(raw) -> int:
  """저장된 '차선변경 최소 속도'(mph) -> 실제로 쓰는 값. 0 이하는 0(끄기), 그 밖에는 20 mph 이상."""
  try:
    v = int(raw)
  except (TypeError, ValueError):
    return LANE_CHANGE_MIN_MPH
  return 0 if v <= 0 else max(LANE_CHANGE_MIN_MPH, v)


# optech 2026-12-17 '차선변경 방식' / '차선변경 지연 시간' (optech-hkg b14e58313, 당근 carrot-wip 의 같은 키
# LaneChangeNeedTorque / LaneChangeDelay). 방식: -1 끄기 = 손 깜빡이로는 차선을 바꾸지 않음 / 0 즉시 = 깜빡이만 켜면 시작 /
# 1 넛지 = 그쪽으로 핸들을 살짝 밀어야 시작 (spst 처음 값 = 예전 그대로; hkg 는 즉시가 처음 값). 지연 = 깜빡이를 켜고 기다리는
# 시간 (0.1초 단위, 0~100). 깜빡이를 켠 채로 한 번 바꾼 뒤 이어서 또 바꾸려면 어느 방식이든 핸들을 밀어야 함 (당근 '두번째부터
# 토크': 즉시로 여러 차로를 연달아 넘지 않게). 후측방에 차가 있으면 어느 방식이든 기다림 (예전과 같음).
LANE_CHANGE_OFF, LANE_CHANGE_NOW, LANE_CHANGE_NUDGE = -1, 0, 1
LANE_CHANGE_PARAMS_EVERY = 100  # DT_MDL(20 Hz) x 100 = 5초마다 메뉴 값을 다시 읽음


def _param_int(params, key, default, lo, hi) -> int:
  try:
    raw = params.get(key, encoding="utf8")
    v = default if raw in (None, "") else int(raw)
  except (TypeError, ValueError):
    v = default
  return min(max(v, lo), hi)

DESIRES = {
  LaneChangeDirection.none: {
    LaneChangeState.off: log.LateralPlan.Desire.none,
    LaneChangeState.preLaneChange: log.LateralPlan.Desire.none,
    LaneChangeState.laneChangeStarting: log.LateralPlan.Desire.none,
    LaneChangeState.laneChangeFinishing: log.LateralPlan.Desire.none,
  },
  LaneChangeDirection.left: {
    LaneChangeState.off: log.LateralPlan.Desire.none,
    LaneChangeState.preLaneChange: log.LateralPlan.Desire.none,
    LaneChangeState.laneChangeStarting: log.LateralPlan.Desire.laneChangeLeft,
    LaneChangeState.laneChangeFinishing: log.LateralPlan.Desire.laneChangeLeft,
  },
  LaneChangeDirection.right: {
    LaneChangeState.off: log.LateralPlan.Desire.none,
    LaneChangeState.preLaneChange: log.LateralPlan.Desire.none,
    LaneChangeState.laneChangeStarting: log.LateralPlan.Desire.laneChangeRight,
    LaneChangeState.laneChangeFinishing: log.LateralPlan.Desire.laneChangeRight,
  },
}


class DesireHelper:
  def __init__(self, params=None):
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.lane_change_ll_prob = 1.0
    self.keep_pulse_timer = 0.0
    self.prev_one_blinker = False
    self.prev_steering_pressed = False
    self.steering_pressed = False    # 조향이 켜진 뒤에 새로 민 힘만 True
    self.desire = log.LateralPlan.Desire.none
    # optech '차선변경 방식' / '차선변경 지연 시간' (위 LANE_CHANGE_*)
    self.params = params
    self.lane_change_mode = LANE_CHANGE_NUDGE
    self.lane_change_delay_s = 0.0
    self.lane_change_delay = 0.0     # 깜빡이를 켜고 남은 기다림 (초)
    self.second_change = False       # 깜빡이를 켠 채 한 번 바꾼 뒤: 다음은 핸들을 밀어야 함
    self.nudge_prompt = False        # 지금 핸들 밀기를 기다림 -> controlsd 가 '핸들을 미세요' 안내를 띄움
    self.params_count = LANE_CHANGE_PARAMS_EVERY

  def read_lane_change_params(self):
    if self.params is None:
      from openpilot.common.params import Params
      self.params = Params()
    self.lane_change_mode = _param_int(self.params, "LaneChangeNeedTorque", LANE_CHANGE_NUDGE, LANE_CHANGE_OFF, LANE_CHANGE_NUDGE)
    self.lane_change_delay_s = _param_int(self.params, "LaneChangeDelay", 0, 0, 100) * 0.1

  def update(self, carstate, lateral_active, lane_change_prob, dp_lat_lane_change_assist_speed):
    self.params_count += 1
    if self.params_count >= LANE_CHANGE_PARAMS_EVERY:
      self.params_count = 0
      self.read_lane_change_params()
    self.lane_change_delay = max(0.0, self.lane_change_delay - DT_MDL)
    manual_off = self.lane_change_mode == LANE_CHANGE_OFF

    v_ego = carstate.vEgo
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    below_lane_change_speed = v_ego < dp_lat_lane_change_assist_speed if dp_lat_lane_change_assist_speed > 0 else True

    # optech 2026-12-23: 조향을 켤 때 이미 잡고 있던 손힘은 '차선을 바꾸라'는 밀기로 세지 않음. 한 번 놓았다가 (또는 켜진 뒤에)
    # 새로 밀어야 셈 (comma openpilot #39549, sunnypilot 8201ea417 과 같음; 당근·스타파일럿·optech-hkg 에는 아직 없음)
    self.steering_pressed = lateral_active and carstate.steeringPressed and (self.steering_pressed or not self.prev_steering_pressed)
    self.prev_steering_pressed = carstate.steeringPressed

    if not lateral_active or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
    else:
      # LaneChangeState.off
      if self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and not below_lane_change_speed \
         and not manual_off:
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_ll_prob = 1.0
        self.lane_change_delay = self.lane_change_delay_s  # 당근과 같음: 깜빡이를 켠 때부터 셈
        self.second_change = False

      # LaneChangeState.preLaneChange
      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Set lane change direction
        self.lane_change_direction = LaneChangeDirection.left if \
          carstate.leftBlinker else LaneChangeDirection.right

        torque_applied = self.steering_pressed and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))

        # optech: 즉시는 핸들을 밀지 않아도 시작 (깜빡이를 켠 채 이어서 바꿀 때는 밀어야 함), 지연 시간 동안은 기다림
        no_nudge = self.lane_change_mode == LANE_CHANGE_NOW and not self.second_change
        if not one_blinker or below_lane_change_speed or manual_off:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
        elif blindspot_detected or self.lane_change_delay > 0:
          pass
        elif torque_applied or no_nudge:
          self.lane_change_state = LaneChangeState.laneChangeStarting

      # LaneChangeState.laneChangeStarting
      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        # fade out over .5s
        self.lane_change_ll_prob = max(self.lane_change_ll_prob - 2 * DT_MDL, 0.0)

        # 98% certainty
        if lane_change_prob < 0.02 and self.lane_change_ll_prob < 0.01:
          self.lane_change_state = LaneChangeState.laneChangeFinishing

      # LaneChangeState.laneChangeFinishing
      elif self.lane_change_state == LaneChangeState.laneChangeFinishing:
        # fade in laneline over 1s
        self.lane_change_ll_prob = min(self.lane_change_ll_prob + DT_MDL, 1.0)

        if self.lane_change_ll_prob > 0.99:
          self.lane_change_direction = LaneChangeDirection.none
          if one_blinker:
            self.lane_change_state = LaneChangeState.preLaneChange
            self.second_change = True  # 당근 '두번째부터 토크'
          else:
            self.lane_change_state = LaneChangeState.off

    # '핸들을 미세요' 안내는 정말 핸들 밀기를 기다릴 때만 (넛지, 또는 이어서 바꿀 때; 지연 시간 동안은 아님)
    self.nudge_prompt = self.lane_change_state == LaneChangeState.preLaneChange and self.lane_change_delay <= 0 and \
                        (self.lane_change_mode == LANE_CHANGE_NUDGE or self.second_change)

    if self.lane_change_state in (LaneChangeState.off, LaneChangeState.preLaneChange):
      self.lane_change_timer = 0.0
    else:
      self.lane_change_timer += DT_MDL

    self.prev_one_blinker = one_blinker

    self.desire = DESIRES[self.lane_change_direction][self.lane_change_state]

    # Send keep pulse once per second during LaneChangeStart.preLaneChange
    if self.lane_change_state in (LaneChangeState.off, LaneChangeState.laneChangeStarting):
      self.keep_pulse_timer = 0.0
    elif self.lane_change_state == LaneChangeState.preLaneChange:
      self.keep_pulse_timer += DT_MDL
      if self.keep_pulse_timer > 1.0:
        self.keep_pulse_timer = 0.0
      elif self.desire in (log.LateralPlan.Desire.keepLeft, log.LateralPlan.Desire.keepRight):
        self.desire = log.LateralPlan.Desire.none
