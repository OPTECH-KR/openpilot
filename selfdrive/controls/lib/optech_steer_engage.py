"""How steering comes on (2026-12-13, the owner's rule for every car, shared spec D:/Workspace Claude/조향켜짐_공통기준.md;
optech-hkg b4bb0e6ae brought to spst): the cruise main button turns steering on, SET / RES turn speed control on.
Turning things off stays as it was.

spst: Hyundai / Kia / Genesis CAN cars under the cruise button rule (values.optech_cruise_rule). Their panda lets
steering run without SET / RES and after a brake press (ALKA, controlsd), so every way below works on every such car,
openpilot long with the radar off included (optech-hkg waits for a panda change there). Not CAN FD (optech-hkg-fd is
not done yet), not the Porter II EV comma pedal (its own panda mode).
- The car's own SCC / no SCC without a pedal: the cruise main already turns steering on (hyundai interface
  cruise_rule_events), unchanged.
- SCC 롱컨 개조 (HyundaiFlags.SCC2_LONG) and the Kia Ray EV comma pedal: the car's cruise main turning on (the radar's
  SCC11 MainMode_ACC / the stock cruise control ready) engages steering only (once per main on). Not when openpilot was
  on with the main off within the last second: that cruise button press turned everything off.
- openpilot long with the radar off (no main of the car to see): the cruise main button pressed while openpilot is off
  -> steering only (pressed while on: all off, as before).
- GM (gm/values.gm_cruise_rule, every GM car): the car's cruise main (ECMEngineStatus.CruiseMainOn) turning on within
  1 s after the driver's cruise main button engages steering only, with the car's ACC / regular cruise and with openpilot
  long alike. The Bolt EV comma pedal too since 2026-12-18 (carstate car_main_on; SET / RES give the pedal's speed
  control only with the main off, controlsd pedal_long_block); there the main button pressed while openpilot is on
  with the main off does not turn all off (steering only, gm interface pedal_main_steer), so a main coming on right
  after a CANCEL is a request too (main_off_keeps, 2026-12-22). The two switches below are Hyundai only for now.
- '조향 버튼으로 조향 켜기' (OptechSteerButton, default off): the LFA button (BCM_PO_11 913; cars without it: CLU13 lane
  button) - off -> steering only, steering only -> off, speed control on -> nothing.
- '자동 조향' (OptechAutoSteer, default off): steering only 2 s after D (once per start). It replaces the Ray
  '오토인게이지 (당근)' when both are on.
- Steering turned on by the LFA button or '자동 조향' stays on with the car's cruise main off (interfaces.py skips
  wrongCarMode / pcmDisable while hold() is true), and the cruise button pressed then does not turn everything off
  (hyundai interface.py): the car turns its cruise on (Sonata DN8 type: speed control too). Once the main has been on the
  usual rules apply again (main off -> all off).
controlsd calls update() each frame before its events, off_request() with the events, engage_request() while disabled,
on_engaged() when it engages (True = steering only: openpilot long starts with speed control paused) and hold() after
the state transition."""
from cereal import car

ButtonType = car.CarState.ButtonEvent.Type
GearShifter = car.CarState.GearShifter

DT = 0.01               # controlsd 100 Hz
MAIN_ARM_TIME = 1.0     # s: after the cruise main turns on, steering comes on as soon as nothing blocks it
AUTO_DELAY = 2.0        # s in D with nothing blocking -> '자동 조향'

SRC_LFA = "조향 버튼"
SRC_MAIN = "크루즈 메인"
SRC_AUTO = "자동 조향"
STEER_ONLY_SOURCES = (SRC_LFA, SRC_MAIN, SRC_AUTO)
MAIN_OFF_OK = (SRC_LFA, SRC_AUTO)


class SteerEngage:
  def __init__(self, panda_ok, steer_button=False, auto_steer=False, main_steer=False, press_main=False,
               main_needs_press=False, main_off_keeps=False):
    """panda_ok: the panda lets steering run without SET / RES (spst: the cruise button rule cars, not CAN FD).
    main_steer: the car's cruise main state engages steering only (SCC 롱컨 개조, Ray pedal, GM);
    press_main: the cruise main button press does (openpilot long with the radar off);
    main_needs_press: with main_steer, only a main turning on within 1 s after the driver's cruise main button (GM:
    the car's own main changes are no request);
    main_off_keeps: the cruise main button pressed while on with the main off never turns all off (Bolt EV pedal), so
    only a main coming on while openpilot is on is no request."""
    self.panda_ok = bool(panda_ok)
    self.button_on = bool(steer_button) and self.panda_ok
    self.auto_on = bool(auto_steer) and self.panda_ok
    self.main_steer = bool(main_steer) and self.panda_ok
    self.press_main = bool(press_main) and self.panda_ok and not self.main_steer
    self.main_needs_press = bool(main_needs_press)
    self.main_off_keeps = bool(main_off_keeps)
    self.main_held_frame = -100000  # last frame the driver's cruise main button was down
    self.frame = 0
    self.lfa_press = False
    self.main_prev = None      # unknown before the first frame: a main already on at start is no rising edge
    self.main_arm = 0          # frames left in which the main's rising edge / press may still engage steering
    self.on_main_off_frame = -100000  # last frame openpilot was on with the car's cruise main off
    self.auto_frames = 0
    self.auto_done = not self.auto_on
    self.src = None            # what engaged openpilot (None: disengaged or the usual ways)
    self.main_seen = False     # the car's cruise main has been on since that engage

  def update(self, CS, main_on, enabled, main_press=False, main_held=False):
    """Every frame with the new carState, before the events: the driver's buttons and the car's cruise main.
    main_press: the cruise main button went down this frame (hyundai / gm interface main_press_edge);
    main_held: it is down now (gm interface main_held, for main_needs_press)."""
    self.frame += 1
    self.lfa_press = False
    if self.button_on:
      for be in CS.buttonEvents:
        if be.pressed and be.type == ButtonType.altButton1:
          self.lfa_press = True
    main_on = bool(main_on)
    if main_held:
      self.main_held_frame = self.frame
    if enabled and not main_on:
      self.on_main_off_frame = self.frame
    if self.main_steer:
      # the cruise button pressed while openpilot was on with the main off turns everything off (interface.py
      # buttonCancel, unchanged) and the same press brings the car's main on 0.1-0.3 s later: that is no request
      pressed = not self.main_needs_press or self.frame - self.main_held_frame <= int(MAIN_ARM_TIME / DT)
      was_on = enabled if self.main_off_keeps else self.frame - self.on_main_off_frame <= int(MAIN_ARM_TIME / DT)
      if main_on and self.main_prev is False and not was_on and pressed:
        self.main_arm = int(MAIN_ARM_TIME / DT)
      elif not main_on:
        self.main_arm = 0
    elif self.press_main and main_press and not enabled:
      self.main_arm = int(MAIN_ARM_TIME / DT)  # pressed while on: the interface turns all off (buttonCancel)
    self.main_prev = main_on
    if not enabled:
      self.src = None
    elif main_on:
      self.main_seen = True

  def off_request(self, enabled, speed_on):
    """The LFA button with steering only on -> turn it off (controlsd adds buttonCancel). Speed control on -> nothing."""
    if self.lfa_press and enabled and not speed_on:
      self.lfa_press = False
      return True
    return False

  def engage_request(self, CS, no_entry, no_entry_main_off_ok):
    """While disengaged: a source that wants steering only now, or None. no_entry: any NO_ENTRY event;
    no_entry_main_off_ok: the same without wrongCarMode (the LFA button and '자동 조향' may engage with the main off).
    The LFA press is one shot (blocked -> the no-entry alert, like the cruise button); the main's rising edge / press
    waits up to 1 s for nothing to block it, then gives up with the alert; '자동 조향' counts 2 s in D with nothing
    blocking."""
    if self.lfa_press:
      self.lfa_press = False
      return SRC_LFA
    if self.main_arm > 0:
      self.main_arm -= 1
      if not no_entry or self.main_arm == 0:
        self.main_arm = 0
        return SRC_MAIN
    if not self.auto_done:
      if CS.gearShifter == GearShifter.drive and not no_entry_main_off_ok:
        self.auto_frames += 1
        if self.auto_frames >= int(AUTO_DELAY / DT):
          return SRC_AUTO
      else:
        self.auto_frames = 0
    return None

  def on_engaged(self, src, main_on):
    """openpilot just engaged (src from engage_request, or None for the usual ways). True = steering only."""
    self.auto_done = True  # '자동 조향' once per start: never later after any engage
    self.main_arm = 0
    self.main_seen = bool(main_on)
    self.src = src
    return src in STEER_ONLY_SOURCES

  def hold(self, enabled):
    """True while steering turned on by the LFA button / '자동 조향' runs and the car's cruise main has not been on
    since: the main being off does not turn it off, the cruise button does not cancel."""
    return bool(enabled) and self.src in MAIN_OFF_OK and not self.main_seen
