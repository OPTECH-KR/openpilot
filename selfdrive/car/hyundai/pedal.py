"""comma pedal (gas interceptor) for the cars without SCC: Kia Ray EV and Hyundai Porter II EV (optech-hkg).

Adapted from StarPilot (Kia Ray EV pedal) through optech-hkg. openpilot sends GAS_COMMAND (0x200) to the pedal box, which
passes it to the car as the accelerator pedal; GAS_SENSOR (0x201) carries the driver's own pedal and the box state.
There is no brake actuator: slowing down is the car's regen when the command drops, so stopping or holding still is up
to the driver.

Each car has its own menu switch (OPTECH 시작 tab, under 차종 선택), its own cap and its own DBC:
  Ray EV: StarPilot's Ray calibration (zero command raw 264 / 497).
  Porter II EV: no calibration exists yet; it starts from the Ray values with a lower cap and must be checked on the car.
The panda (board/safety/safety_hyundai.h, FLAG_HYUNDAI_NON_SCC_PEDAL) only lets these commands through in the same ranges.

Carrot (ajouatom, carrot-wip, Ray EV comma pedal from the same StarPilot calibration); since optech-hkg 2026-11-30 (and
here since 2026-12-02) the Ray follows it in everything (Ray tester: our pedal jerked, carrot did not):
  pedal scaling: carrot PR 570 (a 2024 Ray EV owner's fix for weak acceleration) became carrot's only Ray command DBC -
    half the factor, so the same command is about twice the pedal (command 0.70 = raw 795/1572, 1.00 = 1023/2033; the
    panda allows that only with FLAG_HYUNDAI_NON_SCC_PEDAL_STRONG, now always set for the Ray);
  long control: a PID on the speed error with Kp 1, Kf 1 and Ki from the menu (RayPedalKiV, carrot default 0), and a
    0.2 s actuator delay (carrot LongActuatorDelay) instead of 0.5 s;
  cruise: openpilot's standby from the start (SET / RES engage without the stock cruise control), the stock cruise
    control ready / on keeps the speed (pedal blocked, never cancelled, openpilot steers only), carrot's 오토인게이지 as a
    Ray menu switch (RayAutoEngage), speed control off when the accelerator is let go below 30 km/h and outside i-pedal
    mode (steering stays). The steering-only part uses optech-hkg's cruise button rule (values.optech_cruise_rule).
"""
from openpilot.common.numpy_fast import clip, interp
from openpilot.common.params import Params
from openpilot.selfdrive.car.hyundai.values import CAR, HyundaiFlags

PEDAL_DBC = {
  CAR.KIA_RAY_EV: "hyundai_kia_ray_pedal",
  CAR.PORTER_II_EV: "hyundai_porter_pedal",
}
# menu params per car: (pedal on, pedal cap %)
PEDAL_PARAMS = {
  CAR.KIA_RAY_EV: ("RayPedal", "RayPedalMax"),
  CAR.PORTER_II_EV: ("PorterPedal", "PorterPedalMax"),
}
PEDAL_DBC_STRONG = "hyundai_kia_ray_pedal_strong"
STRONG_PARAM = "RayPedalStrong"  # no longer read: the Ray always uses carrot's scaling (strong_wanted)
KI_PARAM = "RayPedalKiV"  # x0.001 (carrot LongTuningKiV); the old 'RayPedalKi' (default 50) is no longer read
KI_DEFAULT = 0
RAY_LONG_DELAY = 0.2      # s, carrot LongActuatorDelay default 20
AUTO_ENGAGE_PARAM = "RayAutoEngage"
AUTO_ENGAGE_FRAMES = 200  # in D this long (controlsd frames, 2 s) before 오토인게이지 turns steering on
PEDAL_SENSOR_ADDR = 0x201
PEDAL_SENSOR_LEN = 6

# StarPilot Ray EV pedal model
CAP_SPEED_BP = [0.0, 12.0, 20.0, 25.0]
CAP_V = [0.55, 0.55, 0.65, 0.70]
OFFSET_SPEED_BP = [0.0, 2.0, 4.0, 8.0, 12.0, 16.0, 20.0, 25.0]
OFFSET_V = [0.08, 0.13, 0.20, 0.32, 0.42, 0.51, 0.565, 0.60]
ACCEL_GAIN = 0.22
DECEL_GAIN = 0.55
RATE_UP = 0.02    # per command (25 Hz)
RATE_DOWN = 0.06
OVERSPEED_CUTOFF = 0.5    # m/s above the set speed: no pedal
# Kia Ray EV (optech-hkg 2026-11-30, carrot PR 585 "Raise the Ray EV pedal overspeed cutoff to 18 km/h"): the pedal
# tapers to zero over 5 m/s above the set speed instead of dropping at 0.5 m/s (1.8 km/h) - with regen level 3 that
# drop was a sharp regen jerk around the set speed. Porter keeps 0.5.
RAY_OVERSPEED_CUTOFF = 5.0
TAPER_BELOW_TARGET = 0.75  # m/s below the set speed: ease off
COMMAND_MAX = 0.70        # top of StarPilot's speed table (Porter: also what the panda allows, raw 530)
# Kia Ray EV (2027-01-02, Ray tester: weak on climbs; log: wanted pedal 0.73-0.86 at 54-97 km/h, stopped at 0.61-0.70):
# the menu goes up to 100 %. Up to 70 % nothing changes; above it the speed table widens by the same ratio (speed_cap).
# Command 0.70 is about 59 % of the car's own pedal signal, 1.00 about 85 % (E_EMS11 Accel_Pedal_Pos, carrot rlogs).
MENU_MAX = {CAR.KIA_RAY_EV: 100, CAR.PORTER_II_EV: 70}
# Kia Ray EV: carrot AutoGasCancelSpeed (default 30): the driver lets go of the accelerator below this speed ->
# openpilot's speed control turns off (steering stays, SET / RES bring it back); no more surging back to the set speed
RAY_GAS_CANCEL_KPH = 30.
# Kia Ray EV regen level (ELECT_GEAR Elect_Gear_Step, in the Ray pedal DBC) in i-pedal mode (tester's carrot rlogs
# 2026-11-30; regen 3 = 3). The pedal controls the speed only then: in regen 3/2/1/0 a lift-off barely slows the car,
# so speed control overshot, jerked and surged back.
RAY_IPEDAL_STEP = 4

# driver pedal pressed: raw tracks above these (StarPilot, Ray pedal firmware)
DRIVER_TRACK1 = 272
DRIVER_TRACK2 = 513
# GAS_SENSOR scaling in the pedal DBCs (raw = (value - offset) / factor)
_T1_FACTOR, _T1_OFFSET = 0.672, -177.408
_T2_FACTOR, _T2_OFFSET = 0.332, -165.004


def pedal_wanted(candidate, fingerprint) -> bool:
  """the car's menu switch is on and the pedal box answers on the bus (GAS_SENSOR 0x201, 6 bytes)"""
  if candidate not in PEDAL_PARAMS:
    return False
  return Params().get_bool(PEDAL_PARAMS[candidate][0]) and fingerprint[0].get(PEDAL_SENSOR_ADDR) == PEDAL_SENSOR_LEN


def strong_wanted(candidate) -> bool:
  return candidate == CAR.KIA_RAY_EV  # carrot's only Ray pedal scaling (optech-hkg 2026-11-30)


def ray_ki(raw) -> float:
  try:
    v = int(raw)
  except (TypeError, ValueError):
    v = KI_DEFAULT
  return min(max(v, 0), 200) * 0.001


def set_long_tune(ret, candidate) -> None:
  """carrot Ray EV pedal long control: Kp 1, Kf 1 and the Ray menu's Ki (Porter 0.05). Two breakpoints so a single
  breakpoint long tuning menu would not replace it."""
  ki = ray_ki(Params().get(KI_PARAM, encoding="utf8")) if candidate == CAR.KIA_RAY_EV else 0.05
  ret.longitudinalTuning.kpBP = [0., 35.]
  ret.longitudinalTuning.kpV = [1.0, 1.0]
  ret.longitudinalTuning.kiBP = [0., 35.]
  ret.longitudinalTuning.kiV = [ki, ki]
  ret.longitudinalTuning.kf = 1.0


def max_cap(CP) -> float:
  """menu cap (%): Ray 10-100 (default 70), Porter 10-70 (default 40)"""
  if CP.carFingerprint not in PEDAL_PARAMS:
    return 0.5
  default = 70 if CP.carFingerprint == CAR.KIA_RAY_EV else 40
  try:
    v = int(Params().get(PEDAL_PARAMS[CP.carFingerprint][1], encoding="utf8") or default)
  except ValueError:
    v = default
  return min(max(v, 10), MENU_MAX[CP.carFingerprint]) / 100.


def speed_cap(v_ego: float, max_cap: float) -> float:
  """highest pedal command at this speed: StarPilot's table under the menu cap; a menu cap above COMMAND_MAX (Ray only)
  widens the whole table by the same ratio"""
  cap = interp(v_ego, CAP_SPEED_BP, CAP_V)
  if max_cap > COMMAND_MAX:
    cap *= max_cap / COMMAND_MAX
  return min(cap, max_cap)


def pedal_target(accel: float, v_ego: float, set_speed: float, max_cap: float = COMMAND_MAX,
                 ray: bool = False) -> float:
  """pedal command 0..max_cap for the wanted accel (StarPilot get_ray_pedal_target with a menu cap); ray: the Kia Ray
  EV's wider overspeed taper (carrot PR 585)"""
  if set_speed < 1.0:
    return 0.0
  speed_error = set_speed - v_ego
  cutoff = RAY_OVERSPEED_CUTOFF if ray else OVERSPEED_CUTOFF
  if (speed_error < -cutoff) if ray else (speed_error <= -cutoff):
    return 0.0
  offset = interp(v_ego, OFFSET_SPEED_BP, OFFSET_V)
  cap = speed_cap(v_ego, max_cap)
  gain = DECEL_GAIN if accel < 0.0 else ACCEL_GAIN
  target = clip(offset + accel * gain, 0.0, cap)
  if speed_error < 0.0:
    target *= clip(0.65 * (1.0 + speed_error / cutoff), 0.0, 1.0)
  elif speed_error < TAPER_BELOW_TARGET:
    target *= 0.65 + 0.35 * speed_error / TAPER_BELOW_TARGET
  return target


def command_dbc(CP) -> str:
  if CP.flags & HyundaiFlags.NON_SCC_PEDAL_STRONG:
    return PEDAL_DBC_STRONG
  return PEDAL_DBC[CP.carFingerprint]


def next_command(target: float, last: float) -> float:
  if target <= 0.001:
    return 0.0
  return min(clip(target, last - RATE_DOWN, last + RATE_UP), target)


def driver_pressed(gas: float, gas2: float) -> bool:
  """driver's own pedal from GAS_SENSOR (physical values) -> raw tracks above StarPilot's thresholds"""
  track1 = round((gas - _T1_OFFSET) / _T1_FACTOR)
  track2 = round((gas2 - _T2_OFFSET) / _T2_FACTOR)
  return track1 > DRIVER_TRACK1 or track2 > DRIVER_TRACK2


def is_ray_pedal(CP) -> bool:
  """Kia Ray EV with the comma pedal in use (carrot's Ray pedal rules apply)"""
  return CP.carFingerprint == CAR.KIA_RAY_EV and bool(CP.flags & HyundaiFlags.NON_SCC_PEDAL)


def gas_release_cancels(gas_prev: bool, gas_now: bool, long_on: bool, v_cluster_kph: float) -> bool:
  """Kia Ray EV pedal, carrot AutoGasCancelSpeed: the driver just let go of the accelerator while speed control was on
  and the car is below RAY_GAS_CANCEL_KPH -> speed control off"""
  return gas_prev and not gas_now and long_on and v_cluster_kph < RAY_GAS_CANCEL_KPH
