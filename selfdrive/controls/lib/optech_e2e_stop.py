"""optech 'E2E 정지선 앞 여유' (OptechE2EStopPull, cm; optech-hkg 8cbb4abbd + 239969129, 2026-12-07, ported 2026-12-21).

The function is optech-hkg's long_mpc.optech_e2e_stop_pull, unchanged. optech-hkg calls it at the top of long_mpc's
blended branch; optech-spst calls it from longitudinal_planner.py right before mpc.update with the same model x / v / a
and the same MPC start speed (mpc.x0[1]), only in blended mode and without a radar leadOne, so long_mpc.py and its
generated solver stay untouched."""
import numpy as np

from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS

E2E_STOP_PULL_MAX_DECEL = 2.0  # m/s^2: never pull the stop point closer than this braking from the current speed allows


def optech_e2e_stop_pull(x, v, a, pull, v_ego, t_idxs=T_IDXS):
  """optech 2026-12-07 'E2E 정지선 앞 여유' (K5 JF tester: E2E red-light stops ~1 car length past the stop line).
  When the model plans a full stop (end speed ~0), make the same plan stop `pull` m earlier: space is shrunk by
  d_new/d while the speed profile over distance is kept (v(0) stays the current speed), i.e. times shrink by
  d_new/d, speeds are read at stretched times and accels grow by d/d_new. The blended MPC follows the model
  x / v / a references (accel weighted most), so all three move together. The new stop point is never closer than
  E2E_STOP_PULL_MAX_DECEL braking from v_ego allows. Returns (x, v, a, metres pulled).
  A plan that speeds up first (near the end the model creeps on to its own stop point) is never time-shrunk - that
  multiplied its accel by d/d_new and left the planner wanting to go while held (slow start at green, 12-07 test):
  standing or slow, the creep is scaled down (x, v, a all / k: same times, gentler, ends at the new point); moving,
  it becomes an even stop from the current speed at the new point. At (or standing close to) the new point: stay."""
  if pull <= 0. or len(v) == 0 or v[-1] > 0.3:
    return x, v, a, 0.
  d = float(x[-1] - x[0])
  if d <= 0.:
    return x, v, a, 0.
  d_new = min(d, max(d - pull, v_ego ** 2 / (2. * E2E_STOP_PULL_MAX_DECEL)))
  if d - d_new < 0.05:
    return x, v, a, 0.
  v0 = max(float(v[0]), 0.)
  k = d / d_new if d_new > 0. else 0.
  if d_new < 0.3 or (v0 < 0.1 and d_new < 1.0):  # at the pulled stop point: stay
    return np.full_like(x, x[0]), np.zeros_like(v), np.zeros_like(a), d - d_new
  speeds_up = float(np.max(v)) > v0 + 0.3  # more than ~1 km/h faster somewhere before the stop
  if speeds_up and v0 < 0.5:  # standing / creeping on: the same creep, gentler and shorter
    return x[0] + (x - x[0]) / k, v / k, a / k, d - d_new
  if not speeds_up:  # a slow-down: shrink it (small bumps must not grow by k: never faster, never speeding up)
    ts = t_idxs * k
    x_new = x[0] + (np.interp(ts, t_idxs, x) - x[0]) / k
    v_new = np.minimum(np.interp(ts, t_idxs, v), v0)
    a_new = np.minimum(np.interp(ts, t_idxs, a) * k, 0.)
    return x_new, v_new, a_new, d - d_new
  decel = v0 ** 2 / (2. * d_new)  # <= E2E_STOP_PULL_MAX_DECEL unless the model's own stop was already harder
  t_stop = v0 / decel
  tt = np.minimum(t_idxs, t_stop)
  x_new = x[0] + v0 * tt - 0.5 * decel * tt ** 2
  v_new = np.maximum(v0 - decel * t_idxs, 0.)
  a_new = np.where(t_idxs < t_stop, -decel, 0.)
  return x_new, v_new, a_new, d - d_new
