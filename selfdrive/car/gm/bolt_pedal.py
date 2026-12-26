# Chevrolet Bolt EV 2017-21 without ACC: comma pedal model, after StarPilot (firestar5683/StarPilot,
# opendbc/car/gm/carcontroller.py, the pedal-long Bolts without the regen paddle press).
# Only on with the "BoltPedal" toggle (Bolt EV settings page) and the pedal seen on the bus (0x201).
# The car is in L (one pedal) mode: no pedal is regen braking, so slowing down is letting the pedal up.
# With 'D 모드에서도 사용' also in D: weaker slowing down (D lifts into a light regen only), its own pedal map.
from openpilot.common.numpy_fast import interp, clip

PEDAL_PARAM = "BoltPedal"
PEDAL_MAX_PARAM = "BoltPedalMax"  # percent of full pedal, on top of StarPilot's own speed cap
PEDAL_MAX_DEFAULT = 100           # StarPilot as is
PEDAL_MAX_RANGE = (20, 100)
YEAR_2017_PARAM = "BoltYear2017"  # 2017 Bolt EV: its own steering tune and limits
# 2026-12-11 (tester 엘살, Bolt EV 2019 + pedal: "the previous branch worked in D"): 'D 모드에서도 사용', default off.
# On: the car may be in D too (GMFlags.BOLT_PEDAL_DRIVE); there the pedal uses the D-mode map below.
DRIVE_PARAM = "BoltPedalDrive"

# 2026-12-26 (tester ZoRo): SET / RES with the car's cruise main on start the car's own regular cruise too. As carrot and
# StarPilot, openpilot sends CANCEL until it is off (gm/interface.py pedal_cruise_step); longer than this = it does not
# take it: the pedal lets go and the car's cruise keeps the speed (steering only)
CRUISE_CANCEL_TIME = 1.0  # s of CANCEL with no button held
CRUISE_HOLD_TIME = 0.5    # s of the car's cruise on, not being cancelled -> the '차 크루즈가 속도를 맡고 있어요' alert
CANCEL_MSG_TIME = 0.04    # s between two CANCEL messages (carrot / StarPilot)

# D-mode pedal map (ds5ajd/openpilot 0814 = geniuth2 Boltpilot_EON, jc01rho, C2 Bolt EV in D): the pedal that holds the
# speed is lower in D than in L (L lifts into regen first). km/h -> pedal at zero accel.
D_ZERO_BP = [v / 3.6 for v in (0.2, 0.7, 1.5, 3.0, 6.0, 9.0, 18.0, 85.0, 100.0)]
D_ZERO_V = [0.006, 0.02, 0.04, 0.05, 0.07, 0.11, 0.14, 0.175, 0.2125]

# cruise hysteresis (ds5ajd 0814 / Boltpilot actuator_hystereses): pedal changes smaller than this are not passed on,
# 0.01 at 40 km/h .. 0.0055 at 100 km/h. Ours: off below 20 km/h (stop and go as before) and faded out for commands
# from 0.15 to 0.30 m/s^2 (bigger speed-ups / slow-downs as before).
HOLD_BP_KPH = [20., 30., 40., 100.]
HOLD_GAP = [0., 0.01, 0.01, 0.0055]
# ds5ajd's gap is for its D map (about 0.21 pedal per m/s^2 near zero); StarPilot's L map moves about 1.8x as much
# (0.37 .. 0.55 per m/s^2 near zero), so in L the same hold in accel terms is a 1.8x bigger pedal gap.
HOLD_GAP_L_SCALE = 1.8

# StarPilot get_pid_accel_limits for BOLT_PEDAL_LONG_CARS
ACCEL_MIN_BP = [0.0, 1.5, 4.0, 8.0, 15.0, 30.0]
ACCEL_MIN_V = [-0.93, -1.28, -1.98, -2.58, -2.86, -2.95]
ACCEL_MAX_BP = [0.0, 1.5, 4.0, 8.0, 15.0]
ACCEL_MAX_V = [0.54, 0.74, 1.03, 1.46, 2.0]  # last = CarControllerParams.ACCEL_MAX


def pedal_max(raw):
  try:
    v = int(raw)
  except (TypeError, ValueError):
    v = PEDAL_MAX_DEFAULT
  return clip(v, *PEDAL_MAX_RANGE) / 100.


def accel_limits(v_ego):
  return interp(v_ego, ACCEL_MIN_BP, ACCEL_MIN_V), interp(v_ego, ACCEL_MAX_BP, ACCEL_MAX_V)


def speed_cap(v_ego):
  return interp(v_ego, [0.0, 1.0, 2.5, 4.5, 6.0, 8.0, 12.0], [0.20, 0.235, 0.29, 0.365, 0.52, 0.78, 1.0])


def soft_dead_band(accel):
  """StarPilot: 0 below 0.04, the full value from 0.04. At the set speed the command sits around 0.02 .. 0.07, so the
  pedal jumped about 1.4 % every time it crossed 0.04 (12-11 log: ~700 times in a drive, the car pushed / sagged right
  after = 'goes, doesn't go'). Now it fades in from 0.02 to 0.06: the same from 0.06 up, no step."""
  return accel * interp(abs(accel), [0.02, 0.06], [0.0, 1.0])


def target_pedal_drive(accel, v_ego):
  """pedal 0..1 in D (ds5ajd 0814 formula): zero point by speed, +0.025 up to 0.3 m/s^2, then 1/8 of the rest"""
  c = interp(v_ego, D_ZERO_BP, D_ZERO_V)
  pedal = interp(accel, [-0.875, 0.0, 0.30], [0.0, c, c + 0.025]) + (accel - c) / 8.0
  return clip(pedal, 0.0, speed_cap(v_ego))


def hold_gap(accel, v_ego, drive=False):
  gap = interp(v_ego * 3.6, HOLD_BP_KPH, HOLD_GAP) * interp(abs(accel), [0.15, 0.30], [1.0, 0.0])
  return gap if drive else gap * HOLD_GAP_L_SCALE


def target_pedal(accel, v_ego, drive=False):
  """pedal 0..1 for the wanted accel (StarPilot, no regen paddle press); drive = the car is in D ('D 모드에서도 사용')"""
  if drive:
    return target_pedal_drive(accel, v_ego)
  accel_gain = interp(v_ego, [0.0, 3.0, 8.0, 20.0], [0.47, 0.52, 0.57, 0.61])
  pedal_offset = interp(v_ego, [0.0, 1.0, 3.0, 6.0, 15.0, 30.0], [0.085, 0.11, 0.17, 0.23, 0.235, 0.23])

  # tiny planner sign flaps around zero: keep the creep-speed pedal stable (faded in, see soft_dead_band)
  pedal_accel = soft_dead_band(accel)
  if pedal_accel >= 0.0:
    small_cmd_scale = interp(abs(pedal_accel), [0.0, 0.35, 0.8, 1.5, 2.5], [0.58, 0.68, 0.82, 0.93, 1.0])
  else:
    small_cmd_scale = interp(abs(pedal_accel), [0.0, 0.35, 0.8, 1.5, 2.5], [0.44, 0.54, 0.70, 0.89, 1.0])
  accel_cmd = pedal_accel * small_cmd_scale
  if pedal_accel < -2.0:
    accel_cmd *= interp(abs(pedal_accel), [2.0, 2.5, 3.0], [1.0, 1.03, 1.06])
  raw_pedal = clip(pedal_offset + accel_cmd * accel_gain, 0.0, 1.0)
  return clip(raw_pedal, 0.0, speed_cap(v_ego))


def pedal_command(accel, v_ego, steady, active_last, max_pedal, drive=False):
  """returns (pedal 0..max_pedal, new steady); active_last False = first frame after engaging: jump to the target"""
  target = min(target_pedal(accel, v_ego, drive), max_pedal)
  if not active_last:
    pedal = target
  else:
    # rate limits: faster when the planner wants more, gentler for small comfort changes at speed
    urgency = clip(abs(accel) / 2.0, 0.0, 1.0)
    rate_up = interp(v_ego, [0.0, 3.0, 8.0, 20.0], [0.007, 0.012, 0.022, 0.036]) + 0.011 * urgency
    if accel > 0.0 and v_ego > 6.0:
      rate_up *= interp(abs(accel), [0.0, 0.12, 0.25, 0.45, 0.8], [0.55, 0.58, 0.68, 0.82, 1.0])
    if accel > 1.2:
      rate_up += interp(v_ego, [0.0, 4.0, 12.0, 25.0], [0.006, 0.005, 0.003, 0.002])
    rate_down = interp(v_ego, [0.0, 3.0, 8.0, 20.0], [0.008, 0.014, 0.026, 0.045]) + 0.015 * urgency
    # cruise hysteresis (ds5ajd 0814): hold the pedal while the target is within the gap, else go for the target less the
    # gap at the same rates as before (so bigger changes are not slowed down)
    gap = hold_gap(accel, v_ego, drive)
    if gap > 0.0:
      if abs(target - steady) <= gap:
        target = steady
      else:
        target += -gap if target > steady else gap
    pedal = clip(target, steady - rate_down, steady + rate_up)
  return pedal, pedal
