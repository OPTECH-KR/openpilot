"""optech-hkg 2026-12-13: host for StarPilot lane centering (조향 탭 '차선 가운데 맞추기'), ported from optech-spst
(selfdrive/controls/lib/lane_center, 2026-12-05) with StarPilot stable 3a1448924's three later fixes in lane_centering.py
(5cec2773c clipped correction release, d5e185a9d reinforcing corrections near the middle, b97c6c578 EV6 oscillation).

StarPilot adds a small, bounded curvature (max 0.0012 1/m, max 1 m/s^3 lateral jerk) to the model curvature so the car
keeps to the middle of the lane, or a fixed spacing from the one visible line. StarPilot runs it in controlsd every
10 ms; one tick costs ~0.2 ms on a PC but several ms on the C2 CPU, and C2 controlsd is already busy. So (as in spst)
it runs in plannerd, once per model frame (20 Hz; StarPilot's filters take any tick length), and adds the correction to
the lateralPlan it publishes: +c on every curvature and +c * v * t on every psi. controlsd's get_lag_adjusted_curvature()
then gives exactly base + c (curvature rates are unchanged), so controlsd does no extra work.

When it does nothing (the plan is published untouched):
- OptechLaneCentering off (default) - nothing else runs, not even the model reads
- hkg's lateral planner is following the lane lines right now (useLaneLines: both lines clear, chosen by itself): that
  already steers on the lane middle (user 2026-12-13: keep that as it is, like spst's 차선 우선 모드)
- not steering (latActive off), below 5 m/s, turn signal on (fades out in 0.2 s), driver turning the wheel, lane change,
  CAN invalid, model invalid or the lane lines not confident (prob < 0.6, std > 0.3, width outside 2.6 - 4.8 m)
'경로 좌우 보정' (PathOffset) is kept: the planner follows model + PathOffset, so that path is compared with the lane
center + PathOffset (StarPilot limits the wanted spot to 30 cm off center and 1.1 m from each line).
The delay is the menu '조향 지연' (SteerActuatorDelay, 0.01 s) that controlsd passes to get_lag_adjusted_curvature too.
"""
import math
import time

from selfdrive.swaglog import cloudlog
from selfdrive.controls.lib.drive_helpers import CONTROL_N, MIN_SPEED, get_lag_adjusted_curvature
from selfdrive.modeld.constants import T_IDXS
from selfdrive.controls.lib.lane_center.lane_centering import (ControlMode, LaneCenteringController, LaneCenteringInput,
                                                                        LaneCenteringSettings, MAX_OFFSET, STRENGTH_BASELINE,
                                                                        STRENGTH_MAX)

E2E_AUTHORITY = 0.5  # StarPilot default (LaneCenteringE2EAuthority)
T_PLAN = [float(t) for t in T_IDXS[:CONTROL_N]]  # the times get_lag_adjusted_curvature reads psis at


def read_strength(params) -> float:
  """'차선 가운데 맞추기 세기' (OptechLaneCenteringStrength, 0.1 units, 15 = StarPilot's default 1.5)."""
  try:
    value = int(params.get("OptechLaneCenteringStrength", encoding="utf8") or 15) / 10.
  except Exception:  # not a number, or UnknownKeyName (params not rebuilt yet)
    return STRENGTH_BASELINE
  return min(max(value, 0.5), STRENGTH_MAX)


class LaneCenteringHost:
  MAX_GAP_S = 0.15  # a longer gap between model frames (3 frames) restarts the filters

  def __init__(self, CP):
    self.CP = CP
    self.controller = LaneCenteringController()
    # StarPilot uses the live lateralDelay estimate; hkg has none -> the same delay controlsd gives
    # get_lag_adjusted_curvature (menu '조향 지연', read_params); the car's value + 0.2 s until it is read
    self.plan_delay = CP.steerActuatorDelay + 0.2
    self.delay = min(max(self.plan_delay, 0.), 1.)
    self.enabled = False
    self.path_offset = 0.
    self.settings = LaneCenteringSettings()
    self.last_tick = None
    self.applied = 0.
    self.reason = 'off'

  def read_params(self, params, path_offset: float):
    try:
      self.enabled = params.get_bool("OptechLaneCentering")
    except Exception:  # e.g. UnknownKeyName: Python updated but params not rebuilt yet -> plannerd must not die, stay off
      self.enabled = False
    try:  # controlsd: cruise_helper.steerActuatorDelay = SteerActuatorDelay / 100
      delay = float(int(params.get("SteerActuatorDelay", encoding="utf8"))) / 100.
    except Exception:
      delay = 0.
    if math.isfinite(delay) and delay > 0.:
      self.plan_delay = delay
      self.delay = min(delay, 1.)
    self.path_offset = path_offset if math.isfinite(path_offset) else 0.
    offset = min(max(self.path_offset, -MAX_OFFSET), MAX_OFFSET)
    self.settings = LaneCenteringSettings(self.enabled, offset, E2E_AUTHORITY, True, read_strength(params))

  def update(self, sm, base_curvature: float, *, use_lane_lines: bool, lane_change_active: bool) -> float:
    """The curvature to add (0 = nothing). sm: plannerd's SubMaster (carState, carControl, controlsState, modelV2)."""
    self.applied = 0.
    now = time.monotonic()
    previous, self.last_tick = self.last_tick, now
    if not self.enabled:
      if self.reason != 'off':
        self.controller.reset()
        self.reason = 'off'
      return 0.
    CS, CC = sm['carState'], sm['carControl']
    if not CS.canValid or use_lane_lines:
      self.controller.reset()
      self.reason = 'can_invalid' if not CS.canValid else 'lane_lines'
      return 0.
    discontinuity = previous is not None and not 0. < now - previous <= self.MAX_GAP_S
    dt = 0.05 if previous is None or discontinuity else now - previous
    mode = (ControlMode.COMBINED if CC.longActive else ControlMode.LATERAL_ONLY) if CC.latActive else (
      ControlMode.LONGITUDINAL_ONLY if CC.longActive else ControlMode.OFF)
    model = sm['modelV2']
    measured = float(sm['controlsState'].curvature)
    base = float(base_curvature)
    result = self.controller.update(LaneCenteringInput(
      model=model,
      model_sample_id=int(sm.logMonoTime['modelV2']),
      model_valid=bool(sm.all_checks(['modelV2'])),
      base_curvature=base,
      speed_mps=float(CS.vEgo),
      mode=mode,
      lateral_active=bool(CC.latActive),
      settings=self.settings,
      elapsed_seconds=dt,
      turn_signal_active=bool(CS.leftBlinker or CS.rightBlinker),
      driver_override=bool(CS.steeringPressed),
      time_discontinuity=discontinuity,
      measured_curvature=measured,
      lateral_delay_s=self.delay,
      lane_change_active=bool(lane_change_active),
      path_offset_m=self.path_offset,
    ))
    self.reason = result.reason
    if result.candidate_curvature is None or result.correction == 0.:
      return 0.
    # no curvature limiter sits between here and controlsd (get_lag_adjusted_curvature limits the base before and the
    # shifted plan the same way), so StarPilot's after-limiter check runs on the proposed curvature directly
    guarded = self.controller.guard_applied(model, base, result.candidate_curvature, measured, float(CS.vEgo), self.delay)
    self.applied = guarded - base
    return self.applied

  def shift_plan(self, sm, psis, curvatures, curvature_rates, *, use_lane_lines: bool, lane_change_active: bool):
    """lateralPlan psis / curvatures with the correction added (unchanged lists when there is none)."""
    if not self.enabled and self.reason == 'off':
      return psis, curvatures
    try:
      v_ego = sm['carState'].vEgo
      base, _ = get_lag_adjusted_curvature(self.CP, v_ego, psis, curvatures, curvature_rates, self.plan_delay)
      correction = self.update(sm, base, use_lane_lines=use_lane_lines, lane_change_active=lane_change_active)
    except Exception:  # an extra must never take the lateral plan down: publish the plan untouched
      if self.reason != 'error':
        cloudlog.exception("optech lane centering failed")
      self.controller.reset()
      self.applied = 0.
      self.reason = 'error'
      return psis, curvatures
    if correction == 0. or len(psis) != CONTROL_N or len(curvatures) != CONTROL_N:
      return psis, curvatures
    v = max(MIN_SPEED, v_ego)
    return ([float(p) + correction * v * t for p, t in zip(psis, T_PLAN)],
            [float(k) + correction for k in curvatures])
