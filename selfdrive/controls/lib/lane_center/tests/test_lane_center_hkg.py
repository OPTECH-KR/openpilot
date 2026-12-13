"""optech-hkg 2026-12-13 (copied from optech-spst, hkg host: '조향 지연' delay, useLaneLines rest).
optech 2026-12-05: tests for spst's own changes to the StarPilot lane centering port (see lane_centering.py header)
and for the controlsd host (host.py; needs the device's common.realtime, skipped where it can't be imported)."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from cereal import log
from selfdrive.controls.lib.lane_center.lane_centering import (ControlMode, LaneCenteringController, LaneCenteringInput,
                                                                        LaneCenteringSettings, MAX_CORRECTION)

XS = [float(i) for i in range(51)]


def model(*, left=-1.8, right=1.8, path=0.0, prob=0.9, std=0.1):
  event = log.Event.new_message()
  event.init('modelV2')
  m = event.modelV2
  m.init('laneLines', 4)
  for line, y in zip(m.laneLines, (-5.4, left, right, 5.4)):
    line.x = XS
    line.y = [y] * len(XS)
  m.laneLineProbs = [0.0, prob, prob, 0.0]
  m.laneLineStds = [0.0, std, std, 0.0]
  m.position.x = XS
  m.position.y = [path] * len(XS)
  m.position.yStd = [0.1] * len(XS)
  return m


def observation(m, *, offset=0.0, shift=0.0, **updates):
  source = LaneCenteringInput(m, 1, True, 0.0, 20.0, ControlMode.LATERAL_ONLY, True,
                              LaneCenteringSettings(True, offset, 0.5, True), 0.01, path_offset_m=shift)
  return replace(source, **updates)


def settled(source, ticks=300):
  controller = LaneCenteringController()
  result = None
  for _ in range(ticks):
    result = controller.update(source)
  return controller, result


class TestSpstLaneChange(unittest.TestCase):
  def test_lateral_plan_lane_change_resets(self):
    # spst's modeld leaves modelV2.meta.laneChangeState off; the host passes lateralPlan's state instead
    controller, result = settled(observation(model(path=0.4)))
    self.assertNotEqual(result.correction, 0.0)
    result = controller.update(observation(model(path=0.4), lane_change_active=True))
    self.assertEqual((result.reason, result.correction), ('lane_change', 0.0))
    self.assertEqual(controller._correction, 0.0)

  def test_lane_change_flag_must_be_bool(self):
    _, result = settled(observation(model(path=0.4), lane_change_active=1), ticks=1)
    self.assertEqual((result.reason, result.correction), ('invalid_input', 0.0))


class TestSpstPathOffset(unittest.TestCase):
  def test_hugging_model_path_is_pulled_to_the_middle(self):
    # modelV2 y is + to the right: a path 0.4 m right of the middle gets a correction to the left (curvature < 0)
    _, right = settled(observation(model(path=0.4)))
    _, left = settled(observation(model(path=-0.4)))
    self.assertLess(right.correction, 0.0)
    self.assertGreater(left.correction, 0.0)
    self.assertAlmostEqual(right.correction, -left.correction, places=12)
    self.assertLessEqual(abs(right.correction), MAX_CORRECTION)

  def test_path_offset_is_kept_not_fought(self):
    # model wants the middle, '경로 좌우 보정' +25 cm: the planner follows 0.25 m right, which is also the wanted spot
    _, kept = settled(observation(model(path=0.0), offset=0.25, shift=0.25))
    self.assertEqual(kept.correction, 0.0)
    # without the shift the same offset would be pushed a second time on top of the planner's
    _, doubled = settled(observation(model(path=0.0), offset=0.25, shift=0.0))
    self.assertGreater(doubled.correction, 0.0)

  def test_path_offset_does_not_change_the_hug_correction(self):
    _, plain = settled(observation(model(path=0.4)))
    _, offset = settled(observation(model(path=0.4), offset=0.2, shift=0.2))
    self.assertAlmostEqual(plain.correction, offset.correction, places=12)

  def test_offset_beyond_30cm_is_limited_to_30cm(self):
    # PathOffset 50 cm: lane centering keeps at most 30 cm (StarPilot MAX_OFFSET), so it pulls back by 20 cm
    _, result = settled(observation(model(path=0.0), offset=0.3, shift=0.5))
    _, reference = settled(observation(model(path=0.2)))
    self.assertAlmostEqual(result.correction, reference.correction, places=9)  # the model's 0.2 is a float32
    self.assertLess(result.correction, 0.0)

  def test_reader_and_builder_agree_with_shift(self):
    # controlsd passes a capnp reader (geometry cache path), the tests a builder (direct path): same result
    m = model(path=0.35)
    reader = m.as_reader()
    _, built = settled(observation(m, offset=0.1, shift=0.15))
    _, read = settled(observation(reader, offset=0.1, shift=0.15))
    self.assertAlmostEqual(built.correction, read.correction, places=12)
    self.assertNotEqual(read.correction, 0.0)

  def test_invalid_shift_is_rejected(self):
    _, result = settled(observation(model(path=0.4), shift=float('nan')), ticks=1)
    self.assertEqual((result.reason, result.correction), ('invalid_input', 0.0))


try:
  from selfdrive.controls.lib.lane_center.host import LaneCenteringHost
  from selfdrive.controls.lib.drive_helpers import CONTROL_N, get_lag_adjusted_curvature
except ImportError:  # drive_helpers -> common.realtime needs setproctitle / system.hardware (device)
  LaneCenteringHost = None


class FakeParams:
  def __init__(self, **values):
    self.values = values

  def get_bool(self, key):
    return self.values.get(key, '0') == '1'

  def get(self, key, encoding=None):
    value = self.values.get(key)
    return value if value is None or encoding else value.encode()


class FakeSM:
  """plannerd's SubMaster: carState, carControl, controlsState, modelV2."""
  def __init__(self, m, *, lat=True, long=False, measured=0.0, **car_state):
    cs = dict(canValid=True, vEgo=20.0, leftBlinker=False, rightBlinker=False, steeringPressed=False)
    cs.update(car_state)
    self.data = {'modelV2': m.as_reader(), 'carState': SimpleNamespace(**cs),
                 'carControl': SimpleNamespace(latActive=lat, longActive=long),
                 'controlsState': SimpleNamespace(curvature=measured)}
    self.logMonoTime = {'modelV2': 1000}

  def __getitem__(self, name):
    return self.data[name]

  def all_checks(self, names):
    return True


CP = SimpleNamespace(steerActuatorDelay=0.1)
DELAY = 0.3  # the host's delay when '조향 지연' is not set: the car's value + 0.2 s


def straight_plan(curvature=0.0, v=20.0):
  from selfdrive.modeld.constants import T_IDXS
  t = T_IDXS[:CONTROL_N]
  return [curvature * v * float(x) for x in t], [curvature] * CONTROL_N, [0.0] * CONTROL_N


def lane_model(*, offcenter=0.4, curvature=0.0, path=0.0):
  """A real hugging scene: the lane middle is `offcenter` m to the right of the car (+ = car sits left of the middle) and
  the model path keeps the car's own line (+ path) along the bend. (Moving only the model path while the car is centered
  is not a hug: StarPilot's tracking guard then rightly refuses any correction.)"""
  m = model()
  x = np.asarray(XS)
  bend = 0.5 * curvature * x ** 2
  m.laneLines[1].y = (bend - 1.8 + offcenter).tolist()
  m.laneLines[2].y = (bend + 1.8 + offcenter).tolist()
  m.position.y = (bend + path).tolist()
  return m


@unittest.skipIf(LaneCenteringHost is None, "host needs the device's common.realtime")
class TestSpstHost(unittest.TestCase):
  """plannerd calls the host once per model frame (20 Hz); controlsd's measured curvature follows the command."""
  def run_host(self, params, sm, frames=60, base=0.0, use_lane_lines=False, lane_change_active=False):
    host = LaneCenteringHost(CP)
    host.read_params(params, float(params.get('PathOffset', encoding='utf8') or 0) * 0.01)
    clock = [100.0]

    def monotonic():
      clock[0] += 0.05
      return clock[0]
    out = 0.0
    with patch('selfdrive.controls.lib.lane_center.host.time.monotonic', side_effect=monotonic):
      for frame in range(frames):
        sm.logMonoTime['modelV2'] = 1000 + frame * 50_000_000  # a new model frame each call
        sm.data['controlsState'].curvature = base + out
        out = host.update(sm, base, use_lane_lines=use_lane_lines, lane_change_active=lane_change_active)
    return host, out

  def test_off_by_default_adds_nothing(self):
    host, out = self.run_host(FakeParams(), FakeSM(lane_model()), base=0.001)
    self.assertEqual((out, host.reason, host.applied), (0.0, 'off', 0.0))

  def test_on_pulls_to_the_middle(self):
    for offcenter in (0.4, -0.4):
      with self.subTest(offcenter=offcenter):
        host, out = self.run_host(FakeParams(OptechLaneCentering='1'), FakeSM(lane_model(offcenter=offcenter), long=True))
        self.assertEqual(host.reason, 'qualified')
        self.assertGreater(out * offcenter, 0.0)  # middle to the right -> curvature to the right (+)
        self.assertEqual(out, host.applied)
        self.assertLessEqual(abs(out), MAX_CORRECTION)

  def test_20hz_settles_like_100hz(self):
    # StarPilot runs every 10 ms; its filters take any tick length, so 20 Hz ends near the same correction
    _, host_out = self.run_host(FakeParams(OptechLaneCentering='1'), FakeSM(lane_model()), frames=100)
    controller = LaneCenteringController()
    m = lane_model().as_reader()
    delay = DELAY
    applied = 0.0
    for tick in range(500):  # 100 Hz, a new model frame every 5 ticks, the same inputs as the host gets
      result = controller.update(observation(m, model_sample_id=1 + tick // 5, measured_curvature=applied, lateral_delay_s=delay))
      applied = controller.guard_applied(m, 0.0, result.candidate_curvature, applied, 20.0, delay) if result.correction else 0.0
    self.assertGreater(applied, 0.0)
    self.assertAlmostEqual(host_out, applied, delta=abs(applied) * 0.15)

  def test_strength_scales(self):
    _, normal = self.run_host(FakeParams(OptechLaneCentering='1'), FakeSM(lane_model()), frames=20)
    _, soft = self.run_host(FakeParams(OptechLaneCentering='1', OptechLaneCenteringStrength='5'), FakeSM(lane_model()), frames=20)
    self.assertLess(abs(soft), abs(normal))
    self.assertNotEqual(soft, 0.0)

  def test_rests(self):
    cases = (
      ('lane_lines', FakeSM(lane_model()), dict(use_lane_lines=True)),
      ('lane_change', FakeSM(lane_model()), dict(lane_change_active=True)),
      ('signal_release', FakeSM(lane_model(), leftBlinker=True), {}),
      ('driver_override', FakeSM(lane_model(), steeringPressed=True), {}),
      ('inactive', FakeSM(lane_model(), lat=False), {}),
      ('inactive', FakeSM(lane_model(), vEgo=4.0), {}),
      ('can_invalid', FakeSM(lane_model(), canValid=False), {}),
    )
    for reason, sm, kw in cases:
      with self.subTest(reason=reason):
        host, out = self.run_host(FakeParams(OptechLaneCentering='1'), sm, base=0.001, **kw)
        self.assertEqual((out, host.reason), (0.0, reason))

  def test_keeps_path_offset(self):
    # '경로 좌우 보정' +25 cm: the car rides 25 cm right of the middle and the planner's path (model + 25 cm) goes straight
    host, out = self.run_host(FakeParams(OptechLaneCentering='1', PathOffset='25'), FakeSM(lane_model(offcenter=-0.25, path=-0.25)))
    self.assertEqual((out, host.reason), (0.0, 'qualified'))
    # the same spot without the menu value is 25 cm off the middle -> pulled back left
    host, out = self.run_host(FakeParams(OptechLaneCentering='1'), FakeSM(lane_model(offcenter=-0.25)))
    self.assertLess(out, 0.0)

  def test_shifted_plan_gives_controlsd_base_plus_correction(self):
    for v, curvature in ((20.0, 0.0), (25.0, 0.002), (12.0, -0.003)):
      with self.subTest(v=v, curvature=curvature):
        host = LaneCenteringHost(CP)
        host.read_params(FakeParams(OptechLaneCentering='1'), 0.0)
        psis, curvatures, rates = straight_plan(curvature, v)
        base, _ = get_lag_adjusted_curvature(CP, v, psis, curvatures, rates, DELAY)
        sm = FakeSM(lane_model(curvature=curvature), vEgo=v, measured=base)
        shifted = (psis, curvatures)
        clock = [100.0]

        def monotonic():
          clock[0] += 0.05
          return clock[0]
        with patch('selfdrive.controls.lib.lane_center.host.time.monotonic', side_effect=monotonic):
          for frame in range(60):
            sm.logMonoTime['modelV2'] = 1000 + frame * 50_000_000
            sm.data['controlsState'].curvature = base + host.applied
            shifted = host.shift_plan(sm, psis, curvatures, rates, use_lane_lines=False, lane_change_active=False)
        self.assertGreater(host.applied, 0.0)
        desired, rate = get_lag_adjusted_curvature(CP, v, shifted[0], shifted[1], rates, DELAY)
        self.assertAlmostEqual(desired, base + host.applied, places=12)
        self.assertEqual(rate, 0.0)

  def test_error_publishes_the_plan_untouched(self):
    host = LaneCenteringHost(CP)
    host.read_params(FakeParams(OptechLaneCentering='1'), 0.0)
    psis, curvatures, rates = straight_plan(0.001)
    sm = FakeSM(lane_model())
    del sm.data['carControl']  # anything unexpected inside must not take plannerd down
    with patch('selfdrive.controls.lib.lane_center.host.cloudlog') as log:
      for _ in range(3):
        out = host.shift_plan(sm, psis, curvatures, rates, use_lane_lines=False, lane_change_active=False)
    self.assertIs(out[0], psis)
    self.assertIs(out[1], curvatures)
    self.assertEqual((host.reason, host.applied), ('error', 0.0))
    self.assertEqual(log.exception.call_count, 1)  # logged once, not every frame

  def test_unreadable_params_stay_off(self):
    class Raising:  # e.g. UnknownKeyName when the Python is newer than the params build
      def get_bool(self, key):
        raise KeyError(key)

      def get(self, key, encoding=None):
        raise KeyError(key)
    host = LaneCenteringHost(CP)
    host.read_params(Raising(), 0.0)
    self.assertFalse(host.enabled)
    self.assertEqual(host.settings.strength, 1.5)

  def test_menu_delay_is_used_like_controlsd(self):
    # hkg controlsd: get_lag_adjusted_curvature(..., SteerActuatorDelay / 100); the host must shift the same base
    host = LaneCenteringHost(CP)
    host.read_params(FakeParams(OptechLaneCentering='1', SteerActuatorDelay='35'), 0.0)
    self.assertEqual((host.plan_delay, host.delay), (0.35, 0.35))
    host.read_params(FakeParams(OptechLaneCentering='1', SteerActuatorDelay='0'), 0.0)  # 0 / unreadable: keep the last
    self.assertEqual(host.plan_delay, 0.35)
    psis, curvatures, rates = straight_plan(0.002, 25.0)
    sm = FakeSM(lane_model(curvature=0.002), vEgo=25.0)
    host.read_params(FakeParams(OptechLaneCentering='1', SteerActuatorDelay='35'), 0.0)
    clock = [100.0]

    def monotonic():
      clock[0] += 0.05
      return clock[0]
    base, _ = get_lag_adjusted_curvature(CP, 25.0, psis, curvatures, rates, 0.35)
    with patch('selfdrive.controls.lib.lane_center.host.time.monotonic', side_effect=monotonic):
      for frame in range(60):
        sm.logMonoTime['modelV2'] = 1000 + frame * 50_000_000
        sm.data['controlsState'].curvature = base + host.applied
        shifted = host.shift_plan(sm, psis, curvatures, rates, use_lane_lines=False, lane_change_active=False)
    self.assertGreater(host.applied, 0.0)
    desired, _ = get_lag_adjusted_curvature(CP, 25.0, shifted[0], shifted[1], rates, 0.35)
    self.assertAlmostEqual(desired, base + host.applied, places=12)

  def test_off_leaves_plan_lists_alone(self):
    host = LaneCenteringHost(CP)
    host.read_params(FakeParams(), 0.0)
    psis, curvatures, rates = straight_plan(0.001)
    out = host.shift_plan(FakeSM(lane_model()), psis, curvatures, rates, use_lane_lines=False, lane_change_active=False)
    self.assertIs(out[0], psis)
    self.assertIs(out[1], curvatures)


if __name__ == '__main__':
  unittest.main()
