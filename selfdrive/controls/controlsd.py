#!/usr/bin/env python3
import os
import math
import time

from cereal import car, log
from common.numpy_fast import clip, interp
from common.realtime import sec_since_boot, config_realtime_process, Priority, Ratekeeper, DT_CTRL
from common.profiler import Profiler
from common.params import Params, put_nonblocking
import cereal.messaging as messaging
from common.conversions import Conversions as CV
from panda import ALTERNATIVE_EXPERIENCE
from selfdrive.swaglog import cloudlog
from selfdrive.carrot.tools.drivelog import diag_write
from selfdrive.version import is_tested_branch, get_short_branch
from selfdrive.boardd.boardd import can_list_to_can_capnp
from selfdrive.car.car_helpers import get_car, get_startup_event, get_one_can
from selfdrive.controls.lib.lateral_planner import CAMERA_OFFSET
from selfdrive.controls.lib.drive_helpers import VCruiseHelper, get_lag_adjusted_curvature
from selfdrive.controls.lib.latcontrol import LatControl, MIN_LATERAL_CONTROL_SPEED
from selfdrive.controls.lib.longcontrol import LongControl
from selfdrive.controls.lib.latcontrol_pid import LatControlPID
from selfdrive.controls.lib.latcontrol_indi import LatControlINDI
from selfdrive.controls.lib.latcontrol_lqr import LatControlLQR
from selfdrive.controls.lib.latcontrol_angle import LatControlAngle, STEER_ANGLE_SATURATION_THRESHOLD
from selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from selfdrive.controls.lib.events import Events, ET, EVENTS
from selfdrive.controls.lib.alertmanager import AlertManager, set_offroad_alert
from selfdrive.controls.lib.vehicle_model import VehicleModel
from selfdrive.locationd.calibrationd import Calibration
from selfdrive.hardware import HARDWARE, TICI, EON
from selfdrive.manager.process_config import managed_processes
from selfdrive.controls.lib.cruise_helper import CruiseHelper, engage_long_user
from selfdrive.controls.lib.optech_resume import StandstillResumeGate
from selfdrive.controls.lib.blinker_steer_pause import BlinkerSteerPause
from selfdrive.controls.lib.optech_steer_engage import SteerEngage, MAIN_OFF_OK, SRC_GEAR, SRC_LFA, SRC_MAIN

GearShifter = car.CarState.GearShifter

SOFT_DISABLE_TIME = 3  # seconds
LDW_MIN_SPEED = 31 * CV.MPH_TO_MS
LANE_DEPARTURE_THRESHOLD = 0.1

REPLAY = "REPLAY" in os.environ
SIMULATION = "SIMULATION" in os.environ
NOSENSOR = "NOSENSOR" in os.environ
IGNORE_PROCESSES = {"uploader", "drivelog", "deleter", "loggerd", "logmessaged", "tombstoned", "statsd",
                    "logcatd", "proclogd", "clocksd", "updated", "timezoned", "manage_athenad", "laikad"} | \
                   {k for k, v in managed_processes.items() if not v.enabled}
# GPS programs never stop openpilot (user 2026-12-06: GPS는 주행에 영향을 주면 안 됨): only one of ubloxd / gpsd runs on
# EON / C2 (process_config.py gps_not_run) and optech_gps picks which
GPS_PROCESSES = {"ubloxd", "gpsd", "optech_gps"}

ThermalStatus = log.DeviceState.ThermalStatus
State = log.ControlsState.OpenpilotState
PandaType = log.PandaState.PandaType
Desire = log.LateralPlan.Desire
XState = log.LongitudinalPlan.XState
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


class Controls:
  def __init__(self, sm=None, pm=None, can_sock=None, CI=None):
    config_realtime_process(4 if TICI else 3, Priority.CTRL_HIGH)

    # Ensure the current branch is cached, otherwise the first iteration of controlsd lags
    self.branch = get_short_branch("")

    # Setup sockets
    self.pm = pm
    if self.pm is None:
      self.pm = messaging.PubMaster(['sendcan', 'controlsState', 'carState',
                                     'carControl', 'carEvents', 'carParams'])

    self.camera_packets = ["roadCameraState", "driverCameraState"]
    if TICI:
      self.camera_packets.append("wideRoadCameraState")

    self.can_sock = can_sock
    if can_sock is None:
      can_timeout = None if os.environ.get('NO_CAN_TIMEOUT', False) else 20
      self.can_sock = messaging.sub_sock('can', timeout=can_timeout)

    if TICI:
      self.log_sock = messaging.sub_sock('androidLog')

    self.params = Params()
    self.sm = sm
    if self.sm is None:
      ignore = ['testJoystick']
      if SIMULATION:
        ignore += ['driverCameraState', 'managerState']
      if True: #self.params.get_bool('WideCameraOnly'):
        ignore += ['roadCameraState']
      self.sm = messaging.SubMaster(['deviceState', 'pandaStates', 'peripheralState', 'modelV2', 'liveCalibration',
                                     'driverMonitoringState', 'longitudinalPlan', 'lateralPlan', 'liveLocationKalman',
                                     'managerState', 'liveParameters', 'radarState', 'liveTorqueParameters', 'testJoystick', 'roadLimitSpeed'] + self.camera_packets,
                                    ignore_alive=ignore, ignore_avg_freq=['radarState', 'longitudinalPlan', 'testJoystick', 'driverMonitoringState'])

    if CI is None:
      # wait for one pandaState and one CAN packet
      print("Waiting for CAN messages...")
      get_one_can(self.can_sock)

      self.CI, self.CP = get_car(self.can_sock, self.pm.sock['sendcan'])
    else:
      self.CI, self.CP = CI, CI.CP

    self.joystick_mode = self.params.get_bool("JoystickDebugMode") or (self.CP.notCar and sm is None)

    # set alternative experiences from parameters
    self.disengage_on_accelerator = self.params.get_bool("DisengageOnAccelerator")
    self.CP.alternativeExperience = 0
    if not self.disengage_on_accelerator:
      self.CP.alternativeExperience |= ALTERNATIVE_EXPERIENCE.DISABLE_DISENGAGE_ON_GAS

    if self.CP.dashcamOnly and self.params.get_bool("DashcamOverride"):
      self.CP.dashcamOnly = False

    # read params
    self.is_metric = self.params.get_bool("IsMetric")
    self.is_ldw_enabled = self.params.get_bool("IsLdwEnabled")
    openpilot_enabled_toggle = self.params.get_bool("OpenpilotEnabledToggle")
    passive = self.params.get_bool("Passive") or not openpilot_enabled_toggle

    # detect sound card presence and ensure successful init
    sounds_available = HARDWARE.get_sound_card_online()

    car_recognized = self.CP.carName != 'mock'

    controller_available = self.CI.CC is not None and not passive and not self.CP.dashcamOnly
    self.read_only = not car_recognized or not controller_available or self.CP.dashcamOnly
    if self.read_only:
      safety_config = car.CarParams.SafetyConfig.new_message()
      safety_config.safetyModel = car.CarParams.SafetyModel.noOutput
      self.CP.safetyConfigs = [safety_config]

    #if is_tested_branch():
    #  self.CP.experimentalLongitudinalAvailable = False

    # Write CarParams for radard
    cp_bytes = self.CP.to_bytes()
    self.params.put("CarParams", cp_bytes)
    put_nonblocking("CarParamsCache", cp_bytes)
    put_nonblocking("CarParamsPersistent", cp_bytes)

    # cleanup old params
    if not self.CP.experimentalLongitudinalAvailable:
      self.params.delete("ExperimentalLongitudinalEnabled")
    if not self.CP.openpilotLongitudinalControl:
      self.params.delete("ExperimentalMode")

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
    elif self.CP.lateralTuning.which() == 'lqr':  # optech 조향 방식 LQR
      self.LaC = LatControlLQR(self.CP, self.CI)
    elif self.CP.lateralTuning.which() == 'torque':
      self.LaC = LatControlTorque(self.CP, self.CI)

    self.initialized = False
    self.state = State.disabled
    self.enabled = False
    self.active = False
    self.can_rcv_timeout = False
    self.soft_disable_timer = 0
    self.mismatch_counter = 0
    self.cruise_mismatch_counter = 0
    self.can_rcv_timeout_counter = 0
    self.can_rcv_timeout_streak = 0  # frames in a row without CAN (optech 2026-12-14, see below)
    self.last_blinker_frame = 0
    self.blinker_pause = BlinkerSteerPause(self.params)  # optech '깜빡이 켜면 조향 잠시 멈춤' (기본 꺼짐)
    self.last_steering_pressed_frame = 0
    self.distance_traveled = 0
    self.last_functional_fan_frame = 0
    self.events_prev = []
    self.current_alert_types = [ET.PERMANENT]
    self.logged_comm_issue = None
    self.logged_radar_fault = None
    # optech (2026-11-27, Soul EV SK3 tester): the services whose problems raise commIssue. liveTorqueParameters is left
    # out: torqued marks its message invalid whenever one of its own inputs (carControl / carState / liveLocationKalman)
    # is a little late - on a busy C2 (cpu 92 %) that happened twice in one commute ('즉시 운전하세요 / 기기 내부 통신
    # 문제' for 1-3 s) and 12 times in older drives. The torque params are only applied while that message passes its
    # checks (Update Torque Params below), so a late or invalid one just keeps the last learned values. Logged to diag.
    self.comm_services = [s for s in self.sm.alive.keys() if s != 'liveTorqueParameters']
    self.logged_torque_issue = None
    self.torque_issue_log_frame = -1000
    self.not_running = set()
    self.last_step_t = 0.
    self.prof_gap_max = 0.
    self.prof_gaps = 0
    self.last_actuators = car.CarControl.Actuators.new_message()
    self.steer_limited = False
    self.desired_curvature = 0.0
    self.desired_curvature_rate = 0.0
    self.experimental_mode = False
    self.v_cruise_helper = VCruiseHelper(self.CP)

    #ajouatom
    self.cruise_helper = CruiseHelper()
    self.resume_gate = StandstillResumeGate()
    self.debugText1 = ""
    self.debugText2 = ""
    self.pcmLongSpeed = 100.0
    self.cruiseButtonCounter = 0
    self.enableAutoEngage = int(Params().get("EnableAutoEngage")) if self.CP.openpilotLongitudinalControl else 0
    self.autoEngageCounter = 200
    # Kia Ray EV comma pedal, carrot's 오토인게이지 (the Ray menu, 2026-11-30): steering comes on by itself 2 s after D at
    # the start, speed control stays with SET / RES (carrot AutoEngage 2: steering on + cruise standby)
    from selfdrive.car.hyundai.pedal import AUTO_ENGAGE_PARAM, is_ray_pedal
    self.ray_pedal = self.CP.carName == "hyundai" and is_ray_pedal(self.CP)
    self.cruise_helper.gap_menu_live = self.ray_pedal  # no GAP button: 주행 탭 '차간 거리' applies while driving
    if self.ray_pedal and Params().get_bool(AUTO_ENGAGE_PARAM):
      self.enableAutoEngage = 1
    self.ray_gas_prev = False
    # K5 JF 2016-2019 with openpilot long (2026-12-04 tester, SCC2 long mod): gas with speed control off, see update
    from selfdrive.car.hyundai.values import CAR as HKG_CAR
    self.k5jf_long = self.CP.carName == "hyundai" and self.CP.carFingerprint == HKG_CAR.KIA_K5_JF and \
                     self.CP.openpilotLongitudinalControl
    self.k5jf_lau_prev = 0  # speed control state (longActiveUser) one frame ago, see k5jf_main_first
    # MDPS 저속개조 (2026-12-04, Niro HEV tester; OPKR's way, its canlogs: steering 3.5-40 km/h with the cruise main
    # only, SET never pressed). Stock SCC cars already engage steering only on the cruise main's rising edge
    # (interfaces.py pcmEnable) - but only at that instant: main pressed in P / during calibration, or any disengage
    # later (R gear, a fault) left steering off until the main was pressed again. Here, like OPKR: while the main is
    # on, steering comes back by itself 0.5 s after nothing blocks it. The driver's CANCEL (long press) or main off
    # stops that until the next main off -> on.
    from selfdrive.car.hyundai.values import HyundaiFlags
    self.mdps_main_engage = self.CP.carName == "hyundai" and bool(self.CP.flags & HyundaiFlags.MDPS_BUS1.value)
    self.mdps_main_armed = False
    self.mdps_main_prev = False
    self.mdps_main_wait = 0
    # 2026-12-13 how steering comes on, every car (optech_steer_engage.py): SCC2 long mod / Ray pedal cruise main =
    # steering only, '조향 버튼으로 조향 켜기' (the LFA button), '자동 인게이지' (steering only 2 s after D; since 12-15
    # also back in D after P / R / N, carrot's way)
    is_hkg = self.CP.carName == "hyundai"
    self.steer_engage = SteerEngage(self.CP,
                                    steer_button=is_hkg and bool(self.CP.flags & HyundaiFlags.STEER_BUTTON.value),
                                    auto_steer=is_hkg and Params().get_bool("OptechAutoSteer"),
                                    scc2_long=is_hkg and self.CP.openpilotLongitudinalControl and self.CP.sccBus == 2,
                                    ray_pedal=self.ray_pedal)
    if self.steer_engage.auto_on:
      self.enableAutoEngage = 0  # '자동 인게이지' replaces apilot's 오토인게이지 (steering only instead of both)
    self.right_lane_visible = False
    self.left_lane_visible = False

    # TODO: no longer necessary, aside from process replay
    self.sm['liveParameters'].valid = True

    self.startup_event = get_startup_event(car_recognized, controller_available, len(self.CP.carFw) > 0)

    if not sounds_available:
      self.events.add(EventName.soundsUnavailable, static=True)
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
    # sections timed every frame; write_profile() puts the average per frame into /data/drivelog/diag.txt every 30 s
    self.prof = Profiler(True)
    self.prof_frames = 0
    self.prof_max = 0.

  def set_initial_state(self):
    if REPLAY:
      controls_state = Params().get("ReplayControlsState")
      if controls_state is not None:
        controls_state = log.ControlsState.from_bytes(controls_state)
        self.v_cruise_helper.v_cruise_kph = controls_state.vCruise

      if self.sm['pandaStates'][0].controlsAllowed:
        self.state = State.enabled

  def update_events(self, CS):
    """Compute carEvents from carState"""

    self.events.clear()
    # how steering comes on (optech_steer_engage): the driver's buttons and the car's cruise main, every frame
    self.steer_engage.update(CS, self.car_main_on(CS), self.enabled)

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

    # Block resume if cruise never previously enabled
    resume_pressed = any(be.type in (ButtonType.accelCruise, ButtonType.resumeCruise) for be in CS.buttonEvents)
    if not self.CP.pcmCruise and not self.v_cruise_helper.v_cruise_initialized and resume_pressed:
      self.events.add(EventName.resumeBlocked)

    # Disable on rising edge of accelerator or brake. Also disable on brake when speed > 0
    if (CS.gasPressed and not self.CS_prev.gasPressed and self.disengage_on_accelerator) or \
      (CS.brakePressed and (not self.CS_prev.brakePressed or not CS.standstill)) or \
      (CS.regenBraking and (not self.CS_prev.regenBraking or not CS.standstill)):
      #self.events.add(EventName.pedalPressed)
      pass
    #if CS.brakePressed and CS.standstill:
    #  self.events.add(EventName.preEnableStandstill)

    if CS.gasPressed:
      self.events.add(EventName.gasPressedOverride)

    if not self.CP.notCar:
      self.events.add_from_msg(self.sm['driverMonitoringState'].events)

    # Add car events, ignore if CAN isn't valid
    if CS.canValid:
      self.events.add_from_msg(CS.events)

    # '조향 버튼으로 조향 켜기': the LFA button with steering only on turns it off (speed control on: nothing); CANCEL
    # held 0.4 s turns steering from the LFA button / '자동 인게이지' off also with the car's cruise main off
    steer_off = self.steer_engage.off_request(self.enabled, self.cruise_helper.longActiveUser)
    if steer_off:
      self.events.add(EventName.buttonCancel)
      diag_write(f"cruise: {steer_off} with steering only on -> off ({CS.vEgo * 3.6:.0f} km/h)")

    # Create events for battery, temperature, disk space, and memory
    if EON and (self.sm['peripheralState'].pandaType != PandaType.uno) and \
       self.sm['deviceState'].batteryPercent < 1 and self.sm['deviceState'].chargingError:
      # at zero percent battery, while discharging, OP should not allowed
      #self.events.add(EventName.lowBattery)
      pass
    if self.sm['deviceState'].thermalStatus >= ThermalStatus.red:
      self.events.add(EventName.overheat)
    # optech (2026-11-26): only from a real deviceState. With thermald stopped nothing arrives and the default 0 showed
    # '저장 공간 부족 100% 사용 중' although the storage was fine (processNotRunning / commIssue name the real problem)
    if self.sm.rcv_frame['deviceState'] and self.sm['deviceState'].freeSpacePercent < 7 and not SIMULATION:
      # under 7% of space free no enable allowed
      self.events.add(EventName.outOfSpace)
    # TODO: make tici threshold the same
    if self.sm['deviceState'].memoryUsagePercent > (90 if TICI else 65) and not SIMULATION:
      self.events.add(EventName.lowMemory)

    # TODO: enable this once loggerd CPU usage is more reasonable
    #cpus = list(self.sm['deviceState'].cpuUsagePercent)
    #if max(cpus, default=0) > 95 and not SIMULATION:
    #  self.events.add(EventName.highCpuUsage)

    # Alert if fan isn't spinning for 5 seconds
    if self.sm['peripheralState'].pandaType in (PandaType.uno, PandaType.dos):
      if self.sm['peripheralState'].fanSpeedRpm == 0 and self.sm['deviceState'].fanSpeedPercentDesired > 50:
        if (self.sm.frame - self.last_functional_fan_frame) * DT_CTRL > 5.0:
          self.events.add(EventName.fanMalfunction)
      else:
        self.last_functional_fan_frame = self.sm.frame

    # Handle calibration status
    cal_status = self.sm['liveCalibration'].calStatus
    if cal_status != Calibration.CALIBRATED:
      if cal_status == Calibration.UNCALIBRATED:
        self.events.add(EventName.calibrationIncomplete)
      else:
        self.events.add(EventName.calibrationInvalid)

    # Handle lane change
    desireEvent = self.sm['lateralPlan'].desireEvent
    if desireEvent != 0:
      self.events.add(desireEvent)
    #if self.sm['lateralPlan'].laneChangeState == LaneChangeState.preLaneChange:
    #  direction = self.sm['lateralPlan'].laneChangeDirection
    #  md = self.sm['modelV2']
    #  left_road_edge = -md.roadEdges[0].y[0]
    #  right_road_edge = md.roadEdges[1].y[0]

    #  if (CS.leftBlindspot and direction == LaneChangeDirection.left) or \
    #     (CS.rightBlindspot and direction == LaneChangeDirection.right):
    #    self.events.add(EventName.laneChangeBlocked)
    #  elif ((left_road_edge < 3.5) and direction == LaneChangeDirection.left) or \
    #     ((right_road_edge < 3.5) and direction == LaneChangeDirection.right):
    #    if CS.vEgo > 30.0 * CV.KPH_TO_MS:
    #      self.events.add(EventName.laneChangeBlocked)
    #  else:
    #    if direction == LaneChangeDirection.left:
    #      self.events.add(EventName.preLaneChangeLeft)
    #    else:
    #      self.events.add(EventName.preLaneChangeRight)
    #elif self.sm['lateralPlan'].laneChangeState in (LaneChangeState.laneChangeStarting,
    #                                                LaneChangeState.laneChangeFinishing):
    #  self.events.add(EventName.laneChange)


    for i, pandaState in enumerate(self.sm['pandaStates']):
      # All pandas must match the list of safetyConfigs, and if outside this list, must be silent or noOutput
      if i < len(self.CP.safetyConfigs):
        safety_mismatch = pandaState.safetyModel != self.CP.safetyConfigs[i].safetyModel or \
                          pandaState.safetyParam != self.CP.safetyConfigs[i].safetyParam or \
                          pandaState.alternativeExperience != self.CP.alternativeExperience
      else:
        safety_mismatch = pandaState.safetyModel not in IGNORED_SAFETY_MODES

      if safety_mismatch or self.mismatch_counter >= 200:
        self.events.add(EventName.controlsMismatch)

      if log.PandaState.FaultType.relayMalfunction in pandaState.faults:
        self.events.add(EventName.relayMalfunction)

    # Handle HW and system malfunctions
    # Order is very intentional here. Be careful when modifying this.
    # All events here should at least have NO_ENTRY and SOFT_DISABLE.
    num_events = len(self.events)

    #not_running = {p.name for p in self.sm['managerState'].processes if not p.running and p.shouldBeRunning}
    #if self.sm.rcv_frame['managerState'] and (not_running - IGNORE_PROCESSES):
    #  self.events.add(EventName.processNotRunning)
    #else:
    #  if not SIMULATION and not self.rk.lagging:
    #    if not self.sm.all_alive(self.camera_packets):
    #      self.events.add(EventName.cameraMalfunction)
    #    elif not self.sm.all_freq_ok(self.camera_packets):
    #      self.events.add(EventName.cameraFrameRate)
    #if self.rk.lagging:
    #  self.events.add(EventName.controlsdLagging)
    if len(self.sm['radarState'].radarErrors) or not self.sm.all_checks(['radarState']):
      #print("radarFault: ######################")
      self.events.add(EventName.radarFault)
      radar_diag = (list(self.sm['radarState'].radarErrors), self.sm.valid['radarState'], self.sm.alive['radarState'])
      if radar_diag != self.logged_radar_fault:
        diag_write(f"radarFault errors={radar_diag[0]} valid={radar_diag[1]} alive={radar_diag[2]}")
        self.logged_radar_fault = radar_diag
    else:
      self.logged_radar_fault = None
    if not self.sm.valid['pandaStates']:
      self.events.add(EventName.usbError)
    if CS.canTimeout:
      self.events.add(EventName.canBusMissing)
    elif not CS.canValid:
      self.events.add(EventName.canError)

    # generic catch-all. ideally, a more specific event should be added above instead
    has_disable_events = self.events.any(ET.NO_ENTRY) and (self.events.any(ET.SOFT_DISABLE) or self.events.any(ET.IMMEDIATE_DISABLE))
    no_system_errors = (not has_disable_events) or (len(self.events) == num_events)
    if (not self.sm.all_checks(self.comm_services) or self.can_rcv_timeout) and no_system_errors:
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
        'can_rcv_timeout': self.can_rcv_timeout,
      }
      if logs != self.logged_comm_issue:
        cloudlog.event("commIssue", error=True, **logs)
        diag_write("commIssue " + " ".join(f"{k}={v}" for k, v in logs.items() if v))
        self.logged_comm_issue = logs
    else:
      self.logged_comm_issue = None

    # liveTorqueParameters: no event (see comm_services), but keep it visible in the diag log
    torque_issue = None
    if self.initialized and not self.sm.all_checks(['liveTorqueParameters']):
      torque_issue = (self.sm.valid['liveTorqueParameters'], self.sm.alive['liveTorqueParameters'],
                      self.sm.freq_ok['liveTorqueParameters'])
    if torque_issue != self.logged_torque_issue:
      # at most one line per 10 s (the flags can flip at torqued's 4 Hz)
      if torque_issue is not None and self.sm.frame - self.torque_issue_log_frame >= 1000:
        diag_write("liveTorqueParameters not ok (no warning, last learned values kept): valid={} alive={} freq_ok={}".format(*torque_issue))
        self.torque_issue_log_frame = self.sm.frame
      self.logged_torque_issue = torque_issue

    if not self.sm['liveParameters'].valid:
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

    if TICI:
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
    if not SIMULATION:
      #if not NOSENSOR:
      #  if not self.sm['liveLocationKalman'].gpsOK and (self.distance_traveled > 1000):
      #    # Not show in first 1 km to allow for driving out of garage. This event shows after 5 minutes
      #    self.events.add(EventName.noGps)
      if not self.sm.all_alive(self.camera_packets):
        self.events.add(EventName.cameraMalfunction)
      elif not self.sm.all_freq_ok(self.camera_packets):
        self.events.add(EventName.cameraFrameRate)

      if self.sm['modelV2'].frameDropPerc > 20:
        self.events.add(EventName.modeldLagging)
      if self.sm['liveLocationKalman'].excessiveResets:
        self.events.add(EventName.localizerMalfunction)

      # Check if all manager processes are running
      if self.sm.updated['managerState']:  # 2 Hz; rebuilding the set every frame cost about 0.1 ms
        # optech 2026-12-06: the GPS programs are left out (GPS_PROCESSES): e5a08052f counted the GPS not picked (enabled,
        # never started) as stopped and every C2 / EON got '프로그램 일부가 멈춤' (K5 JF tester); a dead GPS program does not
        # stop openpilot either (user). Everything else as before.
        self.not_running = {p.name for p in self.sm['managerState'].processes
                            if not p.running and p.name not in GPS_PROCESSES}
      if self.sm.rcv_frame['managerState'] and (self.not_running - IGNORE_PROCESSES):
        self.events.add(EventName.processNotRunning)

  def data_sample(self):
    """Receive data from sockets and update carState"""

    # Update carState from CAN
    can_strs = messaging.drain_sock_raw(self.can_sock, wait_for_one=True)
    CS = self.CI.update(self.CC, can_strs)

    self.sm.update(0)

    if not self.initialized:
      all_valid = CS.canValid and self.sm.all_checks(self.comm_services)
      timed_out = self.sm.frame * DT_CTRL > (6. if REPLAY else 3.5)
      if all_valid or timed_out or SIMULATION:
        if not self.read_only:
          self.CI.init(self.CP, self.can_sock, self.pm.sock['sendcan'])

        self.initialized = True
        self.set_initial_state()
        Params().put_bool("ControlsReady", True)

    # Check for CAN timeout
    # optech 2026-12-14: commIssue only after 5 frames in a row (~0.1 s) without CAN, as upstream 0.9 / spst
    # (carrot-wip and StarPilot only count it). A phone with its own white panda over USB misses one 20 ms
    # window now and then (Kona EV + OnePlus 3T: ~10 an hour, none on C2) and each one showed the warning.
    if not can_strs:
      self.can_rcv_timeout_counter += 1
      self.can_rcv_timeout_streak += 1
    else:
      self.can_rcv_timeout_streak = 0
    self.can_rcv_timeout = self.can_rcv_timeout_streak >= 5

    # When the panda and controlsd do not agree on controls_allowed
    # we want to disengage openpilot. However the status from the panda goes through
    # another socket other than the CAN messages and one can arrive earlier than the other.
    # Therefore we allow a mismatch for two samples, then we trigger the disengagement.
    if not self.enabled:
      self.mismatch_counter = 0

    # All pandas not in silent mode must have controlsAllowed when openpilot is enabled
    if self.enabled and any(not ps.controlsAllowed for ps in self.sm['pandaStates']
           if ps.safetyModel not in IGNORED_SAFETY_MODES):
      self.mismatch_counter += 1

    self.distance_traveled += CS.vEgo * DT_CTRL

    return CS

  def state_transition(self, CS):
    """Compute conditional state transitions and execute actions on state transitions"""

    # apilot은 cruise_helper에서 처리함..
    #self.v_cruise_helper.update_v_cruise(CS, self.enabled, self.is_metric)

    if CS.cruiseState.available:
      # if stock cruise is completely disabled, then we can use our own set speed logic
      if not self.CP.pcmCruise:
        self.v_cruise_helper.v_cruise_kph = self.cruise_helper.update_v_cruise_apilot(self.v_cruise_helper.v_cruise_kph, CS.buttonEvents, self.enabled, self.is_metric, self, CS)
        self.v_cruise_helper.v_cruise_cluster_kph = self.v_cruise_helper.v_cruise_kph
      else:
        self.v_cruise_helper.v_cruise_kph = self.cruise_helper.update_v_cruise_apilot(self.v_cruise_helper.v_cruise_kph, CS.buttonEvents, self.enabled, self.is_metric, self, CS)
        self.v_cruise_helper.v_cruise_cluster_kph = self.v_cruise_helper.v_cruise_kph
    else:
      self.v_cruise_helper.v_cruise_kph = self.cruise_helper.cruiseSpeedMin #30#V_CRUISE_INITIAL
      self.v_cruise_helper.v_cruise_cluster_kph = self.cruise_helper.cruiseSpeedMin #30#V_CRUISE_INITIAL

    # Kia Ray EV comma pedal (carrot): while the stock cruise control is on it keeps the speed, openpilot steers only
    if self.ray_pedal and CS.cruiseState.enabled and self.cruise_helper.longActiveUser > 0:
      self.cruise_helper.longActiveUser = 0
      diag_write(f"cruise: Ray stock cruise control on -> openpilot speed control off, steering only ({CS.vEgo * 3.6:.0f} km/h)")
    # Kia Ray EV comma pedal, carrot AutoGasCancelSpeed 30 (2026-11-30, tester: after the accelerator in regen level 3
    # the car surged back to the set speed by itself): letting go of the accelerator below 30 km/h turns speed control
    # off, steering stays; SET / RES bring it back
    # Kia Ray EV comma pedal (tester 2026-11-30): speed control only in i-pedal mode (carstate ray_ipedal); in regen
    # 3/2/1/0 it turns off (steering stays) and SET / RES cannot turn it on
    if self.ray_pedal and not getattr(self.CI.CS, "ray_ipedal", True) and self.cruise_helper.longActiveUser > 0:
      self.cruise_helper.longActiveUser = 0
      diag_write(f"cruise: Ray not in i-pedal -> openpilot speed control off, steering only ({CS.vEgo * 3.6:.0f} km/h)")
    if self.ray_pedal:
      from selfdrive.car.hyundai.pedal import gas_release_cancels
      if gas_release_cancels(self.ray_gas_prev, CS.gasPressed, self.cruise_helper.longActiveUser, CS.vEgoCluster * 3.6):
        self.cruise_helper.longActiveUser = 0
        diag_write(f"cruise: Ray accelerator released at {CS.vEgoCluster * 3.6:.0f} km/h (< 30) -> speed control off, steering stays")
      self.ray_gas_prev = CS.gasPressed

    # decrement the soft disable timer at every step, as it's reset on
    # entrance in SOFT_DISABLING state
    self.soft_disable_timer = max(0, self.soft_disable_timer - 1)

    self.current_alert_types = [ET.PERMANENT]

    # MDPS 저속개조: the cruise main turning on arms steering-only engage; main off or the driver's CANCEL disarms it
    if self.mdps_main_engage:
      main_on = CS.cruiseState.available
      if main_on and not self.mdps_main_prev:
        self.mdps_main_armed = True
      elif not main_on:
        self.mdps_main_armed = False
      if EventName.buttonCancel in self.events.names and self.mdps_main_armed:
        self.mdps_main_armed = False
        diag_write("cruise: MDPS 저속개조 - CANCEL -> steering stays off until the cruise main is turned off and on")
      self.mdps_main_prev = main_on

    # '자동 인게이지' (optech_steer_engage, 2026-12-15): only steering on and R - or P / N slower than 9 km/h - turns
    # openpilot off quietly; any openpilot off by the gear alone comes back steering only in D (below and while disabled)
    state_before = self.state
    gear_only = self.gear_only_off()
    if self.state != State.disabled:
      steer_only = self.cruise_helper.longActiveUser <= 0 and (self.CP.openpilotLongitudinalControl or not CS.cruiseState.enabled)
      if self.steer_engage.quiet_gear_off(True, steer_only, gear_only, self.events.names, CS.vEgo):
        self.state = State.disabled
        diag_write(f"cruise: 자동 인게이지 - {CS.gearShifter} with steering only on -> off quietly ({CS.vEgo * 3.6:.0f} km/h)")

    # ENABLED, SOFT DISABLING, PRE ENABLING, OVERRIDING
    if self.state != State.disabled:
      # user and immediate disable always have priority in a non-disabled state
      if self.events.any(ET.USER_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.USER_DISABLE)

      elif self.events.any(ET.IMMEDIATE_DISABLE):
        self.state = State.disabled
        self.current_alert_types.append(ET.IMMEDIATE_DISABLE)

      else:
        # ENABLED
        if self.state == State.enabled:
          if self.events.any(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.events.any(ET.OVERRIDE_LATERAL) or self.events.any(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

        # SOFT DISABLING
        elif self.state == State.softDisabling:
          if not self.events.any(ET.SOFT_DISABLE):
            # no more soft disabling condition, so go back to ENABLED
            self.state = State.enabled

          elif self.soft_disable_timer > 0:
            self.current_alert_types.append(ET.SOFT_DISABLE)

          elif self.soft_disable_timer <= 0:
            self.state = State.disabled

        # PRE ENABLING
        elif self.state == State.preEnabled:
          if not self.events.any(ET.PRE_ENABLE):
            self.state = State.enabled
          else:
            self.current_alert_types.append(ET.PRE_ENABLE)

        # OVERRIDING
        elif self.state == State.overriding:
          if self.events.any(ET.SOFT_DISABLE):
            self.state = State.softDisabling
            self.soft_disable_timer = int(SOFT_DISABLE_TIME / DT_CTRL)
            self.current_alert_types.append(ET.SOFT_DISABLE)
          elif not (self.events.any(ET.OVERRIDE_LATERAL) or self.events.any(ET.OVERRIDE_LONGITUDINAL)):
            self.state = State.enabled
          else:
            self.current_alert_types += [ET.OVERRIDE_LATERAL, ET.OVERRIDE_LONGITUDINAL]

    # DISABLED
    elif self.state == State.disabled:
      autoEngage = False
      ## 오토인게이지 조건시, 시간지연....
      if self.autoEngageCounter > 0 and (self.enableAutoEngage>0 and CS.gearShifter in [GearShifter.drive] and not self.events.any(ET.NO_ENTRY)):
        self.autoEngageCounter -= 1
      elif self.autoEngageCounter == 0 and self.enableAutoEngage>0:
        autoEngage = True
      # MDPS 저속개조: main on -> steering on 0.5 s after nothing blocks it (D, calibration done, ...); waits silently
      # while something does, so no '사용 불가' alert keeps popping up
      mdps_main = False
      if self.mdps_main_armed and not self.events.any(ET.NO_ENTRY) and not self.events.any(ET.ENABLE):
        self.mdps_main_wait += 1
        mdps_main = self.mdps_main_wait >= int(0.5 / DT_CTRL)
      else:
        self.mdps_main_wait = 0
      if mdps_main:
        autoEngage = True
      # how steering comes on (optech_steer_engage): the car's cruise main (SCC2 long mod, Ray pedal), the LFA button,
      # '자동 인게이지' (also back in D after P / R / N) -> steering only. The LFA button / '자동 인게이지' may engage with
      # the car's cruise main off.
      steer_src = None
      if not (self.events.any(ET.ENABLE) or autoEngage):
        no_entry_main_off_ok = any(e != EventName.wrongCarMode and ET.NO_ENTRY in EVENTS.get(e, {}) for e in self.events.names)
        steer_src = self.steer_engage.engage_request(CS, self.events.any(ET.NO_ENTRY), no_entry_main_off_ok)
        if steer_src in MAIN_OFF_OK:
          self.events.events = [e for e in self.events.events if e != EventName.wrongCarMode]
      if self.events.any(ET.ENABLE) or autoEngage or steer_src:
        if self.events.any(ET.NO_ENTRY):
          self.current_alert_types.append(ET.NO_ENTRY)

        else:
          self.enableAutoEngage = 0
          self.mdps_main_wait = 0
          if self.events.any(ET.PRE_ENABLE):
            self.state = State.preEnabled
          elif self.events.any(ET.OVERRIDE_LATERAL) or self.events.any(ET.OVERRIDE_LONGITUDINAL):
            self.state = State.overriding
          else:
            self.state = State.enabled
          self.current_alert_types.append(ET.ENABLE)
          # back in D after P / R / N ('자동 인게이지'): the set speed stays what it was (RES brings it back)
          if not (steer_src == SRC_GEAR and self.v_cruise_helper.v_cruise_initialized):
            self.v_cruise_helper.initialize_v_cruise(CS)
          # carrot's cruise button rule (2026-11-27, replaces the '사용 방식' choice EngageWithLong): the cruise button
          # turns steering on, SET/RES turn speed control on. Stock SCC: engaged by the cruise button -> steering only
          # until the car's SCC is on (the driver's SET/RES, cruise_helper.stock_scc_follow); engaged because the car's
          # SCC came on (SET/RES with the cruise standby on) -> both. openpilot long: engaged by SET/RES -> both.
          self.cruise_helper.longActiveUser = engage_long_user(self.CP, CS)
          # Kia Ray EV comma pedal (carrot): 오토인게이지 = steering only (SET / RES add speed control); the stock
          # cruise control on = it keeps the speed, steering only
          if self.ray_pedal and ((autoEngage and not self.events.any(ET.ENABLE)) or CS.cruiseState.enabled):
            self.cruise_helper.longActiveUser = 0
          if mdps_main:
            self.cruise_helper.longActiveUser = 0  # the main button: steering only (SET / RES add speed control)
            diag_write(f"cruise: MDPS 저속개조 - cruise main on -> steering back on by itself ({CS.vEgo * 3.6:.0f} km/h)")
          # the cruise main / LFA button / '자동 인게이지', and the SCC2 radar's SCC turned on by the cruise button (no SET /
          # RES) -> steering only (2026-12-13 rule)
          self.cruise_helper.longActiveUser, src = self.steer_engage.on_engaged(steer_src, self.car_main_on(CS),
                                                                                self.events.names, self.cruise_helper.longActiveUser)
          if steer_src in (SRC_MAIN, SRC_LFA):
            # 2026-12-22 the driver's own button (cruise main / LFA button) = steering only with the same engage sound as
            # SET (as spst 0ff4833e, sunnypilot MADS lkasEnable). By itself ('자동 인게이지', back in D): silent as before
            self.events.add(EventName.buttonEnable)
          diag_write(f"cruise: engaged, {'steering + speed control' if self.cruise_helper.longActiveUser > 0 else 'steering only'} "
                     f"({'openpilot long' if self.CP.openpilotLongitudinalControl else 'stock SCC'}, car SCC "
                     f"{'on' if CS.cruiseState.enabled else 'off'}, {CS.vEgo * 3.6:.0f} km/h{', by ' + src if src else ''})")

    # '자동 인게이지': openpilot just turned off by the gear alone -> steering comes back in D
    if state_before != State.disabled and self.state == State.disabled and \
       self.steer_engage.gear_off(gear_only, self.car_main_on(CS)):
      diag_write(f"cruise: 자동 인게이지 - off by the gear ({CS.gearShifter}), steering comes back in D")
    why = self.steer_engage.take_gear_cancel()
    if why:
      diag_write(f"cruise: 자동 인게이지 - {why} while waiting for D -> steering does not come back by itself")

    # Check if openpilot is engaged and actuators are enabled
    self.enabled = self.state in ENABLED_STATES
    self.active = self.state in ACTIVE_STATES
    if self.active:
      self.current_alert_types.append(ET.WARNING)
    # steering from the LFA button / '자동 인게이지' with the car's cruise main still off: the car interface skips the
    # main-off disengage (wrongCarMode, pcmDisable) and the cruise button's cancel (interfaces.py, hyundai interface.py)
    self.CI.optech_steer_hold = self.steer_engage.hold(self.enabled)

  def gear_only_off(self):
    """'자동 인게이지': the gear (wrongGear / reverseGear) is there and nothing else turns openpilot off now (not the
    driver's CANCEL, not a fault)"""
    names = self.events.names
    gear = (EventName.wrongGear, EventName.reverseGear)
    if not any(e in gear for e in names):
      return False
    return not any(e not in gear and any(t in EVENTS.get(e, {}) for t in (ET.USER_DISABLE, ET.IMMEDIATE_DISABLE, ET.SOFT_DISABLE))
                   for e in names)

  def car_main_on(self, CS):
    """The car's own cruise main for optech_steer_engage: the Ray pedal's stock cruise ready / on, the SCC2 radar's
    MainMode_ACC (cruiseState.available falls back to 'ACC not disabled' there), else cruiseState.available."""
    if self.ray_pedal:
      return bool(getattr(self.CI.CS, "pedal_cruise_blocked", False))
    if self.steer_engage.scc2_long:
      return bool(getattr(self.CI.CS, "scc2_radar_main", False))
    return bool(CS.cruiseState.available)

  def k5jf_main_first(self, CS):
    """K5 JF 2016-2019, SCC2 long mod (tester 2026-12-06/07, user '크루즈 먼저 안내'): openpilot's speed control only
    works when the car's own cruise main was on before SET / RES (13 of 13 engages; main off = the car coasted while
    openpilot asked for gas, braking still worked). So with the main off, speed control does not come on - whatever
    turned it on (SET / RES engage, SET / RES while steering only, resume after the brake or the gas) - steering stays
    and the driver is asked for the cruise button first (carrot's way: main first). 'Main on' = the radar's
    MainMode_ACC on for 0.5 s without a break (carstate k5jf_radar_main_frames; the radar follows the button in 0.1-0.3 s,
    the tester pressed SET 2 s after the main at the quickest): after an engage with the main off it flickered on and off. Speed control that is already on is left alone."""
    frames = getattr(self.CI.CS, "k5jf_radar_main_frames", None)
    lau = self.cruise_helper.longActiveUser
    if frames is not None and lau > 0 and self.k5jf_lau_prev <= 0 and frames * DT_CTRL < 0.5:
      self.cruise_helper.longActiveUser = 0
      self.events.add(EventName.cruiseMainFirst)
      diag_write(f"cruise: K5 JF - car cruise main off -> speed control stays off, steering only "
                 f"(radar main on for {frames * DT_CTRL:.1f} s, {CS.vEgo * 3.6:.0f} km/h)")
    self.k5jf_lau_prev = self.cruise_helper.longActiveUser

  def state_control(self, CS):
    """Given the state, this function returns a CarControl packet"""

    # Update VehicleModel
    lp = self.sm['liveParameters']
    x = max(lp.stiffnessFactor, 0.1)
    if self.cruise_helper.steerRatioApply > 0.0:
      sr = self.cruise_helper.steerRatioApply
    else:
      sr = max(lp.steerRatio, 0.1)
      sr *= self.cruise_helper.liveSteerRatioApply
    self.VM.update_params(x, sr)

    # Update Torque Params
    if self.CP.lateralTuning.which() == 'torque':
      torque_params = self.sm['liveTorqueParameters']
      if self.sm.all_checks(['liveTorqueParameters']) and torque_params.useParams and not self.cruise_helper.lateralTorqueCustom:
        self.LaC.update_live_torque_params(torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered, torque_params.frictionCoefficientFiltered)
        #self.debugText2 = "LT[{:.0f}:{}] {:.3f},{:.3f},{:.3f}".format(torque_params.totalBucketPoints, "ON" if torque_params.liveValid else "OFF", 
        #                                                                 torque_params.latAccelFactorFiltered, torque_params.latAccelOffsetFiltered,torque_params.frictionCoefficientFiltered)                                                                                              
        #print(self.debugText2)

    lat_plan = self.sm['lateralPlan']
    long_plan = self.sm['longitudinalPlan']

    CC = car.CarControl.new_message()
    CC.enabled = self.enabled

    # Check which actuators can be enabled
    standstill = CS.vEgo <= max(self.CP.minSteerSpeed, MIN_LATERAL_CONTROL_SPEED) or CS.standstill
    CC.latEnabled = True if self.active and CS.gearShifter in [GearShifter.drive] else False
    CC.longEnabled = True if self.enabled and CS.gearShifter in [GearShifter.drive] else False
    CC.latActive = self.active and not CS.steerFaultTemporary and not CS.steerFaultPermanent and \
                   (not standstill or self.joystick_mode) and CC.latEnabled
    # optech 2026-12-10 '깜빡이 켜면 조향 잠시 멈춤' (기본 꺼짐): 차선변경 최소 속도보다 느릴 때 깜박이를 켜면 조향만 멈춤
    if self.blinker_pause.update(CS, DT_CTRL):
      CC.latActive = False
    #CC.longActive = self.active and not self.events.any(ET.OVERRIDE_LONGITUDINAL) and self.CP.openpilotLongitudinalControl
    CC.latOverride = CC.latActive and self.events.any(ET.OVERRIDE_LATERAL)
    longOverrideFlag = self.events.any(ET.OVERRIDE_LONGITUDINAL) or CS.brakeHoldActive
    if self.k5jf_long:
      self.k5jf_main_first(CS)
    longActiveUser = self.cruise_helper.longActiveUser
    longActiveEnabled = CC.longEnabled and longActiveUser > 0 #롱컨 레디~

    CC.longActive = longActiveEnabled and not longOverrideFlag# and not CS.brakeHoldActive
    #CC.longOverride = longActiveEnabled and longOverrideFlag
    CC.longOverride = CC.longEnabled and longOverrideFlag
    # optech 2026-12-04 (K5 JF 2016 tester, SCC2 long mod): with speed control off (steering only) the gas still made
    # an 'override' and the car's ESC got SCC12 ACCMode 2: its ACC came on with every press of the gas (the drive
    # record's car SCC on/off, 125 times with the gas) and the old ESC braked against the driver. Speed control off
    # = nothing to override: the SCC messages stay as with the foot off the gas. AUTO HOLD keeps its own handling.
    if self.k5jf_long and longActiveUser <= 0 and not CS.brakeHoldActive:
      CC.longOverride = False

    if not CC.longEnabled:
      self.cruise_helper.longActiveUser = 0

    CC.activeHda = self.cruise_helper.ndaActive

    hudControl = CC.hudControl
    xState = self.sm['longitudinalPlan'].xState
    hudControl.softHold = True if xState == XState.softHold and CC.longEnabled else False


    actuators = CC.actuators
    actuators.longControlState = self.LoC.long_control_state
    actuators.jerk = 0.0

    if CS.leftBlinker or CS.rightBlinker:
      self.last_blinker_frame = self.sm.frame

    # State specific actions

    if not CC.latActive:
      self.LaC.reset()
    if not CC.longActive:
      self.LoC.reset(v_pid=CS.vEgo)

    if not self.joystick_mode:
      # accel PID loop
      self.prof.checkpoint("Control prep")
      pid_accel_limits = self.CI.get_pid_accel_limits(self.CP, CS.vEgo, self.v_cruise_helper.v_cruise_kph * CV.KPH_TO_MS)
      t_since_plan = (self.sm.frame - self.sm.rcv_frame['longitudinalPlan']) * DT_CTRL
      actuators.accel, actuators.jerk = self.LoC.update(CC.longActive, CS, long_plan, pid_accel_limits, t_since_plan, CC)
      #self.debugText2 = 'Accel=[{:1.2f}]: {:1.2f},{:1.2f}'.format(actuators.accel, pid_accel_limits[0], pid_accel_limits[1])
      #print(self.debugText2)
      if len(long_plan.speeds):
        actuators.speed = long_plan.speeds[-1]
      self.prof.checkpoint("LongControl")

      # Steering PID loop and lateral MPC
      self.desired_curvature, self.desired_curvature_rate = get_lag_adjusted_curvature(self.CP, CS.vEgo,
                                                                                       lat_plan.psis,
                                                                                       lat_plan.curvatures,
                                                                                       lat_plan.curvatureRates, self.cruise_helper.steerActuatorDelay)
      if isinstance(self.LaC, LatControlTorque):  # torque control can use the model plan (NNFF)
        actuators.steer, actuators.steeringAngleDeg, lac_log = self.LaC.update(CC.latActive, CS, self.VM, lp,
                                                                               self.last_actuators, self.steer_limited, self.desired_curvature,
                                                                               self.desired_curvature_rate, self.sm['liveLocationKalman'],
                                                                               model_data=self.sm['modelV2'])
      else:
        actuators.steer, actuators.steeringAngleDeg, lac_log = self.LaC.update(CC.latActive, CS, self.VM, lp,
                                                                               self.last_actuators, self.steer_limited, self.desired_curvature,
                                                                               self.desired_curvature_rate, self.sm['liveLocationKalman'])
      actuators.curvature = self.desired_curvature
      self.prof.checkpoint("LatControl")
    else:
      lac_log = log.ControlsState.LateralDebugState.new_message()
      if self.sm.rcv_frame['testJoystick'] > 0:
        if CC.longActive:
          actuators.accel = 4.0*clip(self.sm['testJoystick'].axes[0], -1, 1)

        if CC.latActive:
          steer = clip(self.sm['testJoystick'].axes[1], -1, 1)
          # max angle is 45 for angle-based cars
          actuators.steer, actuators.steeringAngleDeg = steer, steer * 45.

        lac_log.active = self.active
        lac_log.steeringAngleDeg = CS.steeringAngleDeg
        lac_log.output = actuators.steer
        lac_log.saturated = abs(actuators.steer) >= 0.9

    if CS.steeringPressed:
      self.last_steering_pressed_frame = self.sm.frame
    recent_steer_pressed = (self.sm.frame - self.last_steering_pressed_frame)*DT_CTRL < 2.0

    # Send a "steering required alert" if saturation count has reached the limit
    if lac_log.active and not recent_steer_pressed:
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
      # plain number check: isinstance(attr, typing.SupportsFloat) took about 0.4 ms per frame on the C2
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

    CC.cruiseControl.override = self.enabled and CC.longOverride #not CC.longActive and self.CP.openpilotLongitudinalControl
    CC.cruiseControl.cancel = CS.cruiseState.enabled and (not self.enabled or not self.CP.pcmCruise)
    if self.joystick_mode and self.sm.rcv_frame['testJoystick'] > 0 and self.sm['testJoystick'].buttons[0]:
      CC.cruiseControl.cancel = True

    speeds = self.sm['longitudinalPlan'].speeds
    if len(speeds):
      resume = self.enabled and CS.cruiseState.standstill and speeds[-1] > 0.1
      if not self.CP.openpilotLongitudinalControl:
        # stock SCC: no RES while a stopped lead is in front (the car's radar picks the gap, see optech_resume.py)
        lead = self.sm['radarState'].leadOne
        resume_ok = self.resume_gate.update(CS.cruiseState.standstill, lead.status, lead.dRel, lead.vLead)
        if resume and not resume_ok and not self.resume_gate.logged:
          diag_write(f"standstill RES held: lead={lead.status} d={lead.dRel:.1f} v={lead.vLead:.1f} closest={self.resume_gate.closest}")
          self.resume_gate.logged = True
        resume = resume and resume_ok
      CC.cruiseControl.resume = resume
    else:
      self.pcmLongSpeed = 255.

    xCruiseTarget = int(self.sm['longitudinalPlan'].xCruiseTarget * CV.MS_TO_KPH + 0.5)
    if self.CP.openpilotLongitudinalControl:
      self.pcmLongSpeed = xCruiseTarget
    else:
      self.pcmLongSpeed = max(30, xCruiseTarget + 3.0)# speeds[0] * CV.MS_TO_KPH + 3.0

    hudControl = CC.hudControl

    if self.CP.openpilotLongitudinalControl and CS.vEgo < 0.1:  #정지시에만 목표속도표시함.
      hudControl.setSpeed = float(self.v_cruise_helper.v_cruise_cluster_kph * CV.KPH_TO_MS)
    else:
      #hudControl.setSpeed = float(max(1, min(self.pcmLongSpeed, self.cruise_helper.v_cruise_kph_apply) * CV.KPH_TO_MS)) #float(self.v_cruise_helper.v_cruise_cluster_kph * CV.KPH_TO_MS)
      hudControl.setSpeed = self.cruise_helper.v_cruise_kph_apply * CV.KPH_TO_MS #float(self.v_cruise_helper.v_cruise_cluster_kph * CV.KPH_TO_MS)

    # optech '운전자 모니터링' red alert (awareness < 0, 기본 사용 / 경도 사용): forceDecel only reaches the openpilot
    # longitudinal planner, so stock SCC cars kept their speed. Lower the set speed to the cruise minimum (30 km/h):
    # carcontroller then presses SET- until the car's set speed is there. It stays low after the alert; the driver
    # raises it again. Stock SCC can't go below its minimum, so this does not stop the car
    if self.CP.pcmCruise and self.enabled and self.sm['driverMonitoringState'].awarenessStatus < 0.:
      v_min = max(30, self.cruise_helper.cruiseSpeedMin)  # stock SCC can not be set below 30 km/h
      self.v_cruise_helper.v_cruise_kph = v_min
      self.v_cruise_helper.v_cruise_cluster_kph = v_min
      hudControl.setSpeed = v_min * CV.KPH_TO_MS

    #hudControl.softHold = True if self.sm['longitudinalPlan'].xState == XState.softHold and self.cruise_helper.longActiveUser>0 else False
    hudControl.radarAlarm = True if self.cruise_helper.radarAlarmCount > 1000 else False
    #C2#hudControl.speedVisible = self.enabled
    #C2#hudControl.lanesVisible = self.enabled
    hudControl.leadVisible = self.sm['longitudinalPlan'].hasLead

    hudControl.rightLaneVisible = self.right_lane_visible
    hudControl.leftLaneVisible = self.left_lane_visible
    #hudControl.rightLaneVisible = True
    #hudControl.leftLaneVisible = True

    hudControl.cruiseGap = clip(int(self.sm['longitudinalPlan'].cruiseGap), 1, 4) #CS.cruiseGap
    hudControl.objDist = int(self.cruise_helper.dRel)
    hudControl.objRelSpd = self.cruise_helper.vRel

    recent_blinker = (self.sm.frame - self.last_blinker_frame) * DT_CTRL < 5.0  # 5s blinker cooldown
    ldw_allowed = self.is_ldw_enabled and CS.vEgo > LDW_MIN_SPEED and not recent_blinker \
                  and not CC.latActive and self.sm['liveCalibration'].calStatus == Calibration.CALIBRATED

    model_v2 = self.sm['modelV2']
    desire_prediction = model_v2.meta.desirePrediction

    if len(desire_prediction):
      right_lane_visible = model_v2.laneLineProbs[2] > 0.5
      left_lane_visible = model_v2.laneLineProbs[1] > 0.5
      if self.sm.frame % 100 == 0:
        self.right_lane_visible = right_lane_visible
        self.left_lane_visible = left_lane_visible

    if len(desire_prediction) and ldw_allowed:
      #right_lane_visible = model_v2.laneLineProbs[2] > 0.5
      #left_lane_visible = model_v2.laneLineProbs[1] > 0.5

      # the model's list starts with 'none' like the Desire enum (driving.h ModelOutputDesireProb): no '- 1', which read
      # turnRight / laneChangeLeft and never warned (carrot, sunnypilot, StarPilot and optech-spst read it like this too)
      l_lane_change_prob = desire_prediction[Desire.laneChangeLeft]
      r_lane_change_prob = desire_prediction[Desire.laneChangeRight]

      lane_lines = model_v2.laneLines
      l_lane_close = left_lane_visible and (lane_lines[1].y[0] > -(1.08 + CAMERA_OFFSET))
      r_lane_close = right_lane_visible and (lane_lines[2].y[0] < (1.08 - CAMERA_OFFSET))

      hudControl.leftLaneDepart = bool(l_lane_change_prob > LANE_DEPARTURE_THRESHOLD and l_lane_close)
      hudControl.rightLaneDepart = bool(r_lane_change_prob > LANE_DEPARTURE_THRESHOLD and r_lane_close)

    if hudControl.rightLaneDepart or hudControl.leftLaneDepart:
      self.events.add(EventName.ldw)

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

    if not self.read_only and self.initialized:
      # send car controls over can
      self.prof.checkpoint("Publish prep")
      self.last_actuators, can_sends = self.CI.apply(CC)
      self.prof.checkpoint("CarController")
      self.pm.send('sendcan', can_list_to_can_capnp(can_sends, msgtype='sendcan', valid=CS.canValid))
      CC.actuatorsOutput = self.last_actuators
      if self.CP.steerControlType == car.CarParams.SteerControlType.angle:
        self.steer_limited = abs(CC.actuators.steeringAngleDeg - CC.actuatorsOutput.steeringAngleDeg) > \
                             STEER_ANGLE_SATURATION_THRESHOLD
      else:
        self.steer_limited = abs(CC.actuators.steer - CC.actuatorsOutput.steer) > 1e-2

    force_decel = (self.sm['driverMonitoringState'].awarenessStatus < 0.) or \
                  (self.state == State.softDisabling)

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

    #C2#controlsState.longitudinalPlanMonoTime = self.sm.logMonoTime['longitudinalPlan']
    #C2#controlsState.lateralPlanMonoTime = self.sm.logMonoTime['lateralPlan']
    controlsState.enabled = self.enabled
    controlsState.active = self.active
    controlsState.curvature = curvature
    # optech 2026-12-23: 조향이 요청한 값도 기록에 남김 (실제 값 curvature 와 비교해 조향 지연·흔들림을 보려고. 제어에는 안 씀)
    controlsState.desiredCurvature = self.desired_curvature
    #C2#controlsState.desiredCurvatureRate = self.desired_curvature_rate
    controlsState.state = self.state
    controlsState.engageable = not self.events.any(ET.NO_ENTRY)
    controlsState.longControlState = self.LoC.long_control_state
    #C2#controlsState.vPid = float(self.LoC.v_pid)
    controlsState.vCruise = float(self.cruise_helper.v_cruise_kph_apply) #if self.CP.openpilotLongitudinalControl else float(self.v_cruise_kph)
    controlsState.vCruiseCluster = float(self.v_cruise_helper.v_cruise_cluster_kph)
    controlsState.vCruiseOut = self.cruise_helper.v_cruise_kph_apply #min(self.pcmLongSpeed, self.cruise_helper.v_cruise_kph_apply)

    #ajouatom
    controlsState.debugText1 = self.debugText1
    #self.debugText2 = self.LoC.debugLoCText
    #self.debugText2 = self.LaC.latDebugText
    controlsState.debugText2 = self.debugText2
    controlsState.longActiveUser = self.cruise_helper.longActiveUser
    controlsState.longActiveUserReady = self.cruise_helper.longActiveUserReady
    controlsState.cruiseButtonCounter = self.cruiseButtonCounter
    #controlsState.longCruiseGap = self.cruise_helper.longCruiseGap if self.CP.openpilotLongitudinalControl else CS.cruiseGap
    controlsState.longCruiseGap = self.cruise_helper.longCruiseGap #if self.CP.openpilotLongitudinalControl else CS.cruiseGap
    controlsState.myDrivingMode = self.cruise_helper.myDrivingMode
    controlsState.mySafeModeFactor = self.cruise_helper.mySafeModeFactor
    controlsState.curveSpeed = self.cruise_helper.curveSpeed
    if 0 < self.cruise_helper.naviSpeed < self.cruise_helper.curveSpeed:
      controlsState.curveSpeed = -self.cruise_helper.naviSpeed

    #C2#controlsState.upAccelCmd = float(self.LoC.pid.p)
    #C2#controlsState.uiAccelCmd = float(self.LoC.pid.i)
    #C2#controlsState.ufAccelCmd = float(self.LoC.pid.f)
    #C2#controlsState.cumLagMs = -self.rk.remaining * 1000.

    #print("cumLagMsg={:5.2f}".format(-self.rk.remaining * 1000.))
    #self.debugText1 = 'cumLagMs={:5.1f}'.format(-self.rk.remaining * 1000.)
    #controlsState.debugText1 = self.debugText1

    #C2#controlsState.startMonoTime = int(start_time * 1e9)
    controlsState.forceDecel = bool(force_decel)
    #C2#controlsState.canErrorCounter = self.can_rcv_timeout_counter
    controlsState.experimentalMode = self.experimental_mode

    #C2#lat_tuning = self.CP.lateralTuning.which()
    #C2#if self.joystick_mode:
    #C2#  controlsState.lateralControlState.debugState = lac_log
    #C2#elif self.CP.steerControlType == car.CarParams.SteerControlType.angle:
    #C2#  controlsState.lateralControlState.angleState = lac_log
    #C2#elif lat_tuning == 'pid':
    #C2#  controlsState.lateralControlState.pidState = lac_log
    #C2#elif lat_tuning == 'torque':
    #C2#  controlsState.lateralControlState.torqueState = lac_log
    #C2#elif lat_tuning == 'indi':
    #C2#  controlsState.lateralControlState.indiState = lac_log

    self.pm.send('controlsState', dat)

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
    start_time = sec_since_boot()
    if self.last_step_t > 0.:
      gap = start_time - self.last_step_t
      self.prof_gap_max = max(self.prof_gap_max, gap)
      self.prof_gaps += gap > 0.05
    self.last_step_t = start_time
    self.prof.checkpoint("Ratekeeper", ignore=True)

    if self.sm.frame % 100 == 0:  # two param file reads every frame cost about 2% of the C2 CPU; once a second is enough
      self.is_metric = self.params.get_bool("IsMetric")
      self.experimental_mode = self.params.get_bool("ExperimentalMode") and self.CP.openpilotLongitudinalControl
      self.blinker_pause.read_params()
    #self.experimental_mode = self.experimental_mode or self.sm['lateralPlan'].desireReady != 0
    #self.experimental_mode = self.sm['longitudinalPlan'].xState in [XState.e2eStop, XState.e2eCruisePrepare]

    # Sample data from sockets and get a carState
    CS = self.data_sample()
    #C2#cloudlog.timestamp("Data sampled")
    self.prof.checkpoint("Sample")

    self.update_events(CS)
    #C2#cloudlog.timestamp("Events updated")
    self.prof.checkpoint("Events")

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
    self.prof_max = max(self.prof_max, sec_since_boot() - start_time)

    self.CS_prev = CS

  def write_profile(self):
    """Every 3000 frames (30 s): average ms per frame of each step section, the slowest frame and the CPU time of
    this process, so a busy controlsd (late carState -> radarFault / commIssue elsewhere) shows what is heavy."""
    self.prof_frames += 1
    if self.prof_frames == 1:
      self.prof_cpu0 = time.process_time()
      self.prof_wall0 = time.monotonic()
    if self.prof_frames < 3000:
      return
    n = self.prof_frames
    try:  # diagnostics only: must never stop controlsd
      parts = [f"{k} {v * 1000. / n:.2f}" for k, v in sorted(self.prof.cp.items(), key=lambda x: -x[1])
               if k not in self.prof.cp_ignored]
      cpu = (time.process_time() - self.prof_cpu0) / max(time.monotonic() - self.prof_wall0, 1e-3) * 100.
      diag_write(f"controlsd ms/frame: {', '.join(parts)} | total {self.prof.tot * 1000. / n:.2f} "
                 f"slowest {self.prof_max * 1000.:.0f} | cpu {cpu:.0f}% | "
                 f"frame gap max {self.prof_gap_max * 1000.:.0f} ms, gaps>50ms {self.prof_gaps}")
    except Exception:  # noqa: BLE001
      pass
    self.prof.reset(True)
    self.prof.tot = 0.
    self.prof_frames = 0
    self.prof_max = 0.
    self.prof_gap_max = 0.
    self.prof_gaps = 0

  def controlsd_thread(self):
    while True:
      initialized_prev = self.initialized
      self.step()
      self.rk.monitor_time()
      self.write_profile()

      # ajouatom: CI.init()할때  lag가 disable_ecu(), enable_radar_tracks()로 인해 발생함... 초기화가 필요함. 
      if self.initialized and not initialized_prev:
        self.rk.reset_time()


def main(sm=None, pm=None, logcan=None):
  controls = Controls(sm, pm, logcan)
  controls.controlsd_thread()


if __name__ == "__main__":
  main()
