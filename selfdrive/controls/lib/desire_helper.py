import numpy as np
from cereal import log, car
from common.conversions import Conversions as CV
from common.realtime import DT_MDL
from common.params import Params

LaneChangeState = log.LateralPlan.LaneChangeState
LaneChangeDirection = log.LateralPlan.LaneChangeDirection
EventName = car.CarEvent.EventName

LANE_CHANGE_SPEED_MIN = 20 * CV.MPH_TO_MS
LANE_CHANGE_TIME_MAX = 10.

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
  def __init__(self):
    self.lane_change_state = LaneChangeState.off
    self.lane_change_direction = LaneChangeDirection.none
    self.lane_change_timer = 0.0
    self.lane_change_ll_prob = 1.0
    self.keep_pulse_timer = 0.0
    self.prev_one_blinker = False
    self.desire = log.LateralPlan.Desire.none
    self.lane_change_delay = 0.0  # 당근 LaneChangeDelay: 깜빡이 켜고 남은 기다림 (초)

    self.paramsCount = 100
    self.update_params()
    self.prev_leftBlinker = False
    self.prev_rightBlinker = False
    self.desireEvent = 0
    self.needTorque = False
    self.prev_steering_pressed = False
    self.nudge_pressed = False
    self.desireReady = 0
    self.left_road_edge_width = 0.0
    self.right_road_edge_width = 0.0
    self.turnState = 0
    self.prev_road_edge_stat = 0
    self.latDebugText = ""
    self.apNaviDistance = 0
    self.apNaviSpeed = 0
    self.xIndex = 0


  def update_(self, carstate, lateral_active, lane_change_prob):
    v_ego = carstate.vEgo
    one_blinker = carstate.leftBlinker != carstate.rightBlinker
    below_lane_change_speed = v_ego < LANE_CHANGE_SPEED_MIN

    if not lateral_active or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
    else:
      # LaneChangeState.off
      if self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and not below_lane_change_speed:
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_ll_prob = 1.0

      # LaneChangeState.preLaneChange
      elif self.lane_change_state == LaneChangeState.preLaneChange:
        # Set lane change direction
        self.lane_change_direction = LaneChangeDirection.left if \
          carstate.leftBlinker else LaneChangeDirection.right

        torque_applied = carstate.steeringPressed and \
                         ((carstate.steeringTorque > 0 and self.lane_change_direction == LaneChangeDirection.left) or
                          (carstate.steeringTorque < 0 and self.lane_change_direction == LaneChangeDirection.right))

        blindspot_detected = ((carstate.leftBlindspot and self.lane_change_direction == LaneChangeDirection.left) or
                              (carstate.rightBlindspot and self.lane_change_direction == LaneChangeDirection.right))

        if not one_blinker or below_lane_change_speed:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
        elif torque_applied and not blindspot_detected:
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
          else:
            self.lane_change_state = LaneChangeState.off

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


  def update_params(self):
    self.paramsCount += 1
    if self.paramsCount > 100:
      self.autoTurnControl = int(Params().get("AutoTurnControl", encoding="utf8"))
      self.autoTurnControlSpeedLaneChange = int(Params().get("AutoTurnControlSpeedLaneChange", encoding="utf8"))
      self.autoTurnControlSpeedTurn = int(Params().get("AutoTurnControlSpeedTurn", encoding="utf8"))
      # optech 2026-12-10: 차선변경 최소 속도는 30 km/h 부터 (메뉴 30~60, 예전에 더 낮게 넣은 값도 30 으로 봄)
      self.autoLaneChangeSpeed = max(30, int(Params().get("AutoLaneChangeSpeed", encoding="utf8")))
      # optech 2026-12-17 (tester tory: OPKR had 넛지, 즉시 only felt risky; user '당근방식으로 해줘'): carrot-wip keys,
      # same meaning. LaneChangeNeedTorque -1 = 손 깜빡이로는 차선변경 안 함 / 0 = 즉시 (처음 값, 예전 그대로) /
      # 1 = 넛지 (그쪽으로 핸들을 살짝 밀어야 시작). LaneChangeDelay = 깜빡이 켜고 기다리는 시간 x0.1 s (0~100).
      # Only the manual blinker (nav lane change / turn unchanged).
      self.laneChangeNeedTorque = self._param_int("LaneChangeNeedTorque", 0, -1, 1)
      self.laneChangeDelay = self._param_int("LaneChangeDelay", 0, 0, 100) * 0.1
      self.paramsCount = 0

  @staticmethod
  def _param_int(key, default, lo, hi):
    try:
      v = int(Params().get(key, encoding="utf8") or default)
    except ValueError:
      v = default
    return min(max(v, lo), hi)

  def detect_road_edge(self, md):
    left_edge_prob = np.clip(1.0 - md.roadEdgeStds[0], 0.0, 1.0)
    left_nearside_prob = md.laneLineProbs[0]
    left_close_prob = md.laneLineProbs[1]
    right_close_prob = md.laneLineProbs[2]
    right_nearside_prob = md.laneLineProbs[3]
    right_edge_prob = np.clip(1.0 - md.roadEdgeStds[1], 0.0, 1.0)

    if right_edge_prob > 0.35 and right_nearside_prob < 0.2 and left_nearside_prob >= right_nearside_prob:
      return 1 # right roadedge detected
    elif left_edge_prob > 0.35 and left_nearside_prob < 0.2 and right_nearside_prob >= left_nearside_prob:
      return -1 #left roadedge detected
    return 0

  def detect_road_edge_apilot(self, md, lane_width):
    alpha = 0.3
    # 왼쪽엣지 - 왼쪽차선
    self.left_road_edge_width = self.left_road_edge_width * (1-alpha) + (-md.roadEdges[0].y[0] + md.laneLines[1].y[0]) * alpha
    self.right_road_edge_width = self.right_road_edge_width * (1-alpha) + (md.roadEdges[1].y[0] - md.laneLines[2].y[0]) * alpha

    left_lane_left_exist = True if md.laneLineProbs[0] > 0.2 else False
    left_lane_exist = True if md.laneLineProbs[1] > 0.2 else False
    right_lane_exist = True if md.laneLineProbs[1] > 0.2 else False
    right_lane_right_exist = True if md.laneLineProbs[3] > 0.2 else False

    left_lane_left = md.laneLines[0].y[0]
    left_lane = md.laneLines[1].y[0]
    right_lane = md.laneLines[2].y[0]
    right_lane_right = md.laneLines[3].y[0]

    road_edge_stat = 0
    #로드에지 - 좌측차선 < 차선폭*70%보다 작으면 또는 차선폭*120%보다작은데, 좌측차선이 있고, 좌측도로 좌측의 차선이 없으면 로드에지(갓길이 넓음)
    if self.left_road_edge_width < lane_width*0.7 or (self.left_road_edge_width*1.2 < lane_width and left_lane_exist and not left_lane_left_exist):
      road_edge_stat += 1 # left road edge
    if self.right_road_edge_width < lane_width*0.7 or (self.right_road_edge_width*1.2 < lane_width and right_lane_exist and not right_lane_right_exist):
      road_edge_stat += 2 # right road edge
    return road_edge_stat

  def detect_road_edge_sunny(self, md):
    # Set the minimum lane threshold to 3.0 meters
    min_lane_threshold = 3.0
    # Set the blinker index based on which signal is on
    blinker_index = 0 if carstate.leftBlinker else 1
    desired_edge = model_data.roadEdges[blinker_index]
    current_lane = model_data.laneLines[blinker_index + 1]
    # Check if both the desired lane and the current lane have valid x and y values
    if all([desired_edge.x, desired_edge.y, current_lane.x, current_lane.y]) and len(desired_edge.x) == len(current_lane.x):
      # Interpolate the x and y values to the same length
      x = np.linspace(desired_edge.x[0], desired_edge.x[-1], num=len(desired_edge.x))
      lane_y = np.interp(x, current_lane.x, current_lane.y)
      desired_y = np.interp(x, desired_edge.x, desired_edge.y)
      # Calculate the width of the lane we're wanting to change into
      lane_width = np.abs(desired_y - lane_y)
      # Set road_edge to False if the lane width is not larger than the threshold
      self.road_edge = not (np.amax(lane_width) > min_lane_threshold)
    else:
      self.road_edge = True

  def nav_update(self, carstate, roadLimitSpeed, road_edge_stat):
    direction = nav_direction = LaneChangeDirection.none
    nav_turn = False
    nav_speedDown = False
    nav_event = 0
    need_torque = 0
    if self.autoTurnControl > 0:
      nav_distance = roadLimitSpeed.xDistToTurn
      nav_type = roadLimitSpeed.xTurnInfo
      nav_turn = True if nav_type in [1,2] else False
      nav_speedDown = True if nav_turn or nav_type == 5 else False
      direction = LaneChangeDirection.left if nav_type in [1,3] else LaneChangeDirection.right if nav_type in [2,4,43] else LaneChangeDirection.none
  
    if 5 < nav_distance < 300 and direction != LaneChangeDirection.none:
      if self.desireReady >= 0: # -1이면 현재의 네비정보는 사용안함.
        self.desireReady = 1
        if nav_turn:
          if nav_distance < 60: # 턴시작
            nav_direction = direction
          # 로드에지가 검출안되면 차로변경(토크필요), 그외 차로변경 명령
          elif nav_distance < 200: # and (direction == LaneChangeDirection.right) and (road_edge_stat & 2 != 0) and not carstate.rightBlindspot and self.navActive==0: # 멀리있는경우 차로변경
            need_torque = 1
            nav_turn = False
            nav_direction = direction
          else:
            nav_turn = False
            nav_direction = LaneChangeDirection.none
        elif nav_distance < 180: # and self.navActive == 0: # 차로변경시작
          need_torque = 2
          nav_direction = direction
        nav_event = EventName.audioTurn if nav_turn else EventName.audioLaneChange
      else:
        nav_turn = False

    else:
      nav_turn = False
      self.desireReady = 0
      nav_direction = LaneChangeDirection.none

    self.apNaviDistance = 0
    self.apNaviSpeed = 0
    if self.autoTurnControl >= 3 and self.desireReady >= 0:
      if nav_turn or nav_speedDown or direction != LaneChangeDirection.none:
        self.apNaviDistance = nav_distance
        self.apNaviSpeed = self.autoTurnControlSpeedTurn if nav_turn or nav_speedDown else self.autoTurnControlSpeedLaneChange

    return nav_direction, nav_turn, need_torque, nav_event, nav_distance

  def update(self, carstate, lateral_active, lane_change_prob, md, turn_prob, roadLimitSpeed, lane_width):
    self.update_params()
    self.lane_change_delay = max(0.0, self.lane_change_delay - DT_MDL)
    v_ego = carstate.vEgo
    v_ego_kph = v_ego * CV.MS_TO_KPH

    road_edge_stat = self.detect_road_edge_apilot(md, lane_width)
    #road_edge_stat = self.detect_road_edge_dragonpilot(md)
    leftBlinker = carstate.leftBlinker
    rightBlinker = carstate.rightBlinker

    if self.autoTurnControl > 0:
      nav_direction, nav_turn, need_torque, nav_event, nav_distance = self.nav_update(carstate, roadLimitSpeed, road_edge_stat)
    else:
      nav_direction = LaneChangeDirection.none
      nav_turn = False
      nav_event = 0
      nav_distance = 0
      need_torque = 0
      self.desireReady = 0

    # 음성인식등.
    if roadLimitSpeed.xIndex > 0:
      if roadLimitSpeed.xCmd == "LANECHANGE":
        if roadLimitSpeed.xArg == "RIGHT":
          rightBlinker = True
        elif roadLimitSpeed.xArg == "LEFT":
          leftBlinker = True

    trig_leftBlinker = True if carstate.leftBlinker and not self.prev_leftBlinker else False
    trig_rightBlinker = True if carstate.rightBlinker and not self.prev_rightBlinker else False

    if nav_direction == LaneChangeDirection.right:
      if leftBlinker:
        nav_direction = LaneChangeDirection.none
        if nav_distance < 100:
          self.desireReady = -1
      else:
        rightBlinker = True
    elif nav_direction == LaneChangeDirection.left:
      if rightBlinker:
        nav_direction = LaneChangeDirection.none
        if nav_distance < 100:
          self.desireReady = -1
      else:
        leftBlinker = True

    ## nav것과 carstate것과 같이 사용함.
    one_blinker = leftBlinker != rightBlinker
    ## 네비가 켜지면 강제로 상태변경
    if (one_blinker and nav_direction != LaneChangeDirection.none) or trig_leftBlinker or trig_rightBlinker:
      self.prev_one_blinker = False
      
    ## 핸들토크가 조향방향으로 가해짐.
    torque_applied = carstate.steeringPressed and \
                        ((carstate.steeringTorque > 0 and leftBlinker) or
                        (carstate.steeringTorque < 0 and rightBlinker))

    ## optech 2026-12-23 (comma #39549, sunnypilot 도 같음): 조향이 켜지기 전부터 잡고 있던 핸들 힘은 차로변경 확인으로 치지 않음.
    ## 켜진 뒤 새로 민 힘부터 인정. 차로변경을 '시작'하는 검사에만 씀 (내비 회전 중 취소 판단은 예전 그대로).
    self.nudge_pressed = bool(lateral_active and carstate.steeringPressed and (self.nudge_pressed or not self.prev_steering_pressed))
    self.prev_steering_pressed = carstate.steeringPressed

    ## 핸들토크가 반대방향으로 가해짐.
    steering_pressed = carstate.steeringPressed and \
                        ((carstate.steeringTorque < 0 and leftBlinker) or
                        (carstate.steeringTorque > 0 and rightBlinker))

    blindspot_detected = ((carstate.leftBlindspot and leftBlinker) or
                          (carstate.rightBlindspot and rightBlinker))

    roadedge_detected = ((road_edge_stat & 1 != 0 and leftBlinker) or
                          (road_edge_stat & 2 != 0 and rightBlinker))

    ## 수동 깜박이는 '차선변경 최소 속도'(AutoLaneChangeSpeed)보다 느리면 차로변경을 시작하지 않음 (optech 2026-12-10).
    ## 교차로에서 깜박이 켜고 돌리는 핸들 힘을 차로변경 확인으로 받아 최대 힘으로 같이 돌던 문제 (K7 2020 AEB 경고등).
    ## comma/sunny 32 km/h, carrot-wip/OPKR 30 km/h 아래 차로변경 없음과 같은 규칙. 내비 회전/차로 안내는 그대로.
    manual_below_speed = nav_direction == LaneChangeDirection.none and not nav_turn and v_ego_kph < self.autoLaneChangeSpeed
    ## 당근 LaneChangeNeedTorque -1: 손 깜빡이로는 차선변경을 하지 않음 (지금 차선을 계속 따라감)
    manual_off = nav_direction == LaneChangeDirection.none and not nav_turn and self.laneChangeNeedTorque < 0

    self.desire = log.LateralPlan.Desire.none
    self.desireEvent = 0
    self.latDebugText = "DH:{},EDGE:{},Nav:{},{}".format(self.lane_change_state, road_edge_stat, nav_direction, nav_turn)
    if not lateral_active or self.lane_change_timer > LANE_CHANGE_TIME_MAX:
      self.lane_change_state = LaneChangeState.off
      self.lane_change_direction = LaneChangeDirection.none
    else:
      if self.lane_change_state == LaneChangeState.off and one_blinker and not self.prev_one_blinker and not manual_below_speed \
         and not manual_off:
        self.lane_change_state = LaneChangeState.preLaneChange
        self.lane_change_ll_prob = 1.0
        self.lane_change_delay = self.laneChangeDelay  # 당근과 같음: 깜빡이를 켠 때부터 셈

      if self.lane_change_state == LaneChangeState.preLaneChange:
        self.lane_change_direction = LaneChangeDirection.left if leftBlinker else LaneChangeDirection.right
        if not one_blinker:
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          self.turnState = 0
        else:
          if nav_turn:
            self.lane_change_state = LaneChangeState.laneChangeStarting
            self.needTorque = False
            self.turnState = 1
          else:
            if nav_direction == LaneChangeDirection.none: # 수동깜박이
              if manual_below_speed or manual_off: # 기다리는 중 최소 속도 아래로 느려지면 취소 (comma 와 같음)
                self.lane_change_state = LaneChangeState.off
                self.lane_change_direction = LaneChangeDirection.none
              elif blindspot_detected:
                self.desireEvent = EventName.laneChangeBlocked
              elif roadedge_detected:
                self.desireEvent = EventName.laneChangeRoadEdge
              elif self.lane_change_delay > 0: # 당근 LaneChangeDelay: 깜빡이 켜고 정한 시간까지 기다림
                pass
              else:
                self.lane_change_state = LaneChangeState.laneChangeStarting
                if self.laneChangeNeedTorque > 0: # 당근 LaneChangeNeedTorque 1 = 넛지: 아래 핸들토크검사가 기다리고 안내를 띄움
                  need_torque = 1
            else: # 네비..
              if steering_pressed:
                self.lane_change_state = LaneChangeState.off
                self.lane_change_direction = LaneChangeDirection.none
                self.desireReady = -1
              elif blindspot_detected or roadedge_detected:
                if need_torque > 0 or self.needTorque: # 이벤트때문에.... 
                  self.lane_change_state = LaneChangeState.laneChangeStarting
                pass
              else:
                if nav_direction == LaneChangeDirection.right and carstate.rightBlinker: # 대기중 우측깜박이를 켜면, 토크검사생략하고 작동시작.
                  need_torque = 0
                if self.autoTurnControl >= 2 and need_torque > 0 and nav_direction == LaneChangeDirection.right and self.prev_road_edge_stat & 2 == 2: #우측차로변경, 우측로드에지가 사라짐, 차로변경시작,
                  need_torque = 0
                if need_torque == 2 and carstate.leftBlinker: # need_torque:2 는 차로변경만 하는경우, 1은 턴직전 차로변경조건,
                  need_torque = 0
                self.lane_change_state = LaneChangeState.laneChangeStarting

          ## 핸들토크검사
          if self.lane_change_state == LaneChangeState.laneChangeStarting:
            if need_torque > 0 or self.needTorque:
              if torque_applied and self.nudge_pressed:
                self.needTorque = False
              else:
                self.lane_change_state = LaneChangeState.preLaneChange
                if self.desireEvent == 0:
                  self.desireEvent = EventName.preLaneChangeLeft if self.lane_change_direction == LaneChangeDirection.left else EventName.preLaneChangeRight
          else:
            self.needTorque = False


          #if nav_event > 0 and self.desireEvent == 0:
          #  self.desireEvent = nav_event

      # LaneChangeState.laneChangeStarting
      elif self.lane_change_state == LaneChangeState.laneChangeStarting:
        self.desireEvent = EventName.laneChange

        # fade out over .5s
        self.lane_change_ll_prob = max(self.lane_change_ll_prob - 2 * DT_MDL, 0.0) ## *2씩 뺐으니, 0.5초,

        #if not nav_turn and self.turnState==0 and torque_applied:
        #  self.turnState = 1

        if nav_turn or self.turnState>0:
          lane_change_prob = turn_prob
          if self.turnState == 1:
            if turn_prob < 0.2:
              self.lane_change_ll_prob = 1.0
            else:
              self.turnState = 2

        # 98% certainty
        if turn_prob < 0.02 and lane_change_prob < 0.02 and self.lane_change_ll_prob < 0.01: # 0.5초가 지난후부터 차선변경이 완료되었는지확인.
          self.lane_change_state = LaneChangeState.laneChangeFinishing

        if torque_applied:
          #self.turnState = 1
          pass
        elif carstate.steeringPressed and (nav_turn or self.turnState>0): #steering_pressed: # or (0 < nav_distance < 100 and carstate.gasPressed):
          self.lane_change_state = LaneChangeState.off
          self.lane_change_direction = LaneChangeDirection.none
          if nav_distance < 100:
            self.desireReady = -1
          self.turnState = 0
      # LaneChangeState.laneChangeFinishing
      elif self.lane_change_state == LaneChangeState.laneChangeFinishing:
        self.desireEvent = EventName.laneChange
        # fade in laneline over 1s
        self.lane_change_ll_prob = min(self.lane_change_ll_prob + DT_MDL, 1.0) 

        if self.lane_change_ll_prob > 0.99:
          self.lane_change_state = LaneChangeState.off
          self.turnState = 0
          if one_blinker:
            self.lane_change_state = LaneChangeState.preLaneChange
            self.needTorque = True # 두번째부터 토크...
          else:
            self.lane_change_state = LaneChangeState.off
            self.lane_change_direction = LaneChangeDirection.none

    if self.lane_change_state == LaneChangeState.laneChangeStarting:
      if nav_turn or self.turnState>0:
        self.desire = log.LateralPlan.Desire.turnLeft if self.lane_change_direction == LaneChangeDirection.left else log.LateralPlan.Desire.turnRight
      else:
        self.desire = log.LateralPlan.Desire.laneChangeLeft if self.lane_change_direction == LaneChangeDirection.left else log.LateralPlan.Desire.laneChangeRight

    if self.lane_change_state in (LaneChangeState.off, LaneChangeState.preLaneChange) or nav_turn or self.turnState>0:
      self.lane_change_timer = 0.0
    else:
      self.lane_change_timer += DT_MDL

    self.prev_one_blinker = one_blinker
    self.prev_leftBlinker = carstate.leftBlinker
    self.prev_rightBlinker = carstate.rightBlinker
    self.prev_road_edge_stat = road_edge_stat

