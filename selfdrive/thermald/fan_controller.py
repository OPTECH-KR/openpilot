#!/usr/bin/env python3

import os
import time
from smbus2 import SMBus
from abc import ABC, abstractmethod
from common.realtime import DT_TRML
from common.numpy_fast import interp
from selfdrive.swaglog import cloudlog
from selfdrive.controls.lib.pid import PIDController

class BaseFanController(ABC):
  @abstractmethod
  def update(self, max_cpu_temp: float, ignition: bool) -> int:
    pass

  # optech 2026-12-14: which fan the device has, for the drive logs (thermald -> OptechFanMode):
  # uno = C2 board, speed by temperature + rpm read back, eon = EON case fan board, 4 steps by temperature, no rpm,
  # none = no fan board (a bare phone, a case fan wired straight to power): no control, no rpm
  def mode(self) -> str:
    return "uno"


class EonFanController(BaseFanController):
  # Temp thresholds to control fan speed - high hysteresis
  TEMP_THRS_H = [50., 65., 80., 10000]
  # Temp thresholds to control fan speed - low hysteresis
  TEMP_THRS_L = [42.5, 57.5, 72.5, 10000]
  # Fan speed options
  FAN_SPEEDS = [0, 16384, 32768, 65535]

  # optech 2026-12-14: a bare phone (OnePlus 3T, LePro3 ...) with its own panda and its own fan has no EON fan
  # board, so both fan chips below fail on i2c (Errno 107). That error used to end thermald, again and again, and
  # the device never went onroad. Now the fan is reported as 0 and tried again once a minute.
  FAN_RETRY_S = 60.

  def __init__(self) -> None:
    super().__init__()
    cloudlog.info("Setting up EON fan handler")

    self.fan_speed = -1
    self.fan_missing = False
    self.fan_retry_t = 0.
    self.fan_fail_logged = False
    self.setup_eon_fan()

  def setup_eon_fan(self) -> None:
    os.system("echo 2 > /sys/module/dwc3_msm/parameters/otg_switch")

  def set_eon_fan(self, speed: int) -> None:
    if self.fan_speed != speed:
      # FIXME: this is such an ugly hack to get the right index
      val = speed // 16384

      try:
        bus = SMBus(7, force=True)
        try:
          try:
            i = [0x1, 0x3 | 0, 0x3 | 0x08, 0x3 | 0x10][val]
            bus.write_i2c_block_data(0x3d, 0, [i])
          except OSError:
            # tusb320
            if val == 0:
              bus.write_i2c_block_data(0x67, 0xa, [0])
            else:
              bus.write_i2c_block_data(0x67, 0xa, [0x20])
              bus.write_i2c_block_data(0x67, 0x8, [(val - 1) << 6])
        finally:
          bus.close()
      except OSError as e:
        self.fan_failed(e)
        return
      if self.fan_missing:
        cloudlog.warning("EON fan answers again")
      self.fan_missing = False
      self.fan_speed = speed

  def mode(self) -> str:
    return "none" if self.fan_missing else "eon"

  def fan_failed(self, e: OSError) -> None:
    self.fan_missing = True
    self.fan_retry_t = time.monotonic() + self.FAN_RETRY_S
    if not self.fan_fail_logged:
      self.fan_fail_logged = True
      cloudlog.warning(f"EON fan not found, running without fan control: {e}")
      try:
        from selfdrive.carrot.tools.drivelog import diag_write
        diag_write(f"팬 장치 없음 (EON 팬 보드 응답 없음: {e}), 팬 제어 없이 계속, 1분마다 다시 찾음")
      except Exception:  # noqa: BLE001  (the note must never stop thermald)
        pass

  def update(self, max_cpu_temp: float, ignition: bool) -> int:
    if self.fan_missing and time.monotonic() < self.fan_retry_t:
      return 0

    new_speed_h = next(speed for speed, temp_h in zip(self.FAN_SPEEDS, self.TEMP_THRS_H) if temp_h > max_cpu_temp)
    new_speed_l = next(speed for speed, temp_l in zip(self.FAN_SPEEDS, self.TEMP_THRS_L) if temp_l > max_cpu_temp)

    if new_speed_h > self.fan_speed:
      self.set_eon_fan(new_speed_h)
    elif new_speed_l < self.fan_speed:
      self.set_eon_fan(new_speed_l)

    return 0 if self.fan_missing else self.fan_speed


class UnoFanController(BaseFanController):
  def __init__(self) -> None:
    super().__init__()
    cloudlog.info("Setting up UNO fan handler")

  def update(self, max_cpu_temp: float, ignition: bool) -> int:
    new_speed = int(interp(max_cpu_temp, [40.0, 80.0], [0, 80]))

    if not ignition:
      new_speed = min(30, new_speed)

    return new_speed


class TiciFanController(BaseFanController):
  def __init__(self) -> None:
    super().__init__()
    cloudlog.info("Setting up TICI fan handler")

    self.last_ignition = False
    self.controller = PIDController(k_p=0, k_i=2e-3, k_f=1, neg_limit=-80, pos_limit=0, rate=(1 / DT_TRML))

  def mode(self) -> str:
    return "tici"

  def update(self, max_cpu_temp: float, ignition: bool) -> int:
    self.controller.neg_limit = -(80 if ignition else 30)
    self.controller.pos_limit = -(30 if ignition else 0)

    if ignition != self.last_ignition:
      self.controller.reset()

    error = 75 - max_cpu_temp
    fan_pwr_out = -int(self.controller.update(
                      error=error,
                      feedforward=interp(max_cpu_temp, [60.0, 100.0], [0, -80])
                    ))

    self.last_ignition = ignition
    return fan_pwr_out

