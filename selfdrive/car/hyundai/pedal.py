"""comma pedal (gas interceptor) for the cars without SCC: Kia Ray EV and Hyundai Porter II EV.

Adapted from StarPilot (firestar5683/StarPilot, Kia Ray EV pedal). openpilot sends GAS_COMMAND (0x200) to the pedal box,
which passes it to the car as the accelerator pedal; GAS_SENSOR (0x201) carries the driver's own pedal and the box state.
There is no brake actuator: slowing down is the car's regen when the command drops, so stopping or holding still is up
to the driver.

Each car has its own menu switch, its own cap and its own DBC (the pedal command scaling is per car):
  Ray EV: StarPilot's Ray calibration (zero command raw 264 / 497).
  Porter II EV: no calibration exists yet; it starts from the Ray values with a lower cap and must be checked on the car.
The red panda / uno safety (panda/board/safety/safety_hyundai.h) only lets these commands through in the same ranges.

Carrot (ajouatom, carrot-wip, Ray EV comma pedal from the same StarPilot calibration); since 2026-11-30 the Ray follows it
in everything (Ray tester: our pedal jerked, carrot did not):
  pedal scaling: carrot PR 570 (a 2024 Ray EV owner's fix for weak acceleration) became carrot's only Ray command DBC -
    half the factor, so the same command is about twice the pedal (command 0.70 = raw 795/1572; the panda allows that
    only with FLAG_HYUNDAI_NON_SCC_PEDAL_STRONG, now always set for the Ray);
  long control: a PID on the speed error with Kp 1, Kf 1 and Ki from the menu (RayPedalKiV, carrot default 0), and a
    0.2 s actuator delay (carrot LongActuatorDelay) instead of the menu's 0.5 s;
  cruise: openpilot's standby from the start, the stock cruise control ready / on keeps the speed (pedal blocked, never
    cancelled), carrot's 오토인게이지 as a Ray menu switch (RayAutoEngage).
"""
from common.numpy_fast import clip, interp
from selfdrive.car.hyundai.values import CAR

PEDAL_DBC = {
  CAR.KIA_RAY_EV: "hyundai_kia_ray_pedal",
  CAR.PORTER_II_EV: "hyundai_porter_pedal",
}
# menu params per car: (pedal on, pedal cap %, speed buttons when the pedal is off)
PEDAL_PARAMS = {
  CAR.KIA_RAY_EV: ("RayPedal", "RayPedalMax", "RaySpeedButtons"),
  CAR.PORTER_II_EV: ("PorterPedal", "PorterPedalMax", "PorterSpeedButtons"),
}
PEDAL_DBC_STRONG = "hyundai_kia_ray_pedal_strong"
STRONG_PARAM = "RayPedalStrong"  # no longer read: the Ray always uses carrot's scaling (below)
# 2026-11-30 Ray EV pedal "everything like carrot" (tester: StarPilot-like pedal jerky, carrot fine):
#  - carrot-wip has one pedal DBC for the Ray (opendbc pedal_interceptor.dbc, factor 0.336) = our 'strong' DBC, so
#    the Ray always uses it (the menu switch is gone);
#  - carrot's Ray pedal long control: Kp 1, Ki 0 (LongTuningKiV default 0), Kf 1, and LongActuatorDelay 0.2 s; the Ki
#    menu moved to a new key so the old default 50 does not stay saved;
#  - cruise: openpilot's own standby from the start, the stock cruise control ready / on takes over speed (the pedal
#    is blocked, openpilot never cancels it), carrot's 오토인게이지 (steering on by itself at the start).
KI_PARAM = "RayPedalKiV"  # x0.001 (carrot LongTuningKiV)
KI_DEFAULT = 0
RAY_LONG_DELAY = 0.2      # s, carrot LongActuatorDelay default 20
AUTO_ENGAGE_PARAM = "RayAutoEngage"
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
# Kia Ray EV (2026-11-30, carrot PR 585 commit 1e8b49f3 "Raise the Ray EV pedal overspeed cutoff to 18 km/h"): the
# pedal tapers to zero over 5 m/s above the set speed instead of dropping at 0.5 m/s (1.8 km/h) - with regen level 3
# that drop was a sharp regen jerk around the set speed (tester: '정속 주행 시 조금씩 울컥'). Porter keeps 0.5.
RAY_OVERSPEED_CUTOFF = 5.0
TAPER_BELOW_TARGET = 0.75  # m/s below the set speed: ease off
# Kia Ray EV: carrot AutoGasCancelSpeed (default 30): the driver lets go of the accelerator below this speed ->
# openpilot's speed control turns off (steering stays, SET / RES bring it back); no more surging back to the set speed
RAY_GAS_CANCEL_KPH = 30.
# Kia Ray EV regen level (ELECT_GEAR Elect_Gear_Step) in i-pedal mode (tester's carrot rlogs 2026-11-30; regen 3 = 3).
# The pedal controls the speed only then (tester: "콤마페달 가감속 제어를 아이페달 모드에서만"): in regen 3/2/1/0 a lift-off
# barely slows the car, so speed control overshot, jerked and surged back.
RAY_IPEDAL_STEP = 4
COMMAND_MAX = 0.70        # what the panda allows (raw 530)

# driver pedal pressed: raw tracks above these (StarPilot, Ray pedal firmware)
DRIVER_TRACK1 = 272
DRIVER_TRACK2 = 513
# GAS_SENSOR scaling in the pedal DBCs (raw = (value - offset) / factor)
_T1_FACTOR, _T1_OFFSET = 0.672, -177.408
_T2_FACTOR, _T2_OFFSET = 0.332, -165.004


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
  cap = min(interp(v_ego, CAP_SPEED_BP, CAP_V), max_cap, COMMAND_MAX)
  gain = DECEL_GAIN if accel < 0.0 else ACCEL_GAIN
  target = clip(offset + accel * gain, 0.0, cap)
  if speed_error < 0.0:
    target *= clip(0.65 * (1.0 + speed_error / cutoff), 0.0, 1.0)
  elif speed_error < TAPER_BELOW_TARGET:
    target *= 0.65 + 0.35 * speed_error / TAPER_BELOW_TARGET
  return target


def command_dbc(CP) -> str:
  from selfdrive.car.hyundai.values import HyundaiFlags
  if CP.flags & HyundaiFlags.NON_SCC_PEDAL_STRONG:
    return PEDAL_DBC_STRONG
  return PEDAL_DBC[CP.carFingerprint]


def is_ray_pedal(CP) -> bool:
  """Kia Ray EV with the comma pedal in use (carrot's Ray pedal rules apply)"""
  from selfdrive.car.hyundai.values import HyundaiFlags
  return CP.carFingerprint == CAR.KIA_RAY_EV and bool(CP.flags & HyundaiFlags.NON_SCC_PEDAL)


def ray_ki(raw) -> float:
  try:
    v = int(raw)
  except (TypeError, ValueError):
    v = KI_DEFAULT
  return min(max(v, 0), 200) * 0.001


def gas_release_cancels(gas_prev: bool, gas_now: bool, long_active_user: int, v_cluster_kph: float) -> bool:
  """Kia Ray EV pedal, carrot AutoGasCancelSpeed: the driver just let go of the accelerator while speed control was on
  and the car is below RAY_GAS_CANCEL_KPH -> speed control off"""
  return gas_prev and not gas_now and long_active_user > 0 and v_cluster_kph < RAY_GAS_CANCEL_KPH


def next_command(target: float, last: float) -> float:
  if target <= 0.001:
    return 0.0
  return min(clip(target, last - RATE_DOWN, last + RATE_UP), target)


def driver_pressed(gas: float, gas2: float) -> bool:
  """driver's own pedal from GAS_SENSOR (physical values) -> raw tracks above StarPilot's thresholds"""
  track1 = round((gas - _T1_OFFSET) / _T1_FACTOR)
  track2 = round((gas2 - _T2_OFFSET) / _T2_FACTOR)
  return track1 > DRIVER_TRACK1 or track2 > DRIVER_TRACK2
