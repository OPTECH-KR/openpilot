#!/usr/bin/env python3
import os
import math
import time

from cereal import car, log
from openpilot.common.numpy_fast import clip
from openpilot.common.realtime import config_realtime_process, Priority, Ratekeeper, DT_CTRL
from openpilot.common.profiler import Profiler
from openpilot.common.params import Params, put_nonblocking, put_bool_nonblocking
import cereal.messaging as messaging
from cereal.visionipc import VisionIpcClient, VisionStreamType
from openpilot.common.conversions import Conversions as CV
from panda import ALTERNATIVE_EXPERIENCE
from openpilot.system.swaglog import cloudlog
from openpilot.system.version import is_release_branch, get_short_branch
from openpilot.selfdrive.boardd.boardd import can_list_to_can_capnp
from openpilot.selfdrive.car.car_helpers import get_car, get_startup_event, get_one_can
from openpilot.selfdrive.car.hyundai.values import optech_cruise_rule, HyundaiFlags, CANFD_CAR
from openpilot.selfdrive.car.gm.values import gm_cruise_rule, gm_bolt_pedal
from openpilot.selfdrive.car.hyundai import pedal as hkg_pedal
from openpilot.selfdrive.controls.lib.lateral_planner import CAMERA_OFFSET
from openpilot.selfdrive.controls.lib.drive_helpers import VCruiseHelper, get_lag_adjusted_curvature, V_CRUISE_MAX, \
                                                           V_CRUISE_MIN, V_CRUISE_UNSET
from openpilot.selfdrive.controls.lib.latcontrol import LatControl, MIN_LATERAL_CONTROL_SPEED
from openpilot.selfdrive.controls.lib.longcontrol import LongControl
from openpilot.selfdrive.controls.lib.latcontrol_pid import LatControlPID
from openpilot.selfdrive.controls.lib.latcontrol_indi import LatControlINDI
from openpilot.selfdrive.controls.lib.latcontrol_lqr import LatControlLQR
from openpilot.selfdrive.controls.lib.latcontrol_angle import LatControlAngle, STEER_ANGLE_SATURATION_THRESHOLD
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.selfdrive.controls.lib.events import Events, ET, EVENTS
from openpilot.selfdrive.controls.lib.alertmanager import AlertManager, set_offroad_alert
from openpilot.selfdrive.controls.lib.vehicle_model import VehicleModel
from openpilot.selfdrive.controls.lib.optech_signal import OptechSignal, GREEN, RED
from openpilot.selfdrive.controls.lib.optech_speed_up import OptechSpeedUp, NAVI_TIMEOUT
from openpilot.selfdrive.controls.lib.optech_brake_resume import OptechBrakeResume, resume_car
from openpilot.selfdrive.controls.lib.blinker_steer_pause import BlinkerSteerPause
from openpilot.selfdrive.controls.lib.optech_resume import StandstillResumeGate
from openpilot.selfdrive.controls.lib.optech_steer_engage import SteerEngage, MAIN_OFF_OK, SRC_LFA, SRC_MAIN
from openpilot.selfdrive.controls.lib.optech_speed_cam_haptic import SPEED_CAMERA_HAPTIC_FRAMES, speed_camera_haptic
from openpilot.system.hardware import HARDWARE, TICI

SOFT_DISABLE_TIME = 3  # seconds
LDW_MIN_SPEED = 31 * CV.MPH_TO_MS
LANE_DEPARTURE_THRESHOLD = 0.1

REPLAY = "REPLAY" in os.environ
SIMULATION = "SIMULATION" in os.environ
TESTING_CLOSET = "TESTING_CLOSET" in os.environ
NOSENSOR = "NOSENSOR" in os.environ
IGNORE_PROCESSES = {"loggerd", "encoderd", "statsd", "mapd", "gpxd"}
# optech: the drive record (주행 기록) and its download page only write / serve files: openpilot can be used without
# them (like optech-hkg)
IGNORE_PROCESSES |= {"drivelog", "logserver"}
# optech 2026-12-06 (user: hkg 방식, optech-hkg 6bad99cdb): GPS programs never stop openpilot. Only one of ubloxd / gpsd
# runs on EON / C2 (selfdrive/optech/optech_gps.py picks it); a GPS program that died (gpsd runs offroad too, so the
# manager would not start it again before a reboot) only means no GPS
IGNORE_PROCESSES |= {"ubloxd", "gpsd", "optech_gps"}

NO_IR_CTRL = Params().get_bool("dp_device_no_ir_ctrl")
# optech 토글 > 운전자 모니터링 '경도 사용' (OptechDmMode 1): no driver camera, but dpmonitoringd (steering / pedal /
# button interaction, dragonpilot) still sends driverMonitoringState, so it is used like the camera monitoring
DM_LITE = NO_IR_CTRL and Params().get("OptechDmMode", encoding="utf8") == "1"
if NO_IR_CTRL:
  IGNORE_PROCESSES |= {'driverCameraState'} if DM_LITE else {'driverCameraState', 'driverMonitoringState'}

ThermalStatus = log.DeviceState.ThermalStatus
State = log.ControlsState.OpenpilotState
PandaType = log.PandaState.PandaType
Desire = log.LateralPlan.Desire
LaneChangeState = log.LateralPlan.LaneChangeState
LaneChangeDirection = log.LateralPlan.LaneChangeDirection
EventName = car.CarEvent.EventName
ButtonType = car.CarState.ButtonEvent.Type
SafetyModel = car.CarParams.SafetyModel

IGNORED_SAFETY_MODES = (SafetyModel.silent, SafetyModel.noOutput)
CSID_MAP = {"1": EventName.roadCameraError, "2": EventName.wideRoadCameraError, "0": EventName.driverCameraError}
ACTUATOR_FIELDS = tuple(car.CarControl.Actuators.schema.fields.keys())
ACTIVE_STATES = (State.enabled, State.softDisabling, State.overriding)
ENABLED_STATES = (State.preEnabled, *ACTIVE_STATES)

DP_VAG_TIMEBOMB_BYPASS_WARNING = 34000
DP_VAG_TIMEBOMB_BYPASS_START = 345000
DP_VAG_TIMEBOMB_BYPASS_END = 348000

class Controls:
  def __init__(self, sm=None, pm=None, can_sock=None, CI=None):
    config_realtime_process(4 if TICI else 3, Priority.CTRL_HIGH)

    self.dp_gps_ok_once = False

    # Ensure the current branch is cached, otherwise the first iteration of controlsd lags
    self.branch = get_short_branch("")

    # Setup sockets
    self.pm = pm
    if self.pm is None:
      self.pm = messaging.PubMaster(['sendcan', 'controlsState', 'carState',
                                     'carControl', 'carEvents', 'carParams', 'controlsStateExt'])

    if NO_IR_CTRL:
      self.camera_packets = ["roadCameraState"]
    else:
      self.camera_packets = ["roadCameraState", "driverCameraState"]

    can_timeout = None if os.environ.get('NO_CAN_TIMEOUT', False) else 20
    self.can_sock = messaging.sub_sock('can', timeout=can_timeout)

    self.log_sock = messaging.sub_sock('androidLog')

    self.params = Params()
    # optech (optech-hkg): traffic light guess + green light alert, speed camera alert; optional messages on their
    # own SubMaster so a stopped speedcamd never counts as a comm issue
    self.optech_signal = OptechSignal()
    self.optech_sm = messaging.SubMaster(['optechSpeedCam', 'longitudinalPlanExt', 'roadLimitSpeed'])
    self.cam_active_prev = False
    self.cam_alert_end = 0
    self.optech_speed_up = OptechSpeedUp()  # HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림 (read_optech_steer_params)
    self.optech_brake_resume = OptechBrakeResume()  # HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (read_optech_steer_params)
    self.read_optech_steer_params()  # optech 조향 세부 / 토크 사용자 설정 (state_control reads them again every 5 s)
    self.dp_no_gps_ctrl = self.params.get_bool("dp_no_gps_ctrl")
    self.dp_no_fan_ctrl = self.params.get_bool("dp_no_fan_ctrl")
    self.dp_0813 = self.params.get_bool("dp_0813")
    self._dp_alka = self.params.get_bool("dp_alka")
    self._dp_alka_active = True
    self._dp_alka_trigger_count = 0
    self._dp_alka_btn_block_frame = 0
    self.dp_device_disable_temp_check = self.params.get_bool("dp_device_disable_temp_check")
    self._dp_vag_timebomb_bypass_counter = 0
    self._dp_vag_timebomb_bypass = self.params.get_bool("dp_vag_timebomb_bypass")
    self._dp_lat_lane_change_assist_disabled = int(self.params.get("dp_lat_lane_change_assist_speed", encoding="utf-8")) == 0
    self._dp_lat_lane_change_assist_disabled_active = False
    # optech 2026-12-11 조향 > '깜빡이 켜면 조향 잠시 멈춤' (optech-hkg 12-10), 1초마다 다시 읽음
    self.blinker_pause = BlinkerSteerPause(self.params)
    self.sm = sm
    if self.sm is None:
      ignore = ['testJoystick']
      if SIMULATION:
        ignore += ['driverCameraState', 'managerState']
      if NO_IR_CTRL:
        ignore += ['driverCameraState'] if DM_LITE else ['driverCameraState', 'driverMonitoringState']
      self.sm = messaging.SubMaster(['deviceState', 'pandaStates', 'peripheralState', 'modelV2', 'liveCalibration',
                                     'driverMonitoringState', 'longitudinalPlan', 'lateralPlan', 'liveLocationKalman',
                                     'managerState', 'liveParameters', 'radarState', 'liveTorqueParameters', 'testJoystick'] + self.camera_packets,
                                    ignore_alive=ignore, ignore_avg_freq=['radarState', 'testJoystick'])

    # optech (optech-hkg 2026-11-27, Soul EV SK3 tester): the services whose problems raise commIssue.
    # liveTorqueParameters is left out: torqued marks its message invalid whenever one of its own inputs (carControl /
    # carState / liveLocationKalman) is a little late - on a busy device that flashed '즉시 핸들 잡으세요 / 기기 내부 통신
    # 문제' for 1-3 s. The torque params are only applied while that message passes its checks (see liveTorqueParameters
    # below), so a late or invalid one just keeps the last learned values. Logged (cloudlog) instead.
    self.comm_services = [s for s in self.sm.data.keys() if s != 'liveTorqueParameters']
    self.logged_torque_issue = None
    self.torque_issue_log_frame = -1000

    if CI is None:
      # wait for one pandaState and one CAN packet
      print("Waiting for CAN messages...")
      get_one_can(self.can_sock)

      num_pandas = len(messaging.recv_one_retry(self.sm.sock['pandaStates']).pandaStates)
      experimental_long_allowed = not self.dp_0813 and self.params.get_bool("ExperimentalLongitudinalEnabled") # and not is_release_branch()
      self.CI, self.CP = get_car(self.can_sock, self.pm.sock['sendcan'], experimental_long_allowed, num_pandas)
    else:
      self.CI, self.CP = CI, CI.CP

    self.joystick_mode = self.params.get_bool("JoystickDebugMode") or self.CP.notCar

    # set alternative experiences from parameters
    self.disengage_on_accelerator = self.params.get_bool("DisengageOnAccelerator")
    self.CP.alternativeExperience = 0
    if not self.disengage_on_accelerator:
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.DISABLE_DISENGAGE_ON_GAS

    # optech-hkg cruise button rule on Hyundai / Kia / Genesis (values.optech_cruise_rule): openpilot stays on for steering
    # while speed control is off (short CANCEL, the brake, the car's SCC off). The panda then has no controls_allowed, so
    # steering goes through its ALKA allowance (as dragonpilot's ALKA). dragonpilot's own ALKA (dp_alka, '사용 방식')
    # is not used on these cars.
    # 2026-12-13: the same rule on GM (gm/values.gm_cruise_rule: every GM car; the Bolt EV comma pedal since 2026-12-18)
    self.cruise_rule = optech_cruise_rule(self.CP) or gm_cruise_rule(self.CP)
    self.long_paused = False  # openpilot long: steering on, speed control paused (SET / RES bring it back)
    if self.cruise_rule:
      self._dp_alka = False
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.ALKA

    # Kia Ray EV comma pedal, carrot's rules (optech-hkg 2026-11-30, pedal.py): on top of the cruise button rule, speed
    # control is off (steering stays) while the stock cruise control is on, outside i-pedal mode and after the
    # accelerator is let go below 30 km/h; 오토인게이지 (Ray menu) turns steering on by itself 2 s after D at the start
    self.ray_pedal = self.CP.carName == "hyundai" and hkg_pedal.is_ray_pedal(self.CP)
    self.ray_auto_engage = self.ray_pedal and self.params.get_bool(hkg_pedal.AUTO_ENGAGE_PARAM)
    self.ray_auto_engage_frames = 0
    # Bolt EV comma pedal (2026-12-18, gm/values.gm_cruise_rule): the car's cruise main = steering only, SET / RES = speed
    # control by the pedal, with the main off or (2026-12-26) on: the car's own regular cruise that starts there too is
    # cancelled. Outside L (D without '볼트 EV 설정 > D 모드에서도 사용') speed control stays off
    self.bolt_pedal = gm_bolt_pedal(self.CP)
    self.ray_auto_engaged = False  # the last engage came from 오토인게이지 (steering only)
    # optech MDPS 저속개조 (2026-12-06, from optech-hkg 11c058c65, OPKR's way: the Niro tester steered 3.5-40 km/h with
    # the cruise main only, SET never pressed). The cruise button rule already turns steering on when the driver turns
    # the cruise standby on (interface pcmEnable) - but only at that instant: main pressed in P or during calibration,
    # or any disengage later (R gear, a fault) left steering off until the main was pressed again. Here, while the main
    # is on, steering comes back by itself 0.5 s after nothing blocks it. The driver's CANCEL (held) or main off stops
    # that until the next main off -> on. MDPS 저속개조 cars only (HyundaiFlags.MDPS_BUS1), every other car as before.
    # Only where the car itself shows the cruise main (the car's SCC / regular cruise control): with openpilot long the
    # main is not the car's (cruiseState.available is on all the time) and SET / RES turn openpilot on, as before
    self.mdps_main_engage = self.CP.carName == "hyundai" and bool(self.CP.flags & HyundaiFlags.MDPS_BUS1) and \
                            self.cruise_rule and not self.CP.openpilotLongitudinalControl
    self.mdps_main_armed = False
    self.mdps_main_prev = False
    self.mdps_main_wait = 0
    self.mdps_main_engaged = False  # the last engage came from it (steering only)
    # optech 2026-12-07 (Ray EV tester: '즉시 핸들 잡으세요 / 후진 기어' every time he backed up; comma turns openpilot off
    # in R with its loudest alert). sunnypilot MADS' way on the cruise button rule cars: with only steering on (speed
    # control off), R - or P / N slower than 9 km/h - turns openpilot off quietly (no alert, no sound; the screen still
    # says 후진 기어), and back in D steering comes back by itself 0.5 s after nothing blocks it (speed control stays off,
    # the set speed is kept for RES). The driver's CANCEL or cruise main off ends that wait. Speed control on: as before.
    self.gear_pause_car = self.cruise_rule
    self.gear_paused = False
    self.gear_paused_src = None  # optech_steer_engage source of the paused steering (LFA button / '자동 조향')
    self.gear_resume_wait = 0
    self.gear_resumed = False  # the last engage came from it (steering only)
    self.ray_gas_prev = False
    # HKG > 오토홀드 때 오픈파일럿 유지 (hyundai interface auto_hold_keep, as optech-hkg): while the car's auto hold holds,
    # speed control waits (no accel and no override, so the SCC messages say off and the car keeps holding) and steering
    # stays; when the auto hold lets go (accelerator), speed control goes on if it was not paused (SET / RES during the
    # hold), else SET / RES bring it back as after the brake. Off: auto hold turns openpilot off (brakeHold), as before
    self.auto_hold_keep = bool(getattr(self.CI, "auto_hold_keep", False))
    # HKG > 순정 SCC 자동 감속 (hyundai carcontroller auto_speed, as optech-hkg): the camera / curve speed for the car's
    # own SCC goes to the car controller every frame (optech_stock_scc_target)
    self.stock_scc_auto = bool(getattr(self.CI.CC, "auto_speed", False)) if self.CI.CC is not None else False
    # HKG > 카메라 구간 HUD 깜박임 (hyundai carcontroller optech_hda / OptechHudBlink, as optech-hkg): the level for the
    # car's HDA 'AUTO' goes to the car controller every frame (optech_hda_level); other brands: none
    self.hud_hda_car = self.CI.CC is not None and hasattr(self.CI.CC, "optech_hda")
    # HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림 (optech_speed_up.py, as optech-hkg): openpilot long sets the set
    # speed here; for the car's own SCC (CAN, with SCC) the Hyundai car controller presses RES+ (stock_scc_raise)
    self.speed_up_car = self.CP.carName == "hyundai"
    # optech 정지 중 재출발 신호 (optech_resume.py, as optech-hkg): the car's own SCC on Hyundai / Kia / Genesis gets no RES
    # while a stopped lead is in front (the car's radar picks the gap); other brands and openpilot long as before
    self.resume_gate = StandstillResumeGate() if self.speed_up_car and not self.CP.openpilotLongitudinalControl else None
    self.stock_scc_raise = bool(getattr(self.CI.CC, "speed_up", False)) if self.CI.CC is not None else False
    # HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (optech_brake_resume.py, as optech-hkg): only when the panda got
    # HYUNDAI_PARAM_OPTECH_RESUME at this start (a menu on, CAN with SCC under the cruise button rule). openpilot long
    # turns its paused speed control back on here; the car's own SCC gets RES / SET from the Hyundai car controller
    self.brake_resume_car = resume_car(self.CP) and self.cruise_rule and not self.ray_pedal
    self.brake_off_frame = 0  # the last frame with the brake pressed (a pandaStates newer than it sees the brake off)

    # 2026-12-13 how steering comes on (optech-hkg's rule for every car, optech_steer_engage.py): the cruise main =
    # steering only also on SCC 롱컨 개조, the Ray pedal and openpilot long with the radar off; '조향 버튼으로 조향 켜기'
    # (the LFA button), '자동 조향' (steering only 2 s after D). The cruise button rule CAN cars (panda: ALKA above)
    is_hkg = self.CP.carName == "hyundai"
    self.scc2_main = is_hkg and bool(self.CP.flags & HyundaiFlags.SCC2_LONG)  # the radar's main (carstate scc2_radar_main)
    gm_rule = self.CP.carName == "gm" and self.cruise_rule  # GM: the car's cruise main after the driver's main button
    self.gm_rule = gm_rule
    self.steer_engage = SteerEngage(
      panda_ok=self.cruise_rule and self.CP.carFingerprint not in CANFD_CAR,
      steer_button=is_hkg and bool(self.CP.flags & HyundaiFlags.STEER_BUTTON),
      auto_steer=is_hkg and self.params.get_bool("OptechAutoSteer"),
      main_steer=self.scc2_main or self.ray_pedal or gm_rule,
      press_main=is_hkg and self.CP.openpilotLongitudinalControl and not self.scc2_main and
                 not (self.CP.flags & HyundaiFlags.NON_SCC),
      main_needs_press=gm_rule, main_off_keeps=self.bolt_pedal)
    self.steer_only_engaged = False  # the last engage came from it (steering only)
    if self.steer_engage.auto_on:
      self.ray_auto_engage = False  # '자동 조향' replaces 오토인게이지 (both: steering only 2 s after D)

    if self._dp_alka:
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.ALKA

    # read params
    self.is_metric = self.params.get_bool("IsMetric")
    self.is_ldw_enabled = self.params.get_bool("IsLdwEnabled")
    openpilot_enabled_toggle = self.params.get_bool("OpenpilotEnabledToggle")
    passive = self.params.get_bool("Passive") or not openpilot_enabled_toggle

    # detect sound card presence and ensure successful init
    # sounds_available = HARDWARE.get_sound_card_online()

    car_recognized = self.CP.carName != 'mock'

    controller_available = self.CI.CC is not None and not passive and not self.CP.dashcamOnly
    self.read_only = not car_recognized or not controller_available or self.CP.dashcamOnly
    if self.read_only:
      safety_config = car.CarParams.SafetyConfig.new_message()
      safety_config.safetyModel = car.CarParams.SafetyModel.noOutput
      self.CP.safetyConfigs = [safety_config]

    # Write previous route's CarParams
    prev_cp = self.params.get("CarParamsPersistent")
    if prev_cp is not None:
      self.params.put("CarParamsPrevRoute", prev_cp)

    # Write CarParams for radard
    cp_bytes = self.CP.to_bytes()
    self.params.put("CarParams", cp_bytes)
    put_nonblocking("CarParamsCache", cp_bytes)
    put_nonblocking("CarParamsPersistent", cp_bytes)

    # cleanup old params
    if not self.CP.experimentalLongitudinalAvailable:# or is_release_branch():
      self.params.remove("ExperimentalLongitudinalEnabled")
    if not self.CP.openpilotLongitudinalControl:
      self.params.remove("ExperimentalMode")

    self.CC = car.CarControl.new_message()
    self.CS_prev = car.CarState.new_message()
    self.AM = AlertManager()
    self.events = Events()

    self.LoC = LongControl(self.CP)
    self.VM = VehicleModel(self.CP)

    self.LaC: LatControl
    if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
      self.LaC = LatControlAngle(self.CP, self.CI)
    elif self.CP.lateralTuning.which() == 'pid':
      self.LaC = LatControlPID(self.CP, self.CI)
    elif self.CP.lateralTuning.which() == 'indi':
      self.LaC = LatControlINDI(self.CP, self.CI)
    elif self.CP.lateralTuning.which() == 'lqr':
      self.LaC = LatControlLQR(self.CP, self.CI)
    elif self.CP.lateralTuning.which() == 'torque':
      self.LaC = LatControlTorque(self.CP, self.CI)

    self.initialized = False
    self.state = State.disabled
    self.enabled = False
    self.active = False
    self.soft_disable_timer = 0
    self.mismatch_counter = 0
    self.cruise_mismatch_counter = 0
    self.can_rcv_timeout_counter = 0      # conseuctive timeout count
    self.can_rcv_cum_timeout_counter = 0  # cumulative timeout count
    self.last_blinker_frame = 0
    self.last_steering_pressed_frame = 0
    self.distance_traveled = 0
    self.last_functional_fan_frame = 0
    self.events_prev = []
    self.current_alert_types = [ET.PERMANENT]
    self.logged_comm_issue = None
    self.not_running_prev = None
    self.last_actuators = car.CarControl.Actuators.new_message()
    self.steer_limited = False
    self.desired_curvature = 0.0
    self.desired_curvature_rate = 0.0
    self.experimental_mode = False
    self.v_cruise_helper = VCruiseHelper(self.CP)
    self.recalibrating_seen = False

    # TODO: no longer necessary, aside from process replay
    self.sm['liveParameters'].valid = True
    self.can_log_mono_time = 0

    self.startup_event = get_startup_event(car_recognized, controller_available, len(self.CP.carFw) > 0)

    # if not sounds_available:
    #   self.events.add(EventName.soundsUnavailable, static=True)
    if not car_recognized:
      self.events.add(EventName.carUnrecognized, static=True)
      if len(self.CP.carFw) > 0:
        set_offroad_alert("Offroad_CarUnrecognized", True)
      else:
        set_offroad_alert("Offroad_NoFirmware", True)
    elif self.read_only:
      self.events.add(EventName.dashcamMode, static=True)
    elif self.joystick_mode:
      self.events.add(EventName.joystickDebug, static=True)
      self.startup_event = None

    # controlsd is driven by can recv, expected at 100Hz
    self.rk = Ratekeeper(100, print_delay_threshold=None)
    self.prof = Profiler(False)  # off by default

  def set_initial_state(self):
    if REPLAY:
      controls_state = Params().get("ReplayControlsState")
      if controls_state is not None:
        # with log.ControlsState.from_bytes(controls_state) as controls_state:
        controls_state = log.ControlsState.from_bytes(controls_state)
        self.v_cruise_helper.v_cruise_kph = controls_state.vCruise

      if any(ps.controlsAllowed for ps in self.sm['pandaStates']):
        self.state = State.enabled

  def update_events(self, CS):
    """Compute carEvents from carState"""

    self.events.clear()
    # how steering comes on (optech_steer_engage): the driver's buttons and the car's cruise main, every frame
    self.steer_engage.update(CS, self.car_main_on(CS), self.enabled, getattr(self.CI, "main_press_edge", False),
                             getattr(self.CI, "main_held", False))

    # Add startup event
    if self.startup_event is not None:
      self.events.add(self.startup_event)
      self.startup_event = None

    # Don't add any more events if not initialized
    if not self.initialized:
      self.events.add(EventName.controlsInitializing)
      return

    # no more events while in dashcam mode
    if self.read_only:
      return

    # ALKA combination
    if self._dp_alka and CS.brakePressed:
      # rick - allow ALKA to be enabled/disabled when brake + main pressed twice in 0.5 secs
      if self.CP.pcmCruise and CS.cruiseState.available != self.CS_prev.cruiseState.available:
        self._dp_alka_trigger_count += 1
      if self._dp_alka_trigger_count == 2:
        self._dp_alka_active = not self._dp_alka_active
      if self.sm.frame % 50 == 0:
        self._dp_alka_trigger_count = 0

      # rick - allow ALKA to be enabled/disabled when brake + set is pressed
      # some HKGs doesnt have main buttons like other cars (e.g. EV6)
      if not self.CP.pcmCruise and self._dp_alka_btn_block_frame < self.sm.frame:
        # set/- is pressed
        if any(be.type in (ButtonType.decelCruise, ButtonType.setCruise) for be in CS.buttonEvents):
          self._dp_alka_active = not self._dp_alka_active
          # block activity for a sec
          self._dp_alka_btn_block_frame = self.sm.frame + 100

    # Block resume if cruise never previously enabled
    resume_pressed = any(be.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for be in CS.buttonEvents)
    # (Bolt EV comma pedal: RES without a set speed takes the current speed, clear_set_speed)
    if not self.CP.pcmCruise and not self.v_cruise_helper.v_cruise_initialized and resume_pressed and \
       not getattr(self, "bolt_pedal", False):
      self.events.add(EventName.resumeBlocked)

    # Disable on rising edge of accelerator or brake. Also disable on brake when speed > 0
    # (optech-hkg cruise button rule: while on, the brake only pauses speed control, update_long_pause. Off, it still
    # keeps openpilot from coming on)
    brake_disable = (CS.brakePressed and (not self.CS_prev.brakePressed or not CS.standstill)) or \
                    (CS.regenBraking and (not self.CS_prev.regenBraking or not CS.standstill))
    if (CS.gasPressed and not self.CS_prev.gasPressed and self.disengage_on_accelerator) or \
      (brake_disable and not (self.cruise_rule and self.enabled)):
      self.events.add(EventName.pedalPressed)

    if CS.brakePressed and CS.standstill:
      self.events.add(EventName.preEnableStandstill)

    if CS.gasPressed:
      self.events.add(EventName.gasPressedOverride)

    # optech 주행 > 신호등 (StarPilot stop light detector, optech-hkg): HUD light; '초록불 알림' when the light the car
    # stopped for turns green (only while openpilot is on)
    if self.sm.updated['modelV2']:
      if self.optech_signal_on:
        model = self.sm['modelV2']
        x = model.position.x
        # a capnp list (pycapnp 1.x on the device) can't be sliced: acc[:11] raised TypeError and stopped controlsd
        acc = list(model.acceleration.x)[:11]
        model_accel = float(sum(acc) / len(acc)) if len(acc) else 0.
        lead = self.sm['radarState'].leadOne
        self.optech_signal.update(CS.vEgo, float(x[-1]) if len(x) else 1000., model_accel, CS.standstill,
                                  CS.leftBlinker or CS.rightBlinker, CS.steeringAngleDeg,
                                  bool(lead.status), lead.dRel, lead.vLead)
        if self.optech_signal.green_event and self.optech_green_alert and self.enabled and CS.vEgo < 0.3 and \
           not CS.gasPressed:
          self.events.add(EventName.ipasOverrideDEPRECATED)  # '초록불로 바뀌었어요'
      elif self.optech_signal.state != 0 or self.optech_signal.stopped_for_light:
        self.optech_signal = OptechSignal()

    if not self.CP.notCar and (not NO_IR_CTRL or DM_LITE):
      self.events.add_from_msg(self.sm['driverMonitoringState'].events)

    # Add car events, ignore if CAN isn't valid
    if CS.canValid:
      self.events.add_from_msg(CS.events)

    self.pedal_cruise_events()  # Bolt EV comma pedal

    # '조향 버튼으로 조향 켜기': the LFA button with steering only on turns it off (speed control on: nothing)
    speed_on = not self.long_paused if self.CP.openpilotLongitudinalControl else CS.cruiseState.enabled
    if self.steer_engage.off_request(self.enabled, speed_on):
      self.events.add(EventName.buttonCancel)
      self.steer_diag(f"조향만 켜진 상태에서 조향 버튼 -> 끔 ({CS.vEgo * 3.6:.0f} km/h)")

    # Create events for temperature, disk space, and memory
    if not self.dp_device_disable_temp_check and self.sm['deviceState'].thermalStatus >= ThermalStatus.red:
      self.events.add(EventName.overheat)
    if self.sm['deviceState'].freeSpacePercent < 7 and not SIMULATION:
      # under 7% of space free no enable allowed
      self.events.add(EventName.outOfSpace)
    if self.sm['deviceState'].memoryUsagePercent > 90 and not SIMULATION:
      self.events.add(EventName.lowMemory)

    # TODO: enable this once loggerd CPU usage is more reasonable
    #cpus = list(self.sm['deviceState'].cpuUsagePercent)
    #if max(cpus, default=0) > 95 and not SIMULATION:
    #  self.events.add(EventName.highCpuUsage)

    # Alert if fan isn't spinning for 5 seconds
    if not self.dp_no_fan_ctrl and self.sm['peripheralState'].pandaType != log.PandaState.PandaType.unknown:
      if self.sm['peripheralState'].fanSpeedRpm == 0 and self.sm['deviceState'].fanSpeedPercentDesired > 50:
        # allow enough time for the fan controller in the panda to recover from stalls
        if (self.sm.frame - self.last_functional_fan_frame) * DT_CTRL > 15.0:
          self.events.add(EventName.fanMalfunction)
      else:
        self.last_functional_fan_frame = self.sm.frame

    # Handle calibration status
    cal_status = self.sm['liveCalibration'].calStatus
    if cal_status != log.LiveCalibrationData.Status.calibrated:
      if cal_status == log.LiveCalibrationData.Status.uncalibrated:
        self.events.add(EventName.calibrationIncomplete)
      elif cal_status == log.LiveCalibrationData.Status.recalibrating:
        if not self.recalibrating_seen:
          set_offroad_alert("Offroad_Recalibration", True)
        self.recalibrating_seen = True
        self.events.add(EventName.calibrationRecalibrating)
      else:
        self.events.add(EventName.calibrationInvalid)

    # Handle lane change
    if self.sm['lateralPlan'].laneChangeState == LaneChangeState.preLaneChange:
      direction = self.sm['lateralPlan'].laneChangeDirection
      if (CS.leftBlindspot and direction == LaneChangeDirection.left) or \
         (CS.rightBlindspot and direction == LaneChangeDirection.right):
        self.events.add(EventName.laneChangeBlocked)
      elif self.sm['lateralPlan'].dProbDEPRECATED < 0.5:
        # optech 2026-12-17 '차선변경 방식': only while a nudge is really awaited (desire_helper.nudge_prompt; 즉시 and
        # the '차선변경 지연 시간' wait show no 'steer to start' prompt). 0 = the default = shown as before
        if direction == LaneChangeDirection.left:
          self.events.add(EventName.preLaneChangeLeft)
        else:
          self.events.add(EventName.preLaneChangeRight)
    elif self.sm['lateralPlan'].laneChangeState in (LaneChangeState.laneChangeStarting,
                                                    LaneChangeState.laneChangeFinishing):
      self.events.add(EventName.laneChange)

    for i, pandaState in enumerate(self.sm['pandaStates']):
      # All pandas must match the list of safetyConfigs, and if outside this list, must be silent or noOutput
      if i < len(self.CP.safetyConfigs):
        safety_mismatch = pandaState.safetyModel != self.CP.safetyConfigs[i].safetyModel or \
                          pandaState.safetyParam != self.CP.safetyConfigs[i].safetyParam or \
                          pandaState.alternativeExperience != self.CP.alternativeExperience
      else:
        safety_mismatch = pandaState.safetyModel not in IGNORED_SAFETY_MODES

      if safety_mismatch or pandaState.safetyRxChecksInvalid or self.mismatch_counter >= 200:
        self.events.add(EventName.controlsMismatch)

      if log.PandaState.FaultType.relayMalfunction in pandaState.faults:
        self.events.add(EventName.relayMalfunction)

    # Handle HW and system malfunctions
    # Order is very intentional here. Be careful when modifying this.
    # All events here should at least have NO_ENTRY and SOFT_DISABLE.
    num_events = len(self.events)

    not_running = {p.name for p in self.sm['managerState'].processes if not p.running and p.shouldBeRunning}
    if self.sm.rcv_frame['managerState'] and (not_running - IGNORE_PROCESSES):
      self.events.add(EventName.processNotRunning)
      if not_running != self.not_running_prev:
        cloudlog.event("process_not_running", not_running=not_running, error=True)
      self.not_running_prev = not_running
    else:
      if not SIMULATION and not self.rk.lagging:
        if not self.sm.all_alive(self.camera_packets):
          self.events.add(EventName.cameraMalfunction)
        elif not self.sm.all_freq_ok(self.camera_packets):
          self.events.add(EventName.cameraFrameRate)
    # if not REPLAY and self.rk.lagging:
    #   self.events.add(EventName.controlsdLagging)
    if len(self.sm['radarState'].radarErrors) or (not self.rk.lagging and not self.sm.all_checks(['radarState'])):
      self.events.add(EventName.radarFault)
    if not self.sm.valid['pandaStates']:
      self.events.add(EventName.usbError)
    if CS.canTimeout:
      self.events.add(EventName.canBusMissing)
    elif not CS.canValid:
      self.events.add(EventName.canError)

    # generic catch-all. ideally, a more specific event should be added above instead
    can_rcv_timeout = self.can_rcv_timeout_counter >= 5
    has_disable_events = self.events.contains(ET.NO_ENTRY) and (self.events.contains(ET.SOFT_DISABLE) or self.events.contains(ET.IMMEDIATE_DISABLE))
    no_system_errors = (not has_disable_events) or (len(self.events) == num_events)
    if (not self.sm.all_checks(self.comm_services) or can_rcv_timeout) and no_system_errors:
      if not self.sm.all_alive(self.comm_services):
        self.events.add(EventName.commIssue)
      elif not self.sm.all_freq_ok(self.comm_services):
        self.events.add(EventName.commIssueAvgFreq)
      else:  # invalid or can_rcv_timeout.
        self.events.add(EventName.commIssue)

      logs = {
        'invalid': [s for s, valid in self.sm.valid.items() if not valid],
        'not_alive': [s for s, alive in self.sm.alive.items() if not alive],
        'not_freq_ok': [s for s, freq_ok in self.sm.freq_ok.items() if not freq_ok],
        'can_rcv_timeout': can_rcv_timeout,
      }
      if logs != self.logged_comm_issue:
        cloudlog.event("commIssue", error=True, **logs)
        self.logged_comm_issue = logs
    else:
      self.logged_comm_issue = None

    # liveTorqueParameters: no event (see comm_services), but keep it visible in the log (at most once per 10 s: the
    # flags can flip at torqued's 4 Hz)
    torque_issue = None
    if self.initialized and not self.sm.all_checks(['liveTorqueParameters']):
      torque_issue = (self.sm.valid['liveTorqueParameters'], self.sm.alive['liveTorqueParameters'],
                      self.sm.freq_ok['liveTorqueParameters'])
    if torque_issue != self.logged_torque_issue:
      if torque_issue is not None and self.sm.frame - self.torque_issue_log_frame >= 1000:
        cloudlog.event("optech liveTorqueParameters not ok (no warning, last learned values kept)",
                       valid=torque_issue[0], alive=torque_issue[1], freq_ok=torque_issue[2])
        self.torque_issue_log_frame = self.sm.frame
      self.logged_torque_issue = torque_issue

    if not self.sm['liveParameters'].valid and not TESTING_CLOSET and (not SIMULATION or REPLAY):
      self.events.add(EventName.vehicleModelInvalid)
    if not self.sm['lateralPlan'].mpcSolutionValid:
      self.events.add(EventName.plannerError)
    if not (self.sm['liveParameters'].sensorValid or self.sm['liveLocationKalman'].sensorsOK) and not NOSENSOR:
      if self.sm.frame > 5 / DT_CTRL:  # Give locationd some time to receive all the inputs
        self.events.add(EventName.sensorDataInvalid)
    if not self.sm['liveLocationKalman'].posenetOK:
      self.events.add(EventName.posenetInvalid)
    if not self.sm['liveLocationKalman'].deviceStable:
      self.events.add(EventName.deviceFalling)

    if not REPLAY:
      # Check for mismatch between openpilot and car's PCM
      cruise_mismatch = CS.cruiseState.enabled and (not self.enabled or not self.CP.pcmCruise)
      self.cruise_mismatch_counter = self.cruise_mismatch_counter + 1 if cruise_mismatch else 0
      if self.cruise_mismatch_counter > int(6. / DT_CTRL):
        self.events.add(EventName.cruiseMismatch)

    # Check for FCW
    stock_long_is_braking = self.enabled and not self.CP.openpilotLongitudinalControl and CS.aEgo < -1.25
    model_fcw = self.sm['modelV2'].meta.hardBrakePredicted and not CS.brakePressed and not stock_long_is_braking
    planner_fcw = self.sm['longitudinalPlan'].fcw and self.enabled
    if planner_fcw or model_fcw:
      self.events.add(EventName.fcw)

    for m in messaging.drain_sock(self.log_sock, wait_for_one=False):
      try:
        msg = m.androidLog.message
        if any(err in msg for err in ("ERROR_CRC", "ERROR_ECC", "ERROR_STREAM_UNDERFLOW", "APPLY FAILED")):
          csid = msg.split("CSID:")[-1].split(" ")[0]
          evt = CSID_MAP.get(csid, None)
          if evt is not None:
            self.events.add(evt)
      except UnicodeDecodeError:
        pass

    # TODO: fix simulator
    if not SIMULATION or REPLAY:
      # optech 2026-12-05: EON / C2 now get the phone GPS (system/sensord/gpsd.cc, dp_no_gps_ctrl 0). Like optech-hkg,
      # no 'Poor GPS reception' alert there (long tunnels); before, the GPS was never ok so it never showed either.
      if not NOSENSOR and not self.dp_no_gps_ctrl and TICI:
        # rick - assuming gps never ok before and it's ok once, meaning the gps is functioning
        if not self.dp_gps_ok_once and self.sm['liveLocationKalman'].gpsOK:
          self.dp_gps_ok_once = True
        if self.dp_gps_ok_once and not self.sm['liveLocationKalman'].gpsOK and self.sm['liveLocationKalman'].inputsOK and (self.distance_traveled > 1000):
          # Not show in first 1 km to allow for driving out of garage. This event shows after 5 minutes
          self.events.add(EventName.noGps)

      if self.sm['modelV2'].frameDropPerc > 20:
        self.events.add(EventName.modeldLagging)
      if self.sm['liveLocationKalman'].excessiveResets:
        self.events.add(EventName.localizerMalfunction)

  def data_sample(self):
    """Receive data from sockets and update carState"""

    # Update carState from CAN
    can_strs = messaging.drain_sock_raw(self.can_sock, wait_for_one=True)
    CS = self.CI.update(self.CC, can_strs)
    if len(can_strs) and REPLAY:
      self.can_log_mono_time = messaging.log_from_bytes(can_strs[0]).logMonoTime

    self.sm.update(0)

    if not self.initialized:
      all_valid = CS.canValid and self.sm.all_checks(self.comm_services)
      timed_out = self.sm.frame * DT_CTRL > (6. if REPLAY else 3.5)
      if all_valid or timed_out or (SIMULATION and not REPLAY):
        available_streams = VisionIpcClient.available_streams("camerad", block=False)
        if VisionStreamType.VISION_STREAM_ROAD not in available_streams:
          self.sm.ignore_alive.append('roadCameraState')
        if VisionStreamType.VISION_STREAM_WIDE_ROAD not in available_streams:
          self.sm.ignore_alive.append('wideRoadCameraState')

        if not self.read_only:
          self.CI.init(self.CP, self.can_sock, self.pm.sock['sendcan'])

        self.initialized = True
        self.set_initial_state()
        put_bool_nonblocking("ControlsReady", True)

    # Check for CAN timeout
    if not can_strs:
      self.can_rcv_timeout_counter += 1
      self.can_rcv_cum_timeout_counter += 1
    else:
      self.can_rcv_timeout_counter = 0

    # When the panda and controlsd do not agree on controls_allowed
    # we want to disengage openpilot. However the status from the panda goes through
    # another socket other than the CAN messages and one can arrive earlier than the other.
    # Therefore we allow a mismatch for two samples, then we trigger the disengagement.
    # optech-hkg cruise button rule: with speed control off (paused, or the car's SCC off) openpilot only steers and the
    # panda has no controls_allowed (steering goes through ALKA), so only check while speed control is on
    long_on = not self.cruise_rule or \
              (not self.long_paused if self.CP.openpilotLongitudinalControl else CS.cruiseState.enabled)
    if not self.enabled or not long_on:
      self.mismatch_counter = 0

    # All pandas not in silent mode must have controlsAllowed when openpilot is enabled
    if self.enabled and long_on and any(not ps.controlsAllowed for ps in self.sm['pandaStates']
           if ps.safetyModel not in IGNORED_SAFETY_MODES):
      self.mismatch_counter += 1

    self.distance_traveled += CS.vEgo * DT_CTRL

    return CS

  def state_transition(self, CS):
    """Compute conditional state transitions and execute actions on state transitions"""

    # optech-hkg cruise button rule: +/- do not change the set speed while speed control is paused (they bring it back)
    self.v_cruise_helper.update_v_cruise(CS, self.enabled and not self.long_paused, self.is_metric)
    self.optech_speed_up_step(CS)  # HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림
    was_enabled = self.enabled

    # decrement the soft disable timer at every step, as it's reset on
    # entrance in SOFT_DISABLING state
    self.soft_disable_timer = max(0, self.soft_disable_timer - 1)

    self.current_alert_types = [ET.PERMANENT]
    self.mdps_main_arm_step(CS)  # optech MDPS 저속개조: cruise main on = steering comes back by itself
    self.gear_pause_step(CS)  # optech: R / P / N with only steering on = quiet off, steering back in D

    # ENABLED, SOFT DISABLING, PRE ENABLING, OVERRIDING
    if self.state != State.disabled:
      # user and immediate disable always have priority in a non-disabled state
      if self.events.contains(ET.USER_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.USER_DISABLE)

      elif self.events.contains(ET.IMMEDIATE_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.IMMEDIATE_DISABLE)

      else:
        # ENABLED
        if self.state == State.enabled:
          if self.events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.events.contains(ET.OVERRIDE_LATERAL) or self.events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

        # SOFT DISABLING
        elif self.state == State.softDisabling:
          if not self.events.contains(ET.SOFT_DISABLE):
            # no more soft disabling condition, so go back to ENABLED
            self.state = State.enabled

          elif self.soft_disable_timer > 0:
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.soft_disable_timer <= 0:
            self.state = State.disabled

        # PRE ENABLING
        elif self.state == State.preEnabled:
          if not self.events.contains(ET.PRE_ENABLE):
            self.state = State.enabled
          else:
            self.current_alert_types.append(ET.PRE_ENABLE)

        # OVERRIDING
        elif self.state == State.overriding:
          if self.events.contains(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)
          elif not (self.events.contains(ET.OVERRIDE_LATERAL) or self.events.contains(ET.OVERRIDE_LONGITUDINAL)):
            self.state = State.enabled
          else:
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

    # DISABLED
    elif self.state == State.disabled:
      auto_engage = self.ray_auto_engage_step(CS)
      mdps_main = self.mdps_main_step()
      gear_resume = self.gear_resume_step()
      # how steering comes on (optech_steer_engage): the car's cruise main (SCC 롱컨 개조, Ray pedal) or the cruise
      # main button (openpilot long, radar off), the LFA button, '자동 조향' -> steering only. The LFA button /
      # '자동 조향' may engage with the car's cruise main off.
      steer_src = None
      gear_src = getattr(self, "gear_paused_src", None) if gear_resume else None  # back in D the way it was on
      if not (self.events.contains(ET.ENABLE) or auto_engage or mdps_main or gear_resume):
        steer_src = self.steer_engage.engage_request(CS, self.steer_no_entry(), self.steer_no_entry(main_off_ok=True))
      if steer_src in MAIN_OFF_OK or gear_src in MAIN_OFF_OK:
        self.events.events = [e for e in self.events.events if e != EventName.wrongCarMode]
      if getattr(self, "gm_rule", False) and (steer_src or gear_resume):
        self.events.events = [e for e in self.events.events if e != EventName.belowEngageSpeed]  # steer_no_entry
      if self.events.contains(ET.ENABLE) or auto_engage or mdps_main or gear_resume or steer_src:
        if self.events.contains(ET.NO_ENTRY):
          self.current_alert_types.append(ET.NO_ENTRY)

        else:
          self.steer_only_engaged = self.steer_engage.on_engaged(steer_src or gear_src, self.car_main_on(CS))
          if steer_src:
            self.steer_diag(f"{steer_src} -> 조향만 켜짐 ({CS.vEgo * 3.6:.0f} km/h)")
          self.mdps_main_engaged = mdps_main and not auto_engage and not self.events.contains(ET.ENABLE)
          self.mdps_main_wait = 0
          if self.mdps_main_engaged:
            self.mdps_diag(f"크루즈 메인 켜짐 -> 조향 저절로 다시 켜짐 ({CS.vEgo * 3.6:.0f} km/h)")
          self.gear_resumed = gear_resume and not auto_engage and not self.mdps_main_engaged and \
                              not self.events.contains(ET.ENABLE)
          self.gear_paused = False
          self.gear_resume_wait = 0
          if self.gear_resumed:
            self.gear_diag(f"D -> 조향 저절로 다시 켜짐 ({CS.vEgo * 3.6:.0f} km/h)")
          self.ray_auto_engaged = auto_engage and not self.events.contains(ET.ENABLE)
          self.ray_auto_engage = False  # once per drive, and not after the driver's own SET / RES (carrot)
          if self.events.contains(ET.PRE_ENABLE):
            self.state = State.preEnabled
          elif self.events.contains(ET.OVERRIDE_LATERAL) or self.events.contains(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
          else:
            self.state = State.enabled
          self.current_alert_types.append(ET.ENABLE)
          bolt_pedal = getattr(self, "bolt_pedal", False)
          if steer_src in (SRC_MAIN, SRC_LFA):
            # 2026-12-22 the driver's own button (cruise main / LFA button) = steering only with the same engage sound as
            # SET, every car (sunnypilot MADS lkasEnable). By itself ('자동 조향', 오토인게이지, back in D): silent as before
            self.events.add(EventName.buttonEnable)
          # back from R: the set speed stays what it was before (RES brings it back). Steering only from the cruise
          # main / LFA button / '자동 조향' (optech_steer_engage): no set speed now either - SET sets the current speed,
          # RES the one from before (none yet after start: '처음에는 SET 버튼으로 시작하세요')
          if not ((self.gear_resumed and (self.v_cruise_helper.v_cruise_initialized or bolt_pedal)) or
                  self.steer_only_engaged):
            self.v_cruise_helper.initialize_v_cruise(CS, self.experimental_mode)

    # Check if openpilot is engaged and actuators are enabled
    self.enabled = self.state in ENABLED_STATES
    self.active = self.state in ACTIVE_STATES
    if getattr(self, "bolt_pedal", False) and not self.enabled:
      self.clear_set_speed()
    long_on_before = not self.long_paused
    self.update_long_pause(CS, was_enabled)
    self.optech_brake_resume_step(CS, long_on_before)  # HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기
    if self.active or (self._dp_alka and self._dp_alka_active):
      self.current_alert_types.append(ET.WARNING)
    # steering from the LFA button / '자동 조향' with the car's cruise main still off: the car interface skips the
    # main-off disengage (wrongCarMode, pcmDisable) and the cruise button's cancel (interfaces.py, hyundai interface.py)
    self.CI.optech_steer_hold = self.steer_engage.hold(self.enabled)

  def clear_set_speed(self):
    """Bolt EV comma pedal (2026-12-22, tester 엘살: 85 km/h came back after everything had been turned off and the car
    sped up to it): once openpilot is off, or the cruise main button made it steering only, the set speed is gone. SET
    and RES then both start at the current speed (initialize_v_cruise). RES after the brake (openpilot stayed on)
    still brings the set speed back."""
    self.v_cruise_helper.v_cruise_kph = V_CRUISE_UNSET
    self.v_cruise_helper.v_cruise_cluster_kph = V_CRUISE_UNSET

  def car_main_on(self, CS):
    """The car's own cruise main for optech_steer_engage: the Ray pedal's stock cruise control ready / on, the SCC 롱컨
    개조 radar's MainMode_ACC (cruiseState.available is 'ACC not disabled' there), else cruiseState.available (GM:
    ECMEngineStatus.CruiseMainOn)."""
    if self.ray_pedal:
      return bool(getattr(self.CI.CS, "pedal_cruise_blocked", False))
    if getattr(self, "bolt_pedal", False):
      return bool(getattr(self.CI.CS, "car_main_on", False))  # carstate keeps cruiseState.available on (2026-12-18)
    if getattr(self, "scc2_main", False):
      return bool(getattr(self.CI.CS, "scc2_radar_main", False))
    return bool(CS.cruiseState.available)

  @staticmethod
  def steer_diag(text):
    from openpilot.selfdrive.optech.drivelog import diag_write
    diag_write("조향 켜기: " + text)

  def update_long_pause(self, CS, was_enabled):
    """optech-hkg cruise button rule, openpilot long (values.optech_cruise_rule): a short CANCEL or the brake pauses
    speed control and openpilot keeps steering (the panda also stops speed control there: CANCEL, brake). The release
    of SET brings it back at the current speed, of RES at the set speed from before the pause (the panda allows speed
    control again on that same release). Each time openpilot comes on, speed control is on.
    Kia Ray EV comma pedal (ray_long_block): also paused, and SET / RES can not bring it back, while the stock cruise
    control is on or outside i-pedal mode; paused when the accelerator is let go below 30 km/h; 오토인게이지 and an
    engage with the stock cruise control on start paused (steering only)."""
    gas_prev = self.ray_gas_prev
    self.ray_gas_prev = CS.gasPressed
    bolt_pedal = getattr(self, "bolt_pedal", False)
    if not (self.cruise_rule and self.CP.openpilotLongitudinalControl) or not self.enabled or not was_enabled:
      self.long_paused = False
      if self.cruise_rule and self.CP.openpilotLongitudinalControl and self.enabled and not was_enabled and \
         self.gear_resumed:
        self.long_paused = True  # steering back after R / P / N: speed control stays off (SET / RES)
        cloudlog.info("optech cruise: steering back after R / P / N, speed control stays off")
        return
      if self.cruise_rule and self.CP.openpilotLongitudinalControl and self.enabled and not was_enabled and \
         self.steer_only_engaged:
        # 2026-12-13 (optech_steer_engage): the cruise main / LFA button / '자동 조향' = steering only (SET / RES add
        # speed control)
        self.long_paused = True
        cloudlog.info("optech cruise: engaged steering only (cruise main / steering button / auto steering)")
        return
      if (self.ray_pedal or bolt_pedal) and self.enabled and not was_enabled:
        why = "auto engage" if self.ray_auto_engaged else self.pedal_long_block(CS)
        if why:
          self.long_paused = True
          self.pedal_block_alert(why)
          cloudlog.info(f"optech cruise: {'Ray' if self.ray_pedal else 'Bolt'} pedal engaged steering only ({why})")
      return

    if bolt_pedal and getattr(self.CI, "pedal_main_steer", False):
      # the cruise main button while on with the car's main off (gm interface cruise_rule_events): steering only, with
      # the engage sound; the car's main comes on with it, the next press turns all off
      self.long_paused = True
      self.clear_set_speed()
      self.events.add(EventName.buttonEnable)
      self.current_alert_types.append(ET.ENABLE)
      self.steer_diag(f"켜진 채 크루즈 메인 -> 조향만 ({CS.vEgo * 3.6:.0f} km/h)")
      return

    if not self.long_paused:
      cancel = any(be.type == ButtonType.cancel and be.pressed for be in CS.buttonEvents)
      brake = (CS.brakePressed and (not self.CS_prev.brakePressed or not CS.standstill)) or \
              (CS.regenBraking and (not self.CS_prev.regenBraking or not CS.standstill))
      ray_why = ""
      if self.ray_pedal or bolt_pedal:
        ray_why = self.pedal_long_block(CS)
        if self.ray_pedal and not ray_why and \
           hkg_pedal.gas_release_cancels(gas_prev, CS.gasPressed, True, (CS.vEgoCluster or CS.vEgo) * 3.6):
          ray_why = "accelerator let go below 30 km/h"
      if cancel or brake or ray_why:
        self.long_paused = True
        if ray_why and not (cancel or brake):
          self.pedal_block_alert(ray_why)
        cloudlog.info(f"optech cruise: speed control paused ({'CANCEL' if cancel else 'brake' if brake else ray_why}), "
                      "steering stays")
      return

    released = [be.type for be in CS.buttonEvents
                if be.type in (ButtonType.accelCruise, ButtonType.decelCruise) and not be.pressed]
    if released and (self.ray_pedal or bolt_pedal) and self.pedal_long_block(CS):
      self.pedal_block_alert(self.pedal_long_block(CS))
      cloudlog.info(f"optech cruise: pedal SET / RES ignored ({self.pedal_long_block(CS)}), steering only")
      return
    if released and not CS.brakePressed:
      if self.events.contains(ET.NO_ENTRY):
        self.current_alert_types.append(ET.NO_ENTRY)
      else:
        self.long_paused = False
        self.v_cruise_helper.initialize_v_cruise(CS, self.experimental_mode)  # SET: current speed, RES: the last one
        self.current_alert_types.append(ET.ENABLE)  # engage sound (buttonEnable on this release)
        if not self.events.contains(ET.ENABLE):
          self.events.add(EventName.buttonEnable)  # GM adds it on the RES press, not on this release: no sound before
        cloudlog.info(f"optech cruise: {'RES' if released[0] == ButtonType.accelCruise else 'SET'} -> speed control on "
                      f"at {self.v_cruise_helper.v_cruise_kph:.0f} km/h")

  def optech_stock_scc_target(self, cam_active, cam):
    """HKG > 순정 SCC 자동 감속: km/h for the car's own SCC set speed now, 0 = nothing to slow down for. The lower of
    '카메라 감속' (speedcamd's target, only while that menu is on) and '커브 자동 감속' (the planner's vision turn speed while
    a curve is handled; the planner runs it only while that menu is on)"""
    target = 0.
    if self.optech_cam_decel and cam_active and cam.targetSpeed > 0:
      target = float(cam.targetSpeed)
    ext = self.optech_sm['longitudinalPlanExt']
    ext_age = (self.optech_sm.frame - self.optech_sm.rcv_frame['longitudinalPlanExt']) * DT_CTRL
    if self.optech_sm.rcv_frame['longitudinalPlanExt'] > 0 and ext_age < 1.0 and \
       str(ext.visionTurnControllerState) != "disabled" and ext.visionTurnSpeed > 0:
      turn = float(ext.visionTurnSpeed) * CV.MS_TO_KPH
      target = min(target, turn) if target > 0 else turn
    return target

  def optech_hda_level(self, CS, cam_active, cam):
    """HKG > 카메라 구간 HUD 깜박임 (OptechHudBlink): 0 nothing, 1 '카메라 감속' handles the speed (the car's HDA 'AUTO' lit),
    2 slowing for a camera (it blinks). '카메라 감속' has to be on and openpilot has to be doing the speed: openpilot long
    with speed control on (not paused), or the car's own SCC on with HKG > 순정 SCC 자동 감속. Slowing: speedcamd's target
    under the driver's set speed (for the car's SCC while 순정 SCC 자동 감속 has lowered it: the driver's one from before)."""
    if not (self.optech_cam_decel and self.enabled):
      return 0
    if self.CP.openpilotLongitudinalControl:
      if self.long_paused:
        return 0
      ref = self.v_cruise_helper.v_cruise_kph
    elif self.stock_scc_auto and CS.cruiseState.enabled:
      cc = self.CI.CC
      ref = cc.auto_driver * cc.cluster_kph if cc.auto_active else CS.cruiseState.speed * CV.MS_TO_KPH
    else:
      return 0
    return 2 if cam_active and 0 < cam.targetSpeed < ref - 0.5 else 1

  def optech_speed_up_step(self, CS):
    """HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림 (optech_speed_up.py, as optech-hkg). openpilot long: the set
    speed goes up here while speed control is on (not paused). The car's own SCC (CAN, with SCC): the higher speed goes
    to the car controller, which presses RES+ (0 = nothing). Both settings 0: nothing at all, as before."""
    if not self.speed_up_car:
      return
    up = self.optech_speed_up
    if not up.on:
      up.hold = False
      up.gas_prev = CS.gasPressed
      if self.stock_scc_raise:
        self.CI.CC.optech_raise_kph = 0.
      return
    navi = self.optech_sm['roadLimitSpeed']
    navi_age = (self.optech_sm.frame - self.optech_sm.rcv_frame['roadLimitSpeed']) * DT_CTRL
    navi_ok = self.optech_sm.rcv_frame['roadLimitSpeed'] > 0 and navi_age < NAVI_TIMEOUT
    road_kph = float(navi.roadLimitSpeed) if navi_ok and navi.roadLimitSpeed > 0 else 0.
    lead = self.sm['radarState'].leadOne
    if not self.CP.pcmCruise:
      vch = self.v_cruise_helper
      active = self.enabled and not self.long_paused and CS.cruiseState.available and vch.v_cruise_initialized
      new = up.update(CS, active, vch.v_cruise_kph, road_kph, lead, self.is_metric, V_CRUISE_MAX)
      if active and new > vch.v_cruise_kph:
        vch.v_cruise_kph = new
        vch.v_cruise_cluster_kph = new
    elif self.stock_scc_raise:
      active = self.enabled and CS.cruiseState.enabled
      car_set = CS.cruiseState.speed * CV.MS_TO_KPH
      new = up.update(CS, active, car_set, road_kph, lead, self.is_metric, V_CRUISE_MAX)
      self.CI.CC.optech_raise_kph = new if active and new > car_set + 0.5 else 0.

  def optech_brake_resume_step(self, CS, long_on_before):
    """HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (optech_brake_resume.py, as optech-hkg): speed control the driver's
    brake paused comes back by itself (the menus say when and at what set speed). openpilot long: speed control on
    again once the panda shows controls allowed after the brake was let go (it allows them as the brake goes off, with
    HYUNDAI_PARAM_OPTECH_RESUME), with the engage sound. The car's own SCC: the car controller presses RES (the set
    speed from before braking) or SET (the current speed) until the SCC is on. Nothing without the panda flag."""
    if not self.brake_resume_car:
      return
    br = self.optech_brake_resume
    hcs = self.CI.CS
    driver_off = hcs.cruise_buttons[-1] == 4 or bool(hcs.main_buttons[-1])  # CANCEL (4) / the cruise (main) button
    op_long = self.CP.openpilotLongitudinalControl
    vch = self.v_cruise_helper
    if op_long:
      speed_on, set_kph = long_on_before, vch.v_cruise_kph
    else:
      speed_on, set_kph = CS.cruiseState.enabled, CS.cruiseState.speed * CV.MS_TO_KPH
    v_kph = (CS.vEgoCluster if CS.vEgoCluster > 0.1 else CS.vEgo) * CV.MS_TO_KPH
    v_set = float(round(v_kph)) if self.is_metric else round(v_kph * CV.KPH_TO_MPH) * CV.MPH_TO_KPH
    lead = self.sm['radarState'].leadOne
    lead_d = float(lead.dRel) if lead.status else 0.
    red = self.optech_signal_on and self.optech_signal.state == RED
    brake = CS.brakePressed or CS.regenBraking
    if brake:
      self.brake_off_frame = self.sm.frame
    want, current = br.update(self.enabled, speed_on, set_kph, brake, CS.gasPressed, v_kph, v_set, lead_d,
                              CS.steeringAngleDeg, red, driver_off)
    if not op_long:
      self.CI.CC.optech_resume = (2 if current else 1) if want > 0 else 0  # Buttons.SET_DECEL / RES_ACCEL / none
      return
    if want <= 0 or not self.long_paused or self.events.contains(ET.NO_ENTRY) or not self.panda_allowed_after_brake():
      return
    if not self.is_metric:
      want = round(want * CV.KPH_TO_MPH) * CV.MPH_TO_KPH
    self.long_paused = False
    vch.v_cruise_kph = vch.v_cruise_cluster_kph = float(clip(want, V_CRUISE_MIN, V_CRUISE_MAX))
    self.events.add(EventName.buttonEnable)  # the engage sound, as SET / RES
    self.current_alert_types.append(ET.ENABLE)
    cloudlog.info(f"optech cruise: speed control back on by itself ({br.why}) at {vch.v_cruise_kph:.0f} km/h")

  def panda_allowed_after_brake(self):
    """Every car panda reports controls allowed in a pandaStates sent after the brake was let go (2 Hz)"""
    if self.sm.rcv_frame['pandaStates'] <= self.brake_off_frame:
      return False
    return all(ps.controlsAllowed for ps in self.sm['pandaStates'] if ps.safetyModel not in IGNORED_SAFETY_MODES)

  def auto_hold_waits(self, CS):
    """HKG > 오토홀드 때 오픈파일럿 유지 on and the car's auto hold holds: speed control waits (no accel, no override)"""
    return self.auto_hold_keep and CS.brakeHoldActive

  def pedal_cruise_events(self):
    """Bolt EV comma pedal, the car's own regular cruise (gm/interface.py pedal_cruise_step): '차 크루즈가 속도를 맡고
    있어요' while it has the speed and openpilot only steers (D without its menu, or it did not take the CANCEL), and how
    long the CANCEL took into the diag record"""
    if not getattr(self, "bolt_pedal", False):
      return
    if self.enabled and self.long_paused and getattr(self.CI.CS, "pedal_cruise_hold", False):
      self.events.add(EventName.gasUnavailableDEPRECATED)
    note = getattr(self.CI, "pedal_cruise_note", None)
    if note:
      self.pedal_diag(note)

  @staticmethod
  def pedal_diag(text):
    from openpilot.selfdrive.optech.drivelog import diag_write
    diag_write("볼트 페달: " + text)

  def pedal_cruise_cancel(self, CS):
    """Bolt EV comma pedal: True while the car's own regular cruise has to go off - openpilot has the speed (SET / RES
    with the car's cruise main on start both). With openpilot off or steering only that cruise is the driver's."""
    return bool(self.enabled and not self.long_paused and CS.cruiseState.enabled)

  def pedal_long_block(self, CS):
    """comma pedal cars: why openpilot may not do the speed now ('' = it may). Kia Ray EV: ray_long_block.
    Bolt EV: not in L / one pedal mode (D only with '볼트 EV 설정 > D 모드에서도 사용', interface pedal_gear_ok) -
    steering only runs in any forward gear; or the car's own regular cruise did not take openpilot's CANCEL
    (2026-12-26, carstate pedal_cruise_stuck; before, the car's cruise main on was enough to keep the pedal off)."""
    if self.ray_pedal:
      return self.ray_long_block(CS)
    if not getattr(self, "bolt_pedal", False):
      return ""
    if not getattr(self.CI.CS, "pedal_gear_ok", True):
      return "gear not L"
    if getattr(self.CI.CS, "pedal_cruise_stuck", False):
      return "car cruise stays on"
    return ""

  def pedal_block_alert(self, why):
    """Bolt EV comma pedal: the driver wanted speed control and pedal_long_block keeps it off -> say why (one shot,
    the no-entry alert of that event while openpilot keeps steering). Ray: nothing (as before)."""
    if not getattr(self, "bolt_pedal", False):
      return
    if why == "car cruise stays on":
      self.events.add(EventName.gasUnavailableDEPRECATED)  # '차 크루즈가 꺼지지 않아요 · SET을 다시 누르세요'
    elif why == "gear not L":
      self.events.add(EventName.brakeUnavailableDEPRECATED)  # '페달 사용 중에는 기어를 L(원페달)로 두세요'
    else:
      return
    self.current_alert_types.append(ET.NO_ENTRY)

  def ray_long_block(self, CS):
    """Kia Ray EV comma pedal (carrot, optech-hkg 2026-11-30): why openpilot may not do the speed now ('' = it may).
    The stock cruise control on keeps the speed itself; outside i-pedal mode (regen 3/2/1/0) a lift-off barely slows
    the car, so speed control overshot and surged."""
    if not self.ray_pedal:
      return ""
    if CS.cruiseState.enabled:
      return "stock cruise control on"
    if not getattr(self.CI.CS, "ray_ipedal", True):
      return "not in i-pedal mode"
    return ""

  def mdps_main_arm_step(self, CS):
    """optech MDPS 저속개조: the cruise main turning on arms steering-only engage; main off or the driver's CANCEL
    (held, buttonCancel) disarms it"""
    if not self.mdps_main_engage:
      return
    main_on = CS.cruiseState.available
    if main_on and not self.mdps_main_prev:
      self.mdps_main_armed = True
    elif not main_on:
      self.mdps_main_armed = False
    if self.mdps_main_armed and EventName.buttonCancel in self.events.names:
      self.mdps_main_armed = False
      self.mdps_diag("CANCEL -> 크루즈 메인을 껐다 켤 때까지 조향 저절로 켜기 멈춤")
    self.mdps_main_prev = main_on

  def mdps_main_step(self):
    """optech MDPS 저속개조: True once the main is on (armed) and nothing has blocked an engage for 0.5 s (D, calibration
    done, ...); waits silently while something does, so no '사용 불가' alert keeps popping up"""
    if self.mdps_main_armed and not self.events.contains(ET.NO_ENTRY) and not self.events.contains(ET.ENABLE):
      self.mdps_main_wait += 1
      return self.mdps_main_wait >= int(0.5 / DT_CTRL)
    self.mdps_main_wait = 0
    return False

  def steer_no_entry(self, main_off_ok=False):
    """Any NO_ENTRY event that keeps steering only from coming on (optech_steer_engage, gear_resume_step).
    main_off_ok: the car's cruise main off is no reason (wrongCarMode; the LFA button / '자동 조향').
    GM (gm/values.gm_cruise_rule, 2026-12-13): belowEngageSpeed is no reason either - it is the lowest speed the car
    takes speed control at (5 km/h camera cars, 18 mph gateway cars), not a steering limit; SET / RES still meet it
    (update_long_pause, the car's own cruise). Hyundai: the same as before."""
    skip = set()
    if main_off_ok:
      skip.add(EventName.wrongCarMode)
    if getattr(self, "gm_rule", False):
      skip.add(EventName.belowEngageSpeed)
    return any(e not in skip and ET.NO_ENTRY in EVENTS.get(e, {}) for e in self.events.names)

  def gear_pause_step(self, CS):
    """optech (cruise button rule cars): only steering on and R - or P / N slower than 9 km/h - turns openpilot off
    quietly, before the state machine sees wrongGear / reverseGear (no '즉시 핸들 잡으세요', no sound); steering comes
    back in D (gear_resume_step). The driver's CANCEL or cruise main off while it waits ends the wait."""
    if not self.gear_pause_car:
      return
    paused_src = getattr(self, "gear_paused_src", None)
    if self.gear_paused:
      if self.state != State.disabled:
        self.gear_paused = False
      elif any(be.type == ButtonType.cancel for be in CS.buttonEvents) or \
           (not CS.cruiseState.available and paused_src not in MAIN_OFF_OK):
        self.gear_paused = False
        self.gear_diag("CANCEL / 크루즈 메인 끔 -> D 에서 조향 다시 켜기 취소")
      return
    if self.state == State.disabled:
      return
    steer_only = self.long_paused if self.CP.openpilotLongitudinalControl else not CS.cruiseState.enabled
    reverse = EventName.reverseGear in self.events.names
    if not steer_only or not (reverse or (EventName.wrongGear in self.events.names and CS.vEgo < 2.5)):
      return
    # steering from the LFA button / '자동 조향' with the car's cruise main off (optech_steer_engage hold): it comes
    # back the same way in D (the main still off is no reason to wait)
    self.gear_paused_src = self.steer_engage.src if getattr(self.CI, "optech_steer_hold", False) else None
    self.state = State.disabled
    self.gear_paused = True
    self.gear_resume_wait = 0
    self.gear_diag(f"{'R' if reverse else 'P / N'} -> 조향 조용히 멈춤 ({CS.vEgo * 3.6:.0f} km/h), D 에서 다시 켜짐")

  def gear_resume_step(self):
    """optech: True once steering was paused by R / P / N and nothing has blocked an engage for 0.5 s (D again, ...);
    waits silently while something does"""
    # LFA button / '자동 조향': the main may stay off
    no_entry = self.steer_no_entry(main_off_ok=getattr(self, "gear_paused_src", None) in MAIN_OFF_OK)
    if self.gear_paused and not no_entry and not self.events.contains(ET.ENABLE):
      self.gear_resume_wait += 1
      return self.gear_resume_wait >= int(0.5 / DT_CTRL)
    self.gear_resume_wait = 0
    return False

  @staticmethod
  def gear_diag(text):
    from openpilot.selfdrive.optech.drivelog import diag_write
    diag_write("기어: " + text)

  @staticmethod
  def mdps_diag(text):
    from openpilot.selfdrive.optech.drivelog import diag_write
    diag_write("MDPS 저속개조: " + text)

  def ray_auto_engage_step(self, CS):
    """Kia Ray EV comma pedal 오토인게이지 (RayAutoEngage, carrot AutoEngage 2): True once the car has been in D with
    nothing blocking an engage for 2 s at the start (steering only, update_long_pause). Off after the first engage."""
    if not self.ray_auto_engage:
      return False
    if CS.gearShifter != car.CarState.GearShifter.drive or self.events.contains(ET.NO_ENTRY):
      return False
    self.ray_auto_engage_frames += 1
    return self.ray_auto_engage_frames >= hkg_pedal.AUTO_ENGAGE_FRAMES

  def read_optech_steer_params(self):
    def num(key, default):
      try:
        return int(self.params.get(key, encoding="utf8") or default)
      except ValueError:
        return default
    self.optech_sr_fixed = num("SteerRatioApply", 0) / 10.
    self.optech_sr_live = min(max(num("LiveSteerRatioApply", 100), 50), 110) / 100.
    self.optech_torque_custom = num("LateralTorqueCustom", 0) > 0
    self.optech_torque_accel = max(num("LateralTorqueAccelFactor", 2500), 100) / 1000.
    self.optech_torque_friction = max(num("LateralTorqueFriction", 100), 0) / 1000.
    self.optech_signal_on = self.params.get_bool("OptechSignalEnable")
    self.optech_green_alert = self.params.get_bool("OptechGreenAlert")
    self.cam_haptic_mode = num("HapticFeedbackWhenSpeedCamera", 0)
    self.optech_cam_decel = self.params.get_bool("OptechSpeedCamDecel")  # 카메라 감속 (HKG 순정 SCC 자동 감속 uses it)
    self.optech_speed_up.read_params(self.params)  # HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림
    self.optech_brake_resume.read_params(self.params)  # HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기

  def state_control(self, CS):
    """Given the state, this function returns a CarControl packet"""

    # Update VehicleModel
    lp = self.sm['liveParameters']
    x = max(lp.stiffnessFactor, 0.1)
    sr = max(lp.steerRatio, 0.1)
    # optech 조향 탭 '조향 세부' (optech-hkg): '조향비 고정' (SteerRatioApply, 0.1 units) replaces the learned steer
    # ratio, else '실시간 조향비 적용' (LiveSteerRatioApply %) scales it. Read every 5 s, so changes apply while driving
    if self.sm.frame % 500 == 0:
      self.read_optech_steer_params()
    if self.optech_sr_fixed > 0.:
      sr = self.optech_sr_fixed
    else:
      sr *= self.optech_sr_live
    self.VM.update_params(x, sr)

    # Update Torque Params
    if self.CP.lateralTuning.which() == 'torque':
      torque_params = self.sm['liveTorqueParameters']
      if self.optech_torque_custom:
        # '토크 사용자 설정': the menu's 토크 가속 계수 / 토크 마찰 계수 instead of the learned values
        self.LaC.update_live_torque_params(self.optech_torque_accel, 0.0, self.optech_torque_friction)
      elif self.sm.all_checks(['liveTorqueParameters']) and torque_params.useParams:
        self.LaC.update_live_torque_params(torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered,
                                           torque_params.frictionCoefficientFiltered)

    lat_plan = self.sm['lateralPlan']
    long_plan = self.sm['longitudinalPlan']

    CC = car.CarControl.new_message()
    CC.enabled = self.enabled

    # Check which actuators can be enabled
    standstill = CS.vEgo <= max(self.CP.minSteerSpeed, MIN_LATERAL_CONTROL_SPEED) or CS.standstill
    CC.latActive = self.active and not CS.steerFaultTemporary and not CS.steerFaultPermanent and \
                   (not standstill or self.joystick_mode)
    CC.longActive = self.enabled and not self.events.contains(ET.OVERRIDE_LONGITUDINAL) and self.CP.openpilotLongitudinalControl \
                    and not self.long_paused and not self.auto_hold_waits(CS)  # optech: steering only while paused / auto hold

    # rick - alka
    if (self._dp_alka and self._dp_alka_active) and not standstill and CS.cruiseState.available:
      if self.sm['liveCalibration'].calStatus != log.LiveCalibrationData.Status.calibrated:
        pass
      elif CS.steerFaultTemporary or CS.steerFaultPermanent:
        pass
      elif CS.gearShifter == car.CarState.GearShifter.reverse:
        pass
      else:
        CC.latActive = True

    # rick - assist-less lane change
    if self._dp_lat_lane_change_assist_disabled:
      # de-activate
      if not CS.leftBlinker and not CS.rightBlinker:
        self._dp_lat_lane_change_assist_disabled_active = False

      # activate
      if not self._dp_lat_lane_change_assist_disabled_active and CS.steeringPressed and \
        ((CS.steeringTorque > 0 and CS.leftBlinker) or
         (CS.steeringTorque < 0 and CS.rightBlinker)):
        self._dp_lat_lane_change_assist_disabled_active = True

      if self._dp_lat_lane_change_assist_disabled_active:
        self.events.add(EventName.laneChange)
        CC.latActive = False

    # optech 2026-12-11 '깜빡이 켜면 조향 잠시 멈춤': '차선변경 최소 속도'보다 느릴 때 방향지시등을 켜는 동안
    # 조향만 멈춤 (가속·감속 그대로). ALKA 가 켠 조향도 멈춤
    if self.sm.frame % 100 == 0:
      self.blinker_pause.read_params()
    if self.blinker_pause.update(CS, DT_CTRL):
      CC.latActive = False

    # rick - vag timebomb bypass
    if self._dp_vag_timebomb_bypass:
      if not CC.latActive:
        self._dp_vag_timebomb_bypass_counter = 0
      else:
        self._dp_vag_timebomb_bypass_counter += 1

        # start warning
        if DP_VAG_TIMEBOMB_BYPASS_WARNING <= self._dp_vag_timebomb_bypass_counter < DP_VAG_TIMEBOMB_BYPASS_START:
          self.events.add(EventName.steerTimeLimit)

        # disable steering
        if self._dp_vag_timebomb_bypass_counter >= DP_VAG_TIMEBOMB_BYPASS_START:
          self.events.add(EventName.ldw)
          CC.latActive = False
          CC.longActive = False

        # reset counter
        if self._dp_vag_timebomb_bypass_counter >= DP_VAG_TIMEBOMB_BYPASS_END:
          self._dp_vag_timebomb_bypass_counter = 0

    actuators = CC.actuators
    actuators.longControlState = self.LoC.long_control_state

    # Enable blinkers while lane changing
    if self.sm['lateralPlan'].laneChangeState != LaneChangeState.off:
      CC.leftBlinker = self.sm['lateralPlan'].laneChangeDirection == LaneChangeDirection.left
      CC.rightBlinker = self.sm['lateralPlan'].laneChangeDirection == LaneChangeDirection.right

    if CS.leftBlinker or CS.rightBlinker:
      self.last_blinker_frame = self.sm.frame

    # State specific actions

    if not CC.latActive:
      self.LaC.reset()
    if not CC.longActive:
      self.LoC.reset(v_pid=CS.vEgo)

    if not self.joystick_mode:
      # accel PID loop
      pid_accel_limits = self.CI.get_pid_accel_limits(self.CP, CS.vEgo, self.v_cruise_helper.v_cruise_kph * CV.KPH_TO_MS)
      t_since_plan = (self.sm.frame - self.sm.rcv_frame['longitudinalPlan']) * DT_CTRL
      actuators.accel = self.LoC.update(CC.longActive, CS, long_plan, pid_accel_limits, t_since_plan)

      # Steering PID loop and lateral MPC
      self.desired_curvature, self.desired_curvature_rate = get_lag_adjusted_curvature(self.CP, CS.vEgo,
                                                                                       lat_plan.psis,
                                                                                       lat_plan.curvatures,
                                                                                       lat_plan.curvatureRates)
      if isinstance(self.LaC, LatControlTorque):  # torque control can use the model plan (NNFF, optech-hkg)
        actuators.steer, actuators.steeringAngleDeg, lac_log = self.LaC.update(CC.latActive, CS, self.VM, lp,
                                                                               self.last_actuators, self.steer_limited, self.desired_curvature,
                                                                               self.desired_curvature_rate, self.sm['liveLocationKalman'],
                                                                               model_data=self.sm['modelV2'])
      else:
        actuators.steer, actuators.steeringAngleDeg, lac_log = self.LaC.update(CC.latActive, CS, self.VM, lp,
                                                                               self.last_actuators, self.steer_limited, self.desired_curvature,
                                                                               self.desired_curvature_rate, self.sm['liveLocationKalman'])
      actuators.curvature = self.desired_curvature
    else:
      lac_log = log.ControlsState.LateralDebugState.new_message()
      if self.sm.rcv_frame['testJoystick'] > 0:
        if CC.longActive:
          actuators.accel = 4.0*clip(self.sm['testJoystick'].axes[0], -1, 1)

        if CC.latActive:
          steer = clip(self.sm['testJoystick'].axes[1], -1, 1)
          # max angle is 45 for angle-based cars, max curvature is 0.02
          actuators.steer, actuators.steeringAngleDeg, actuators.curvature = steer, steer * 45., steer * -0.02

        lac_log.active = self.active
        lac_log.steeringAngleDeg = CS.steeringAngleDeg
        lac_log.output = actuators.steer
        lac_log.saturated = abs(actuators.steer) >= 0.9

    if CS.steeringPressed:
      self.last_steering_pressed_frame = self.sm.frame
    recent_steer_pressed = (self.sm.frame - self.last_steering_pressed_frame)*DT_CTRL < 2.0

    # Send a "steering required alert" if saturation count has reached the limit
    if lac_log.active and not recent_steer_pressed and not self.CP.notCar:
      if self.CP.lateralTuning.which() == 'torque' and not self.joystick_mode:
        undershooting = abs(lac_log.desiredLateralAccel) / abs(1e-3 + lac_log.actualLateralAccel) > 1.2
        turning = abs(lac_log.desiredLateralAccel) > 1.0
        good_speed = CS.vEgo > 5
        max_torque = abs(self.last_actuators.steer) > 0.99 * self.LaC.steer_max  # optech '최대 조향 힘' may be > 1.0
        if undershooting and turning and good_speed and max_torque:
          lac_log.active and self.events.add(EventName.steerSaturated)
      elif lac_log.saturated:
        dpath_points = lat_plan.dPathPoints
        if len(dpath_points):
          # Check if we deviated from the path
          # TODO use desired vs actual curvature
          if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
            steering_value = actuators.steeringAngleDeg
          else:
            steering_value = actuators.steer

          left_deviation = steering_value > 0 and dpath_points[0] < -0.20
          right_deviation = steering_value < 0 and dpath_points[0] > 0.20

          if left_deviation or right_deviation:
            self.events.add(EventName.steerSaturated)

    # Ensure no NaNs/Infs
    for p in ACTUATOR_FIELDS:
      attr = getattr(actuators, p)
      # optech 2026-12-04: plain number check (as optech-hkg). isinstance(attr, typing.SupportsFloat) took 0.58 ms per
      # frame on the C2's Python 3.8 (9 fields); same answer for every field (floats yes, longControlState enum no)
      if not isinstance(attr, (int, float)):
        continue

      if not math.isfinite(attr):
        cloudlog.error(f"actuators.{p} not finite {actuators.to_dict()}")
        setattr(actuators, p, 0.0)

    return CC, lac_log

  def publish_logs(self, CS, start_time, CC, lac_log):
    """Send actuators and hud commands to the car, send controlsstate and MPC logging"""

    # Orientation and angle rates can be useful for carcontroller
    # Only calibrated (car) frame is relevant for the carcontroller
    orientation_value = list(self.sm['liveLocationKalman'].calibratedOrientationNED.value)
    if len(orientation_value) > 2:
      CC.orientationNED = orientation_value
    angular_rate_value = list(self.sm['liveLocationKalman'].angularVelocityCalibrated.value)
    if len(angular_rate_value) > 2:
      CC.angularVelocity = angular_rate_value

    # (optech: no override while speed control is paused, so the car's SCC shows off: hyundai carcontroller)
    # (and none while the car's auto hold holds with 오토홀드 때 오픈파일럿 유지: the SCC says off, as optech-hkg)
    CC.cruiseControl.override = self.enabled and not CC.longActive and self.CP.openpilotLongitudinalControl and \
                                not self.long_paused and not self.auto_hold_waits(CS)
    CC.cruiseControl.cancel = CS.cruiseState.enabled and (not self.enabled or not self.CP.pcmCruise)
    if getattr(self, "bolt_pedal", False):
      CC.cruiseControl.cancel = self.pedal_cruise_cancel(CS)
    if self.joystick_mode and self.sm.rcv_frame['testJoystick'] > 0 and self.sm['testJoystick'].buttons[0]:
      CC.cruiseControl.cancel = True

    speeds = self.sm['longitudinalPlan'].speeds
    if len(speeds):
      resume = self.enabled and CS.cruiseState.standstill and speeds[-1] > 0.1
      if self.resume_gate is not None:
        # optech (as optech-hkg d7e4e4b6a): no RES while a stopped lead is in front (optech_resume.py)
        lead = self.sm['radarState'].leadOne
        resume_ok = self.resume_gate.update(CS.cruiseState.standstill, lead.status, lead.dRel, lead.vLead)
        if resume and not resume_ok and not self.resume_gate.logged:
          from openpilot.selfdrive.optech.drivelog import diag_write
          diag_write(f"정지 중 RES 보류: 앞차={lead.status} 거리={lead.dRel:.1f} m 속도={lead.vLead:.1f} m/s "
                     f"가장 가까울 때={self.resume_gate.closest}")
          self.resume_gate.logged = True
        resume = resume and resume_ok
      CC.cruiseControl.resume = resume

    hudControl = CC.hudControl
    hudControl.setSpeed = float(self.v_cruise_helper.v_cruise_cluster_kph * CV.KPH_TO_MS)
    hudControl.speedVisible = self.enabled
    hudControl.lanesVisible = self.enabled
    hudControl.leadVisible = self.sm['longitudinalPlan'].hasLead

    hudControl.rightLaneVisible = True
    hudControl.leftLaneVisible = True

    recent_blinker = (self.sm.frame - self.last_blinker_frame) * DT_CTRL < 5.0  # 5s blinker cooldown
    ldw_allowed = self.is_ldw_enabled and CS.vEgo > LDW_MIN_SPEED and not recent_blinker \
                  and not CC.latActive and self.sm['liveCalibration'].calStatus == log.LiveCalibrationData.Status.calibrated

    model_v2 = self.sm['modelV2']
    desire_prediction = model_v2.meta.desirePrediction
    if len(desire_prediction) and ldw_allowed:
      right_lane_visible = model_v2.laneLineProbs[2] > 0.5
      left_lane_visible = model_v2.laneLineProbs[1] > 0.5
      l_lane_change_prob = desire_prediction[Desire.laneChangeLeft]
      r_lane_change_prob = desire_prediction[Desire.laneChangeRight]

      lane_lines = model_v2.laneLines
      l_lane_close = left_lane_visible and (lane_lines[1].y[0] > -(1.08 + CAMERA_OFFSET))
      r_lane_close = right_lane_visible and (lane_lines[2].y[0] < (1.08 - CAMERA_OFFSET))

      hudControl.leftLaneDepart = bool(l_lane_change_prob > LANE_DEPARTURE_THRESHOLD and l_lane_close)
      hudControl.rightLaneDepart = bool(r_lane_change_prob > LANE_DEPARTURE_THRESHOLD and r_lane_close)

    if hudControl.rightLaneDepart or hudControl.leftLaneDepart:
      self.events.add(EventName.ldw)

    # optech '과속 단속 알림' (HapticFeedbackWhenSpeedCamera, optech-hkg): from the moment the camera slowdown starts
    # (speedcamd 'active'). 1 / 2: Hyundai LKAS lane warning (steering wheel / cluster; carcontroller reads both lane
    # departs as this) for 1 s, a 0.5 s pause, 1 s again (optech_speed_cam_haptic; was 3 s + 2 s + 3 s until
    # 2026-12-17, like optech-hkg 9e7ad940f). 3: an alert on the screen (every brand)
    self.optech_sm.update(0)
    cam = self.optech_sm['optechSpeedCam']
    cam_age = (self.optech_sm.frame - self.optech_sm.rcv_frame['optechSpeedCam']) * DT_CTRL
    cam_active = self.optech_sm.rcv_frame['optechSpeedCam'] > 0 and cam_age < 1.0 and bool(cam.active)
    if cam_active and not self.cam_active_prev:
      self.cam_alert_end = self.sm.frame + SPEED_CAMERA_HAPTIC_FRAMES
      if self.cam_haptic_mode == 3:
        self.events.add(EventName.geofenceDEPRECATED)  # '앞에 과속 단속 카메라가 있어요'
    self.cam_active_prev = cam_active
    if self.stock_scc_auto:
      self.CI.CC.optech_auto_kph = self.optech_stock_scc_target(cam_active, cam)
    if self.hud_hda_car:
      self.CI.CC.optech_hda = self.optech_hda_level(CS, cam_active, cam)
    if self.sm.frame < self.cam_alert_end and self.cam_haptic_mode in (1, 2):
      if speed_camera_haptic(self.cam_alert_end - self.sm.frame):
        hudControl.leftLaneDepart = True
        hudControl.rightLaneDepart = True

    clear_event_types = set()
    if ET.WARNING not in self.current_alert_types:
      clear_event_types.add(ET.WARNING)
    if self.enabled:
      clear_event_types.add(ET.NO_ENTRY)

    alerts = self.events.create_alerts(self.current_alert_types, [self.CP, CS, self.sm, self.is_metric, self.soft_disable_timer])
    self.AM.add_many(self.sm.frame, alerts)
    current_alert = self.AM.process_alerts(self.sm.frame, clear_event_types)
    if current_alert:
      hudControl.visualAlert = current_alert.visual_alert

    # optech '운전자 모니터링' red alert (awareness < 0, 기본 사용 / 경도 사용; optech-hkg 597c59ab1, spst 2026-12-13):
    # forceDecel only reaches the openpilot longitudinal planner, so a Hyundai / Kia car on its own SCC kept its speed.
    # The Hyundai car controller then presses SET- until the car's set speed is the SCC's lowest (30 km/h / 20 mph). It
    # stays low after the alert; the driver raises it again. The SCC can't go below that, so this does not stop the car
    if getattr(self.CI.CC, "dm_slow_ok", False):
      self.CI.CC.optech_dm_slow = self.enabled and (not NO_IR_CTRL or DM_LITE) and \
                                  self.sm['driverMonitoringState'].awarenessStatus < 0.

    if not self.read_only and self.initialized:
      # send car controls over can
      now_nanos = self.can_log_mono_time if REPLAY else int(time.monotonic() * 1e9)
      self.last_actuators, can_sends = self.CI.apply(CC, now_nanos)
      self.pm.send('sendcan', can_list_to_can_capnp(can_sends, msgtype='sendcan', valid=CS.canValid))
      CC.actuatorsOutput = self.last_actuators
      if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
        self.steer_limited = abs(CC.actuators.steeringAngleDeg - CC.actuatorsOutput.steeringAngleDeg) > \
                             STEER_ANGLE_SATURATION_THRESHOLD
      else:
        self.steer_limited = abs(CC.actuators.steer - CC.actuatorsOutput.steer) > 1e-2

    dm_decel = (not NO_IR_CTRL or DM_LITE) and self.sm['driverMonitoringState'].awarenessStatus < 0.
    force_decel = dm_decel or (self.state == State.softDisabling)

    # Curvature & Steering angle
    lp = self.sm['liveParameters']

    steer_angle_without_offset = math.radians(CS.steeringAngleDeg - lp.angleOffsetDeg)
    curvature = -self.VM.calc_curvature(steer_angle_without_offset, CS.vEgo, lp.roll)

    # controlsState
    dat = messaging.new_message('controlsState')
    dat.valid = CS.canValid
    controlsState = dat.controlsState
    if current_alert:
      controlsState.alertText1 = current_alert.alert_text_1
      controlsState.alertText2 = current_alert.alert_text_2
      controlsState.alertSize = current_alert.alert_size
      controlsState.alertStatus = current_alert.alert_status
      controlsState.alertBlinkingRate = current_alert.alert_rate
      controlsState.alertType = current_alert.alert_type
      controlsState.alertSound = current_alert.audible_alert

    controlsState.longitudinalPlanMonoTime = self.sm.logMonoTime['longitudinalPlan']
    controlsState.lateralPlanMonoTime = self.sm.logMonoTime['lateralPlan']
    controlsState.enabled = self.enabled
    controlsState.active = self.active
    controlsState.curvature = curvature
    controlsState.desiredCurvature = self.desired_curvature
    # rick - deprecated
    # controlsState.desiredCurvatureRate = self.desired_curvature_rate
    controlsState.state = self.state
    controlsState.engageable = not self.events.contains(ET.NO_ENTRY)
    controlsState.longControlState = self.LoC.long_control_state
    controlsState.vPid = float(self.LoC.v_pid)
    controlsState.vCruise = float(self.v_cruise_helper.v_cruise_kph)
    controlsState.vCruiseCluster = float(self.v_cruise_helper.v_cruise_cluster_kph)
    controlsState.upAccelCmd = float(self.LoC.pid.p)
    controlsState.uiAccelCmd = float(self.LoC.pid.i)
    controlsState.ufAccelCmd = float(self.LoC.pid.f)
    controlsState.cumLagMs = -self.rk.remaining * 1000.
    controlsState.startMonoTime = int(start_time * 1e9)
    controlsState.forceDecel = bool(force_decel)
    controlsState.canErrorCounter = self.can_rcv_cum_timeout_counter
    controlsState.experimentalMode = self.experimental_mode

    lat_tuning = self.CP.lateralTuning.which()
    if self.joystick_mode:
      controlsState.lateralControlState.debugState = lac_log
    elif self.CP.steerControlType == car.CarParams.SteerControlType.angle:
      controlsState.lateralControlState.angleState = lac_log
    elif lat_tuning == 'pid':
      controlsState.lateralControlState.pidState = lac_log
    elif lat_tuning == 'torque':
      controlsState.lateralControlState.torqueState = lac_log
    elif lat_tuning == 'indi':
      controlsState.lateralControlState.indiState = lac_log
    elif lat_tuning == 'lqr':
      controlsState.lateralControlState.lqrState = lac_log

    self.pm.send('controlsState', dat)

    # controlsState
    dat = messaging.new_message('controlsStateExt')
    dat.valid = CS.canValid
    controlsStateExt = dat.controlsStateExt
    controlsStateExt.alkaActive = self._dp_alka_active
    controlsStateExt.alkaEnabled = self._dp_alka
    tpms = getattr(self.CI.CS, 'tpms', None) if self.CI.CS is not None else None
    if tpms is not None:
      controlsStateExt.tpmsFl, controlsStateExt.tpmsFr, controlsStateExt.tpmsRl, controlsStateExt.tpmsRr = [float(v) for v in tpms]
    controlsStateExt.trafficState = int(self.optech_signal.state)
    self.pm.send('controlsStateExt', dat)

    # carState
    car_events = self.events.to_msg()
    cs_send = messaging.new_message('carState')
    cs_send.valid = CS.canValid
    cs_send.carState = CS
    cs_send.carState.events = car_events
    self.pm.send('carState', cs_send)

    # carEvents - logged every second or on change
    if (self.sm.frame % int(1. / DT_CTRL) == 0) or (self.events.names != self.events_prev):
      ce_send = messaging.new_message('carEvents', len(self.events))
      ce_send.carEvents = car_events
      self.pm.send('carEvents', ce_send)
    self.events_prev = self.events.names.copy()

    # carParams - logged every 50 seconds (> 1 per segment)
    if (self.sm.frame % int(50. / DT_CTRL) == 0):
      cp_send = messaging.new_message('carParams')
      cp_send.carParams = self.CP
      self.pm.send('carParams', cp_send)

    # carControl
    cc_send = messaging.new_message('carControl')
    cc_send.valid = CS.canValid
    cc_send.carControl = CC
    self.pm.send('carControl', cc_send)

    # copy CarControl to pass to CarInterface on the next iteration
    self.CC = CC

  def step(self):
    start_time = time.monotonic()
    self.prof.checkpoint("Ratekeeper", ignore=True)

    self.is_metric = self.params.get_bool("IsMetric")
    self.experimental_mode = self.params.get_bool("ExperimentalMode") and self.CP.openpilotLongitudinalControl
    # rick - we should disable experimental mode on radarless car w/ 0.8.13 model
    if self.CP.radarUnavailable and self.dp_0813:
      self.experimental_mode = False

    # Sample data from sockets and get a carState
    CS = self.data_sample()
    cloudlog.timestamp("Data sampled")
    self.prof.checkpoint("Sample")

    self.update_events(CS)
    cloudlog.timestamp("Events updated")

    if not self.read_only and self.initialized:
      # Update control state
      self.state_transition(CS)
      self.prof.checkpoint("State transition")

    # Compute actuators (runs PID loops and lateral MPC)
    CC, lac_log = self.state_control(CS)

    self.prof.checkpoint("State Control")

    # Publish data
    self.publish_logs(CS, start_time, CC, lac_log)
    self.prof.checkpoint("Sent")

    self.CS_prev = CS

  def controlsd_thread(self):
    while True:
      self.step()
      self.rk.monitor_time()
      self.prof.display()


def main(sm=None, pm=None, logcan=None):
  controls = Controls(sm, pm, logcan)
  controls.controlsd_thread()


if __name__ == "__main__":
  main()
