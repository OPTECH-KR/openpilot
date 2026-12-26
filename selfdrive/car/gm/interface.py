#!/usr/bin/env python3
from cereal import car
from math import fabs, exp
from panda import Panda

from openpilot.common.conversions import Conversions as CV
from openpilot.selfdrive.car import create_button_events, get_safety_config
from openpilot.selfdrive.car.gm.radar_interface import RADAR_HEADER_MSG
from openpilot.selfdrive.car.gm.values import CAR, CruiseButtons, CarControllerParams, EV_CAR, CAMERA_ACC_CAR, CanBus, CC_ONLY_CAR, GMFlags, ALT_ACC_CAR, \
                                              gm_cruise_rule, gm_bolt_pedal
from openpilot.selfdrive.car.interfaces import CarInterfaceBase, TorqueFromLateralAccelCallbackType, FRICTION_THRESHOLD
from openpilot.selfdrive.controls.lib.drive_helpers import get_friction
from openpilot.common.realtime import DT_CTRL

from openpilot.common.params import Params
from openpilot.selfdrive.car.gm import bolt_pedal
from openpilot.selfdrive.car.gm.bolt_tune import get_bolt_tune, make_torque_from_lateral_accel, apply_bolt_tune

ButtonType = car.CarState.ButtonEvent.Type
EventName = car.CarEvent.EventName
GearShifter = car.CarState.GearShifter
TransmissionType = car.CarParams.TransmissionType
NetworkLocation = car.CarParams.NetworkLocation
ACCELERATOR_POS_MSG = 0xBE  # ECMAcceleratorPos
BUTTONS_DICT = {CruiseButtons.RES_ACCEL: ButtonType.accelCruise, CruiseButtons.DECEL_SET: ButtonType.decelCruise,
                CruiseButtons.MAIN: ButtonType.altButton3, CruiseButtons.CANCEL: ButtonType.cancel}
CANCEL_ALL_OFF_TIME = 0.4  # optech 2026-12-13 (values.gm_cruise_rule): CANCEL held this long turns everything off


NON_LINEAR_TORQUE_PARAMS = {
  CAR.BOLT_EUV: [2.6531724862969748, 1.0, 0.1919764879840985, 0.009054123646805178],
  CAR.ACADIA: [4.78003305, 1.0, 0.3122, 0.05591772],
  CAR.SILVERADO: [3.29974374, 1.0, 0.25571356, 0.0465122]
}


class CarInterface(CarInterfaceBase):
  def __init__(self, CP, CarController, CarState):
    super().__init__(CP, CarController, CarState)
    self.cruise_rule = gm_cruise_rule(CP)  # optech 2026-12-13: cruise main = steering only (values.gm_cruise_rule)
    self.cancel_frames = 0           # frames the CANCEL button has been held
    self.main_pressed_prev = False
    self.main_press_edge = False     # the cruise main button went down this frame (controlsd optech_steer_engage)
    self.main_held = False           # ... is down now
    self.optech_steer_hold = False   # set by controlsd (optech_steer_engage.hold)
    # Bolt EV comma pedal (2026-12-22, cruise_rule_events)
    self.bolt_pedal = gm_bolt_pedal(CP)
    self.pedal_main_steer = False    # the cruise main button pressed while on with the car's main off -> steering only
    self.car_main_prev = False
    self.main_cancel_wait = 0        # frames in which the car's main going off belongs to a press that turned all off
    # ... the car's own regular cruise after SET / RES with its main on (2026-12-26, pedal_cruise_step)
    self.pedal_cancel_frames = 0     # frames openpilot has been cancelling it with no button held
    self.pedal_hold_frames = 0       # frames it has been on without openpilot cancelling it
    self.pedal_cruise_note = None    # a line for the diag record this frame (controlsd pedal_cruise_events)

  @staticmethod
  def get_pid_accel_limits(CP, current_speed, cruise_speed):
    if CP.carFingerprint == CAR.BOLT_CC and CP.enableGasInterceptor:
      return bolt_pedal.accel_limits(current_speed)  # StarPilot BOLT_PEDAL_LONG_CARS
    return CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX

  # Determined by iteratively plotting and minimizing error for f(angle, speed) = steer.
  @staticmethod
  def get_steer_feedforward_volt(desired_angle, v_ego):
    desired_angle *= 0.02904609
    sigmoid = desired_angle / (1 + fabs(desired_angle))
    return 0.10006696 * sigmoid * (v_ego + 3.12485927)

  def get_steer_feedforward_function(self):
    if self.CP.carFingerprint in (CAR.VOLT, CAR.VOLT_CC):
      return self.get_steer_feedforward_volt
    else:
      return CarInterfaceBase.get_steer_feedforward_default

  def torque_from_lateral_accel_siglin(self, lateral_accel_value: float, torque_params: car.CarParams.LateralTorqueTuning,
                                       lateral_accel_error: float, lateral_accel_deadzone: float, friction_compensation: bool) -> float:
    friction = get_friction(lateral_accel_error, lateral_accel_deadzone, FRICTION_THRESHOLD, torque_params, friction_compensation)

    def sig(val):
      return 1 / (1 + exp(-val)) - 0.5

    # The "lat_accel vs torque" relationship is assumed to be the sum of "sigmoid + linear" curves
    # An important thing to consider is that the slope at 0 should be > 0 (ideally >1)
    # This has big effect on the stability about 0 (noise when going straight)
    # ToDo: To generalize to other GMs, explore tanh function as the nonlinear
    non_linear_torque_params = NON_LINEAR_TORQUE_PARAMS.get(self.CP.carFingerprint)
    assert non_linear_torque_params, "The params are not defined"
    a, b, c, _ = non_linear_torque_params
    steer_torque = (sig(lateral_accel_value * a) * b) + (lateral_accel_value * c)
    return float(steer_torque) + friction

  def torque_from_lateral_accel(self) -> TorqueFromLateralAccelCallbackType:
    bolt_tune = get_bolt_tune(self.CP)  # optech: Bolt EV without ACC, StarPilot's curve
    if bolt_tune is not None:
      return make_torque_from_lateral_accel(bolt_tune)
    if self.CP.carFingerprint in NON_LINEAR_TORQUE_PARAMS:
      return self.torque_from_lateral_accel_siglin
    else:
      return self.torque_from_lateral_accel_linear

  @staticmethod
  def _get_params(ret, candidate, fingerprint, car_fw, experimental_long, docs):
    ret.carName = "gm"
    ret.safetyConfigs = [get_safety_config(car.CarParams.SafetyModel.gm)]
    ret.autoResumeSng = False
    ret.enableBsm = 0x142 in fingerprint[CanBus.POWERTRAIN]

    # optech: Bolt EV 2017-21 without ACC - comma pedal only with its toggle on the 볼트 EV 설정 page and the pedal on the bus
    if candidate == CAR.BOLT_CC:
      ret.enableGasInterceptor = 0x201 in fingerprint[CanBus.POWERTRAIN] and Params().get_bool(bolt_pedal.PEDAL_PARAM)
      if ret.enableGasInterceptor and Params().get_bool(bolt_pedal.DRIVE_PARAM):
        ret.flags |= GMFlags.BOLT_PEDAL_DRIVE.value
      if Params().get_bool(bolt_pedal.YEAR_2017_PARAM):
        ret.flags |= GMFlags.BOLT_2017.value
        ret.safetyConfigs[0].safetyParam |= Panda.FLAG_GM_BOLT_2017

    if candidate in EV_CAR:
      ret.transmissionType = TransmissionType.direct
    else:
      ret.transmissionType = TransmissionType.automatic

    ret.longitudinalTuning.deadzoneBP = [0.]
    ret.longitudinalTuning.deadzoneV = [0.15]

    ret.longitudinalTuning.kpBP = [5., 35.]
    ret.longitudinalTuning.kiBP = [0.]

    if candidate in CAMERA_ACC_CAR:
      ret.experimentalLongitudinalAvailable = candidate not in (CC_ONLY_CAR | ALT_ACC_CAR)
      ret.networkLocation = NetworkLocation.fwdCamera
      ret.radarUnavailable = True  # no radar
      ret.pcmCruise = True
      ret.safetyConfigs[0].safetyParam |= Panda.FLAG_GM_HW_CAM
      ret.minEnableSpeed = 5 * CV.KPH_TO_MS
      ret.minSteerSpeed = 10 * CV.KPH_TO_MS

      # Tuning for experimental long
      ret.longitudinalTuning.kpV = [2.0, 1.5]
      ret.longitudinalTuning.kiV = [0.72]
      ret.stoppingDecelRate = 2.0  # reach brake quickly after enabling
      ret.vEgoStopping = 0.25
      ret.vEgoStarting = 0.25

      if experimental_long and ret.experimentalLongitudinalAvailable:
        ret.pcmCruise = False
        ret.openpilotLongitudinalControl = True
        ret.safetyConfigs[0].safetyParam |= Panda.FLAG_GM_HW_CAM_LONG

      # optech: no ACC - openpilot steers while the car's regular cruise is on (ECMCruiseControl); speed stays with the car
      if candidate in CC_ONLY_CAR:
        ret.safetyConfigs[0].safetyParam |= Panda.FLAG_GM_NO_ACC
        ret.minEnableSpeed = -1.  # the car's cruise decides when it can be set
        if ACCELERATOR_POS_MSG not in fingerprint[CanBus.POWERTRAIN]:
          ret.flags |= GMFlags.NO_ACCELERATOR_POS_MSG.value

        # ... with a comma pedal openpilot does the speed: SET / RESUME engage (the car's cruise main off or on)
        if ret.enableGasInterceptor:
          ret.safetyConfigs[0].safetyParam |= Panda.FLAG_GM_PEDAL
          ret.pcmCruise = False
          ret.openpilotLongitudinalControl = True
          ret.stoppingControl = True
          ret.stoppingDecelRate = 0.8
          ret.stopAccel = 0.
          ret.vEgoStopping = 0.5
          ret.vEgoStarting = 0.5
          # this base's long control is a PID on the speed error: ds5ajd's Bolt EV gains (same kind of controller);
          # StarPilot's pedal map and limits turn its output into the pedal (bolt_pedal.py)
          ret.longitudinalTuning.kpBP = [0., 18.0 * CV.KPH_TO_MS, 80.0 * CV.KPH_TO_MS]
          ret.longitudinalTuning.kpV = [1.10, 1.0, 0.76]
          ret.longitudinalTuning.kiBP = [0., 18.0 * CV.KPH_TO_MS, 80.0 * CV.KPH_TO_MS]
          ret.longitudinalTuning.kiV = [0.140, 0.125, 0.115]
          ret.longitudinalTuning.kf = 1.0
          ret.longitudinalTuning.deadzoneBP = [0., 30. * CV.KPH_TO_MS]
          ret.longitudinalTuning.deadzoneV = [0., 0.10]

    else:  # ASCM, OBD-II harness
      ret.openpilotLongitudinalControl = True
      ret.networkLocation = NetworkLocation.gateway
      ret.radarUnavailable = RADAR_HEADER_MSG not in fingerprint[CanBus.OBSTACLE] and not docs
      ret.pcmCruise = False  # stock non-adaptive cruise control is kept off
      # supports stop and go, but initial engage must (conservatively) be above 18mph
      ret.minEnableSpeed = 18 * CV.MPH_TO_MS
      ret.minSteerSpeed = 7 * CV.MPH_TO_MS

      # Tuning
      ret.longitudinalTuning.kpV = [2.4, 1.5]
      ret.longitudinalTuning.kiV = [0.36]

    # These cars have been put into dashcam only due to both a lack of users and test coverage.
    # These cars likely still work fine. Once a user confirms each car works and a test route is
    # added to selfdrive/car/tests/routes.py, we can remove it from this list.
    # optech 2026-12-16: no GM car is dashcam only by this rule any more (carrot-wip comments it out too). The list cars
    # were "lack of users"; gateway (ASCM) cars without the radar on the object bus drive with camera-only leads (Korean
    # Malibu 2017 tester: no LRR header in the fingerprint), as everyone did with '대시캠 모드 해제' on. Cars that already
    # drove (radar seen, camera harness, Bolt EV / EUV) are not changed. (12-15: MALIBU out of the list)
    # ret.dashcamOnly = candidate in {CAR.CADILLAC_ATS, CAR.HOLDEN_ASTRA, CAR.BUICK_REGAL, CAR.EQUINOX} or \
    #                   (ret.networkLocation == NetworkLocation.gateway and ret.radarUnavailable)

    ret.dashcamOnly = False if ret.dashcamOnly and Params().get_bool("dp_car_dashcam_mode_removal") else ret.dashcamOnly

    # Start with a baseline tuning for all GM vehicles. Override tuning as needed in each model section below.
    ret.lateralTuning.pid.kiBP, ret.lateralTuning.pid.kpBP = [[0.], [0.]]
    ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.2], [0.00]]
    ret.lateralTuning.pid.kf = 0.00004   # full torque for 20 deg at 80mph means 0.00007818594
    ret.steerActuatorDelay = 0.1  # Default delay, not measured yet
    ret.tireStiffnessFactor = 0.444  # not optimized yet

    ret.steerLimitTimer = 0.4
    ret.radarTimeStep = 0.0667  # GM radar runs at 15Hz instead of standard 20Hz
    ret.longitudinalActuatorDelayUpperBound = 0.5  # large delay to initially start braking

    if candidate == CAR.VOLT:
      ret.mass = 1607.
      ret.wheelbase = 2.69
      ret.steerRatio = 17.7  # Stock 15.7, LiveParameters
      ret.tireStiffnessFactor = 0.469  # Stock Michelin Energy Saver A/S, LiveParameters
      ret.centerToFront = ret.wheelbase * 0.45  # Volt Gen 1, TODO corner weigh

      ret.lateralTuning.pid.kpBP = [0., 40.]
      ret.lateralTuning.pid.kpV = [0., 0.17]
      ret.lateralTuning.pid.kiBP = [0.]
      ret.lateralTuning.pid.kiV = [0.]
      ret.lateralTuning.pid.kf = 1.  # get_steer_feedforward_volt()
      ret.steerActuatorDelay = 0.2

    elif candidate == CAR.MALIBU:
      ret.mass = 1496.
      ret.wheelbase = 2.83
      ret.steerRatio = 15.8
      ret.centerToFront = ret.wheelbase * 0.4  # wild guess
      # optech 2026-12-15 (carrot-wip): torque instead of the weak GM baseline PID, so live torque learning and
      # '토크 사용자 설정' work; torque values = VOLT PREMIER 2017 via torque_data/substitute.toml
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.HOLDEN_ASTRA:
      ret.mass = 1363.
      ret.wheelbase = 2.662
      # Remaining parameters copied from Volt for now
      ret.centerToFront = ret.wheelbase * 0.4
      ret.steerRatio = 15.7

    elif candidate == CAR.ACADIA:
      ret.minEnableSpeed = -1.  # engage speed is decided by pcm
      ret.mass = 4353. * CV.LB_TO_KG
      ret.wheelbase = 2.86
      ret.steerRatio = 14.4  # end to end is 13.46
      ret.centerToFront = ret.wheelbase * 0.4
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.BUICK_LACROSSE:
      ret.mass = 1712.
      ret.wheelbase = 2.91
      ret.steerRatio = 15.8
      ret.centerToFront = ret.wheelbase * 0.4  # wild guess
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.BUICK_REGAL:
      ret.mass = 3779. * CV.LB_TO_KG  # (3849+3708)/2
      ret.wheelbase = 2.83  # 111.4 inches in meters
      ret.steerRatio = 14.4  # guess for tourx
      ret.centerToFront = ret.wheelbase * 0.4  # guess for tourx

    elif candidate == CAR.CADILLAC_ATS:
      ret.mass = 1601.
      ret.wheelbase = 2.78
      ret.steerRatio = 15.3
      ret.centerToFront = ret.wheelbase * 0.5

    elif candidate == CAR.ESCALADE:
      ret.minEnableSpeed = -1.  # engage speed is decided by pcm
      ret.mass = 5653. * CV.LB_TO_KG  # (5552+5815)/2
      ret.wheelbase = 2.95  # 116 inches in meters
      ret.steerRatio = 17.3
      ret.centerToFront = ret.wheelbase * 0.5
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate in (CAR.ESCALADE_ESV, CAR.ESCALADE_ESV_2019):
      ret.minEnableSpeed = -1.  # engage speed is decided by pcm
      ret.mass = 2739.
      ret.wheelbase = 3.302
      ret.steerRatio = 17.3
      ret.centerToFront = ret.wheelbase * 0.5
      ret.tireStiffnessFactor = 1.0

      if candidate == CAR.ESCALADE_ESV:
        ret.lateralTuning.pid.kiBP, ret.lateralTuning.pid.kpBP = [[10., 41.0], [10., 41.0]]
        ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.13, 0.24], [0.01, 0.02]]
        ret.lateralTuning.pid.kf = 0.000045
      else:
        ret.steerActuatorDelay = 0.2
        CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.BOLT_EUV:
      ret.mass = 1669.
      ret.wheelbase = 2.63779
      ret.steerRatio = 16.8
      ret.centerToFront = ret.wheelbase * 0.4
      ret.tireStiffnessFactor = 1.0
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.SILVERADO:
      ret.mass = 2450.
      ret.wheelbase = 3.75
      ret.steerRatio = 16.3
      ret.centerToFront = ret.wheelbase * 0.5
      ret.tireStiffnessFactor = 1.0
      # On the Bolt, the ECM and camera independently check that you are either above 5 kph or at a stop
      # with foot on brake to allow engagement, but this platform only has that check in the camera.
      # TODO: check if this is split by EV/ICE with more platforms in the future
      if ret.openpilotLongitudinalControl:
        ret.minEnableSpeed = -1.
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.EQUINOX:
      ret.mass = 3500. * CV.LB_TO_KG
      ret.wheelbase = 2.72
      ret.steerRatio = 14.4
      ret.centerToFront = ret.wheelbase * 0.4
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.TRAILBLAZER:
      ret.mass = 1345.
      ret.wheelbase = 2.64
      ret.steerRatio = 16.8
      ret.centerToFront = ret.wheelbase * 0.4
      ret.tireStiffnessFactor = 1.0
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    # ---- optech: more camera-harness ACC cars (StarPilot specs, via optech-hkg) ----
    elif candidate == CAR.TRAX:
      ret.mass = 1365.
      ret.wheelbase = 2.7
      ret.steerRatio = 16.4
      ret.centerToFront = ret.wheelbase * 0.4
      ret.steerActuatorDelay = 0.46  # StarPilot
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.SUBURBAN:
      ret.minEnableSpeed = -1.  # engage speed is decided by the car's ACC (StarPilot ALT_ACCS)
      ret.mass = 2731.
      ret.wheelbase = 3.302
      ret.steerRatio = 17.3
      ret.centerToFront = ret.wheelbase * 0.49
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    # ---- optech: cars without ACC (StarPilot / FrogPilot specs, via optech-hkg) ----
    elif candidate == CAR.VOLT_CC:
      ret.mass = 1607.
      ret.wheelbase = 2.69
      ret.steerRatio = 17.7
      ret.tireStiffnessFactor = 0.469
      ret.centerToFront = ret.wheelbase * 0.45
      ret.lateralTuning.pid.kpBP = [0., 40.]
      ret.lateralTuning.pid.kpV = [0., 0.17]
      ret.lateralTuning.pid.kiBP = [0.]
      ret.lateralTuning.pid.kiV = [0.]
      ret.lateralTuning.pid.kf = 1.  # get_steer_feedforward_volt()
      ret.steerActuatorDelay = 0.2

    elif candidate == CAR.BOLT_CC:
      ret.mass = 1616.
      ret.wheelbase = 2.60096
      ret.steerRatio = 16.8
      ret.centerToFront = ret.wheelbase * 0.4
      ret.tireStiffnessFactor = 1.0
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
      apply_bolt_tune(ret, get_bolt_tune(ret))  # StarPilot 2018-21 / 2017 (볼트 EV 설정)

    elif candidate == CAR.TRAILBLAZER_CC:
      ret.mass = 1345.
      ret.wheelbase = 2.64
      ret.steerRatio = 16.8
      ret.centerToFront = ret.wheelbase * 0.4
      ret.tireStiffnessFactor = 1.0
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.EQUINOX_CC:
      ret.mass = 3500. * CV.LB_TO_KG
      ret.wheelbase = 2.72
      ret.steerRatio = 14.4
      ret.centerToFront = ret.wheelbase * 0.4
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.MALIBU_CC:
      ret.mass = 1450.
      ret.wheelbase = 2.8
      ret.steerRatio = 18.25
      ret.centerToFront = ret.wheelbase * 0.4
      ret.tireStiffnessFactor = 0.997
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.SILVERADO_CC:
      ret.mass = 2450.
      ret.wheelbase = 3.75
      ret.steerRatio = 16.3
      ret.centerToFront = ret.wheelbase * 0.5
      ret.tireStiffnessFactor = 1.0
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.SUBURBAN_CC:
      ret.mass = 2731.
      ret.wheelbase = 3.302
      ret.steerRatio = 17.3
      ret.centerToFront = ret.wheelbase * 0.49
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.YUKON_CC:
      ret.mass = 2541.
      ret.wheelbase = 2.95
      ret.steerRatio = 16.3
      ret.centerToFront = ret.wheelbase * 0.4
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.CT6_CC:
      ret.mass = 2358.
      ret.wheelbase = 3.11
      ret.steerRatio = 17.7
      ret.centerToFront = ret.wheelbase * 0.4
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.XT4_CC:
      ret.mass = 1660.
      ret.wheelbase = 2.78
      ret.steerRatio = 14.4
      ret.centerToFront = ret.wheelbase * 0.4
      ret.steerActuatorDelay = 0.2
      ret.minSteerSpeed = 30 * CV.MPH_TO_MS  # StarPilot
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    elif candidate == CAR.XT5_CC:
      ret.mass = 1810.
      ret.wheelbase = 2.86
      ret.steerRatio = 16.34
      ret.centerToFront = ret.wheelbase * 0.5
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    return ret

  # returns a car.CarState
  def _update(self, c):
    ret = self.CS.update(self.cp, self.cp_cam, self.cp_loopback)

    # Don't add event if transitioning from INIT, unless it's to an actual button
    if self.CS.cruise_buttons != CruiseButtons.UNPRESS or self.CS.prev_cruise_buttons != CruiseButtons.INIT:
      ret.buttonEvents = create_button_events(self.CS.cruise_buttons, self.CS.prev_cruise_buttons, BUTTONS_DICT,
                                              unpressed_btn=CruiseButtons.UNPRESS)

    # The ECM allows enabling on falling edge of set, but only rising edge of resume
    # (optech 2026-12-13 cruise rule: the car's cruise going off neither turns openpilot off nor does a short CANCEL,
    # cruise_rule_events below)
    events = self.create_common_events(ret, extra_gears=[GearShifter.sport, GearShifter.low,
                                                         GearShifter.eco, GearShifter.manumatic],
                                       pcm_enable=self.CP.pcmCruise and not self.cruise_rule,
                                       enable_buttons=(ButtonType.decelCruise,), cancel_disables=not self.cruise_rule)
    if not self.CP.pcmCruise:
      if any(b.type == ButtonType.accelCruise and b.pressed for b in ret.buttonEvents):
        events.add(EventName.buttonEnable)
    if self.cruise_rule:
      self.cruise_rule_events(ret, c, events)

    # Enabling at a standstill with brake is allowed
    # TODO: verify 17 Volt can enable for the first time at a stop and allow for all GMs
    below_min_enable_speed = ret.vEgo < self.CP.minEnableSpeed or self.CS.moving_backward
    if below_min_enable_speed and not (ret.standstill and ret.brake >= 20 and
                                       self.CP.networkLocation == NetworkLocation.fwdCamera):
      events.add(EventName.belowEngageSpeed)
    if ret.cruiseState.standstill:
      events.add(EventName.resumeRequired)
    if ret.vEgo < self.CP.minSteerSpeed:
      events.add(EventName.belowSteerSpeed)
    # optech: comma pedal on an EV - no pedal is regen braking only in L / one pedal mode
    # (2026-12-11: D too with 'D 모드에서도 사용' = GMFlags.BOLT_PEDAL_DRIVE, ds5ajd 0814 / Boltpilot did not check the gear)
    pedal_drive_ok = bool(self.CP.flags & GMFlags.BOLT_PEDAL_DRIVE) and ret.gearShifter == GearShifter.drive
    self.CS.pedal_gear_ok = not (self.CP.enableGasInterceptor and self.CP.transmissionType == TransmissionType.direct and
                                 not self.CS.single_pedal_mode and not pedal_drive_ok)
    # 2026-12-18 under the cruise rule (values.gm_cruise_rule, the pedal Bolt too) the gear only keeps openpilot's speed
    # control off - steering only runs in any forward gear (controlsd pedal_long_block shows this alert on SET / RES)
    if not self.CS.pedal_gear_ok and not self.cruise_rule:
      events.add(EventName.brakeUnavailableDEPRECATED)  # optech: own L-mode alert in events.py

    ret.events = events.to_msg()

    return ret

  def cruise_rule_events(self, ret, c, events):
    """optech 2026-12-13 (values.gm_cruise_rule, as the Hyundai interface cruise_rule_events): the on / off events
    from the buttons. Steering only from the cruise main turning on is controlsd's optech_steer_engage (main_press_edge /
    main_held here, cruiseState.available = ECMEngineStatus.CruiseMainOn); speed control pausing on a short CANCEL or
    the brake with openpilot long is controlsd's update_long_pause; with the car's ACC / regular cruise the car does that
    and openpilot keeps steering (no pcmDisable).
    Bolt EV comma pedal with the car's cruise main OFF (SET / RES turned openpilot on; 2026-12-22 tester 엘살): the
    cruise main button there turns the car's main ON: that is steering only (controlsd update_long_pause), not all off -
    all off left the car's main on with openpilot off and it took two more presses to get steering back. The car's main
    going off while openpilot is on = all off, as on the other GM cars. A short CANCEL
    is the common rule above here too (the owner, 2026-12-22: no menu for all off at once)."""
    pedal_main_off = self.bolt_pedal and not self.CS.car_main_on

    # CANCEL held 0.4 s -> all off (every frame while it stays held, so it also keeps openpilot from coming on)
    self.cancel_frames = self.cancel_frames + 1 if self.CS.cruise_buttons == CruiseButtons.CANCEL else 0
    if self.cancel_frames >= int(CANCEL_ALL_OFF_TIME / DT_CTRL):
      events.add(EventName.buttonCancel)

    # the cruise main button pressed while openpilot is on -> all off (the car's cruise main goes off as well)
    main_pressed = self.CS.cruise_buttons == CruiseButtons.MAIN
    self.main_press_edge = main_pressed and not self.main_pressed_prev
    self.main_held = main_pressed
    self.pedal_main_steer = pedal_main_off and self.main_press_edge and c.enabled
    self.main_cancel_wait = max(self.main_cancel_wait - 1, 0)
    if self.main_press_edge and c.enabled and not self.optech_steer_hold and not pedal_main_off:
      events.add(EventName.buttonCancel)
      self.main_cancel_wait = int(1. / DT_CTRL)
    self.main_pressed_prev = main_pressed
    if self.bolt_pedal:
      if self.car_main_prev and not self.CS.car_main_on and c.enabled and self.main_cancel_wait == 0:
        events.add(EventName.buttonCancel)  # e.g. the main button pressed twice quickly
      self.car_main_prev = self.CS.car_main_on
      self.pedal_cruise_step(ret, c)

    if self.CP.pcmCruise and ret.cruiseState.enabled and not self.CS.out.cruiseState.enabled:
      # the driver's SET / RES turned the car's ACC / regular cruise on -> openpilot on as well (steering + the car's
      # speed control); already on (steering only): stays on
      events.add(EventName.pcmEnable)

    # the car's cruise mode (adaptive or regular, ASCMActiveCruiseControlStatus.ACCCruiseState) only decides how the
    # car holds the speed: steering does not wait for it (2026-12-13 Trailblazer tester: regular cruise gave no steering)
    if EventName.wrongCruiseMode in events.events:
      events.events = [e for e in events.events if e != EventName.wrongCruiseMode]

  def pedal_cruise_step(self, ret, c):
    """Bolt EV comma pedal (2026-12-26, tester ZoRo; the owner: '크루즈 (조향만) -> SET (페달까지)' as carrot / StarPilot):
    with the car's cruise main on the ECM hears SET / RES too and starts its own regular cruise. openpilot takes the
    speed with the pedal and cancels that cruise (controlsd pedal_cruise_cancel -> carcontroller). When it is still on
    after CRUISE_CANCEL_TIME (pedal_cruise_stuck) the pedal lets go and the car's cruise keeps the speed, with an alert.
    The next SET / RES tries again."""
    cancel_max = int(bolt_pedal.CRUISE_CANCEL_TIME / DT_CTRL)
    idle = self.CS.cruise_buttons == CruiseButtons.UNPRESS
    self.pedal_cruise_note = None
    if any(b.type in (ButtonType.accelCruise, ButtonType.decelCruise) for b in ret.buttonEvents):
      # (the alert goes as well: its event would keep this SET / RES from turning the pedal on)
      self.pedal_cancel_frames = self.pedal_hold_frames = 0
    if not ret.cruiseState.enabled:
      if 0 < self.pedal_cancel_frames < cancel_max and not ret.brakePressed:
        self.pedal_cruise_note = f"차 크루즈 취소됨 ({self.pedal_cancel_frames * DT_CTRL:.2f}초, {ret.vEgo * 3.6:.0f} km/h)"
      self.pedal_cancel_frames = self.pedal_hold_frames = 0
    elif c.cruiseControl.cancel:
      self.pedal_hold_frames = 0
      if idle:
        self.pedal_cancel_frames += 1
        if self.pedal_cancel_frames == cancel_max:
          self.pedal_cruise_note = f"차 크루즈가 취소 신호를 안 받음 -> 조향만 ({ret.vEgo * 3.6:.0f} km/h)"
    elif idle:
      self.pedal_hold_frames += 1
    self.CS.pedal_cruise_stuck = self.pedal_cancel_frames >= cancel_max
    self.CS.pedal_cruise_hold = self.pedal_hold_frames >= int(bolt_pedal.CRUISE_HOLD_TIME / DT_CTRL)

  def apply(self, c, now_nanos):
    return self.CC.update(c, self.CS, now_nanos)
