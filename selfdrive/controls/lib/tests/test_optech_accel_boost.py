#!/usr/bin/env python3
# optech 2026-12-17: 속도 탭 '가속 성향' on the new-model planner (optech_accel_boost.py)
import unittest
from types import SimpleNamespace

from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.optech_accel_boost import (OptechAccelBoost, parse_profile, plan_ahead, PLAN_GATE,
                                                                 PROFILE_STOCK, PROFILE_ECO, PROFILE_NORMAL, PROFILE_SPORT)

T_END = 10.0


def model(avg_speed, n=33):
  """modelV2 stand-in whose plan averages avg_speed m/s over 10 s."""
  t = [T_END * i / (n - 1) for i in range(n)]
  return SimpleNamespace(position=SimpleNamespace(x=[avg_speed * ti for ti in t], t=t))


def run(boost, profile, a_max, v_ego, mdl, blocked=False, frames=1):
  out = None
  for _ in range(frames):
    out = boost.max_accel(profile, a_max, v_ego, mdl, blocked)
  return out


class TestParseProfile(unittest.TestCase):
  def test_values(self):
    self.assertEqual(parse_profile("0"), PROFILE_STOCK)
    self.assertEqual(parse_profile(b"1"), PROFILE_ECO)
    self.assertEqual(parse_profile("2"), PROFILE_NORMAL)
    self.assertEqual(parse_profile(3), PROFILE_SPORT)

  def test_bad_values_are_stock(self):
    for raw in (None, "", "x", "4", "-1"):
      self.assertEqual(parse_profile(raw), PROFILE_STOCK, raw)


class TestPlanAhead(unittest.TestCase):
  def test_plan_speed_minus_ego(self):
    self.assertAlmostEqual(plan_ahead(model(25.0), 20.0), 5.0)
    self.assertAlmostEqual(plan_ahead(model(18.0), 20.0), -2.0)

  def test_low_speed_uses_1_mps_floor(self):
    self.assertAlmostEqual(plan_ahead(model(0.0), 0.0), -1.0)

  def test_empty_or_bad_plan_means_no_boost(self):
    empty = SimpleNamespace(position=SimpleNamespace(x=[], t=[]))
    self.assertEqual(plan_ahead(empty, 20.0), PLAN_GATE[0])
    zero_t = SimpleNamespace(position=SimpleNamespace(x=[0.0, 1.0], t=[0.0, 0.0]))
    self.assertEqual(plan_ahead(zero_t, 20.0), PLAN_GATE[0])

  def test_missing_t_uses_10_s(self):
    no_t = SimpleNamespace(position=SimpleNamespace(x=[0.0, 250.0], t=[]))
    self.assertAlmostEqual(plan_ahead(no_t, 20.0), 5.0)


class TestStockAndEco(unittest.TestCase):
  def test_stock_is_unchanged(self):
    b = OptechAccelBoost()
    for a_max in (1.6, 1.2, 0.8, 0.6):
      self.assertEqual(run(b, PROFILE_STOCK, a_max, 20.0, model(30.0), frames=50), a_max)

  def test_eco_is_0_8(self):
    b = OptechAccelBoost()
    self.assertAlmostEqual(run(b, PROFILE_ECO, 1.6, 0.0, model(0.0)), 1.28)
    self.assertAlmostEqual(run(b, PROFILE_ECO, 0.8, 25.0, model(30.0), frames=100), 0.64)

  def test_eco_ignores_blocked(self):
    self.assertAlmostEqual(run(OptechAccelBoost(), PROFILE_ECO, 1.0, 10.0, model(10.0), blocked=True), 0.8)

  def test_blended_only_eco_caps(self):
    self.assertAlmostEqual(OptechAccelBoost.blended_max_accel(PROFILE_ECO, 2.0, 1.6), 1.28)
    self.assertAlmostEqual(OptechAccelBoost.blended_max_accel(PROFILE_ECO, 1.0, 1.6), 1.0)
    for p in (PROFILE_STOCK, PROFILE_NORMAL, PROFILE_SPORT):
      self.assertEqual(OptechAccelBoost.blended_max_accel(p, 2.0, 1.6), 2.0)


class TestBoost(unittest.TestCase):
  def test_normal_settles_at_comma_standard(self):
    # clear road (plan 2 m/s ahead) for 15 s: a_max x 1.1 + 0.15
    out = run(OptechAccelBoost(), PROFILE_NORMAL, 0.8, 20.0, model(22.0), frames=int(15 / DT_MDL))
    self.assertAlmostEqual(out, 0.8 * 1.1 + 0.15, places=3)

  def test_sport_settles_at_comma_aggressive(self):
    out = run(OptechAccelBoost(), PROFILE_SPORT, 1.2, 10.0, model(12.0), frames=int(15 / DT_MDL))
    self.assertAlmostEqual(out, 1.2 * 1.2 + 0.3, places=3)

  def test_bias_comes_in_over_about_1_s(self):
    b = OptechAccelBoost()
    first = run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0))
    self.assertAlmostEqual(first, 1.0 * 1.2 + 0.3 * DT_MDL / (1.0 + DT_MDL), places=4)  # gain at once, bias starts at 0
    after_1s = run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0), frames=int(1 / DT_MDL) - 1)
    self.assertGreater(after_1s - 1.2, 0.3 * 0.55)
    self.assertLess(after_1s - 1.2, 0.3 * 0.7)

  def test_half_gate(self):
    # plan 0.25 m/s ahead -> gate 0.5
    out = run(OptechAccelBoost(), PROFILE_NORMAL, 1.0, 20.0, model(20.25), frames=int(15 / DT_MDL))
    self.assertAlmostEqual(out, 1.0 + 0.5 * 0.1 + 0.5 * 0.15, places=3)

  def test_slowing_plan_drops_bias_at_once(self):
    b = OptechAccelBoost()
    run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0), frames=int(15 / DT_MDL))
    # the plan slows (filter 0.3 s): within 0.5 s the limit is back to the base, never below it
    outs = [run(b, PROFILE_SPORT, 1.0, 20.0, model(15.0)) for _ in range(int(0.5 / DT_MDL))]
    self.assertAlmostEqual(outs[-1], 1.0, places=3)
    self.assertTrue(all(o >= 1.0 - 1e-9 for o in outs))

  def test_blocked_drops_at_once(self):
    b = OptechAccelBoost()
    run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0), frames=int(15 / DT_MDL))
    self.assertAlmostEqual(run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0), blocked=True), 1.0, places=6)

  def test_never_below_base(self):
    b = OptechAccelBoost()
    for i in range(400):
      avg = 22.0 if (i // 37) % 2 else 14.0
      out = run(b, PROFILE_NORMAL, 0.9, 20.0, model(avg), blocked=(i % 50 == 0))
      self.assertGreaterEqual(out, 0.9 - 1e-9)
      self.assertLessEqual(out, 0.9 * 1.1 + 0.15 + 1e-9)

  def test_stock_after_boost_resets(self):
    b = OptechAccelBoost()
    run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0), frames=200)
    self.assertEqual(run(b, PROFILE_STOCK, 1.0, 20.0, model(22.0)), 1.0)
    self.assertEqual(b.bias_filter.x, 0.0)
    # back on SPT: the bias comes in again from 0 (no jump)
    self.assertLess(run(b, PROFILE_SPORT, 1.0, 20.0, model(22.0)), 1.0 * 1.2 + 0.3 * 0.1)


if __name__ == "__main__":
  unittest.main()
