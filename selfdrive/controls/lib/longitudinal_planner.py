#!/usr/bin/env python3
import math
import numpy as np
from common.numpy_fast import clip, interp

import cereal.messaging as messaging
from common.conversions import Conversions as CV
from common.filter_simple import FirstOrderFilter
from common.realtime import DT_MDL
from selfdrive.modeld.constants import T_IDXS
from selfdrive.controls.lib.longcontrol import LongCtrlState
from selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc, MIN_ACCEL, MAX_ACCEL, N
from selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from selfdrive.controls.lib.drive_helpers import V_CRUISE_MAX, CONTROL_N, get_speed_error
from selfdrive.swaglog import cloudlog
from common.params import Params
from selfdrive.controls.lib.turn_accel import get_future_curvature, limit_accel_in_turns as carrot_limit_accel_in_turns
from selfdrive.controls.lib.cutin_predecel import apply_cutin_predecel_accel_limit, get_cutin_predecel_accel_limit
from selfdrive.controls.lib.longitudinal_stopping_lead import StoppingLeadFilter
from selfdrive.controls.lib.dynamic_endtoend_controller import DynamicEndtoEndController
from selfdrive.carrot.tools.drivelog import diag_write

LON_MPC_STEP = 0.2  # first step is 0.2s
CARROT_TURN_A_LAT_MAX = 3.0  # carrot-wip planner value; limited further by its 0.70 safety ratio
A_CRUISE_MIN = -1.2
#A_CRUISE_MAX_VALS = [1.6, 1.2, 0.8, 0.6]
#A_CRUISE_MAX_VALS = [2.0, 1.2, 0.8, 0.6]
A_CRUISE_MAX_VALS = [2.0, 1.4, 0.5, 0.2, 0.15]
A_CRUISE_MAX_BP = [0., 40 * CV.KPH_TO_MS, 60 * CV.KPH_TO_MS, 80 * CV.KPH_TO_MS, 110 * CV.KPH_TO_MS, 140 * CV.KPH_TO_MS]

# optech: Soul EV SK3 resume hold (2026-12-07 tester drive, 18:16-18:23). Openpilot long stayed on while the car's ESC
# stopped taking the accel request for 1-6 s (TCS13 ACC_REQ 0 = carState.cruiseState.enabled, no brake pedal; the
# car slowed by regen, e.g. 81 -> 61 km/h): the plan's speed ran on ahead, the PID wound up to 2.5, and when the ESC
# took the request again the car shot past the set speed (+5..+11 km/h) and closed in on the lead. So, at 20 km/h or
# more: while the car does not take the request the plan stays at the car's speed, and for a few seconds after it
# takes it again (also after a brake resume, RES / + button, gas resume) the plan starts at most 1 km/h above it.
RESUME_HOLD_CAR = "KIA SOUL EV (SK3)"  # selfdrive/car/hyundai/values.py CAR.KIA_SOUL_EV_SK3
RESUME_HOLD_TIME = 4.0  # s
RESUME_HOLD_MARGIN = 1.0 * CV.KPH_TO_MS
RESUME_HOLD_MIN_V = 20.0 * CV.KPH_TO_MS  # slower (stop-and-go launches) unchanged

# Lookup table for turns
#_A_TOTAL_MAX_V = [1.7, 3.2]
_A_TOTAL_MAX_V = [2.5, 3.2]
_A_TOTAL_MAX_BP = [20., 40.]


def get_max_accel(v_ego):
  return interp(v_ego, A_CRUISE_MAX_BP, A_CRUISE_MAX_VALS)


def limit_accel_in_turns(v_ego, angle_steers, a_target, CP):
  """
  This function returns a limited long acceleration allowed, depending on the existing lateral acceleration
  this should avoid accelerating when losing the target in turns
  """

  # FIXME: This function to calculate lateral accel is incorrect and should use the VehicleModel
  # The lookup table for turns should also be updated if we do this
  a_total_max = interp(v_ego, _A_TOTAL_MAX_BP, _A_TOTAL_MAX_V)
  a_y = v_ego ** 2 * angle_steers * CV.DEG_TO_RAD / (CP.steerRatio * CP.wheelbase)
  a_x_allowed = math.sqrt(max(a_total_max ** 2 - a_y ** 2, 0.))

  return [a_target[0], min(a_target[1], a_x_allowed)]


class LongitudinalPlanner:
  def __init__(self, CP, init_v=0.0, init_a=0.0):
    self.CP = CP
    self.mpc = LongitudinalMpc()
    self.fcw = False

    self.a_desired = init_a
    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, DT_MDL)
    self.v_model_error = 0.0
    self.e2e_pull_logged = False  # optech 'E2E 정지선 앞 여유': one diag line per stop
    self.e2e_pull_max = 0.
    self.e2e_pull_idle = 0

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)
    self.solverExecutionTime = 0.0
    self.params = Params()
    self.param_read_counter = 0
    self.read_param()

    self.vCluRatio = 1.0

    self.myEcoModeFactor = 1.0
    self.params_count = 0
    self.cruiseMaxVals1 = float(int(Params().get("CruiseMaxVals1", encoding="utf8"))) / 100.
    self.cruiseMaxVals2 = float(int(Params().get("CruiseMaxVals2", encoding="utf8"))) / 100.
    self.cruiseMaxVals3 = float(int(Params().get("CruiseMaxVals3", encoding="utf8"))) / 100.
    self.cruiseMaxVals4 = float(int(Params().get("CruiseMaxVals4", encoding="utf8"))) / 100.
    self.cruiseMaxVals5 = float(int(Params().get("CruiseMaxVals5", encoding="utf8"))) / 100.
    self.cruiseMaxVals6 = float(int(Params().get("CruiseMaxVals6", encoding="utf8"))) / 100.
    self.autoTurnControl = int(Params().get("AutoTurnControl", encoding="utf8"))

    self.mpc.openpilotLongitudinalControl = CP.openpilotLongitudinalControl
    self.stopping_lead_filter = StoppingLeadFilter()
    # optech '자동 E2E / ACC 전환' (OptechAutoE2E, spst dp_long_de2e): openpilot long only
    self.dynamic_endtoend_controller = DynamicEndtoEndController()
    self.auto_e2e_prev = None
    self.auto_e2e_log_frame = -1000
    # optech Soul EV SK3 resume hold (RESUME_HOLD_CAR)
    self.resume_hold_car = CP.carFingerprint == RESUME_HOLD_CAR and CP.openpilotLongitudinalControl
    self.resume_hold_frames = 0
    self.resume_hold_max_lead = 0.
    self.resume_hold_prev_following = False
    self.resume_hold_prev_active = False
    self.resume_hold_why = ""
    self.car_off_frames = 0
    self.car_off_v0 = 0.
    if self.resume_hold_car:
      diag_write(f"resume hold on ({RESUME_HOLD_CAR}): at >= {RESUME_HOLD_MIN_V * CV.MS_TO_KPH:.0f} km/h the plan stays at "
                 f"the car's speed while the car's ACC does not take the request, and for {RESUME_HOLD_TIME:.0f} s after it "
                 f"(or a resume) starts <= {RESUME_HOLD_MARGIN * CV.MS_TO_KPH:.0f} km/h above the car")

  def update_resume_hold(self, sm, v_ego):
    """optech Soul EV SK3 (RESUME_HOLD_CAR): 'stay' = keep the plan at the car's speed, 'hold' = at most
    RESUME_HOLD_MARGIN above it, None = unchanged"""
    if not self.resume_hold_car:
      return None
    ctl = sm['controlsState']
    active = ctl.enabled and ctl.longActiveUser > 0
    car_takes = sm['carState'].cruiseState.enabled  # TCS13 ACC_REQ on op-long SCC0 cars
    following = active and car_takes
    fast = v_ego >= RESUME_HOLD_MIN_V

    car_off = active and not car_takes and fast
    if car_off:
      if self.car_off_frames == 0:
        self.car_off_v0 = v_ego
      self.car_off_frames += 1
    elif self.car_off_frames > 0:
      if self.car_off_frames * DT_MDL >= 0.5:
        diag_write(f"resume hold: the car's ACC did not take the request for {self.car_off_frames * DT_MDL:.1f} s with "
                   f"speed control on ({self.car_off_v0 * CV.MS_TO_KPH:.0f} -> {v_ego * CV.MS_TO_KPH:.0f} km/h), "
                   f"the plan stayed at the car's speed")
      self.car_off_frames = 0

    if following and not self.resume_hold_prev_following and fast:
      self.resume_hold_frames = int(RESUME_HOLD_TIME / DT_MDL)
      self.resume_hold_max_lead = 0.
      # speed control was already on (the car did not take it) -> the car's ACC came back; else a resume / RES
      self.resume_hold_why = "the car's ACC came back" if self.resume_hold_prev_active else "speed control came back on"
    elif not following:
      self.resume_hold_frames = 0
    self.resume_hold_prev_following = following
    self.resume_hold_prev_active = active

    if car_off:
      return 'stay'
    if self.resume_hold_frames <= 0:
      return None
    self.resume_hold_frames -= 1
    if self.resume_hold_frames == 0 and self.resume_hold_max_lead > 0.05:
      diag_write(f"resume hold: after {self.resume_hold_why} the plan wanted up to "
                 f"{self.resume_hold_max_lead * CV.MS_TO_KPH:.1f} km/h above the car, held to "
                 f"{RESUME_HOLD_MARGIN * CV.MS_TO_KPH:.0f} (now {v_ego * CV.MS_TO_KPH:.0f} km/h)")
    return 'hold'

  def read_param(self):
    #try:
    #  self.personality = int(self.params.get('LongitudinalPersonality'))
    #except (ValueError, TypeError):
    #  self.personality = log.LongitudinalPersonality.standard

    self.myEcoModeFactor = float(int(Params().get("MyEcoModeFactor", encoding="utf8"))) / 100.
    self.cruiseMaxVals1 = float(int(Params().get("CruiseMaxVals1", encoding="utf8"))) / 100.
    self.cruiseMaxVals2 = float(int(Params().get("CruiseMaxVals2", encoding="utf8"))) / 100.
    self.cruiseMaxVals3 = float(int(Params().get("CruiseMaxVals3", encoding="utf8"))) / 100.
    self.cruiseMaxVals4 = float(int(Params().get("CruiseMaxVals4", encoding="utf8"))) / 100.
    self.cruiseMaxVals5 = float(int(Params().get("CruiseMaxVals5", encoding="utf8"))) / 100.
    self.cruiseMaxVals6 = float(int(Params().get("CruiseMaxVals6", encoding="utf8"))) / 100.
    self.autoTurnControl = int(Params().get("AutoTurnControl", encoding="utf8"))
    self.carrotTurnAccel = self.read_int_param("CarrotTurnAccel", 0)
    self.carrotCutInPredecel = self.read_int_param("CarrotCutInPredecel", 0)
    self.carrotCutOutRelief = self.read_int_param("CarrotCutOutRelief", 0)
    self.carrotStoppingLead = self.read_int_param("CarrotStoppingLead", 0)
    self.optechAutoE2E = self.read_int_param("OptechAutoE2E", 0) == 1

  def update_auto_e2e(self, sm):
    """optech '자동 E2E / ACC 전환' (spst / dragonpilot dynamic e2e): with openpilot long, choose 'acc' (follow the
    radar lead) or 'blended' (the driving model's stop / slow-down, e.g. a red light with no car ahead) every plan.
    The MPC uses it before 실험 모드 (long_mpc.update); set here first so this plan's accel limits match it."""
    if not (self.optechAutoE2E and self.CP.openpilotLongitudinalControl):
      self.dynamic_endtoend_controller.set_enabled(False)
      self.mpc.autoE2EMode = None
      self.auto_e2e_prev = None
      return
    dec = self.dynamic_endtoend_controller
    dec.set_enabled(True)
    dec.set_mpc_fcw_crash_cnt(self.mpc.crash_cnt)
    mode = dec.get_mpc_mode(self.CP.radarUnavailable, sm['carState'], sm['radarState'].leadOne, sm['modelV2'],
                            sm['controlsState'])
    self.mpc.autoE2EMode = mode
    self.mpc.mode = mode
    if mode != self.auto_e2e_prev:
      # diag.txt: why it switched (at most every 2 s; the 'blended' hold keeps it from flapping faster anyway)
      if self.auto_e2e_prev is not None and self.param_read_counter - self.auto_e2e_log_frame >= 40:
        self.auto_e2e_log_frame = self.param_read_counter
        diag_write(f"auto e2e: {self.auto_e2e_prev} -> {mode} (lead {int(dec._has_lead_filtered)} slow_down "
                   f"{int(dec._has_slow_down)} standstill {int(dec._has_standstill)} blinker {int(dec._has_blinkers)} "
                   f"slowness {int(dec._has_slowness)} fcw {int(dec._has_mpc_fcw)} ttc {int(dec._has_dangerous_ttc)}, "
                   f"{dec._v_ego_kph:.0f} km/h)")
      self.auto_e2e_prev = mode

  @staticmethod
  def service_ok(sm, name):
    valid, alive = getattr(sm, 'valid', None), getattr(sm, 'alive', None)
    return valid is None or alive is None or (valid.get(name, True) and alive.get(name, True))

  @staticmethod
  def read_int_param(key, default):
    # A key missing from an older params build or an empty value must fall back, not crash plannerd.
    try:
      return int(Params().get(key, encoding="utf8") or default)
    except Exception:
      return default

  def get_max_accel(self, v_ego):
    cruiseMaxVals = [self.cruiseMaxVals1, self.cruiseMaxVals2, self.cruiseMaxVals3, self.cruiseMaxVals4, self.cruiseMaxVals5, self.cruiseMaxVals6]
    return interp(v_ego, A_CRUISE_MAX_BP, cruiseMaxVals)
  @staticmethod
  def parse_model(model_msg, model_error, v_ego, autoTurnControl):
    if (len(model_msg.position.x) == 33 and
       len(model_msg.velocity.x) == 33 and
       len(model_msg.acceleration.x) == 33):
      x = np.interp(T_IDXS_MPC, T_IDXS, model_msg.position.x) - model_error * T_IDXS_MPC
      v = np.interp(T_IDXS_MPC, T_IDXS, model_msg.velocity.x) - model_error
      a = np.interp(T_IDXS_MPC, T_IDXS, model_msg.acceleration.x)
      j = np.zeros(len(T_IDXS_MPC))
      y = np.interp(T_IDXS_MPC, T_IDXS, model_msg.position.y)
    else:
      x = np.zeros(len(T_IDXS_MPC))
      v = np.zeros(len(T_IDXS_MPC))
      a = np.zeros(len(T_IDXS_MPC))
      j = np.zeros(len(T_IDXS_MPC))
      y = np.zeros(len(T_IDXS_MPC))
      
    if False: #autoTurnControl == 2: # 속도를 줄이자~
      max_lat_accel = interp(v_ego, [5, 10, 20], [1.5, 2.0, 3.0])
      curvatures = np.interp(T_IDXS_MPC, T_IDXS, model_msg.orientationRate.z) / np.clip(v, 0.3, 100.0)
      max_v = np.sqrt(max_lat_accel / (np.abs(curvatures) + 1e-3)) - 2.0
      v = np.minimum(max_v, v)
    
    return x, v, a, j, y

  def update(self, sm):
    if self.param_read_counter % 50 == 0:
      self.read_param()
    self.param_read_counter += 1
    #self.mpc.mode = 'blended' if sm['controlsState'].experimentalMode else 'acc'
    self.mpc.experimentalMode = sm['controlsState'].experimentalMode
    self.update_auto_e2e(sm)

    v_ego = sm['carState'].vEgo
    v_cruise_kph = sm['controlsState'].vCruise
    v_cruise_kph = min(v_cruise_kph, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS

    # neokii
    vCluRatio = sm['carState'].vCluRatio
    if vCluRatio > 0.5:
      self.vCluRatio = vCluRatio
      v_cruise *= vCluRatio
      #v_cruise = int(v_cruise * CV.MS_TO_KPH + 0.25) * CV.KPH_TO_MS
    mySafeModeFactor = sm['controlsState'].mySafeModeFactor
    myDrivingMode = sm['controlsState'].myDrivingMode

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off
    force_slow_decel = sm['controlsState'].forceDecel

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['controlsState'].enabled

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    if self.mpc.mode == 'acc':
      #accel_limits = [A_CRUISE_MIN, get_max_accel(v_ego)]      
      if myDrivingMode in [1]: # 연비
        myMaxAccel = clip(self.get_max_accel(v_ego)*self.myEcoModeFactor, 0, MAX_ACCEL)
      elif myDrivingMode in [2]: # 안전
        myMaxAccel = clip(self.get_max_accel(v_ego)*self.myEcoModeFactor*mySafeModeFactor, 0, MAX_ACCEL)
      elif myDrivingMode in [3,4]: # 일반, 고속
        myMaxAccel = clip(self.get_max_accel(v_ego), 0, MAX_ACCEL)
      else:
        myMaxAccel = self.get_max_accel(v_ego)
      accel_limits = [A_CRUISE_MIN, myMaxAccel]
      if self.carrotTurnAccel == 1:
        # carrot: cap acceleration using model path curvature up to 3 s / reachable distance ahead
        curvature_future = get_future_curvature(sm['modelV2'], sm['controlsState'].curvature)
        accel_limits_turns = carrot_limit_accel_in_turns(v_ego, curvature_future, accel_limits, CARROT_TURN_A_LAT_MAX,
                                                         model_msg=sm['modelV2'], v_cruise=v_cruise,
                                                         current_curvature=sm['controlsState'].curvature)
      else:
        accel_limits_turns = limit_accel_in_turns(v_ego, sm['carState'].steeringAngleDeg, accel_limits, self.CP)
    else:
      accel_limits = [MIN_ACCEL, MAX_ACCEL]
      accel_limits_turns = [MIN_ACCEL, MAX_ACCEL]

    if reset_state:
      self.v_desired_filter.x = v_ego
      # Clip aEgo to cruise limits to prevent large accelerations when becoming active
      self.a_desired = clip(sm['carState'].aEgo, accel_limits[0], accel_limits[1])
      self.mpc.prev_a = np.full(N+1, self.a_desired) ## mpc에서는 prev_a를 참고하여 constraint작동함.... pid off -> on시에는 현재 constraint가 작동하지 않아서 집어넣어봄...
      accel_limits_turns[0] = accel_limits_turns[0] = 0.0

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))
    hold = self.update_resume_hold(sm, v_ego)
    if hold == 'stay':
      self.v_desired_filter.x = v_ego
    elif hold == 'hold':
      lead = self.v_desired_filter.x - v_ego
      self.resume_hold_max_lead = max(self.resume_hold_max_lead, lead)
      if lead > RESUME_HOLD_MARGIN:
        self.v_desired_filter.x = v_ego + RESUME_HOLD_MARGIN
    # Compute model v_ego error
    self.v_model_error = get_speed_error(sm['modelV2'], v_ego)

    if force_slow_decel:
      v_cruise = 0.0
    # clip limits, cannot init MPC outside of bounds
    accel_limits_turns[0] = min(accel_limits_turns[0], self.a_desired + 0.05)
    if self.carrotCutInPredecel == 1:
      # carrot: a confirmed cut-in risk (radarState.leadCutInRisk, published with CarrotRadar=1) caps
      # acceleration at -0.25..-0.65 m/s^2 by time-to-collision, lowered at most 0.15 per plan step.
      # Without a risk this is the same a_desired - 0.05 floor as below.
      cutin_limit = (get_cutin_predecel_accel_limit(sm['radarState'])
                     if not reset_state and not sm['carState'].gasPressed else None)
      accel_limits_turns[1] = apply_cutin_predecel_accel_limit(accel_limits_turns[1], self.a_desired, cutin_limit)
    else:
      accel_limits_turns[1] = max(accel_limits_turns[1], self.a_desired - 0.05)

    #self.mpc.set_weights(prev_accel_constraint)
    self.mpc.set_accel_limits(accel_limits_turns[0], accel_limits_turns[1])
    self.mpc.set_cur_state(self.v_desired_filter.x, self.a_desired)
    x, v, a, j, y = self.parse_model(sm['modelV2'], self.v_model_error, v_ego, self.autoTurnControl)

    radar_state = sm['radarState']
    if self.carrotStoppingLead == 1:
      # carrot: while stopped behind a stopped radar lead (carrot radard track ids), hand the MPC zero lead
      # speed/accel until the range has really opened (0.15 m for 0.1 s); raw radarState is unchanged.
      radar_state = self.stopping_lead_filter.update(
        radar_state,
        stopping=(self.CP.openpilotLongitudinalControl
                  and sm['controlsState'].longControlState == LongCtrlState.stopping
                  and not sm['controlsState'].experimentalMode and self.mpc.mode == 'acc'
                  and not sm['carState'].gasPressed),
        v_ego=v_ego,
        mono_time_ns=int(getattr(sm, 'logMonoTime', {}).get('radarState', 0)),
        valid=self.service_ok(sm, 'radarState') and self.service_ok(sm, 'carState'),
      )
    self.mpc.cutout_relief_enabled = (self.carrotCutOutRelief == 1 and not reset_state
                                      and not sm['carState'].gasPressed and not force_slow_decel)

    self.mpc.update(sm['carState'], radar_state, sm['modelV2'], sm['controlsState'], v_cruise, x, v, a, j, y, prev_accel_constraint, reset_state)
    # optech 'E2E 정지선 앞 여유' (long_mpc.optech_e2e_stop_pull): one drivelog diag.txt line per stop with the
    # most the model's stop point was pulled on the way in (at the stop itself it can be 0 if the car rolled past it)
    pull_used = self.mpc.e2eStopPullUsed
    if sm['carState'].standstill:
      pull_max = max(self.e2e_pull_max, pull_used)
      if not self.e2e_pull_logged and pull_max > 0.:
        diag_write(f"e2e stop pull: stopped, the model's stop point was pulled up to {pull_max:.1f} m on the way in "
                   f"(setting {self.mpc.e2eStopPull:.1f} m)")
        self.e2e_pull_logged = True
      self.e2e_pull_max = 0.
    else:
      self.e2e_pull_logged = False
      if pull_used > 0.:
        self.e2e_pull_max = max(self.e2e_pull_max, pull_used)
        self.e2e_pull_idle = 0
      else:
        self.e2e_pull_idle += 1
        if self.e2e_pull_idle > 100:  # 5 s without a pull (e.g. green before the stop): forget it
          self.e2e_pull_max = 0.

    self.v_desired_trajectory_full = np.interp(T_IDXS, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory_full = np.interp(T_IDXS, T_IDXS_MPC, self.mpc.a_solution)
    self.v_desired_trajectory = self.v_desired_trajectory_full[:CONTROL_N]
    self.a_desired_trajectory = self.a_desired_trajectory_full[:CONTROL_N]
    self.j_desired_trajectory = np.interp(T_IDXS[:CONTROL_N], T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill and not reset_state
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Interpolate 0.05 seconds and save as starting point for next iteration
    a_prev = self.a_desired
    self.a_desired = float(interp(DT_MDL, T_IDXS[:CONTROL_N], self.a_desired_trajectory))
    self.v_desired_filter.x = self.v_desired_filter.x + DT_MDL * (self.a_desired + a_prev) / 2.0

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks(service_list=['carState', 'controlsState'])

    longitudinalPlan = plan_send.longitudinalPlan
    #C2#longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    #C2#longitudinalPlan.processingDelay = (plan_send.logMonoTime / 1e9) - sm.logMonoTime['modelV2']

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.status
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    #C2#longitudinalPlan.solverExecutionTime = self.mpc.solve_time

    longitudinalPlan.debugLongText1 = self.mpc.debugLongText1
    #self.mpc.debugLongText2 = "Vout={:3.2f},{:3.2f},{:3.2f},{:3.2f},{:3.2f}".format(longitudinalPlan.speeds[0]*3.6,longitudinalPlan.speeds[1]*3.6,longitudinalPlan.speeds[2]*3.6,longitudinalPlan.speeds[3]*3.6,longitudinalPlan.speeds[-1]*3.6)
    #self.mpc.debugLongText2 = "VisionTurn:State={},Speed={:.1f}".format(self.vision_turn_controller.state, self.vision_turn_controller.v_turn*3.6)
    longitudinalPlan.debugLongText2 = self.mpc.debugLongText2
    longitudinalPlan.trafficState = self.mpc.trafficState
    longitudinalPlan.xState = self.mpc.xState
    if self.mpc.trafficError:
      longitudinalPlan.trafficState = self.mpc.trafficState + 1000
    longitudinalPlan.xStop = float(self.mpc.stopDist) #float(self.mpc.xStop)
    longitudinalPlan.tFollow = float(self.mpc.t_follow)
    longitudinalPlan.cruiseGap = float(self.mpc.applyCruiseGap)
    longitudinalPlan.xObstacle = float(self.mpc.x_obstacle_min[0])
    longitudinalPlan.mpcEvent = self.mpc.mpcEvent
    longitudinalPlan.mpcMode = 1 if self.mpc.mode == 'blended' else 0

    if self.CP.openpilotLongitudinalControl:
      longitudinalPlan.xCruiseTarget = float(self.mpc.v_cruise / self.vCluRatio)
    else:
      longitudinalPlan.xCruiseTarget = float(longitudinalPlan.speeds[-1] / self.vCluRatio)

    pm.send('longitudinalPlan', plan_send)
