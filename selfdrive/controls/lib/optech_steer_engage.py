"""How steering comes on (2026-12-13, the owner's rule for every car, shared spec D:/Workspace Claude/조향켜짐_공통기준.md):
the cruise main button turns steering on, SET / RES turn speed control on. Turning things off stays as it was.

- SCC2 long mod (radar moved to bus 2): the cruise button made the radar's SCC come on -> openpilot engaged (pcmEnable)
  with speed control too. Now steering only, unless the driver pressed SET / RES (within 1 s, or the release engaged).
- SCC2 long mod and the Kia Ray EV comma pedal: the car's cruise main turning on engages steering only (once per main on;
  the older SCC2 cars only turn the radar's main on, nothing engaged before). Not when openpilot was on with the main
  off within the last second: that cruise button press turned everything off (the rule for turning off is unchanged).
- '조향 버튼으로 조향 켜기' (OptechSteerButton, default off): the LFA button (BCM_PO_11 913; cars without it: CLU13 lane
  button) - off -> steering only, steering only -> off, speed control on -> nothing.
- '자동 인게이지' (OptechAutoSteer, default off; called '자동 조향' until 2026-12-15): steering only 2 s after D (once per
  start). Since 2026-12-15 (Niro EV tester: after P / R the cruise button took two presses) also carrot's way (AutoEngage +
  AlwaysLateral: steering stays wanted, it only runs in a driving gear): openpilot turned off by the gear (P / R / N,
  wrongGear / reverseGear) comes back steering only 0.5 s after D with nothing blocking it. With only steering on, R -
  or P / N slower than 9 km/h - turns it off quietly (no warning, no sound; sunnypilot MADS / spst 8b0cd7e2 do the same).
  The driver's CANCEL or the cruise main turning off while it waits ends the wait (carrot: CANCEL -> lateral off).
- Steering turned on by the LFA button or '자동 인게이지' stays on with the car's cruise main off (interfaces.py skips
  wrongCarMode / pcmDisable while hold() is true), and the cruise button pressed then does not turn everything off
  (hyundai interface.py): the car turns its cruise on (Sonata DN8 type: speed control too). Once the main has been on the
  usual rules apply again (main off -> all off).
- CAN FD (optech-hkg-fd, 2026-12-15): the car's cruise main is SCC_CONTROL MainMode_ACC (cruiseState.available stays
  always on there); its turning on engages steering only like the SCC2 long mod. The LFA button is in CRUISE_BUTTONS
  (0x1cf, bit 23) / CRUISE_BUTTONS_ALT (0x1aa, LFA_BTN). With openpilot long the CAN FD panda allows control only from
  SET / RES, so those cars get none of the new ways (panda_allows_steer_only).
- Openpilot long with the radar off (radar tracks, free long; panda safety mode hyundai or legacy): the panda does not
  give steering back after a brake press without SET / RES, so these cars get none of the new ways (panda change later,
  panda_allows_steer_only).
controlsd calls update() each frame before its events, off_request() with the events, engage_request() while disabled,
on_engaged() when it engages, and hold() after the state transition."""
from cereal import car

ButtonType = car.CarState.ButtonEvent.Type
EventName = car.CarEvent.EventName
GearShifter = car.CarState.GearShifter
SafetyModel = car.CarParams.SafetyModel

DT = 0.01               # controlsd 100 Hz
SET_RES_WINDOW = 1.0    # s: SET / RES pressed this recently -> the engage is theirs (speed control on)
MAIN_ARM_TIME = 1.0     # s: after the car's cruise main turns on, steering comes on as soon as nothing blocks it
AUTO_DELAY = 2.0        # s in D with nothing blocking -> '자동 인게이지'
GEAR_DELAY = 0.5        # s back in D with nothing blocking -> steering back after P / R / N ('자동 인게이지')
GEAR_QUIET_SPEED = 2.5  # m/s: only steering on and P / N slower than this (9 km/h) -> quiet off (R: any speed)
CANCEL_LONG_TIME = 0.4  # s: CANCEL held this long turns everything off (cruise_helper's rule)

SRC_LFA = "steering button"
SRC_MAIN = "cruise main"
SRC_AUTO = "auto steering"
SRC_RADAR = "cruise button (radar SCC on)"
SRC_GEAR = "back in D"
STEER_ONLY_SOURCES = (SRC_LFA, SRC_MAIN, SRC_AUTO, SRC_GEAR)
MAIN_OFF_OK = (SRC_LFA, SRC_AUTO, SRC_GEAR)


NON_SCC_FLAG = 65536    # HyundaiFlags.NON_SCC (values.py; not imported here so the module loads without the car code)


def panda_allows_steer_only(CP):
  """True when the panda keeps steering allowed without SET / RES and gives it back after a brake press (the brake
  press always takes it away, panda safety.h). Without openpilot long the panda re-allows on every SCC11 / wheel speed
  message (safety_hyundai_common.h). With openpilot long: the safety mode hyundai allows only from the SET / RES
  release; the legacy mode re-allows on the radar's SCC11 (SCC2 harness: on bus 2) or, without SCC (comma pedal), on
  the wheel speed message - but with the radar off (radar tracks, free long) no SCC11 comes, so not after the first
  brake press. Those cars wait for the panda change (phase 2)."""
  if not CP.openpilotLongitudinalControl:
    return True
  if any(cfg.safetyModel in (SafetyModel.hyundai, SafetyModel.hyundaiCanfd) for cfg in CP.safetyConfigs):
    return False
  if CP.flags & NON_SCC_FLAG:
    return True
  return CP.sccBus == 2


class SteerEngage:
  def __init__(self, CP, steer_button=False, auto_steer=False, scc2_long=False, ray_pedal=False, canfd_main=False):
    self.panda_ok = panda_allows_steer_only(CP)
    self.button_on = bool(steer_button) and self.panda_ok
    self.auto_on = bool(auto_steer) and self.panda_ok
    self.scc2_long = bool(scc2_long)
    self.canfd_main = bool(canfd_main)  # CAN FD stock SCC: controlsd reads the car's main from SCC_CONTROL MainMode_ACC
    self.main_steer = bool(scc2_long or ray_pedal or canfd_main) and self.panda_ok
    self.frame = 0
    self.setres_frame = -100000
    self.lfa_press = False
    self.main_prev = None      # unknown before the first frame: a main already on at start is no rising edge
    self.main_arm = 0          # frames left in which the main's rising edge may still engage steering
    self.on_main_off_frame = -100000  # last frame openpilot was on with the car's cruise main off
    self.auto_frames = 0
    self.auto_done = not self.auto_on
    self.src = None            # what engaged openpilot (None: disengaged or the usual ways)
    self.main_seen = False     # the car's cruise main has been on since that engage
    self.cancel_frame = None   # frame the CANCEL button went down (None: not held)
    self.cancel_off = False    # CANCEL held long during hold(): turn everything off this frame
    self.gear_paused = False   # '자동 인게이지': openpilot was turned off by the gear -> steering back in D
    self.gear_main_off = False # the car's cruise main was off then (steering held on by hold()) -> may come back main off
    self.gear_frames = 0
    self.gear_cancel = None    # why the wait just ended (for the drive record), read once by controlsd

  def update(self, CS, main_on, enabled):
    """Every frame with the new carState, before the events: the driver's buttons and the car's cruise main."""
    self.frame += 1
    self.lfa_press = False
    self.cancel_off = False
    for be in CS.buttonEvents:
      if be.type == ButtonType.cancel:
        self.cancel_frame = self.frame if be.pressed else None
        if be.pressed and self.gear_paused and not enabled:
          self.gear_paused = False  # carrot: CANCEL -> lateral off, so no steering back in D
          self.gear_cancel = "CANCEL"
        continue
      if not be.pressed:
        continue
      if be.type in (ButtonType.accelCruise, ButtonType.decelCruise):
        self.setres_frame = self.frame
      elif be.type == ButtonType.altButton1 and self.button_on:
        self.lfa_press = True
    main_on = bool(main_on)
    if enabled and not main_on:
      self.on_main_off_frame = self.frame
    if self.gear_paused and not enabled and self.main_prev and not main_on:
      self.gear_paused = False  # the driver turned the car's cruise main off while it waited
      self.gear_cancel = "cruise main off"
    if self.main_steer:
      # the cruise button pressed while openpilot was on with the main off turns everything off (interface.py
      # buttonCancel, unchanged) and the same press brings the car's main on 0.1-0.3 s later: that is no request
      if main_on and self.main_prev is False and self.frame - self.on_main_off_frame > int(MAIN_ARM_TIME / DT):
        self.main_arm = int(MAIN_ARM_TIME / DT)
      elif not main_on:
        self.main_arm = 0
    self.main_prev = main_on
    if not enabled:
      self.src = None
    elif main_on:
      self.main_seen = True
    # CANCEL held 0.4 s turns everything off (the rule for turning off is unchanged). cruise_helper does it only while
    # cruiseState.available (update_v_cruise_apilot): steering held on by the LFA button / '자동 인게이지' with the car's
    # cruise main off needs it here
    if self.cancel_frame is not None and self.frame - self.cancel_frame >= int(CANCEL_LONG_TIME / DT):
      self.cancel_frame = None
      self.cancel_off = self.hold(enabled) and not CS.cruiseState.available

  def off_request(self, enabled, long_active_user):
    """What turns openpilot off now (controlsd adds buttonCancel), or None: the LFA button with steering only on (speed
    control on -> nothing), CANCEL held 0.4 s while hold() runs with the car's main off."""
    if self.cancel_off and enabled:
      self.cancel_off = False
      return "CANCEL held"
    if self.lfa_press and enabled and long_active_user <= 0:
      self.lfa_press = False
      return "steering button"
    return None

  def engage_request(self, CS, no_entry, no_entry_main_off_ok):
    """While disengaged: a source that wants steering only now, or None. no_entry: any NO_ENTRY event;
    no_entry_main_off_ok: the same without wrongCarMode (the LFA button and '자동 인게이지' may engage with the main off).
    The LFA press is one shot (blocked -> the no-entry alert, like the cruise button); the main's rising edge waits up to
    1 s for nothing to block it, then gives up with the alert; '자동 인게이지' counts 2 s in D with nothing blocking."""
    if self.lfa_press:
      self.lfa_press = False
      return SRC_LFA
    if self.main_arm > 0:
      self.main_arm -= 1
      if not no_entry or self.main_arm == 0:
        self.main_arm = 0
        return SRC_MAIN
    if self.gear_paused:
      blocked = no_entry_main_off_ok if self.gear_main_off else no_entry
      if CS.gearShifter == GearShifter.drive and not blocked:
        self.gear_frames += 1
        if self.gear_frames >= int(GEAR_DELAY / DT):
          return SRC_GEAR
      else:
        self.gear_frames = 0
      return None
    if not self.auto_done:
      if CS.gearShifter == GearShifter.drive and not no_entry_main_off_ok:
        self.auto_frames += 1
        if self.auto_frames >= int(AUTO_DELAY / DT):
          return SRC_AUTO
      else:
        self.auto_frames = 0
    return None

  def on_engaged(self, src, main_on, event_names, long_active_user):
    """openpilot just engaged (src from engage_request, or None for the usual ways). Returns the speed control state
    (longActiveUser) to start with and the source for the drive record."""
    self.auto_done = True  # the first '자동 인게이지' once per start: never later after any engage
    self.gear_paused = False
    self.gear_frames = 0
    self.main_arm = 0
    self.main_seen = bool(main_on)
    if src is None and self.scc2_long and EventName.pcmEnable in event_names and \
       EventName.buttonEnable not in event_names and self.frame - self.setres_frame > int(SET_RES_WINDOW / DT):
      src = SRC_RADAR
    self.src = src
    if src in STEER_ONLY_SOURCES or src == SRC_RADAR:
      return 0, src
    return long_active_user, src

  def quiet_gear_off(self, enabled, steer_only, gear_only, event_names, v_ego):
    """'자동 인게이지' with only steering on: R - or P / N slower than 9 km/h - turns openpilot off quietly (controlsd
    sets disabled before the state machine sees wrongGear / reverseGear: no '즉시 핸들 잡으세요', no sound; carrot just
    stops steering outside a driving gear). gear_only: no other event turns it off now."""
    if not (self.auto_on and enabled and steer_only and gear_only):
      return False
    return EventName.reverseGear in event_names or (EventName.wrongGear in event_names and v_ego < GEAR_QUIET_SPEED)

  def gear_off(self, gear_only, main_on):
    """controlsd: openpilot just turned off. By the gear alone (P / R / N, not the driver's CANCEL, not a fault) with
    '자동 인게이지' on -> steering comes back steering only 0.5 s after D with nothing blocking it."""
    if not (self.auto_on and gear_only):
      return False
    self.gear_paused = True
    self.gear_frames = 0
    self.gear_main_off = not bool(main_on)
    return True

  def take_gear_cancel(self):
    """Why the wait for D ended this frame (CANCEL / cruise main off), once, or None."""
    why, self.gear_cancel = self.gear_cancel, None
    return why

  def hold(self, enabled):
    """True while steering turned on by the LFA button / '자동 인게이지' runs and the car's cruise main has not been on
    since: the main being off does not turn it off, the cruise button does not cancel."""
    return bool(enabled) and self.src in MAIN_OFF_OK and not self.main_seen
