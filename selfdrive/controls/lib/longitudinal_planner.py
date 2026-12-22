#!/usr/bin/env python3
import math
import numpy as np
from openpilot.common.numpy_fast import clip, interp
from openpilot.common.params import Params
from cereal import log

import cereal.messaging as messaging
from openpilot.common.conversions import Conversions as CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.hybrid_modeld.constants import ModelConstants
from openpilot.selfdrive.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalMpc
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import STOP_DISTANCE
from openpilot.selfdrive.controls.lib.drive_helpers import V_CRUISE_MAX, CONTROL_N, get_speed_error
from openpilot.system.swaglog import cloudlog

from openpilot.selfdrive.controls.lib.vision_turn_controller import VisionTurnController
from openpilot.selfdrive.controls.lib.optech_accel_boost import OptechAccelBoost, parse_profile, PROFILE_STOCK
from openpilot.selfdrive.controls.lib.dynamic_endtoend_controller import DynamicEndtoEndController
from openpilot.selfdrive.controls.lib.optech_e2e_stop import optech_e2e_stop_pull
from openpilot.selfdrive.controls.lib.optech_follow import FollowExtra
from openpilot.selfdrive.optech.drivelog import diag_write

LON_MPC_STEP = 0.2  # first step is 0.2s
A_CRUISE_MIN = -1.2
A_CRUISE_MAX_VALS = [1.6, 1.2, 0.8, 0.6]
A_CRUISE_MAX_BP = [0., 10.0, 25., 40.]

# Lookup table for turns
_A_TOTAL_MAX_V = [1.7, 3.2]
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
  def __init__(self, CP, init_v=0.0, init_a=0.0, dt=DT_MDL):
    # mapd
    self.cruise_source = 'cruise'
    self.vision_turn_controller = VisionTurnController(CP)
    # optech 2026-12-17: 속도 탭 '가속 성향' (dp_long_accel_profile) on the new model, replaces dp's AccelController here
    self.optech_accel = OptechAccelBoost(dt)
    self.optech_accel_profile = PROFILE_STOCK
    self.dynamic_endtoend_controller = DynamicEndtoEndController()

    self.CP = CP
    self.mpc = LongitudinalMpc()
    self.fcw = False
    self.dt = dt

    self.a_desired = init_a
    self.v_desired_filter = FirstOrderFilter(init_v, 2.0, self.dt)
    self.v_model_error = 0.0

    self.v_desired_trajectory = np.zeros(CONTROL_N)
    self.a_desired_trajectory = np.zeros(CONTROL_N)
    self.j_desired_trajectory = np.zeros(CONTROL_N)
    self.solverExecutionTime = 0.0
    # optech 2026-12-21 속도 탭 'E2E 정지선 앞 여유' (OptechE2EStopPull, from optech-hkg, optech_e2e_stop.py)
    self.e2e_stop_pull = 0.  # m
    self.e2e_stop_pull_used = 0.  # m pulled in this plan
    self.e2e_pull_logged = False  # one diag line per stop
    self.e2e_pull_max = 0.
    self.e2e_pull_idle = 0
    self.follow_extra = FollowExtra()  # 속도 탭 '앞차와의 거리 더하기' (optech_follow.py)
    self.params = Params()
    self.param_read_counter = 0
    self.read_param()
    self.personality = log.LongitudinalPersonality.standard
    self.dp_long_use_df_tune = False
    self.optech_cam_decel = False
    self.dp_long_use_df_tune_active = False
    self.dp_long_use_krkeegen_tune = False
    self.dp_long_use_krkeegen_tune_active = False

  def read_param(self):
    try:
      self.personality = int(self.params.get('LongitudinalPersonality'))
    except (ValueError, TypeError):
      self.personality = log.LongitudinalPersonality.standard

    self.dp_long_use_df_tune = self.params.get_bool('dp_long_use_df_tune')
    self.dp_long_use_krkeegen_tune = self.params.get_bool('dp_long_use_krkeegen_tune')
    self.optech_cam_decel = self.params.get_bool('OptechSpeedCamDecel')
    # optech 속도 > 앞차 뒤 정지 거리 (cm, 200-1000; 600 = openpilot's own 6 m)
    try:
      stop_cm = int(self.params.get('StopDistance') or 600)
    except ValueError:
      stop_cm = 600
    self.mpc.stop_distance_offset = min(max(stop_cm, 200), 1000) / 100. - STOP_DISTANCE
    # optech 속도 > E2E 정지선 앞 여유 (cm, 0-500; 0 = as before)
    try:
      pull_cm = int(self.params.get('OptechE2EStopPull') or 0)
    except Exception:  # noqa: BLE001  bad text, or a params build that does not know the key yet: never stop plannerd
      pull_cm = 0
    self.e2e_stop_pull = min(max(pull_cm, 0), 500) / 100.
    self.follow_extra.read(self.params)

  @staticmethod
  def parse_model(model_msg, model_error, v_ego, taco=False):
    if (len(model_msg.position.x) == 33 and
      len(model_msg.velocity.x) == 33 and
      len(model_msg.acceleration.x) == 33):
      x = np.interp(T_IDXS_MPC, ModelConstants.T_IDXS, model_msg.position.x) - model_error * T_IDXS_MPC
      v = np.interp(T_IDXS_MPC, ModelConstants.T_IDXS, model_msg.velocity.x) - model_error
      a = np.interp(T_IDXS_MPC, ModelConstants.T_IDXS, model_msg.acceleration.x)
      j = np.zeros(len(T_IDXS_MPC))
    else:
      x = np.zeros(len(T_IDXS_MPC))
      v = np.zeros(len(T_IDXS_MPC))
      a = np.zeros(len(T_IDXS_MPC))
      j = np.zeros(len(T_IDXS_MPC))

    # rick - taco tune
    if taco:
      max_lat_accel = interp(v_ego, [5, 10, 20], [1.5, 2.0, 3.0])
      curvatures = np.interp(T_IDXS_MPC, ModelConstants.T_IDXS, model_msg.orientationRate.z) / np.clip(v, 0.3, 100.0)
      max_v = np.sqrt(max_lat_accel / (np.abs(curvatures) + 1e-3)) - 2.0
      v = np.minimum(max_v, v)
    return x, v, a, j

  def update(self, sm):
    if self.param_read_counter % 50 == 0:
      self.read_param()

    if self.param_read_counter % 100 == 0:
      self.optech_accel_profile = parse_profile(self.params.get("dp_long_accel_profile", encoding='utf-8'))
      self.vision_turn_controller.set_enabled(self.params.get_bool("dp_mapd_vision_turn_control"))
      self.dynamic_endtoend_controller.set_enabled(self.params.get_bool("dp_long_de2e"))

    self.param_read_counter += 1
    if self.dynamic_endtoend_controller.is_enabled():
      self.dynamic_endtoend_controller.set_mpc_fcw_crash_cnt(self.mpc.crash_cnt)
      self.mpc.mode = self.dynamic_endtoend_controller.get_mpc_mode(self.CP.radarUnavailable, sm['carState'], sm['radarState'].leadOne, sm['modelV2'], sm['controlsState'])
    else:
      self.mpc.mode = 'blended' if sm['controlsState'].experimentalMode else 'acc'

    v_ego = sm['carState'].vEgo
    v_cruise_kph = min(sm['controlsState'].vCruise, V_CRUISE_MAX)
    v_cruise = v_cruise_kph * CV.KPH_TO_MS

    long_control_off = sm['controlsState'].longControlState == LongCtrlState.off
    force_slow_decel = sm['controlsState'].forceDecel

    # Reset current state when not engaged, or user is controlling the speed
    reset_state = long_control_off if self.CP.openpilotLongitudinalControl else not sm['controlsState'].enabled

    # No change cost when user is controlling the speed, or when standstill
    prev_accel_constraint = not (reset_state or sm['carState'].standstill)

    if self.mpc.mode == 'acc':
      accel_limits = [A_CRUISE_MIN, get_max_accel(v_ego)]
      accel_limits_turns = limit_accel_in_turns(v_ego, sm['carState'].steeringAngleDeg, accel_limits, self.CP)
    else:
      accel_limits = [ACCEL_MIN, ACCEL_MAX]
      accel_limits_turns = [ACCEL_MIN, ACCEL_MAX]

    # optech 2026-12-17: 속도 탭 '가속 성향' (optech_accel_boost.py). dp's override here replaced the limits AFTER the turn
    # limits were taken, so it only clipped a_desired at engage and ECO / NOR / SPT did nothing while driving. Now ECO = the
    # limit x 0.8, NOR / SPT = comma openpilot 1.0's standard / aggressive boost on a clear road (acc mode only). OP (the
    # default) leaves both limits exactly as before. Only the upper (accel) limit changes, braking never does.
    if self.optech_accel_profile == PROFILE_STOCK:
      self.optech_accel.reset()
    elif self.mpc.mode == 'acc':
      cs = sm['carState']
      in_turn = accel_limits_turns[1] < accel_limits[1] - 1e-3  # limit_accel_in_turns already cuts the limit
      blocked = (reset_state or cs.standstill or cs.gasPressed or cs.brakePressed or force_slow_decel or
                 self.fcw or self.mpc.crash_cnt > 0 or in_turn or self.cruise_source != 'cruise' or
                 not (sm.alive['modelV2'] and sm.valid['modelV2']))
      a_max = min(self.optech_accel.max_accel(self.optech_accel_profile, accel_limits[1], v_ego, sm['modelV2'], blocked),
                  ACCEL_MAX)
      accel_limits = [accel_limits[0], a_max]
      accel_limits_turns = limit_accel_in_turns(v_ego, sm['carState'].steeringAngleDeg, accel_limits, self.CP)
    else:
      self.optech_accel.reset()
      a_max = self.optech_accel.blended_max_accel(self.optech_accel_profile, accel_limits[1], get_max_accel(v_ego))
      accel_limits = [accel_limits[0], a_max]
      accel_limits_turns = [accel_limits_turns[0], min(accel_limits_turns[1], a_max)]

    if reset_state:
      self.v_desired_filter.x = v_ego
      # Clip aEgo to cruise limits to prevent large accelerations when becoming active
      self.a_desired = clip(sm['carState'].aEgo, accel_limits[0], accel_limits[1])

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))
    # Compute model v_ego error
    self.v_model_error = get_speed_error(sm['modelV2'], v_ego)

    # Get acceleration and active solutions for custom long mpc.
    self.cruise_source, a_min_sol, v_cruise_sol = self.cruise_solutions(not reset_state, self.v_desired_filter.x,
                                                                        self.a_desired, v_cruise, sm)
    if force_slow_decel:
      v_cruise_sol = 0.0
    # clip limits, cannot init MPC outside of bounds
    accel_limits_turns[0] = min(accel_limits_turns[0], self.a_desired + 0.05, a_min_sol)
    accel_limits_turns[1] = max(accel_limits_turns[1], self.a_desired - 0.05)

    self.mpc.set_weights(prev_accel_constraint, personality=self.personality)
    self.mpc.set_accel_limits(accel_limits_turns[0], accel_limits_turns[1])
    self.mpc.set_cur_state(self.v_desired_filter.x, self.a_desired)
    x, v, a, j = self.parse_model(sm['modelV2'], self.v_model_error, v_ego, taco=True)
    self.dp_long_use_krkeegen_tune_active = self.dp_long_use_krkeegen_tune and v_ego <= 7.5
    self.dp_long_use_df_tune_active = self.dp_long_use_df_tune and sm['radarState'].leadOne.status
    # optech 'E2E 정지선 앞 여유' (optech_e2e_stop.py): only in E2E (blended: 실험 모드, or E2E 모드 when it picks E2E) and
    # only for a model stop without any lead (red light / stop line); same model plan and MPC start speed as optech-hkg
    self.e2e_stop_pull_used = 0.
    if self.mpc.mode == 'blended' and self.e2e_stop_pull > 0. and not sm['radarState'].leadOne.status:
      x, v, a, self.e2e_stop_pull_used = optech_e2e_stop_pull(x, v, a, self.e2e_stop_pull, self.mpc.x0[1])
    self.mpc.follow_extra = self.follow_extra.step()
    self.mpc.update(sm['radarState'], v_cruise_sol, x, v, a, j, personality=self.personality, use_df_tune=self.dp_long_use_df_tune_active, use_krkeegen_tune=self.dp_long_use_krkeegen_tune_active)
    self.log_e2e_stop_pull(sm['carState'].standstill)

    self.v_desired_trajectory_full = np.interp(ModelConstants.T_IDXS, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory_full = np.interp(ModelConstants.T_IDXS, T_IDXS_MPC, self.mpc.a_solution)
    self.v_desired_trajectory = self.v_desired_trajectory_full[:CONTROL_N]
    self.a_desired_trajectory = self.a_desired_trajectory_full[:CONTROL_N]
    self.j_desired_trajectory = np.interp(ModelConstants.T_IDXS[:CONTROL_N], T_IDXS_MPC[:-1], self.mpc.j_solution)

    # TODO counter is only needed because radar is glitchy, remove once radar is gone
    self.fcw = self.mpc.crash_cnt > 2 and not sm['carState'].standstill
    if self.fcw:
      cloudlog.info("FCW triggered")

    # Interpolate 0.05 seconds and save as starting point for next iteration
    a_prev = self.a_desired
    self.a_desired = float(interp(self.dt, ModelConstants.T_IDXS[:CONTROL_N], self.a_desired_trajectory))
    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.a_desired + a_prev) / 2.0

  def publish(self, sm, pm):
    plan_send = messaging.new_message('longitudinalPlan')

    plan_send.valid = sm.all_checks(service_list=['carState', 'controlsState'])

    longitudinalPlan = plan_send.longitudinalPlan
    longitudinalPlan.modelMonoTime = sm.logMonoTime['modelV2']
    longitudinalPlan.processingDelay = (plan_send.logMonoTime / 1e9) - sm.logMonoTime['modelV2']

    longitudinalPlan.speeds = self.v_desired_trajectory.tolist()
    longitudinalPlan.accels = self.a_desired_trajectory.tolist()
    longitudinalPlan.jerks = self.j_desired_trajectory.tolist()

    longitudinalPlan.hasLead = sm['radarState'].leadOne.status
    longitudinalPlan.longitudinalPlanSource = self.mpc.source
    longitudinalPlan.fcw = self.fcw

    longitudinalPlan.solverExecutionTime = self.mpc.solve_time
    longitudinalPlan.personality = self.personality

    pm.send('longitudinalPlan', plan_send)

    # dp - extension
    plan_ext_send = messaging.new_message('longitudinalPlanExt')

    longitudinalPlanExt = plan_ext_send.longitudinalPlanExt

    longitudinalPlanExt.visionTurnControllerState = self.vision_turn_controller.state
    longitudinalPlanExt.visionTurnSpeed = float(self.vision_turn_controller.v_turn)

    longitudinalPlanExt.dpE2EIsBlended = self.mpc.mode == 'blended'

    longitudinalPlanExt.longitudinalPlanExtSource = self.mpc.source if self.mpc.source != 'cruise' else self.cruise_source
    pm.send('longitudinalPlanExt', plan_ext_send)

  # mapd
  def log_e2e_stop_pull(self, standstill):
    """optech 'E2E 정지선 앞 여유': one drivelog diag.txt line per stop with the most the model's stop point was pulled on
    the way in (at the stop itself it can be 0 if the car rolled past it); as optech-hkg's planner"""
    pull_used = self.e2e_stop_pull_used
    if standstill:
      pull_max = max(self.e2e_pull_max, pull_used)
      if not self.e2e_pull_logged and pull_max > 0.:
        diag_write(f"e2e stop pull: stopped, the model's stop point was pulled up to {pull_max:.1f} m on the way in "
                   f"(setting {self.e2e_stop_pull:.1f} m)")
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

  def cruise_solutions(self, enabled, v_ego, a_ego, v_cruise, sm):
    # Update controllers
    self.vision_turn_controller.update(enabled, v_ego, a_ego, v_cruise, sm)

    # Pick solution with lowest velocity target.
    a_solutions = {'cruise': float("inf")}
    v_solutions = {'cruise': v_cruise}

    if self.vision_turn_controller.is_active:
      a_solutions['turn'] = self.vision_turn_controller.a_target
      v_solutions['turn'] = self.vision_turn_controller.v_turn

    # optech - slow down for the speed camera ahead (selfdrive/optech/speedcamd.py)
    if self.optech_cam_decel and enabled and sm.alive['optechSpeedCam']:
      cam = sm['optechSpeedCam']
      if cam.active and cam.targetSpeed > 0:
        a_solutions['limit'] = float("inf")  # 'limit': plan source enum has no camera entry
        v_solutions['limit'] = cam.targetSpeed * CV.KPH_TO_MS

    source = min(v_solutions, key=v_solutions.get)

    return source, a_solutions[source], v_solutions[source]
