#!/usr/bin/env python3
# a simple steering only driver monitor module for C2

import gc

import cereal.messaging as messaging
from common.realtime import set_realtime_priority
from selfdrive.controls.lib.events import Events
from selfdrive.dragonpilot.driver_monitor import DriverStatus
from cereal import car

from common.realtime import DT_DMON
MAX_TERMINAL_ALERTS = 3  # not allowed to engage after 3 terminal alerts
MAX_TERMINAL_DURATION = int(30 / DT_DMON)  # not allowed to engage after 30s of terminal alerts
from common.realtime import Ratekeeper

# optech (2026-12-08, Soul EV tester): while a warning shows, a light left-right turn of the wheel also counts as the
# driver being there. steeringPressed needs > STEER_THRESHOLD (150, CAN FD 250) for 5 frames, so a gentle wiggle
# (-72 then +57 1.4 s later, +79 at most) did not clear the orange warning. A plain lower threshold can't be used: with
# the hands just resting on the wheel the 10 Hz torque often reaches 60-130, so the 5 min count would hardly ever run
# out. Only samples taken while the warning shows count, so the 5 min count is unchanged; a warning showing at a
# random moment of the Soul EV 12-07 / 12-08 drives would have been cleared by this without any input 12-15 % of the time.
WIGGLE_RATIO = 1. / 3.  # x STEER_THRESHOLD: 150 -> 50, CAN FD 250 -> 83
WIGGLE_WINDOW = 25  # loops at 10 Hz = 2.5 s: both sides must be reached within it


def wiggle_threshold():
  try:
    from common.params import Params
    from selfdrive.car.hyundai.values import CarControllerParams
    CP = car.CarParams.from_bytes(Params().get("CarParams"))
    return WIGGLE_RATIO * CarControllerParams(CP).STEER_THRESHOLD
  except Exception:  # noqa: BLE001
    return WIGGLE_RATIO * 150


class WiggleCheck:
  """Left and right steering torque both past the threshold within WIGGLE_WINDOW loops."""
  def __init__(self):
    self.thr = None
    self.reset()

  def reset(self):
    self.frame = 0
    self.pos_frame = self.neg_frame = -WIGGLE_WINDOW
    self.pos_peak = self.neg_peak = 0.

  def update(self, torque):
    if self.thr is None:
      self.thr = wiggle_threshold()
    self.frame += 1
    if torque >= self.thr:
      self.pos_frame = self.frame
      self.pos_peak = max(self.pos_peak, torque)
    elif torque <= -self.thr:
      self.neg_frame = self.frame
      self.neg_peak = min(self.neg_peak, torque)
    return self.frame - self.pos_frame < WIGGLE_WINDOW and self.frame - self.neg_frame < WIGGLE_WINDOW


def check_wiggle(driver_status, wiggle, steering_torque, driver_engaged):
  """True when a light left-right wheel turn happens while the green / orange warning shows
  (red is cleared only by turning openpilot off, see driver_monitor.update_events)"""
  warning_on = 0. < driver_status.awareness <= driver_status.threshold_pre
  hit = warning_on and not driver_engaged and wiggle.update(steering_torque)
  if hit:
    color = "orange" if driver_status.awareness <= driver_status.threshold_prompt else "green"
    try:
      from selfdrive.carrot.tools.drivelog import diag_write
      diag_write(f"light DM: a left-right wheel turn ({wiggle.pos_peak:+.0f} / {wiggle.neg_peak:+.0f}, "
                 f"threshold {wiggle.thr:.0f}) cleared the {color} warning")
    except Exception:  # noqa: BLE001
      pass
  if hit or driver_engaged or not warning_on:
    wiggle.reset()
  return hit


def dpmonitoringd_thread(sm=None, pm=None):
  rk = Ratekeeper(10, print_delay_threshold=None)  # Keeps rate at 10 hz
  gc.disable()
  set_realtime_priority(2)

  if pm is None:
    pm = messaging.PubMaster(['driverMonitoringState'])

  if sm is None:
    sm = messaging.SubMaster(['carState', 'controlsState'])

  driver_status = DriverStatus()
  # optech 화면 '운전자 모니터링: 사용 안 함' (OptechDmMode 2, applied at reboot): send no driver warnings at all.
  # Still publish driverMonitoringState so controlsd keeps getting it
  from common.params import Params
  no_warnings = (Params().get("OptechDmMode", encoding="utf8") or "") == "2"

  sm['carState'].buttonEvents = []
  sm['carState'].standstill = True

  v_cruise_last = 0
  driver_engaged = False
  wiggle = WiggleCheck()

  while True:
    sm.update()

    # Get interaction
    if sm.updated['carState']:
      v_cruise = sm['carState'].cruiseState.speed
      driver_engaged = len(sm['carState'].buttonEvents) > 0 or \
                        v_cruise != v_cruise_last or \
                        sm['carState'].steeringPressed or \
                       sm['carState'].gasPressed or \
                       sm['carState'].brakePressed
      v_cruise_last = v_cruise
      if check_wiggle(driver_status, wiggle, sm['carState'].steeringTorque, driver_engaged):
        driver_engaged = True

    events = Events()

    if driver_status.terminal_alert_cnt >= MAX_TERMINAL_ALERTS or \
       driver_status.terminal_time >= MAX_TERMINAL_DURATION:
      events.add(car.CarEvent.EventName.tooDistracted)

    # Update events from driver state
    driver_status.update_events(events, driver_engaged, sm['controlsState'].enabled, sm['carState'].standstill)
    if no_warnings:
      events = Events()
      driver_status.awareness = 1.
      driver_status.terminal_alert_cnt = 0
      driver_status.terminal_time = 0
    # driver_status.update_events(events, driver_engaged, True, False)

    # build driverMonitoringState packet
    dat = messaging.new_message('driverMonitoringState')
    dat.driverMonitoringState = {
      "events": events.to_msg(),
      # "faceDetected": False,
      # "isDistracted": True,
      # "distractedType": sum(driver_status.distracted_types),
      "awarenessStatus": driver_status.awareness,
      # "posePitchOffset": driver_status.pose.pitch_offseter.filtered_stat.mean(),
      # "posePitchValidCount": driver_status.pose.pitch_offseter.filtered_stat.n,
      # "poseYawOffset": driver_status.pose.yaw_offseter.filtered_stat.mean(),
      # "poseYawValidCount": driver_status.pose.yaw_offseter.filtered_stat.n,
      # "stepChange": driver_status.step_change,
      # "awarenessActive": driver_status.awareness_active,
      # "awarenessPassive": driver_status.awareness_passive,
      # "isLowStd": driver_status.pose.low_std,
      # "hiStdCount": driver_status.hi_stds,
      "isActiveMode": driver_status.awareness <= driver_status.threshold_prompt,
      # "isRHD": driver_status.wheel_on_right,
    }
    pm.send('driverMonitoringState', dat)
    rk.keep_time()


def main(sm=None, pm=None):
  dpmonitoringd_thread(sm, pm)


if __name__ == '__main__':
  main()
