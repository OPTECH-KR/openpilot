#!/usr/bin/env python3
# optech 2026-12-17 '차선변경 방식' / '차선변경 지연 시간' (desire_helper.py) + '과속 단속 알림' 진동 시간
# (optech_speed_cam_haptic.py). 기기에서: python3 -B -m unittest selfdrive.controls.lib.tests.test_optech_lane_change_mode
import unittest
from types import SimpleNamespace

from cereal import log
from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper, LANE_CHANGE_PARAMS_EVERY
from openpilot.selfdrive.controls.lib.optech_speed_cam_haptic import SPEED_CAMERA_HAPTIC_FRAMES, speed_camera_haptic

LCS = log.LateralPlan.LaneChangeState
LCD = log.LateralPlan.LaneChangeDirection
SPEED_FLOOR = 9.0  # m/s (차선변경 최소 속도)


class FakeParams:
  def __init__(self, **kv):
    self.kv = {k: str(v) for k, v in kv.items()}

  def get(self, key, encoding=None):
    return self.kv.get(key)


def cs(v=20.0, left=False, right=False, pressed=False, torque=0.0, lbsm=False, rbsm=False):
  return SimpleNamespace(vEgo=v, leftBlinker=left, rightBlinker=right, steeringPressed=pressed, steeringTorque=torque,
                         leftBlindspot=lbsm, rightBlindspot=rbsm)


def make(**params):
  return DesireHelper(FakeParams(**params))


def run(dh, n, carstate, prob=0.5, active=True):
  for _ in range(n):
    dh.update(carstate, active, prob, SPEED_FLOOR)
  return dh.lane_change_state


class TestParams(unittest.TestCase):
  def test_defaults_are_old_behaviour(self):
    dh = make()
    run(dh, 1, cs())
    self.assertEqual(dh.lane_change_mode, 1)  # 넛지
    self.assertEqual(dh.lane_change_delay_s, 0.0)

  def test_bad_and_out_of_range_values(self):
    dh = make(LaneChangeNeedTorque="x", LaneChangeDelay="999")
    run(dh, 1, cs())
    self.assertEqual(dh.lane_change_mode, 1)
    self.assertAlmostEqual(dh.lane_change_delay_s, 10.0)
    dh = make(LaneChangeNeedTorque="-5", LaneChangeDelay="-3")
    run(dh, 1, cs())
    self.assertEqual(dh.lane_change_mode, -1)
    self.assertEqual(dh.lane_change_delay_s, 0.0)

  def test_reread_every_5s(self):
    p = FakeParams(LaneChangeNeedTorque="1")
    dh = DesireHelper(p)
    run(dh, 1, cs())
    p.kv["LaneChangeNeedTorque"] = "0"
    run(dh, LANE_CHANGE_PARAMS_EVERY - 1, cs())
    self.assertEqual(dh.lane_change_mode, 1)
    run(dh, 1, cs())
    self.assertEqual(dh.lane_change_mode, 0)


class TestNudge(unittest.TestCase):
  def test_waits_for_nudge_with_prompt(self):
    dh = make(LaneChangeNeedTorque="1")
    run(dh, 1, cs())
    self.assertEqual(run(dh, 40, cs(left=True)), LCS.preLaneChange)
    self.assertTrue(dh.nudge_prompt)
    self.assertEqual(run(dh, 1, cs(left=True, pressed=True, torque=1.0)), LCS.laneChangeStarting)
    self.assertEqual(dh.lane_change_direction, LCD.left)

  def test_wrong_way_nudge_does_nothing(self):
    dh = make(LaneChangeNeedTorque="1")
    run(dh, 1, cs())
    self.assertEqual(run(dh, 10, cs(left=True, pressed=True, torque=-1.0)), LCS.preLaneChange)

  def test_delay_then_nudge(self):
    dh = make(LaneChangeNeedTorque="1", LaneChangeDelay="20")  # 2 s
    run(dh, 1, cs())
    run(dh, 1, cs(left=True))
    self.assertEqual(run(dh, int(1.5 / DT_MDL), cs(left=True, pressed=True, torque=1.0)), LCS.preLaneChange)
    self.assertFalse(dh.nudge_prompt)  # no 'steer' prompt while the delay runs
    self.assertEqual(run(dh, int(0.6 / DT_MDL), cs(left=True, pressed=True, torque=1.0)), LCS.laneChangeStarting)

  def test_blindspot_waits(self):
    dh = make(LaneChangeNeedTorque="1")
    run(dh, 1, cs())
    self.assertEqual(run(dh, 10, cs(left=True, pressed=True, torque=1.0, lbsm=True)), LCS.preLaneChange)


class TestHeldThroughEngage(unittest.TestCase):
  """2026-12-23: 조향을 켤 때 이미 잡고 있던 손힘은 밀기로 세지 않음 (comma #39549)"""
  def test_held_press_does_not_start(self):
    for left, torque in ((True, 1.0), (False, -1.0)):
      dh = make(LaneChangeNeedTorque="1")
      held = dict(pressed=True, torque=torque)
      run(dh, 10, cs(**held), active=False)       # 핸들을 잡은 채
      run(dh, 5, cs(**held))                      # 조향을 켬
      self.assertEqual(run(dh, 40, cs(left=left, right=not left, **held)), LCS.preLaneChange)
      self.assertTrue(dh.nudge_prompt)            # '핸들을 미세요' 안내는 그대로
      run(dh, 1, cs(left=left, right=not left))   # 놓았다가
      self.assertEqual(run(dh, 1, cs(left=left, right=not left, **held)), LCS.laneChangeStarting)  # 다시 밀면 시작

  def test_press_after_engage_before_blinker_counts(self):
    dh = make(LaneChangeNeedTorque="1")
    run(dh, 5, cs(), active=False)
    run(dh, 5, cs())
    run(dh, 5, cs(pressed=True, torque=1.0))      # 켠 뒤에 새로 민 힘
    run(dh, 1, cs(left=True, pressed=True, torque=1.0))
    self.assertEqual(run(dh, 1, cs(left=True, pressed=True, torque=1.0)), LCS.laneChangeStarting)

  def test_now_mode_unchanged(self):
    dh = make(LaneChangeNeedTorque="0")
    run(dh, 5, cs(pressed=True, torque=1.0), active=False)
    run(dh, 1, cs(pressed=True, torque=1.0))
    run(dh, 1, cs(left=True, pressed=True, torque=1.0))
    self.assertEqual(run(dh, 1, cs(left=True, pressed=True, torque=1.0)), LCS.laneChangeStarting)


class TestNow(unittest.TestCase):
  def test_starts_without_nudge(self):
    dh = make(LaneChangeNeedTorque="0")
    run(dh, 1, cs())
    run(dh, 1, cs(right=True))
    self.assertEqual(run(dh, 1, cs(right=True)), LCS.laneChangeStarting)
    self.assertEqual(dh.lane_change_direction, LCD.right)

  def test_delay(self):
    dh = make(LaneChangeNeedTorque="0", LaneChangeDelay="10")  # 1 s
    run(dh, 1, cs())
    run(dh, 1, cs(left=True))
    self.assertEqual(run(dh, int(0.8 / DT_MDL), cs(left=True)), LCS.preLaneChange)
    self.assertFalse(dh.nudge_prompt)
    self.assertEqual(run(dh, int(0.4 / DT_MDL), cs(left=True)), LCS.laneChangeStarting)

  def test_blindspot_waits_then_goes(self):
    dh = make(LaneChangeNeedTorque="0")
    run(dh, 1, cs())
    run(dh, 1, cs(left=True, lbsm=True))
    self.assertEqual(run(dh, 20, cs(left=True, lbsm=True)), LCS.preLaneChange)
    self.assertFalse(dh.nudge_prompt)
    self.assertEqual(run(dh, 1, cs(left=True)), LCS.laneChangeStarting)

  def test_second_change_needs_nudge(self):
    dh = make(LaneChangeNeedTorque="0")
    run(dh, 1, cs())
    run(dh, 2, cs(left=True))
    self.assertEqual(dh.lane_change_state, LCS.laneChangeStarting)
    run(dh, int(0.6 / DT_MDL), cs(left=True), prob=0.0)   # model says done -> finishing
    self.assertEqual(dh.lane_change_state, LCS.laneChangeFinishing)
    run(dh, int(1.1 / DT_MDL), cs(left=True), prob=0.0)   # lane lines back, blinker still on
    self.assertEqual(dh.lane_change_state, LCS.preLaneChange)
    self.assertTrue(dh.nudge_prompt)
    self.assertEqual(run(dh, 20, cs(left=True)), LCS.preLaneChange)  # no second change without a nudge
    self.assertEqual(run(dh, 1, cs(left=True, pressed=True, torque=1.0)), LCS.laneChangeStarting)

  def test_below_speed_nothing(self):
    dh = make(LaneChangeNeedTorque="0")
    run(dh, 1, cs(v=5.0))
    self.assertEqual(run(dh, 10, cs(v=5.0, left=True)), LCS.off)


class TestOff(unittest.TestCase):
  def test_blinker_does_nothing(self):
    dh = make(LaneChangeNeedTorque="-1")
    run(dh, 1, cs())
    self.assertEqual(run(dh, 20, cs(left=True, pressed=True, torque=1.0)), LCS.off)
    self.assertFalse(dh.nudge_prompt)

  def test_switch_to_off_cancels_waiting(self):
    p = FakeParams(LaneChangeNeedTorque="1")
    dh = DesireHelper(p)
    run(dh, 1, cs())
    run(dh, 2, cs(left=True))
    self.assertEqual(dh.lane_change_state, LCS.preLaneChange)
    p.kv["LaneChangeNeedTorque"] = "-1"
    run(dh, LANE_CHANGE_PARAMS_EVERY, cs(left=True))
    self.assertEqual(dh.lane_change_state, LCS.off)


class TestSpeedCamHaptic(unittest.TestCase):
  def test_pattern(self):
    self.assertEqual(SPEED_CAMERA_HAPTIC_FRAMES, int(round(2.5 / DT_CTRL)))
    on = [speed_camera_haptic(SPEED_CAMERA_HAPTIC_FRAMES - i) for i in range(SPEED_CAMERA_HAPTIC_FRAMES)]
    secs = sum(on) * DT_CTRL
    self.assertAlmostEqual(secs, 2.0, places=2)                 # 1 s + 1 s
    self.assertTrue(on[0] and on[int(0.9 / DT_CTRL)])           # 0 - 1 s on
    self.assertFalse(on[int(1.2 / DT_CTRL)])                    # 0.5 s pause
    self.assertTrue(on[int(1.6 / DT_CTRL)] and on[int(2.4 / DT_CTRL)])
    self.assertFalse(speed_camera_haptic(0))
    self.assertFalse(speed_camera_haptic(SPEED_CAMERA_HAPTIC_FRAMES + 1))


if __name__ == "__main__":
  unittest.main()
