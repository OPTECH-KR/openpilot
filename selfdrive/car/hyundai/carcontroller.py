from random import randint

from cereal import car
from openpilot.common.conversions import Conversions as CV
from openpilot.common.params import Params
from openpilot.common.numpy_fast import clip, interp
from openpilot.common.realtime import DT_CTRL
from opendbc.can.packer import CANPacker
from openpilot.selfdrive.car import apply_driver_steer_torque_limits, common_fault_avoidance, create_gas_interceptor_command
from openpilot.selfdrive.car.hyundai import pedal as hkg_pedal
from openpilot.selfdrive.car.hyundai import hyundaicanfd, hyundaican
from openpilot.selfdrive.car.hyundai.hyundaicanfd import CanBus
from openpilot.selfdrive.car.hyundai.values import HyundaiFlags, Buttons, CarControllerParams, CANFD_CAR, CAR, \
                                                   optech_steer_max
from openpilot.selfdrive.controls.lib import optech_brake_resume

VisualAlert = car.CarControl.HUDControl.VisualAlert
LongCtrlState = car.CarControl.Actuators.LongControlState

# EPS faults if you apply torque while the steering angle is above 90 degrees for more than 1 second
# All slightly below EPS thresholds to avoid fault
MAX_ANGLE = 85
MAX_ANGLE_FRAMES = 89
MAX_ANGLE_CONSECUTIVE_FRAMES = 2

# KIA SOUL EV (SK3), carrot e5cf102 via optech-hkg (2026-12-13, measured in that car): its MDPS starts taking our torque
# (MDPS12 ToiActive 0 -> 1) only when the requested torque is near 0 at its check - every start seen was at |torque| <= 9,
# a steady 30..409 was refused for good. So while it does not take our torque (ignored anyway), send 0 with the request
# bit still on: it starts at its next check and our torque then ramps up from 0. Carrot also found: do NOT toggle the
# request bit to coax it (faults the MDPS or turns short slips into full drops); keep the request steady.
SK3_NOACT_ZERO_FRAMES = 10    # MDPS not taking torque this long (100 Hz, small debounce) -> send 0
SK3_NOACT_WARN_FRAMES = 100   # ... and this long while moving -> cluster 'keep hands on wheel'

# optech HKG > 브레이크 후 다시 켜기 (optech-hkg carcontroller): when RES / SET may turn the car's SCC back on (res_allowed)
RES_MIN_KPH = 30.0       # no lead: from this speed
RES_LEAD_MIN_KPH = 5.0   # with a lead: once moving (at a standstill the car refuses)
RES_TRY_S = 3.0          # the SCC still off after this long -> stop pressing ...
RES_RETRY_KPH = 5.0      # ... until the speed is this much higher, a lead shows up,
RES_HOLD_S = 15.0        # ... or this long has passed


def process_hud_alert(enabled, fingerprint, hud_control):
  sys_warning = (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw))

  # initialize to no line visible
  # TODO: this is not accurate for all cars
  sys_state = 1
  if hud_control.leftLaneVisible and hud_control.rightLaneVisible or sys_warning:  # HUD alert only display when LKAS status is active
    sys_state = 3 if enabled or sys_warning else 4
  elif hud_control.leftLaneVisible:
    sys_state = 5
  elif hud_control.rightLaneVisible:
    sys_state = 6

  # initialize to no warnings
  left_lane_warning = 0
  right_lane_warning = 0
  if hud_control.leftLaneDepart:
    left_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2
  if hud_control.rightLaneDepart:
    right_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2

  return sys_warning, sys_state, left_lane_warning, right_lane_warning



def optech_driver_steer_limits(apply_torque, apply_torque_last, driver_torque, P, base, limit):
  """selfdrive.car.apply_driver_steer_torque_limits for a '최대 조향 힘' above the car's own (values.optech_steer_max,
  optech-hkg 86f925e35). The driver override is the car's own: the same driver torque gives the same cap as with
  STEER_MAX = base. Only while the driver is not holding against openpilot (the cap would be the full base) may the
  torque go on past base, up to limit. Same rate limits (STEER_DELTA_UP / DOWN). The panda (max 384, same rates)
  allows all of it: its driver cap uses 384, which is never below this one."""
  driver_max_torque = base + (P.STEER_DRIVER_ALLOWANCE + driver_torque * P.STEER_DRIVER_FACTOR) * P.STEER_DRIVER_MULTIPLIER
  driver_min_torque = -base + (-P.STEER_DRIVER_ALLOWANCE + driver_torque * P.STEER_DRIVER_FACTOR) * P.STEER_DRIVER_MULTIPLIER
  max_steer_allowed = limit if driver_max_torque >= base else max(driver_max_torque, 0)
  min_steer_allowed = -limit if driver_min_torque <= -base else min(driver_min_torque, 0)
  apply_torque = clip(apply_torque, min_steer_allowed, max_steer_allowed)

  if apply_torque_last > 0:
    apply_torque = clip(apply_torque, max(apply_torque_last - P.STEER_DELTA_DOWN, -P.STEER_DELTA_UP),
                        apply_torque_last + P.STEER_DELTA_UP)
  else:
    apply_torque = clip(apply_torque, apply_torque_last - P.STEER_DELTA_UP,
                        min(apply_torque_last + P.STEER_DELTA_DOWN, P.STEER_DELTA_UP))

  return int(round(float(apply_torque)))

class CarController:
  def __init__(self, dbc_name, CP, VM):
    self.CP = CP
    self.CAN = CanBus(CP)
    self.params = CarControllerParams(CP)
    # HKG > '최대 조향 힘' (values.optech_steer_max): torque counted in units of the car's own STEER_MAX (steer_base),
    # only the limit may be higher. steer_base == steer_limit (menu 0) = exactly the old code path
    self.steer_base, self.steer_limit = optech_steer_max(CP, self.params.STEER_MAX)
    self.packer = CANPacker(dbc_name)
    self.angle_limit_counter = 0
    self.sk3 = CP.carFingerprint == CAR.KIA_SOUL_EV_SK3
    self.mdps_noact_frames = 0  # SK3: frames the MDPS has not taken our torque while steering is on
    self.lkas_noact_frames = 0  # SK3: the same while moving (cluster warning)
    self.frame = 0

    self.accel_last = 0
    self.apply_steer_last = 0
    self.car_fingerprint = CP.carFingerprint
    self.last_button_frame = 0

    # optech: set speed sync after engaging (set_speed_sync)
    self.set_current_speed = Params().get_bool("OptechCruiseSetCurrent")
    self.ldws_car = Params().get_bool("OptechLdwsCar")  # 토글 > LDWS 차량 (read at start: reboot to apply)
    self.cam_haptic = 0  # 과속 단속 알림 (read every 5 s in update)
    self.jerk_start = 1.0  # optech 속도 > 재출발 가속 (JerkStartLimit x 0.1)
    self.start_frame = -1000  # last frame the car was stopped / stopping
    # optech: cars without SCC; with a comma pedal openpilot does the speed through the accelerator (pedal.py)
    self.non_scc = bool(CP.flags & HyundaiFlags.NON_SCC)
    self.pedal = bool(CP.flags & HyundaiFlags.NON_SCC_PEDAL)
    self.pedal_packer = CANPacker(hkg_pedal.command_dbc(CP)) if self.pedal else None
    self.pedal_gas_last = 0.
    self.pedal_max = hkg_pedal.max_cap(CP) if self.pedal else 0.
    self.pedal_cancel_frame = 0
    # Kia Ray EV (optech-hkg 2026-11-29): own 8-byte LFAHDA_MFC and the LKA icon in LKAS11, like carrot
    self.lfa_8byte = bool(CP.flags & HyundaiFlags.SEND_LFA_8BYTE)
    # Kia Ray EV with the comma pedal: carrot's rules (pedal.is_ray_pedal; optech-hkg 2026-11-30)
    self.ray_pedal = hkg_pedal.is_ray_pedal(CP)
    # optech '롱컨' (SCC 롱컨 개조): the radar's own SCC messages go on with openpilot's accel (hyundaican)
    self.scc2_long = bool(CP.flags & HyundaiFlags.SCC2_LONG)
    # optech MDPS 저속개조 (2026-12-06, from optech-hkg): LKAS11 and CLU11 also to the MDPS on bus 1, MDPS12 to the camera
    self.mdps_bus1 = bool(CP.flags & HyundaiFlags.MDPS_BUS1)
    # K7 / K7 HEV / K9 / G90 (2026-12-13, optech-hkg): only the MDPS12 copy for the camera (HyundaiFlags.MDPS12_CAM)
    self.mdps12_cam = bool(CP.flags & HyundaiFlags.MDPS12_CAM)
    self.clu11_mdps_cnt = 0
    self.cruise_on_prev = False
    self.sync_target = 0  # set speed to reach, in the cluster unit; 0 = nothing to do
    self.sync_start_frame = 0
    self.sync_button_frame = 0
    self.sync_wait = 10
    self.sync_alive = 0
    self.sync_alive_frame = 0
    # optech HKG > 순정 SCC 자동 감속 (OptechStockSccSpeed, 2026-12-04, as optech-hkg): on the car's own SCC (CAN, with
    # SCC), openpilot's camera / curve slow-down moves the car's set speed with SET- / RES+ (stock_scc_auto_speed).
    # Read at start (restart to apply); controlsd hands over the speed in optech_auto_kph (0 = none)
    self.auto_speed = not CP.openpilotLongitudinalControl and not self.non_scc and CP.carFingerprint not in CANFD_CAR \
                      and Params().get_bool("OptechStockSccSpeed")
    self.optech_auto_kph = 0.
    # optech '운전자 모니터링' red alert on the car's own SCC (optech-hkg 597c59ab1, spst 2026-12-13): controlsd sets
    # optech_dm_slow while it lasts and SET- brings the car's set speed down to the SCC's lowest (stock_scc_dm_slow)
    self.dm_slow_ok = not CP.openpilotLongitudinalControl and not self.non_scc and CP.carFingerprint not in CANFD_CAR
    self.optech_dm_slow = False
    self.auto_active = False  # the set speed is (being) moved for a camera / curve
    self.auto_driver = 0  # the driver's set speed to go back to, in the cluster unit
    self.auto_suppress = False  # the driver's own button during it: no more until the camera / curve is passed
    self.auto_back_frame = 0  # since when it is going back to the driver's set speed
    self.auto_raising = False  # going up toward a higher curve speed (all the way, not stopping 1 short)
    # optech HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림 (2026-12-04, as optech-hkg) on the car's own SCC (CAN,
    # with SCC): controlsd (selfdrive/controls/lib/optech_speed_up.py) hands the higher set speed in optech_raise_kph
    # (km/h, 0 = none; both settings 0 = always 0) and stock_scc_raise presses RES+ up to it
    self.speed_up = not CP.openpilotLongitudinalControl and not self.non_scc and CP.carFingerprint not in CANFD_CAR
    self.optech_raise_kph = 0.
    self.raise_target = 0  # set speed to reach, in the cluster unit; 0 = nothing to do
    self.raise_frame = 0  # when the car's set speed last went up toward raise_target (or it was set)
    self.raise_last_set = 0  # the car's set speed then
    self.raise_given_up = 0  # a target the car did not go toward for 5 s: not tried again until a higher one or a new start
    # optech HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (2026-12-04, as optech-hkg) on the car's own SCC (CAN, with SCC):
    # controlsd (selfdrive/controls/lib/optech_brake_resume.py) hands the button in optech_resume (1 RES: the set speed
    # from before braking, 2 SET: the current speed, 0 nothing) and stock_scc_resume presses it. Only when the panda got
    # HYUNDAI_PARAM_OPTECH_RESUME at this start (it lets the button through after a brake pause only)
    self.brake_resume = not CP.openpilotLongitudinalControl and not self.non_scc and CP.carFingerprint not in CANFD_CAR \
                        and optech_brake_resume.resume_car(CP)
    self.optech_resume = 0
    self.res_try_frame = -1  # frame of the first press of the current try (-1: not trying)
    self.res_hold = False    # the car did not take it for RES_TRY_S: wait for a better chance
    self.res_hold_kph = 0.
    self.res_hold_lead = False
    self.res_hold_frame = 0
    self.resume_press_frame = -1000  # last frame openpilot pressed RES / SET to turn the SCC back on
    # optech HKG > 카메라 구간 HUD 깜박임 (OptechHudBlink, 2026-12-04, as optech-hkg) on cars that get openpilot's
    # LFAHDA_MFC (SEND_LFA): controlsd hands optech_hda (0 nothing, 1 '카메라 감속' handles the speed, 2 slowing for a
    # camera; hyundaican.optech_hda_values). hud_blink: the menu (0 AUTO + lane icon, 1 AUTO only, 2 no blink,
    # 3 사용 안 함 = the message as before), read every 5 s. cluster_kph: km/h per cluster unit (controlsd reads it)
    self.optech_hda = 0
    self.hud_blink = 3
    self.cluster_kph = 1.

  def clu11_to_mdps(self, CS, lat_active):
    """optech MDPS 저속개조 (from optech-hkg, OPKR enabled_speed): while openpilot steers below 60 km/h (38 mph) the MDPS
    is told 60, so it takes the torque at low speed; otherwise the car's own speed. The panda holds the car's CLU11 back
    from the MDPS meanwhile (0.4 s after openpilot's last one)."""
    speed = float(CS.clu11["CF_Clu_Vanz"])
    low = 60. if CS.is_metric else 38.
    if lat_active and speed < low:
      speed = low
    self.clu11_mdps_cnt = (self.clu11_mdps_cnt + 1) % 0x10
    return hyundaican.create_clu11_to_mdps(self.packer, CS.clu11, self.clu11_mdps_cnt, speed)

  def update(self, CC, CS, now_nanos):
    actuators = CC.actuators
    hud_control = CC.hudControl

    # steering torque
    new_steer = int(round(actuators.steer * self.steer_base))
    if self.steer_limit == self.steer_base:
      apply_steer = apply_driver_steer_torque_limits(new_steer, self.apply_steer_last, CS.out.steeringTorque, self.params)
    else:
      apply_steer = optech_driver_steer_limits(new_steer, self.apply_steer_last, CS.out.steeringTorque, self.params,
                                               self.steer_base, self.steer_limit)

    # >90 degree steering fault prevention
    self.angle_limit_counter, apply_steer_req = common_fault_avoidance(abs(CS.out.steeringAngleDeg) >= MAX_ANGLE, CC.latActive,
                                                                       self.angle_limit_counter, MAX_ANGLE_FRAMES,
                                                                       MAX_ANGLE_CONSECUTIVE_FRAMES)

    if self.sk3:
      # KIA SOUL EV (SK3), carrot e5cf102: no 2-frame request cut above 85 degrees. This MDPS drops steering at each
      # cut and has to start again, so it let go over and over through every sharp turn; the >90 degree EPS fault the
      # cut prevents was never seen on this car (it held steering at 89 degrees under high torque)
      apply_steer_req = CC.latActive

    if not CC.latActive:
      apply_steer = 0

    # KIA SOUL EV (SK3): MDPS not taking our torque -> request 0 so it starts, then ramp up from 0 (see SK3_NOACT_*)
    mdps_noact = self.sk3 and CC.latActive and int(round(getattr(CS, "steer_state", 1))) == 0
    self.mdps_noact_frames = self.mdps_noact_frames + 1 if mdps_noact else 0
    self.lkas_noact_frames = self.lkas_noact_frames + 1 if mdps_noact and CS.out.vEgoRaw >= 2.0 else 0
    if self.mdps_noact_frames >= SK3_NOACT_ZERO_FRAMES:
      apply_steer = 0

    # Hold torque with induced temporary fault when cutting the actuation bit
    torque_fault = CC.latActive and not apply_steer_req

    self.apply_steer_last = apply_steer

    # accel + longitudinal
    accel = clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX)
    stopping = actuators.longControlState == LongCtrlState.stopping
    set_speed_in_units = hud_control.setSpeed * (CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH)

    # HUD messages
    sys_warning, sys_state, left_lane_warning, right_lane_warning = process_hud_alert(CC.enabled, self.car_fingerprint,
                                                                                      hud_control)
    self.cluster_kph = 1. if CS.is_metric else CV.MPH_TO_KPH
    # optech '과속 단속 알림' 1 핸들 진동 / 2 계기판 표시 (optech-hkg): controlsd sets both lane departs together for it
    if self.frame % 500 == 0:
      try:
        self.cam_haptic = int(Params().get("HapticFeedbackWhenSpeedCamera", encoding="utf8") or 0)
      except ValueError:
        self.cam_haptic = 0
      try:
        self.jerk_start = min(max(int(Params().get("JerkStartLimit", encoding="utf8") or 10), 1), 50) * 0.1
      except ValueError:
        self.jerk_start = 1.0
      try:
        self.hud_blink = int(Params().get("OptechHudBlink", encoding="utf8") or 3)
      except ValueError:
        self.hud_blink = 3
      if self.hud_blink not in (0, 1, 2, 3):
        self.hud_blink = 3
      if self.pedal:
        self.pedal_max = hkg_pedal.max_cap(self.CP)
    if hud_control.leftLaneDepart and hud_control.rightLaneDepart and self.cam_haptic in (1, 2):
      left_lane_warning = right_lane_warning = self.cam_haptic

    can_sends = []

    # optech-hkg cruise button rule (values.optech_cruise_rule): openpilot on for steering with speed control paused
    # (short CANCEL / brake) -> the SCC messages say off, so the cluster shows the cruise as off, not as an override.
    # Otherwise the same as CC.enabled (gas override: longActive off, override on)
    acc_on = CC.enabled and (CC.longActive or CC.cruiseControl.override)

    # *** common hyundai stuff ***

    # tester present - w/ no response (keeps relevant ECU disabled)
    # optech 2026-12-03: not on the cars without SCC (no radar; the comma pedal's panda mode blocks it anyway) and not
    # with '롱컨' (the radar keeps running)
    if self.frame % 100 == 0 and not (self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC.value) and \
       self.CP.openpilotLongitudinalControl and not self.non_scc and not self.scc2_long:
      # for longitudinal control, either radar or ADAS driving ECU
      addr, bus = 0x7d0, 0
      if self.CP.flags & HyundaiFlags.CANFD_HDA2.value:
        addr, bus = 0x730, self.CAN.ECAN
      can_sends.append([addr, 0, b"\x02\x3E\x80\x00\x00\x00\x00\x00", bus])

      # for blinkers
      if self.CP.flags & HyundaiFlags.ENABLE_BLINKERS:
        can_sends.append([0x7b1, 0, b"\x02\x3E\x80\x00\x00\x00\x00\x00", self.CAN.ECAN])

    # CAN-FD platforms
    if self.CP.carFingerprint in CANFD_CAR:
      hda2 = self.CP.flags & HyundaiFlags.CANFD_HDA2
      hda2_long = hda2 and self.CP.openpilotLongitudinalControl

      # steering control
      can_sends.extend(hyundaicanfd.create_steering_messages(self.packer, self.CP, self.CAN, CC.enabled, apply_steer_req, apply_steer))

      # prevent LFA from activating on HDA2 by sending "no lane lines detected" to ADAS ECU
      if self.frame % 5 == 0 and hda2:
        can_sends.append(hyundaicanfd.create_suppress_lfa(self.packer, self.CAN, CS.hda2_lfa_block_msg,
                                                          self.CP.flags & HyundaiFlags.CANFD_HDA2_ALT_STEERING))

      # LFA and HDA icons
      if self.frame % 5 == 0 and (not hda2 or hda2_long):
        can_sends.append(hyundaicanfd.create_lfahda_cluster(self.packer, self.CAN, CC.enabled))

      # blinkers
      if hda2 and self.CP.flags & HyundaiFlags.ENABLE_BLINKERS:
        can_sends.extend(hyundaicanfd.create_spas_messages(self.packer, self.CAN, self.frame, CC.leftBlinker, CC.rightBlinker))

      if self.CP.openpilotLongitudinalControl:
        if hda2:
          can_sends.extend(hyundaicanfd.create_adrv_messages(self.packer, self.CAN, self.frame))
        if self.frame % 2 == 0:
          can_sends.append(hyundaicanfd.create_acc_control(self.packer, self.CAN, acc_on, self.accel_last, accel, stopping, CC.cruiseControl.override,
                                                           set_speed_in_units))
          self.accel_last = accel
      else:
        # button presses
        can_sends.extend(self.create_button_messages(CC, CS, use_clu11=False))
    else:
      # optech-hkg 2026-11-26: openpilot off and nothing to warn about -> the cluster / HUD shows what the stock camera
      # shows (no faint white car + lanes before SCC is set, K7 HEV tester)
      stock_display = not CC.enabled and not sys_warning and not left_lane_warning and not right_lane_warning
      lkas11 = hyundaican.create_lkas11(self.packer, self.frame, self.car_fingerprint, apply_steer, apply_steer_req,
                                        torque_fault, CS.lkas11, sys_warning, sys_state, CC.enabled,
                                        hud_control.leftLaneVisible, hud_control.rightLaneVisible,
                                        left_lane_warning, right_lane_warning, ldws_car=self.ldws_car,
                                        noact_warning=self.lkas_noact_frames >= SK3_NOACT_WARN_FRAMES,
                                        stock_display=stock_display,
                                        lka_icon=(2 if CC.enabled else 1) if self.lfa_8byte else None)
      can_sends.append(lkas11)
      if self.mdps_bus1:
        # optech MDPS 저속개조: the same LKAS11 to the MDPS on bus 1 (the panda lets it through only right after the
        # checked bus 0 one), the car's CLU11 (50 Hz) with the speed the MDPS needs, and MDPS12 for the camera (100 Hz)
        can_sends.append([lkas11[0], lkas11[1], lkas11[2], 1])
        if self.frame % 2 == 0:
          can_sends.append(self.clu11_to_mdps(CS, CC.latActive))
        can_sends.append(hyundaican.create_mdps12(self.packer, self.frame, CS.mdps12))
      elif self.mdps12_cam:
        can_sends.append(hyundaican.create_mdps12(self.packer, self.frame, CS.mdps12))

      if not self.CP.openpilotLongitudinalControl:
        buttons = self.create_button_messages(CC, CS, use_clu11=True)
        sync = self.set_speed_sync(CC, CS) if not self.non_scc else []  # optech: SCC cars only
        auto = self.stock_scc_auto_speed(CC, CS) if self.auto_speed else []  # (never while sync has a target)
        up = self.stock_scc_raise(CC, CS) if self.speed_up else []  # (never while sync / auto are at work)
        res = self.stock_scc_resume(CC, CS) if self.brake_resume else []  # (only while the car's SCC is off)
        dm = self.stock_scc_dm_slow(CC, CS) if self.dm_slow_ok else []
        if self.optech_dm_slow:  # red driver alert: nothing raises the set speed while it lasts
          sync = auto = up = res = []
        can_sends.extend(buttons if (buttons or CC.cruiseControl.cancel or CC.cruiseControl.resume) else
                         (dm or res or sync or auto or up))

      # optech: comma pedal (cars without SCC): openpilot's accel becomes the accelerator (StarPilot Ray EV pedal model,
      # 25 Hz). Porter II EV: the car's own cruise control is cancelled while openpilot is engaged. Kia Ray EV (carrot,
      # optech-hkg 2026-11-30): never cancelled - while it is ready / on it has the speed and the pedal rests (carrot
      # pedal_active: not pedal_interceptor_cruise_blocked), and the pedal works only in i-pedal mode
      if self.pedal:
        if not self.ray_pedal and CC.enabled and CS.out.cruiseState.enabled and \
           (self.frame - self.pedal_cancel_frame) * DT_CTRL > 0.04:
          can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP.carFingerprint))
          self.pedal_cancel_frame = self.frame
        if self.frame % 4 == 0:
          ready = CS.pedal_valid and CS.pedal_state == 0
          active = CC.longActive and ready and not CC.cruiseControl.override and not CS.out.gasPressed and \
                   not CS.out.brakePressed
          if self.ray_pedal:
            active = active and not CS.pedal_cruise_blocked and CS.ray_ipedal
          if active:
            target = hkg_pedal.pedal_target(accel, CS.out.vEgo, hud_control.setSpeed, self.pedal_max, ray=self.ray_pedal)
            self.pedal_gas_last = hkg_pedal.next_command(target, self.pedal_gas_last)
          else:
            self.pedal_gas_last = 0.
          can_sends.append(create_gas_interceptor_command(self.pedal_packer, self.pedal_gas_last, (self.frame // 4) & 0xF))

      if self.frame % 2 == 0 and self.CP.openpilotLongitudinalControl and not self.non_scc:
        # optech 재출발 가속 (optech-hkg JerkStartLimit): after a stop the car's SCC may raise the accel only this
        # fast for 1.5 s, then up to the normal 3.0 by 2.5 s
        if CS.out.standstill or actuators.longControlState == LongCtrlState.stopping:
          self.start_frame = self.frame
        if actuators.longControlState == LongCtrlState.pid:
          jerk = interp((self.frame - self.start_frame) * DT_CTRL, [0., 1.5, 2.5], [self.jerk_start, self.jerk_start, 3.0])
        elif actuators.longControlState == LongCtrlState.starting:
          jerk = self.jerk_start
        else:
          jerk = 1.0
        if self.scc2_long:
          if not CS.scc2_not_modded:
            can_sends.extend(hyundaican.create_acc_commands_scc2(self.packer, CS, acc_on, accel, jerk, int(self.frame / 2),
                                                                 set_speed_in_units, stopping, CC.cruiseControl.override))
        else:
          use_fca = self.CP.flags & HyundaiFlags.USE_FCA.value
          can_sends.extend(hyundaican.create_acc_commands(self.packer, acc_on, accel, jerk, int(self.frame / 2),
                                                          hud_control.leadVisible, set_speed_in_units, stopping,
                                                          CC.cruiseControl.override, use_fca))

      # 20 Hz LFA MFA message
      if self.frame % 5 == 0 and self.CP.flags & HyundaiFlags.SEND_LFA.value:
        # 카메라 구간 HUD 깜박임: 1 Hz, the first half shown; never blinking while stopped (optech-hkg OPTECH_STOPPED_MS)
        blink = self.frame % 100 >= 50 and CS.out.vEgo > 3.0 / 3.6
        hda = hyundaican.optech_hda_values(self.optech_hda, blink, self.hud_blink)
        can_sends.append(hyundaican.create_lfahda_mfc(self.packer, CC.enabled, optech_hda=hda))
      elif self.frame % 5 == 0 and self.lfa_8byte:
        can_sends.append(hyundaican.create_lfahda_mfc_8byte(CC.latActive))

      # 5 Hz ACC options
      if self.frame % 20 == 0 and self.CP.openpilotLongitudinalControl and not self.non_scc:
        if not self.scc2_long:
          can_sends.extend(hyundaican.create_acc_opt(self.packer))
        elif CS.scc13 is not None and not CS.scc2_not_modded:
          can_sends.append(hyundaican.create_scc13_copy(self.packer, CS.scc13))  # '롱컨': the radar's FCA12 goes through

      # 2 Hz front radar options
      if self.frame % 50 == 0 and self.CP.openpilotLongitudinalControl and not self.non_scc and not self.scc2_long:
        can_sends.append(hyundaican.create_frt_radar_opt(self.packer))

    new_actuators = actuators.copy()
    new_actuators.steer = apply_steer / self.steer_base  # above 1.0 only with a higher '최대 조향 힘'
    new_actuators.steerOutputCan = apply_steer
    new_actuators.accel = accel

    self.frame += 1
    return new_actuators, can_sends

  def set_speed_sync(self, CC, CS):
    """optech: openpilot engaged while driving -> bring the car's own cruise (SCC) set speed to the current speed.

    The stock SCC starts from SET or from the last set speed (RES, e.g. 60 km/h) and then speeds up hard, which startles
    people. Right after engaging, openpilot presses SET- / RES+ (one CLU11 per frame for 4-8 frames, then a 8-15 frame
    pause: optech-hkg / apilot timing) until the set speed is the speed at engaging. After that the set speed is the
    driver's again: a cruise button pressed later than 1 s after engaging, braking, disengaging or 10 s end it.
    The panda allows SET- / RES+ only while engaged (safety_hyundai.h)."""
    cruise_on = CS.out.cruiseState.enabled
    to_unit = CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH
    # (not when openpilot's own RES / SET turned it back on after the brake: 브레이크 후 다시 켜기 chose that speed)
    resumed = (self.frame - self.resume_press_frame) * DT_CTRL < 1.
    if cruise_on and not self.cruise_on_prev and self.set_current_speed and not resumed:
      v = CS.out.vEgoCluster if CS.out.vEgoCluster > 0.1 else CS.out.vEgo
      speed = v * to_unit
      if speed >= (10 if CS.is_metric else 6):  # driving, not starting from a stop
        self.sync_target = int(round(max(speed, 30 if CS.is_metric else 20)))  # the SCC sets nothing lower
        self.sync_start_frame = self.frame
        self.sync_button_frame = self.frame
    self.cruise_on_prev = cruise_on
    if not self.sync_target:
      return []

    set_speed = int(round(CS.out.cruiseState.speed * to_unit))
    driver_button = CS.cruise_buttons[-1] != Buttons.NONE
    since = (self.frame - self.sync_start_frame) * DT_CTRL
    done = set_speed == self.sync_target or since > 10.
    if done or not cruise_on or not CC.enabled or CS.out.brakePressed or (driver_button and since > 1.):
      self.sync_target = 0
      return []
    if driver_button:  # still holding the button that engaged
      return []

    if self.press_now():
      button = Buttons.SET_DECEL if set_speed > self.sync_target else Buttons.RES_ACCEL
      return [hyundaican.create_clu11(self.packer, self.frame, CS.clu11, button, self.CP.carFingerprint, CS.camera_scc,
                                      next_counter=True)]
    return []

  def press_now(self):
    """optech-hkg / apilot button timing: a press (one CLU11 per frame) for 4-8 frames, then let go for 8-15 frames.
    True on the frames to send the button."""
    if self.frame - self.sync_button_frame > self.sync_wait:
      if self.frame - self.sync_alive_frame > self.sync_alive:  # pressed long enough: let go and wait
        self.sync_wait = randint(8, 15)
        self.sync_button_frame = self.frame
        return False
      return True
    self.sync_alive = randint(4, 8)
    self.sync_alive_frame = self.frame
    return False

  def stock_scc_dm_slow(self, CC, CS):
    """optech '운전자 모니터링' red alert (controlsd optech_dm_slow, optech-hkg 597c59ab1): while the car's own SCC drives,
    SET- (same press timing as the other button helpers) until the car's set speed is the SCC's lowest, 30 km/h / 20 mph.
    Stops a running sync / camera slow-down so they don't push it back up afterwards; the speed stays low after the
    alert and the driver raises it again. No button while the driver presses one, the accelerator or the brake."""
    if not (self.optech_dm_slow and CS.out.cruiseState.enabled and CC.enabled):
      return []
    self.sync_target = 0
    self.auto_active = False
    to_unit = CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH
    min_set = 30 if CS.is_metric else 20
    car_set = int(round(CS.out.cruiseState.speed * to_unit))
    driver_button = CS.cruise_buttons[-1] != Buttons.NONE
    if car_set <= min_set or driver_button or CS.out.gasPressed or CS.out.brakePressed:
      return []
    if self.press_now():
      return [hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.SET_DECEL, self.CP.carFingerprint,
                                      CS.camera_scc, next_counter=True)]
    return []

  def stock_scc_auto_speed(self, CC, CS):
    """optech HKG > 순정 SCC 자동 감속 (OptechStockSccSpeed, as optech-hkg's stock SCC button speed control): while the
    car's own SCC drives, openpilot's 카메라 감속 / 커브 자동 감속 speed (controlsd -> optech_auto_kph, km/h) moves the
    car's set speed down with SET- and, once the camera / curve is passed, back up with RES+ to the driver's set speed
    from before. Never below 30 km/h (20 mph, the SCC's lowest). The driver's own cruise button during it ends it: the
    set speed stays where the driver put it, and nothing more until this camera / curve is passed. The SCC going off
    (brake, CANCEL) or openpilot off ends it where it is. Going back up stops trying after 15 s (e.g. the car's own HDA
    keeps a lower speed). No button while the driver presses one, the accelerator or the brake."""
    to_unit = CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH
    min_set = 30 if CS.is_metric else 20
    car_set = int(round(CS.out.cruiseState.speed * to_unit))
    target = self.optech_auto_kph * (1. if CS.is_metric else CV.KPH_TO_MPH) if self.optech_auto_kph > 0 else 0.
    want = max(int(round(target)), min_set) if target > 0 else 0  # 0 = no camera / curve now
    driver_button = CS.cruise_buttons[-1] != Buttons.NONE
    if not want:
      self.auto_suppress = False
    if not (CS.out.cruiseState.enabled and CC.enabled):
      self.auto_active = False
      return []
    if self.auto_active and driver_button:
      self.auto_active = False
      self.auto_suppress = True
    if not self.auto_active:
      if not want or want >= car_set or self.auto_suppress or driver_button or self.sync_target:
        return []
      self.auto_active = True
      self.auto_driver = car_set
      self.auto_back_frame = 0
      self.auto_raising = False

    if want:
      self.auto_back_frame = 0
      desired = min(want, self.auto_driver)
      if desired <= car_set:
        self.auto_raising = False
      elif not self.auto_raising and desired - car_set < 2 and desired < self.auto_driver:
        desired = car_set  # a curve speed moving up by 1: not worth a press (once going up, it goes all the way)
      else:
        self.auto_raising = True
    else:
      if not self.auto_back_frame:
        self.auto_back_frame = self.frame
      desired = self.auto_driver
      if car_set == desired or (self.frame - self.auto_back_frame) * DT_CTRL > 15.:
        self.auto_active = False  # back at the driver's set speed (or given up)
        return []
    if car_set == desired or driver_button or CS.out.gasPressed or CS.out.brakePressed or self.sync_target:
      return []
    if self.press_now():
      button = Buttons.SET_DECEL if car_set > desired else Buttons.RES_ACCEL
      return [hyundaican.create_clu11(self.packer, self.frame, CS.clu11, button, self.CP.carFingerprint, CS.camera_scc,
                                      next_counter=True)]
    return []

  def stock_scc_raise(self, CC, CS):
    """optech HKG > 가속페달 속도 맞춤 상한 / 제한속도까지 자동 올림 on the car's own SCC (as optech-hkg, whose stock SCC set
    speed follows openpilot's): the higher set speed from controlsd (optech_raise_kph, km/h) goes to the car with RES+
    (the same button timing as set_speed_sync), also while the accelerator is pressed (the set speed climbs with the car).
    It is kept until the car's set speed is there, so letting go of the accelerator still finishes it. The driver's cruise
    button, the brake, the SCC or openpilot off end it; 5 s without the car's set speed going up (e.g. its highest set
    speed) gives it up until a higher speed comes (a long way up, 50 -> 100, takes about 10 s of presses).
    During 순정 SCC 자동 감속 (a camera / curve) it becomes the set speed to go back to after the camera / curve."""
    to_unit = CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH
    car_set = int(round(CS.out.cruiseState.speed * to_unit))
    want = int(self.optech_raise_kph * (1. if CS.is_metric else CV.KPH_TO_MPH) + 1e-6) if self.optech_raise_kph > 0 else 0
    driver_button = CS.cruise_buttons[-1] != Buttons.NONE
    if not want:
      self.raise_given_up = 0
    if not (CS.out.cruiseState.enabled and CC.enabled) or driver_button or CS.out.brakePressed:
      self.raise_target = 0
      self.raise_given_up = 0
      return []
    if want > max(self.raise_target, self.raise_given_up, car_set):
      self.raise_target = want
      self.raise_frame = self.frame
      self.raise_last_set = car_set
    if not self.raise_target:
      return []
    if self.auto_active:  # 순정 SCC 자동 감속 is lowering it: go back up to this speed after the camera / curve
      self.auto_driver = max(self.auto_driver, self.raise_target)
      self.raise_target = 0
      return []
    if car_set >= self.raise_target:
      self.raise_target = 0
      return []
    if car_set > self.raise_last_set or self.sync_target:  # going up (or waiting for set_speed_sync): not stuck
      self.raise_last_set = car_set
      self.raise_frame = self.frame
    if (self.frame - self.raise_frame) * DT_CTRL > 5.:
      self.raise_given_up = self.raise_target
      self.raise_target = 0
      return []
    if self.sync_target:
      return []
    if self.press_now():
      return [hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint,
                                      CS.camera_scc, next_counter=True)]
    return []

  def res_allowed(self, CS, lead):
    """optech-hkg optech_res_allowed: may RES / SET go to the car now to turn its SCC back on? Only when the car can take
    it - from 30 km/h, or 5 km/h behind a lead, never while braking: every refused press shows '스마트 크루즈 컨트롤
    작동조건이 아님' on the cluster. Still off after 3 s of presses: wait until 5 km/h faster, a lead shows up or 15 s."""
    v_kph = CS.out.vEgo * CV.MS_TO_KPH
    if CS.out.brakePressed or not (v_kph >= RES_MIN_KPH or (lead and v_kph >= RES_LEAD_MIN_KPH)):
      self.res_try_frame = -1
      return False
    if self.res_hold:
      if v_kph >= self.res_hold_kph + RES_RETRY_KPH or (lead and not self.res_hold_lead) or \
         (self.frame - self.res_hold_frame) * DT_CTRL >= RES_HOLD_S:
        self.res_hold = False
      else:
        return False
    if self.res_try_frame < 0:
      self.res_try_frame = self.frame
    elif (self.frame - self.res_try_frame) * DT_CTRL >= RES_TRY_S:
      self.res_try_frame = -1
      self.res_hold, self.res_hold_kph, self.res_hold_lead, self.res_hold_frame = True, v_kph, lead, self.frame
      return False
    return True

  def stock_scc_resume(self, CC, CS):
    """optech HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 on the car's own SCC (as optech-hkg): after the driver's brake
    took the SCC off while openpilot steers on, controlsd hands the button (optech_resume: RES_ACCEL for the set speed
    from before braking, SET_DECEL for the current speed) and it is pressed (set_speed_sync timing) until the SCC is on,
    as long as the car can take it (res_allowed). Not while the driver presses a cruise button, nor without the SCC
    standby (cruise main on). The panda lets these through only after a brake pause (HYUNDAI_PARAM_OPTECH_RESUME)."""
    if CS.out.cruiseState.enabled or not CC.enabled:
      self.res_try_frame = -1
      self.res_hold = False
      return []
    btn = self.optech_resume
    if btn not in (Buttons.RES_ACCEL, Buttons.SET_DECEL) or not CS.out.cruiseState.available:
      self.res_try_frame = -1
      return []
    if CS.cruise_buttons[-1] != Buttons.NONE:  # the driver's own button
      return []
    if not self.res_allowed(CS, CC.hudControl.leadVisible):
      return []
    if self.press_now():
      self.resume_press_frame = self.frame
      return [hyundaican.create_clu11(self.packer, self.frame, CS.clu11, btn, self.CP.carFingerprint, CS.camera_scc,
                                      next_counter=True)]
    return []

  def create_button_messages(self, CC: car.CarControl, CS: car.CarState, use_clu11: bool):
    can_sends = []
    if use_clu11:
      if CC.cruiseControl.cancel:
        can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP.carFingerprint, CS.camera_scc))
      elif CC.cruiseControl.resume:
        # send resume at a max freq of 10Hz
        if (self.frame - self.last_button_frame) * DT_CTRL > 0.1:
          # send 25 messages at a time to increases the likelihood of resume being accepted
          can_sends.extend([hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint, CS.camera_scc)] * 25)
          if (self.frame - self.last_button_frame) * DT_CTRL >= 0.15:
            self.last_button_frame = self.frame
    else:
      if (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
        # cruise cancel
        if CC.cruiseControl.cancel:
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            can_sends.append(hyundaicanfd.create_acc_cancel(self.packer, self.CP, self.CAN, CS.cruise_info))
            self.last_button_frame = self.frame
          else:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter+1, Buttons.CANCEL))
            self.last_button_frame = self.frame

        # cruise standstill resume
        elif CC.cruiseControl.resume:
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            # TODO: resume for alt button cars
            pass
          else:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter+1, Buttons.RES_ACCEL))
            self.last_button_frame = self.frame

    return can_sends
