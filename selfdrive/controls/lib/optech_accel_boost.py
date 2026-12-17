"""optech 2026-12-17: 속도 탭 '가속 성향' (dp_long_accel_profile) for the new-model planner (longitudinal_planner.py).

Before, the profile only clipped a_desired at engage (it was applied after the turn limits the MPC uses), so ECO / NOR / SPT
did nothing while driving on the new model. The old model (legacy_longitudinal_planner.py, dp_0813) keeps dp's own tables.

  OP  (0, default): unchanged.
  ECO (1): the acc-mode accel limit x 0.8 (carrot '안전' 0.8); in blended (실험 모드) the limit is capped the same way.
  NOR (2) / SPT (3): comma openpilot 1.0 accel_boost.py (#39248, Nov 26 2026; sunnypilot master and StarPilot stable carry
      the same code) = its 'standard' (0.15 m/s^2 + 10 % of the accel) / 'aggressive' (0.3 m/s^2 + 20 %). In 1.0 it is added to
      the model's own accel; here (acc mode, no e2e accel output) to the acc-mode accel limit. Only while the model plan runs
      at or ahead of the current speed (PLAN_GATE), the bias drops at once when a slow-down shows up and comes back over 1 s.
      None in turns, while slowing for a turn / speed camera, near a crash warning, with a pedal pressed, at standstill or
      when the model is stale (StarPilot's block list, trimmed to what spst has). Braking is never changed. Not in blended:
      there the limit is already ACCEL_MAX and the model decides. The car's own max accel (longcontrol) still applies.
"""
import numpy as np

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL

PROFILE_STOCK = 0
PROFILE_ECO = 1
PROFILE_NORMAL = 2
PROFILE_SPORT = 3

ECO_FACTOR = 0.8
# (bias m/s^2, gain on the accel) = comma 1.0 get_accel_boost() standard / aggressive
BOOST = {PROFILE_NORMAL: (0.15, 0.1), PROFILE_SPORT: (0.3, 0.2)}
PLAN_GATE = [-0.5, 1.0]  # m/s the plan runs ahead of holding the current speed: no boost at 0.5 behind, full at 1 ahead
PLAN_HORIZON = 10.0      # s, the model's last plan point when modelV2.position.t is empty


def parse_profile(raw):
  try:
    p = int(raw)
  except (TypeError, ValueError):
    return PROFILE_STOCK
  return p if p in (PROFILE_STOCK, PROFILE_ECO, PROFILE_NORMAL, PROFILE_SPORT) else PROFILE_STOCK


def plan_ahead(model, v_ego):
  """m/s the model plan's average speed over its horizon (distance / time) runs ahead of the current speed."""
  pos = model.position
  if len(pos.x) == 0:
    return PLAN_GATE[0]
  t_end = pos.t[len(pos.t) - 1] if len(pos.t) == len(pos.x) else PLAN_HORIZON
  if not t_end > 0.:
    return PLAN_GATE[0]
  return float(pos.x[len(pos.x) - 1]) / float(t_end) - max(v_ego, 1.0)


class OptechAccelBoost:
  def __init__(self, dt=DT_MDL):
    self.plan_ahead_filter = FirstOrderFilter(0.0, 0.3, dt, initialized=False)  # smooths 1-3 frame blips in the plan
    self.bias_filter = FirstOrderFilter(0.0, 1.0, dt)  # drops at once when the plan slows, comes back over ~1 s
    self.gate = 0.0

  def reset(self):
    self.plan_ahead_filter.initialized = False
    self.bias_filter.x = 0.0
    self.gate = 0.0

  def max_accel(self, profile, a_max, v_ego, model, blocked):
    """New upper accel limit for the acc-mode MPC. a_max = the planner's own limit (get_max_accel)."""
    if profile == PROFILE_ECO:
      self.reset()
      return a_max * ECO_FACTOR
    bias, gain = BOOST.get(profile, (0.0, 0.0))
    if bias == 0.0 and gain == 0.0:
      self.reset()
      return a_max

    self.plan_ahead_filter.update(plan_ahead(model, v_ego))  # the first value after reset() is taken as it is
    self.gate = 0.0 if blocked else float(np.interp(self.plan_ahead_filter.x, PLAN_GATE, [0.0, 1.0]))
    self.bias_filter.x = min(self.bias_filter.x, bias * self.gate)  # drop at once when a slow-down shows up in the plan
    self.bias_filter.update(bias * self.gate)                       # come back slowly once it clears
    return a_max + self.gate * gain * max(a_max, 0.0) + self.bias_filter.x

  @staticmethod
  def blended_max_accel(profile, a_max_blended, a_max_acc):
    """Upper accel limit in blended (실험 모드): only ECO caps it (at the acc-mode curve x 0.8)."""
    if profile == PROFILE_ECO:
      return min(a_max_blended, a_max_acc * ECO_FACTOR)
    return a_max_blended
