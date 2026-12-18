from cereal import car
from common.conversions import Conversions as CV
from common.numpy_fast import clip, interp
from common.realtime import DT_CTRL
from opendbc.can.packer import CANPacker
from selfdrive.car import apply_driver_steer_torque_limits, create_gas_interceptor_command
from selfdrive.car.hyundai import hyundaicanfd, hyundaican
from selfdrive.car.hyundai.esc_acc_watch import EscAccWatch, sent_scc12
from selfdrive.car.hyundai.values import HyundaiFlags, Buttons, CarControllerParams, CANFD_CAR, CAR, FEATURES, LEGACY_SAFETY_MODE_CAR, \
                                         optech_steer_max
import random
import time
from random import randint
from common.params import Params

VisualAlert = car.CarControl.HUDControl.VisualAlert
LongCtrlState = car.CarControl.Actuators.LongControlState

# EPS faults if you apply torque while the steering angle is above 90 degrees for more than 1 second
# All slightly below EPS thresholds to avoid fault
MAX_ANGLE = 85
MAX_ANGLE_FRAMES = 89
MAX_ANGLE_CONSECUTIVE_FRAMES = 2

# KIA SOUL EV (SK3), carrot e5cf102 (measured in that car): its MDPS starts taking our torque (MDPS12 ToiActive 0 -> 1)
# only when the requested torque is near 0 at its check - every start seen was at |torque| <= 9, a steady 30..409 was
# refused for good. So while it does not take our torque (ignored anyway), send 0 with the request bit still on: it
# starts at its next check and our torque then ramps up from 0. Carrot also found: do NOT toggle the request bit to
# coax it (faults the MDPS or turns short slips into full drops); keep the request steady.
SK3_NOACT_ZERO_FRAMES = 10    # MDPS not taking torque this long (100 Hz, small debounce) -> send 0
SK3_NOACT_WARN_FRAMES = 100   # ... and this long while moving -> cluster 'keep hands on wheel'

# RES that turns the car's own SCC on while openpilot is engaged (stock SCC cars), see optech_res_allowed().
# K7 HEV 2018 drive record 2026-11-24 (28 tries): every RES below 30 km/h without a lead (11..26 km/h) and every RES at
# a standstill was refused, and each refusal showed '스마트 크루즈 컨트롤 작동조건이 아님' on the cluster (SCC11
# DriverAlertDisplay 2, 21 times; the old rule kept pressing RES for up to 12 s). From 30 km/h, or moving with a lead,
# the car took it within 1-2 s. Hyundai/Kia manuals of these years: without a car ahead SCC sets from 30 km/h.
RES_MIN_KPH = 30.0       # no lead: from this speed
RES_LEAD_MIN_KPH = 5.0   # with a lead: once moving (at a standstill the car refuses RES)
RES_TRY_S = 3.0          # car SCC still off after this long -> stop pressing RES ...
RES_RETRY_KPH = 5.0      # ... until the speed is this much higher, a lead appears,
RES_HOLD_S = 15.0        # ... or this long has passed

OPTECH_STOPPED_MS = 3.0 / 3.6  # below this the car counts as stopped for the cluster's speed camera blink


def process_hud_alert(enabled, fingerprint, hud_control):
  sys_warning = (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw))

  # initialize to no line visible
  # TODO: this is not accurate for all cars
  sys_state = 1
  # optech (K7 HEV HUD feedback, like OPKR which always sends both lanes visible): while openpilot is on show both
  # lane lines all the time, so the HUD lines just mean 'on'. The model's lane visibility flips around 50 % on faded
  # lines / intersections and made the lines come and go every second (drivelog still records the real values)
  if enabled:
    sys_state = 3
  elif hud_control.leftLaneVisible and hud_control.rightLaneVisible or sys_warning:  # HUD alert only display when LKAS status is active
    sys_state = 3 if enabled or sys_warning else 4
  elif hud_control.leftLaneVisible:
    sys_state = 5
  elif hud_control.rightLaneVisible:
    sys_state = 6
  # optech (K7 HEV HUD feedback): while openpilot is off show no lane lines, not lines that come and go with the model's
  # lane visibility (lane departure warnings still show)
  if not enabled and not sys_warning:
    sys_state = 1

  # initialize to no warnings
  left_lane_warning = 0
  right_lane_warning = 0
  if hud_control.leftLaneDepart:
    left_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2
  if hud_control.rightLaneDepart:
    right_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2

  return sys_warning, sys_state, left_lane_warning, right_lane_warning


# '과속 단속 알림' (HapticFeedbackWhenSpeedCamera): when the camera slowdown starts (activeHda 2) the menu value goes
# into LKAS11 CF_Lkas_LdwsLH/RHWarning, i.e. the car's own lane departure warning (cluster warning + chime, or the
# wheel vibrates on cars set that way). Was on 0-3 s and 5-8 s; 2026-12-17 DN8 HEV tester: too long and scary ->
# on 0-1 s and 1.5-2.5 s. carrot-wip (12-17) means five 0.5 s pulses in 8 s (vibrate_intervals) but clears the end
# frame on the frame after its start edge, so it sends one frame; sunnypilot / StarPilot have no such alert
SPEED_CAMERA_HAPTIC_ON = ((0.0, 1.0), (1.5, 2.5))  # seconds from the slowdown start
SPEED_CAMERA_HAPTIC_FRAMES = int(round(SPEED_CAMERA_HAPTIC_ON[-1][1] / DT_CTRL))


def speed_camera_haptic(frames_left):
  """True while the 과속 단속 알림 pattern is on; frames_left = frames until the pattern ends (1 .. FRAMES)"""
  t = (SPEED_CAMERA_HAPTIC_FRAMES - frames_left) * DT_CTRL + 1e-6
  return any(start <= t < end for start, end in SPEED_CAMERA_HAPTIC_ON)


def optech_driver_steer_limits(apply_torque, apply_torque_last, driver_torque, P, base, limit):
  """selfdrive.car.apply_driver_steer_torque_limits for a '최대 조향 힘' above the car's own (values.optech_steer_max).
  The driver override is the car's own: the same driver torque gives the same cap as with STEER_MAX = base. Only while
  the driver is not holding against openpilot (the cap would be the full base) may the torque go on past base, up to
  limit. Same rate limits (STEER_DELTA_UP / DOWN), so a cap coming down is a ramp, not a jump. limit == base gives
  exactly apply_driver_steer_torque_limits."""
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
    self.params = CarControllerParams(CP)
    # 조향 탭 '최대 조향 힘' (values.optech_steer_max): torque counted in units of the car's own STEER_MAX (steer_base),
    # only the limit may be higher. steer_base == steer_limit (menu 0) = exactly the old code path
    self.steer_base, self.steer_limit = optech_steer_max(CP, self.params.STEER_MAX)
    self.ldws_car =Params().get_bool("OptechLdwsCar")  # 토글 > LDWS 차량 (read at start: reboot to apply)
    # MDPS 저속개조: LKAS11 and CLU11 also to the MDPS on bus 1 (HyundaiFlags.MDPS_BUS1, set from the fingerprint)
    self.mdps_bus1 = bool(CP.flags & HyundaiFlags.MDPS_BUS1)
    # Kia Ray EV: own 8-byte LFAHDA_MFC and the LKA icon in LKAS11, like carrot (HyundaiFlags.SEND_LFA_8BYTE)
    self.lfa_8byte = bool(CP.flags & HyundaiFlags.SEND_LFA_8BYTE)
    self.clu11_mdps_cnt = 0
    self.packer = CANPacker(dbc_name)
    self.angle_limit_counter = 0
    self.frame = 0
    self.sk3 = CP.carFingerprint == CAR.KIA_SOUL_EV_SK3
    self.mdps_noact_frames = 0  # SK3: frames the MDPS has not taken our torque while steering is on
    self.lkas_noact_frames = 0  # SK3: the same while moving (cluster warning)
    # SK3 openpilot long: 0.5 s around every ACC_REQ drop for the drive record (esc_acc_watch.py, record only)
    self.esc_watch = None
    if self.sk3 and CP.openpilotLongitudinalControl:
      self.esc_watch = EscAccWatch()

    self.accel_last = 0
    self.apply_steer_last = 0
    self.non_scc_speed_buttons = False
    # comma pedal (Ray EV / Porter II EV without SCC)
    self.pedal = bool(CP.flags & HyundaiFlags.NON_SCC_PEDAL)
    self.pedal_packer = None
    self.pedal_gas_last = 0.
    self.pedal_max = 0.7
    if self.pedal:
      from selfdrive.car.hyundai.pedal import command_dbc
      self.pedal_packer = CANPacker(command_dbc(CP))  # the Ray EV's strong scaling has its own command DBC
    self.car_fingerprint = CP.carFingerprint
    #self.send_lfa_mfa_lkas = True if self.car_fingerprint in FEATURES["send_lfa_mfa"] and self.car_fingerprint not in [CAR.HYUNDAI_GENESIS] else False
    self.send_lfa_mfa_lkas = CP.flags & HyundaiFlags.SEND_LFA.value
    self.last_button_frame = 0
    self.pcmCruiseButtonDelay = 0
    self.jerkStartLimit = 1.0
    self.speedCameraHapticEndFrame = 0
    self.hapticFeedbackWhenSpeedCamera = 0
    self.hudBlinkMode = 0  # OptechHudBlink: 0 'AUTO' + lane icon blink at a speed camera, 1 'AUTO' only, 2 none
    self.maxAngleFrames = MAX_ANGLE_FRAMES
    self.softHoldMode = 1
    self.blinking_signal = False #아이콘 깜박이용 1Hz
    self.blinking_frame = int(1.0 / DT_CTRL)
    self.steerDeltaUp = 3
    self.steerDeltaDown = 7
    self.button_wait = 12
    self.jerk_count = 0

    # for Legacy mode car auto resume (DH etc, not tested)
    self.resume_cnt = 0
    self.resume_wait_timer = 0
    self.button_alive = 0
    self.button_alive_frame = 0
    # RES while the car's SCC is off (optech_res_allowed)
    self.res_try_frame = -1    # frame of the first RES of the current try (-1: not trying)
    self.res_hold = False      # the car refused for RES_TRY_S: wait for a better chance
    self.res_hold_kph = 0.
    self.res_hold_lead = False
    self.res_hold_frame = 0
    # optech drive record: cruise buttons openpilot sent to the car (CLU11), counted since start -
    # RES while the car's SCC is off / RES while on / SET- / GAP / CANCEL (drivelog reads the change)
    self.btn_counts = [0, 0, 0, 0, 0]

  def clu11_to_mdps(self, CS, lat_active):
    """MDPS 저속개조 (OPKR enabled_speed): while openpilot steers below 60 km/h (38 mph) the MDPS is told 60, so it takes
    the torque at low speed; otherwise the car's own speed. The panda holds the car's CLU11 back from the MDPS meanwhile."""
    speed = float(CS.clu11["CF_Clu_Vanz"])
    low = 60. if CS.is_metric else 38.
    if lat_active and speed < low:
      speed = low
    self.clu11_mdps_cnt = (self.clu11_mdps_cnt + 1) % 0x10
    return hyundaican.create_clu11_to_mdps(self.packer, CS.clu11, self.clu11_mdps_cnt, speed)

  def drive_record_text(self, CS, can_sends):
    """carControl.debugTextCC for selfdrive/carrot/tools/drivelog.py (nothing else shows it)."""
    for msg in can_sends:
      if msg[0] == 1265 and msg[3] != 1:  # CLU11: CF_Clu_CruiseSwState is the low 3 bits of byte 0 (bus 1: MDPS copy)
        btn = msg[2][0] & 0x7
        if btn == Buttons.RES_ACCEL:
          self.btn_counts[1 if CS.out.cruiseState.enabled else 0] += 1
        elif btn == Buttons.SET_DECEL:
          self.btn_counts[2] += 1
        elif btn == Buttons.GAP_DIST:
          self.btn_counts[3] += 1
        elif btn == Buttons.CANCEL:
          self.btn_counts[4] += 1
    scc = CS.scc_diag if CS.scc_diag is not None else (-1, -1, -1, -1)
    cam = CS.cam_lkas_diag if CS.cam_lkas_diag is not None else (-1, -1)
    fca = CS.fca_diag if CS.fca_diag is not None else (-1, -1)
    fcw = CS.cam_fcw_diag if CS.cam_fcw_diag is not None else (-1, -1)
    text = "OPT i={} a={} f={} m={} cl={} cw={} r0={} r1={} s={} g={} c={} fi={} fs={} cf={} cu={}".format(
      *scc, *cam, *self.btn_counts, *fca, *fcw)
    eng = getattr(CS, "engine_cruise_diag", None)  # K5 JF only (carstate): engine lamps, radar main, ESC ACC state
    if eng is not None:
      text += " em={} es={} rm={} ar={} ae={}".format(*eng)
    if self.esc_watch is not None:  # SK3 openpilot long only
      text += self.esc_watch.text()
    return text

  def optech_res_allowed(self, CS, lead):
    """May RES go to the car now to turn its SCC on? Only when the car can accept it (see RES_MIN_KPH): every refused
    RES shows '작동조건이 아님' on the cluster. Called on every frame a RES would be sent."""
    v_kph = CS.out.vEgo * CV.MS_TO_KPH
    if CS.out.brakePressed or CS.out.brakeLights or not (v_kph >= RES_MIN_KPH or (lead and v_kph >= RES_LEAD_MIN_KPH)):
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

  def update(self, CC, CS):
    actuators = CC.actuators
    hud_control = CC.hudControl

    # steering torque
    new_steer = int(round(actuators.steer * self.steer_base))
    self.params.STEER_DELTA_UP = self.steerDeltaUp
    self.params.STEER_DELTA_DOWN = self.steerDeltaDown
    if self.steer_limit == self.steer_base:
      apply_steer = apply_driver_steer_torque_limits(new_steer, self.apply_steer_last, CS.out.steeringTorque, self.params)
    else:
      apply_steer = optech_driver_steer_limits(new_steer, self.apply_steer_last, CS.out.steeringTorque, self.params,
                                               self.steer_base, self.steer_limit)

    if not CC.latActive:
      apply_steer = 0

    # KIA SOUL EV (SK3): MDPS not taking our torque -> request 0 so it starts, then ramp up from 0 (see SK3_NOACT_*)
    mdps_noact = self.sk3 and CC.latActive and int(round(getattr(CS, "steer_state", 1))) == 0
    self.mdps_noact_frames = self.mdps_noact_frames + 1 if mdps_noact else 0
    self.lkas_noact_frames = self.lkas_noact_frames + 1 if mdps_noact and CS.out.vEgoRaw >= 2.0 else 0
    if self.mdps_noact_frames >= SK3_NOACT_ZERO_FRAMES:
      apply_steer = 0

    self.apply_steer_last = apply_steer

    # accel + longitudinal
    accel = clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX)
    stopping = actuators.longControlState == LongCtrlState.stopping
    set_speed_in_units = hud_control.setSpeed * (CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH)

    # HUD messages
    sys_warning, sys_state, left_lane_warning, right_lane_warning = process_hud_alert(CC.enabled, self.car_fingerprint,
                                                                                      hud_control)

    if CC.activeHda == 2 and self.speedCameraHapticEndFrame < 0: # 과속카메라 감속시작
      self.speedCameraHapticEndFrame = self.frame + SPEED_CAMERA_HAPTIC_FRAMES  # 1 s + 0.5 s pause + 1 s
    elif CC.activeHda != 2:
      self.speedCameraHapticEndFrame = -1

    if self.frame < self.speedCameraHapticEndFrame and self.hapticFeedbackWhenSpeedCamera > 0:
      if speed_camera_haptic(self.speedCameraHapticEndFrame - self.frame):
        left_lane_warning = right_lane_warning = self.hapticFeedbackWhenSpeedCamera

    if self.frame % self.blinking_frame == 0:
      self.blinking_signal = True
    elif self.frame % self.blinking_frame == self.blinking_frame / 2:
      self.blinking_signal = False

    jerk = actuators.jerk
    #jerk = accel - self.accel_last
    can_sends = []

    # *** common hyundai stuff ***
    if self.frame % 100 == 0:
      self.jerkStartLimit = float(int(Params().get("JerkStartLimit", encoding="utf8"))) * 0.1
      self.hapticFeedbackWhenSpeedCamera = int(Params().get("HapticFeedbackWhenSpeedCamera", encoding="utf8"))
      try:
        self.hudBlinkMode = int(Params().get("OptechHudBlink", encoding="utf8") or 0)
      except ValueError:
        self.hudBlinkMode = 0
      self.maxAngleFrames = int(Params().get("MaxAngleFrames", encoding="utf8"))
      self.softHoldMode = int(Params().get("SoftHoldMode", encoding="utf8"))
      self.steerDeltaUp = int(Params().get("SteerDeltaUp", encoding="utf8"))
      self.steerDeltaDown = int(Params().get("SteerDeltaDown", encoding="utf8"))
      from selfdrive.car.hyundai.pedal import PEDAL_PARAMS
      if self.CP.flags & HyundaiFlags.NON_SCC and self.CP.carFingerprint in PEDAL_PARAMS:  # Ray EV / Porter II EV menu
        _, max_param, buttons_param = PEDAL_PARAMS[self.CP.carFingerprint]
        self.non_scc_speed_buttons = Params().get_bool(buttons_param)
        try:
          self.pedal_max = min(max(int(Params().get(max_param, encoding="utf8") or 70), 10), 70) / 100.
        except ValueError:
          self.pedal_max = 0.5

    # tester present - w/ no response (keeps relevant ECU disabled)
    if self.frame % 100 == 0 and not (self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC.value) and self.CP.openpilotLongitudinalControl:
      addr, bus = 0x7d0, 0
      if self.CP.flags & HyundaiFlags.CANFD_HDA2.value:
        addr, bus = 0x730, 5
      can_sends.append([addr, 0, b"\x02\x3E\x80\x00\x00\x00\x00\x00", bus])

    # >90 degree steering fault prevention
    # Count up to MAX_ANGLE_FRAMES, at which point we need to cut torque to avoid a steering fault
    if CC.latActive and abs(CS.out.steeringAngleDeg) >= MAX_ANGLE:
      self.angle_limit_counter += 1
    else:
      self.angle_limit_counter = 0

    # Cut steer actuation bit for two frames and hold torque with induced temporary fault
    torque_fault = CC.latActive and self.angle_limit_counter > self.maxAngleFrames
    lat_active = CC.latActive and not torque_fault

    if self.angle_limit_counter >= self.maxAngleFrames + MAX_ANGLE_CONSECUTIVE_FRAMES:
      self.angle_limit_counter = 0

    if self.sk3:
      # KIA SOUL EV (SK3), carrot e5cf102: no 2-frame request cut above 85 degrees. This MDPS drops steering at each
      # cut and has to start again, so it let go over and over through every sharp turn; the >90 degree EPS fault the
      # cut prevents was never seen on this car (it held steering at 89 degrees under high torque).
      torque_fault = False
      lat_active = CC.latActive

    # CAN-FD platforms
    if self.CP.carFingerprint in CANFD_CAR:
      hda2 = self.CP.flags & HyundaiFlags.CANFD_HDA2
      hda2_long = hda2 and self.CP.openpilotLongitudinalControl

      # steering control
      can_sends.extend(hyundaicanfd.create_steering_messages(self.packer, self.CP, CC.enabled, lat_active, apply_steer))

      # disable LFA on HDA2
      if self.frame % 5 == 0 and hda2:
        can_sends.append(hyundaicanfd.create_cam_0x2a4(self.packer, CS.cam_0x2a4))

      # LFA and HDA icons
      if self.frame % 5 == 0 and (not hda2 or hda2_long):
        can_sends.append(hyundaicanfd.create_lfahda_cluster(self.packer, self.CP, CC.enabled))

      if self.CP.openpilotLongitudinalControl:
        if hda2:
          can_sends.extend(hyundaicanfd.create_adrv_messages(self.packer, self.frame))
        if self.frame % 2 == 0:
          can_sends.append(hyundaicanfd.create_acc_control(self.packer, self.CP, CC.enabled, self.accel_last, accel, stopping, CC.cruiseControl.override,
                                                           set_speed_in_units))
          self.accel_last = accel
      else:
        # button presses
        if (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
          # cruise cancel
          if CC.cruiseControl.cancel:
            if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
              can_sends.append(hyundaicanfd.create_acc_cancel(self.packer, self.CP, CS.cruise_info))
              self.last_button_frame = self.frame
            else:
              for _ in range(20):
                can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, CS.buttons_counter+1, Buttons.CANCEL))
              self.last_button_frame = self.frame

          # cruise standstill resume
          elif CC.cruiseControl.resume:
            if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
              # TODO: resume for alt button cars
              pass
            else:
              for _ in range(20):
                can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, CS.buttons_counter+1, Buttons.RES_ACCEL))
              self.last_button_frame = self.frame
    else:
      # openpilot off and nothing to warn about: the cluster / HUD shows what the stock camera shows (no faint white
      # car + lanes before SCC is set, K7 HEV tester 2026-11-26)
      stock_display = not CC.enabled and not sys_warning and not left_lane_warning and not right_lane_warning
      lkas11 = hyundaican.create_lkas11(self.packer, self.frame, self.car_fingerprint, self.send_lfa_mfa_lkas, apply_steer, lat_active,
                                        torque_fault, CS.lkas11, sys_warning, sys_state, CC.enabled,
                                        hud_control.leftLaneVisible or CC.enabled, hud_control.rightLaneVisible or CC.enabled,
                                        left_lane_warning, right_lane_warning, ldws_car=self.ldws_car,
                                        noact_warning=self.lkas_noact_frames >= SK3_NOACT_WARN_FRAMES,
                                        stock_display=stock_display,
                                        lka_icon=(2 if CC.enabled else 1) if self.lfa_8byte else None)
      can_sends.append(lkas11)
      if self.mdps_bus1:
        # MDPS 저속개조: the same LKAS11 to the MDPS on bus 1, and the car's CLU11 (50 Hz) with the speed it needs
        can_sends.append([lkas11[0], lkas11[1], lkas11[2], 1])
        if self.frame % 2 == 0:
          can_sends.append(self.clu11_to_mdps(CS, lat_active))

      if not self.CP.openpilotLongitudinalControl:
        if CC.cruiseControl.cancel:
          can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP.carFingerprint))
        elif CC.cruiseControl.resume:
          if self.CP.carFingerprint in LEGACY_SAFETY_MODE_CAR:            
            if self.resume_wait_timer > 0:
              self.resume_wait_timer -= 1
            else:
              can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint))
              self.resume_cnt += 1
              if self.resume_cnt >= int(randint(4, 5) * 2):
                self.resume_cnt = 0
                self.resume_wait_timer = int(randint(20, 25) * 2)
              
          else:
            # send resume at a max freq of 10Hz
            if (self.frame - self.last_button_frame) * DT_CTRL > 0.1:
              # send 25 messages at a time to increases the likelihood of resume being accepted
              #can_sends.extend([hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint)] * 25)
              can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint))
              self.last_button_frame = self.frame
        else:
          self.resume_wait_timer = 0
          self.resume_cnt = 0
          if CS.out.cruiseState.enabled or not CC.enabled:
            self.res_try_frame = -1
            self.res_hold = False
          target = int(set_speed_in_units+0.5)
          current = int(CS.out.cruiseState.speed*CV.MS_TO_KPH + 0.5)

          #CC.debugTextCC = "BTN:00,T:{:.1f},C:{:.1f},{},{}".format(target, current, self.wait_timer, self.alive_timer)
          if self.CP.flags & HyundaiFlags.NON_SCC and not self.non_scc_speed_buttons:
            pass  # cruise-control-only car: the driver sets the speed unless '크루즈 속도 자동 조절' is on
          elif (self.frame - self.last_button_frame) > self.button_wait:
            if (self.frame - self.button_alive_frame) > self.button_alive:
              self.button_wait = randint(8,15)
              self.last_button_frame = self.frame
            elif CC.enabled and CS.cruise_buttons[-1] == Buttons.NONE:
              if not CS.out.cruiseState.enabled:
                # was: CC.longActive and (hud_control.leadVisible or current > 10.0), current = the car's set speed
                if CC.longActive and self.optech_res_allowed(CS, hud_control.leadVisible):
                  can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint))
                  CC.debugTextCC = "BTN:++,T:{:.1f},C:{:.1f}".format(target, current)
                #elif CC.longActive:
                #  can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.SET_DECEL, self.CP.carFingerprint))
                #  CC.debugTextCC = "BTN:--,T:{:.1f},C:{:.1f}".format(target, current)
                #elif CS.out.cruiseGap != hud_control.cruiseGap:
                #  can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.GAP_DIST, self.CP.carFingerprint))
                #  #print("currentGap = {}, target = {}".format(CS.out.cruiseGap, hud_control.cruiseGap))
              elif CS.out.cruiseGap != hud_control.cruiseGap:
                can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.GAP_DIST, self.CP.carFingerprint))
                CC.debugTextCC = "currentGap = {}, target = {}".format(CS.out.cruiseGap, hud_control.cruiseGap)
              elif target < current and current>= 31:
                can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.SET_DECEL, self.CP.carFingerprint))
                CC.debugTextCC = "BTN:--,T:{:.1f},C:{:.1f}".format(target, current)
              elif target > current and current < 160:
                can_sends.append(hyundaican.create_clu11_button(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP.carFingerprint))
                CC.debugTextCC = "BTN:++,T:{:.1f},C:{:.1f}".format(target, current)
          else:
            self.button_alive = randint(4, 8) #randint(12, 18)
            self.button_alive_frame = self.frame

      #CC.debugTextCC = "230206"

      # K7 2020 also needs MDPS12 feedback toward the camera, or LKAS/FCA faults appear while openpilot steers (carrot-wip fix)
      # K7 hybrids + K9 too (carrot-wip 0a99089dc, 2026-12-02: K7 Premier Hybrid 2021 camera saw ToiActive while openpilot
      # steered -> fault + FCA warning; our K7 HEV 2018 testers saw '전방 충돌방지 보조 시스템을 점검하세요' come and go)
      # MDPS 저속개조 too (OPKR carcontroller "send mdps12 to LKAS to prevent LKAS error"): the MDPS now takes torque at low
      # speed, which the stock camera never sees; it gets this copy (CF_Mdps_ToiActive 0 / ToiUnavail 1) instead of the real
      # MDPS12 from bus 1 (panda hyundai_fwd_hook: bus 1 MDPS12 to the car only while openpilot sends its own)
      if self.mdps_bus1 or self.CP.carFingerprint in (CAR.GENESIS_G90_2019, CAR.GENESIS_G90, CAR.K7, CAR.K7_PE,
                                                     CAR.K7_HEV, CAR.K7_HEV_PE, CAR.KIA_K9):
        can_sends.append(hyundaican.create_mdps12(self.packer, self.frame, CS.mdps12))

      # comma pedal: openpilot long through the accelerator. Porter II EV: the car's own cruise control is cancelled
      # while engaged. Kia Ray EV (carrot, 2026-11-30): never cancelled - while it is ready / on it has the speed and
      # the pedal rests (carrot pedal_active: not pedal_interceptor_cruise_blocked)
      if self.pedal:
        from selfdrive.car.hyundai.pedal import pedal_target, next_command
        ray = getattr(CS, "ray_pedal", False)
        if not ray and CC.enabled and CS.out.cruiseState.enabled and (self.frame - self.last_button_frame) * DT_CTRL > 0.04:
          can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP.carFingerprint))
          self.last_button_frame = self.frame
        if self.frame % 4 == 0:
          ready = getattr(CS, "pedal_valid", False) and getattr(CS, "pedal_state", 5) == 0
          active = CC.longActive and ready and not CC.cruiseControl.override and not CS.out.gasPressed and not CS.out.brakePressed
          active = active and not (ray and CS.pedal_cruise_blocked)
          active = active and not (ray and not CS.ray_ipedal)  # Ray: speed control only in i-pedal mode
          if active:
            target = pedal_target(accel, CS.out.vEgo, hud_control.setSpeed, self.pedal_max, ray=ray)
            self.pedal_gas_last = next_command(target, self.pedal_gas_last)
          else:
            self.pedal_gas_last = 0.
          can_sends.append(create_gas_interceptor_command(self.pedal_packer, self.pedal_gas_last, (self.frame // 4) & 0xF))

      if self.frame % 2 == 0 and self.CP.openpilotLongitudinalControl and not self.CP.flags & HyundaiFlags.NON_SCC:
        # TODO: unclear if this is needed
        startingJerk = self.jerkStartLimit
        jerkLimit = 5.0
        self.jerk_count += DT_CTRL
        jerk_max = interp(self.jerk_count, [0, 1.5, 2.5], [startingJerk, startingJerk, jerkLimit])
        a_error = accel - CS.out.aEgo
        v_error = actuators.speed - CS.out.vEgo
        cb_upper = cb_lower = 0
        if actuators.longControlState == LongCtrlState.off:
          jerk_u = jerkLimit
          jerk_l = jerkLimit          
          self.jerk_count = 0
        elif actuators.longControlState == LongCtrlState.stopping or hud_control.softHold:
          jerk_u = 0.5
          jerk_l = jerkLimit
          self.jerk_count = 0
        else:
          jerk_u = min(max(0.5, jerk * 2.0), jerk_max)
          jerk_l = min(max(1.0, -jerk * 2.0), jerk_max)
          cb_upper = clip(0.9 + accel * 0.2, 0, 1.2)
          cb_lower = clip(0.8 + accel * 0.2, 0, 1.2)

        can_sends.extend(hyundaican.create_acc_commands_mix_scc(self.CP, self.packer, CC.enabled, accel, jerk_u, jerk_l, int(self.frame / 2),
                                                      hud_control, set_speed_in_units, stopping, CC, CS, self.softHoldMode, cb_upper, cb_lower))
        self.accel_last = accel

      # 20 Hz LFA MFA message
      if self.frame % 5 == 0 and self.CP.flags & HyundaiFlags.SEND_LFA.value:
        # the HDA icon / 'AUTO' set speed blinks while slowing for a speed camera; not while stopped (tester 2026-11-26:
        # at a red light 41 m before a 70 camera the cluster kept blinking 80 at 0 km/h), steady green then
        blink = self.blinking_signal and CS.out.vEgo > OPTECH_STOPPED_MS
        can_sends.append(hyundaican.create_lfahda_mfc(self.packer, CC, blink, self.hudBlinkMode))
      elif self.frame % 5 == 0 and self.lfa_8byte:
        can_sends.append(hyundaican.create_lfahda_mfc_8byte(CC.latActive))

      # 5 Hz ACC options
      if self.frame % 20 == 0 and self.CP.openpilotLongitudinalControl and not self.CP.flags & HyundaiFlags.NON_SCC:
        if self.CP.sccBus == 0:
          can_sends.extend(hyundaican.create_acc_opt(self.CP, CS, self.packer))
        elif CS.scc13 is not None:
          can_sends.append(hyundaican.create_acc_opt_copy(self.CP, CS, self.packer))

      # 2 Hz front radar options
      if self.frame % 50 == 0 and self.CP.openpilotLongitudinalControl  and self.CP.sccBus == 0 and not self.CP.flags & HyundaiFlags.NON_SCC:
        can_sends.append(hyundaican.create_frt_radar_opt(self.packer))

    new_actuators = actuators.copy()
    new_actuators.steer = apply_steer / self.steer_base  # above 1.0 only with a higher '최대 조향 힘'
    new_actuators.accel = accel

    try:
      if self.esc_watch is not None:
        self.esc_watch.update(getattr(CS, "esc_acc_diag", None), sent_scc12(can_sends), CC.enabled, time.monotonic())
      CC.debugTextCC = self.drive_record_text(CS, can_sends)
    except Exception:  # noqa: BLE001  (the drive record must never stop the car's messages)
      pass

    self.frame += 1
    return new_actuators, can_sends
