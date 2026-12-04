"""optech HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (2026-12-04, optech-hkg's cruise_helper rules and param names).

Hyundai / Kia / Genesis on CAN with SCC under the cruise button rule (values.optech_cruise_rule): the speed control that
the driver's brake took away while openpilot keeps steering comes back by itself.
 - 브레이크 후 다시 켜기 (OptechBrakeResumeMode): 0 at the set speed from before braking, 1 at the speed braked down to
   (from 30 km/h; slower, e.g. creeping behind a lead, the set speed from before), 2 never (spst's default: SET / RES as
   before). It comes back once the brake is let go, off the gas, at 10 km/h or more or behind a lead within 10 m.
 - 악셀로 다시 켜기 (OptechGasResume): the gas held 0.5 s at '악셀로 켜지는 속도' (OptechGasResumeSpeed, 30 - 100 km/h) or
   more, the wheel within 20 degrees, not at a red light -> at '악셀로 켜질 때 속도' (OptechGasResumeTarget: 0 the speed
   then, 1 the set speed from before braking).
The driver's CANCEL / cruise (main) button, or openpilot off, ends the pause: no comeback after the driver's own off.
The panda allows it only with HYUNDAI_PARAM_OPTECH_RESUME, which the car gets at its start while one of the two menus
is on (selfdrive/car/hyundai/interface.py); controlsd and the carcontroller do nothing without it (resume_car)."""
from openpilot.common.realtime import DT_CTRL

MODE_BEFORE, MODE_CURRENT, MODE_OFF = 0, 1, 2
TARGET_CURRENT, TARGET_BEFORE = 0, 1
RESUME_MIN_KPH = 10.     # the brake let go: back from this speed ...
RESUME_LEAD_M = 10.      # ... or behind a lead this close
CURRENT_MIN_KPH = 30.    # '현재 속도로' from this speed (slower: the set speed from before braking)
GAS_HOLD_S = 0.5
GAS_STEER_DEG = 20.
GAS_SPEED_MIN, GAS_SPEED_MAX = 30, 100
PAUSE_WINDOW_S = 0.5     # the brake this soon after the speed control went off is still the brake's pause (stock SCC:
                         # the car's SCC may show off a moment before the brake does)
FLAG_OPTECH_RESUME = 4096  # panda/python Panda.FLAG_HYUNDAI_OPTECH_RESUME (safety_hyundai_common.h)


def resume_car(CP) -> bool:
  """Did the panda get HYUNDAI_PARAM_OPTECH_RESUME at this start (Hyundai / Kia / Genesis CAN with SCC, a menu on)?"""
  return CP.carName == "hyundai" and len(CP.safetyConfigs) > 0 and \
    str(CP.safetyConfigs[-1].safetyModel) in ("hyundai", "hyundaiLegacy") and \
    bool(CP.safetyConfigs[-1].safetyParam & FLAG_OPTECH_RESUME)


def wanted(params) -> bool:
  """Is one of the two menus on (read at the car's start for the panda flag)?"""
  try:
    mode = int(params.get("OptechBrakeResumeMode", encoding="utf8") or MODE_OFF)
  except ValueError:
    mode = MODE_OFF
  return mode in (MODE_BEFORE, MODE_CURRENT) or params.get_bool("OptechGasResume")


class OptechBrakeResume:
  def __init__(self):
    self.mode = MODE_OFF
    self.gas_on = False
    self.gas_speed = GAS_SPEED_MIN
    self.gas_target = TARGET_CURRENT
    self.paused = False       # the speed control is off because of the driver's brake
    self.before_kph = 0.      # the set speed from before braking (0: unknown)
    self.on_kph = 0.          # the set speed while the speed control was last on
    self.blocked = True       # the driver's CANCEL / cruise button or openpilot off since the speed control was on
    self.off_frames = 1000    # frames since the speed control was last on
    self.speed_on_prev = False
    self.gas_frames = 0
    self.brake_prev = False
    self.want_kph = 0.        # come back at this set speed (0: nothing to do)
    self.want_current = False  # ... and it is the current speed (stock SCC: SET), else the one from before (RES)
    self.why = ""

  def read_params(self, params):
    def num(key, default, lo, hi):
      try:
        v = int(params.get(key, encoding="utf8") or default)
      except ValueError:
        v = default
      return v if lo <= v <= hi else default
    self.mode = num("OptechBrakeResumeMode", MODE_OFF, MODE_BEFORE, MODE_OFF)
    self.gas_on = params.get_bool("OptechGasResume")
    self.gas_speed = num("OptechGasResumeSpeed", GAS_SPEED_MIN, GAS_SPEED_MIN, GAS_SPEED_MAX)
    self.gas_target = num("OptechGasResumeTarget", TARGET_CURRENT, TARGET_CURRENT, TARGET_BEFORE)

  def clear(self):
    self.paused = False
    self.before_kph = 0.
    self.want_kph = 0.
    self.want_current = False

  def update(self, enabled, speed_on, set_kph, brake, gas, v_kph, v_set_kph, lead_d, steer_deg, red, driver_off):
    """One control frame. enabled: openpilot on; speed_on: its speed control on (openpilot long: not paused, before this
    frame's brake / CANCEL pause; stock SCC: the car's SCC on); set_kph: the set speed then; brake: the brake (or regen)
    pressed; v_kph: the speed now, v_set_kph: as a set speed (km/h); lead_d: the lead's distance (m, 0: none); red: a
    red light; driver_off: the driver's CANCEL / cruise button now.
    Returns (want_kph, want_current): come back at want_kph (0: nothing to do), until the speed control is on again,
    the brake, the driver's off or openpilot off."""
    brake_edge = brake and not self.brake_prev
    self.brake_prev = brake
    self.gas_frames = self.gas_frames + 1 if gas else 0
    if not enabled:
      self.clear()
      self.blocked = True
      self.speed_on_prev = False  # (speed control on as openpilot comes on counts as coming on)
      return 0., False
    rising = speed_on and not self.speed_on_prev
    self.speed_on_prev = speed_on
    if driver_off:
      self.clear()
      self.blocked = True
      return 0., False

    if speed_on:
      self.off_frames = 0
      if rising:  # only a new start: CANCEL while the car's SCC is still on a moment keeps it blocked
        self.blocked = False
      self.on_kph = set_kph
      if not brake:  # on and off the brake: it is back (the car's SCC stays on a few frames into the brake)
        self.paused = False
        self.want_kph = 0.
    else:
      self.off_frames += 1

    if brake_edge and not self.blocked and \
       (speed_on or self.want_kph > 0 or self.paused or self.off_frames * DT_CTRL < PAUSE_WINDOW_S):
      if not self.paused:  # braking again while still paused keeps the set speed from before the first press
        self.before_kph = self.want_kph if self.want_kph > 0 else self.on_kph
      self.paused = True
      self.want_kph = 0.
    if brake:
      self.want_kph = 0.
      return 0., False
    if speed_on or not self.paused:
      return self.want_kph, self.want_current

    before = self.before_kph if self.before_kph > 0 else v_set_kph
    # 악셀로 다시 켜기
    if self.gas_on and gas and self.gas_frames * DT_CTRL >= GAS_HOLD_S and v_kph >= self.gas_speed and \
       abs(steer_deg) < GAS_STEER_DEG and not red:
      self.want_current = not (self.gas_target == TARGET_BEFORE and self.before_kph > 0)
      self.want_kph = v_set_kph if self.want_current else before
      self.paused = False
      self.why = "gas"
    # 브레이크 후 다시 켜기
    elif self.mode != MODE_OFF and not gas and (v_kph >= RESUME_MIN_KPH or 0 < lead_d < RESUME_LEAD_M):
      self.want_current = self.mode == MODE_CURRENT and v_kph >= CURRENT_MIN_KPH
      self.want_kph = v_set_kph if self.want_current else before
      self.paused = False
      self.why = "brake released"
    return self.want_kph, self.want_current
