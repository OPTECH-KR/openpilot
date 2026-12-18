#!/usr/bin/env python3
# a simple steering only driver monitor module for C2 (dragonpilot, as optech-hkg's 토글 > 운전자 모니터링 '경도 사용')
# No driver camera: any steering, pedal or cruise button use counts as attention; 5 min without any -> warnings.

import gc

import cereal.messaging as messaging
from cereal import car
from openpilot.common.realtime import set_realtime_priority, Ratekeeper, DT_DMON
from openpilot.selfdrive.controls.lib.events import Events
from openpilot.selfdrive.dragonpilot.driver_monitor import DriverStatus

MAX_TERMINAL_ALERTS = 3  # not allowed to engage after 3 terminal alerts
MAX_TERMINAL_DURATION = int(30 / DT_DMON)  # not allowed to engage after 30s of terminal alerts

# optech (optech-hkg 443f76784, 2026-12-08 Soul EV tester; spst 2026-12-13): while a warning shows, a light left-right
# turn of the wheel also counts as the driver being there. steeringPressed needs > STEER_THRESHOLD (Hyundai 150, CAN FD
# 250) for 5 frames, so a gentle wiggle (-72 then +57 1.4 s later) did not clear the orange warning. A plain lower
# threshold can't be used: hands just resting on the wheel often give 60-130, so the 5 min count would hardly ever run
# out. Only samples taken while the warning shows count, so the 5 min count is unchanged. Hyundai / Kia / Genesis only
# (hkg measured its torque); other brands keep steeringPressed alone until a drive log shows their resting torque.
WIGGLE_RATIO = 1. / 3.  # x STEER_THRESHOLD: 150 -> 50, CAN FD 250 -> 83
WIGGLE_WINDOW = 25  # loops at 10 Hz = 2.5 s: both sides must be reached within it


def wiggle_threshold(CP):
  """The wiggle threshold for this car, or None (not a Hyundai / Kia / Genesis: no wiggle check)"""
  try:
    if CP is None or CP.carName != "hyundai":
      return None
    from openpilot.selfdrive.car.hyundai.values import CarControllerParams
    return WIGGLE_RATIO * CarControllerParams(CP).STEER_THRESHOLD
  except Exception:  # noqa: BLE001
    return None


class WiggleCheck:
  """Left and right steering torque both past the threshold within WIGGLE_WINDOW loops."""
  def __init__(self, thr):
    self.thr = thr
    self.reset()

  def reset(self):
    self.frame = 0
    self.pos_frame = self.neg_frame = -WIGGLE_WINDOW
    self.pos_peak = self.neg_peak = 0.

  def update(self, torque):
    if self.thr is None:
      return False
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
    color = "주황" if driver_status.awareness <= driver_status.threshold_prompt else "초록"
    try:
      from openpilot.selfdrive.optech.drivelog import diag_write
      diag_write(f"경도 DM: 핸들을 좌우로 살짝 돌려 ({wiggle.pos_peak:+.0f} / {wiggle.neg_peak:+.0f}, "
                 f"기준 {wiggle.thr:.0f}) {color} 경고가 꺼짐")
    except Exception:  # noqa: BLE001
      pass
  if hit or driver_engaged or not warning_on:
    wiggle.reset()
  return hit


def read_car_params():
  try:
    from openpilot.common.params import Params
    cp_bytes = Params().get("CarParams")
    return car.CarParams.from_bytes(cp_bytes) if cp_bytes else None
  except Exception:  # noqa: BLE001
    return None


def dpmonitoringd_thread(sm=None, pm=None):
  rk = Ratekeeper(1. / DT_DMON, print_delay_threshold=None)
  gc.disable()
  set_realtime_priority(2)

  if pm is None:
    pm = messaging.PubMaster(['driverMonitoringState'])

  if sm is None:
    sm = messaging.SubMaster(['carState', 'controlsState'])

  driver_status = DriverStatus()

  v_cruise_last = 0
  driver_engaged = False
  wiggle = None  # WiggleCheck, made once CarParams is there (controlsd writes it at start)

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
      if wiggle is None and sm['controlsState'].enabled:
        wiggle = WiggleCheck(wiggle_threshold(read_car_params()))
      if wiggle is not None and check_wiggle(driver_status, wiggle, sm['carState'].steeringTorque, driver_engaged):
        driver_engaged = True

    events = Events()

    if driver_status.terminal_alert_cnt >= MAX_TERMINAL_ALERTS or \
       driver_status.terminal_time >= MAX_TERMINAL_DURATION:
      events.add(car.CarEvent.EventName.tooDistracted)

    # Update events from driver state
    driver_status.update_events(events, driver_engaged, sm['controlsState'].enabled, sm['carState'].standstill)

    dat = messaging.new_message('driverMonitoringState')
    dat.driverMonitoringState = {
      "events": events.to_msg(),
      "awarenessStatus": driver_status.awareness,
      "isActiveMode": driver_status.awareness <= driver_status.threshold_prompt,
    }
    pm.send('driverMonitoringState', dat)
    rk.keep_time()


def main(sm=None, pm=None):
  dpmonitoringd_thread(sm, pm)


if __name__ == '__main__':
  main()
