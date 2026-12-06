#!/usr/bin/env python3
"""optech 2026-12-06 고급 > 'GPS 종류': exactly one GPS program runs on EON / C2, the one boardd picked.

boardd (selfdrive/boardd/boardd.cc) reads OptechGpsSource (0 자동 / 1 판다 / 2 폰) once at start and writes
OptechGpsActive = "panda" (panda uBlox -> ubloxd) or "phone" (phone built-in GPS -> gpsd). Both programs publish
gpsLocationExternal / ubloxGnss, so they must never run together. Bolt EUV tester 12-06: the phone GPS saw 0-2
satellites where its panda uBlox had 11-17 on 12-01.

process_config.py is loaded with small stand-ins for Params / hardware / the process classes, so this runs on the PC
(no params build) and on the device alike.
"""
import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROCESS_CONFIG = os.path.join(HERE, "..", "process_config.py")


class FakeParams:
  store = {}

  def get(self, key, encoding=None):
    v = self.store.get(key)
    if v is None:
      return None
    return v if encoding else v.encode()

  def get_bool(self, key):
    return self.store.get(key) == "1"

  def put_bool(self, key, val):
    self.store[key] = "1" if val else "0"


class FakeProc:
  def __init__(self, name, *args, enabled=True, onroad=True, offroad=False, callback=None, **kwargs):
    self.name, self.enabled, self.onroad, self.offroad, self.callback = name, enabled, onroad, offroad, callback


def load_process_config(eon):
  """process_config.py with stand-ins; eon = what system.hardware.EON says."""
  stubs = {
    "openpilot": types.ModuleType("openpilot"),
    "openpilot.common": types.ModuleType("openpilot.common"),
    "openpilot.common.params": types.ModuleType("openpilot.common.params"),
    "openpilot.system": types.ModuleType("openpilot.system"),
    "openpilot.system.hardware": types.ModuleType("openpilot.system.hardware"),
    "openpilot.selfdrive": types.ModuleType("openpilot.selfdrive"),
    "openpilot.selfdrive.manager": types.ModuleType("openpilot.selfdrive.manager"),
    "openpilot.selfdrive.manager.process": types.ModuleType("openpilot.selfdrive.manager.process"),
    "cereal": types.ModuleType("cereal"),
  }
  stubs["openpilot.common.params"].Params = FakeParams
  stubs["openpilot.system.hardware"].PC = False
  stubs["openpilot.system.hardware"].TICI = False
  stubs["openpilot.system.hardware"].EON = eon
  for n in ("PythonProcess", "NativeProcess", "DaemonProcess"):
    setattr(stubs["openpilot.selfdrive.manager.process"], n, FakeProc)
  stubs["cereal"].car = types.SimpleNamespace(CarParams=object)
  saved = {k: sys.modules.get(k) for k in stubs}
  sys.modules.update(stubs)
  try:
    spec = importlib.util.spec_from_file_location("optech_process_config_under_test", PROCESS_CONFIG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
  finally:
    for k, v in saved.items():
      if v is None:
        sys.modules.pop(k, None)
      else:
        sys.modules[k] = v
  return mod


def running(mod, started, params):
  """Which of ubloxd / gpsd the manager would run (same rule as process.py ensure_running)."""
  cp = types.SimpleNamespace(notCar=False)
  out = set()
  for p in mod.procs:
    if p.name not in ("ubloxd", "gpsd"):
      continue
    run = (p.offroad and not started) or (p.onroad and started)
    if p.callback is not None:
      run = run or p.callback(started, params, cp)
    if run and p.enabled:
      out.add(p.name)
  return out


class TestGpsSource(unittest.TestCase):
  def setUp(self):
    FakeParams.store = {}
    self.params = FakeParams()

  def test_eon_panda_runs_ubloxd_only_onroad(self):
    mod = load_process_config(eon=True)
    FakeParams.store["OptechGpsActive"] = "panda"
    self.assertEqual(running(mod, True, self.params), {"ubloxd"})
    self.assertEqual(running(mod, False, self.params), set())  # the uBlox is off with the car off (as before 12-05)
    FakeParams.store["GpsCheck"] = "1"
    self.assertEqual(running(mod, False, self.params), {"ubloxd"})  # GPS 확인 with the car off

  def test_eon_phone_runs_gpsd_only(self):
    mod = load_process_config(eon=True)
    FakeParams.store["OptechGpsActive"] = "phone"
    self.assertEqual(running(mod, True, self.params), {"gpsd"})
    # gpsd stays up with the car off (it starts the engine itself only onroad / GpsCheck), as on 12-05
    self.assertEqual(running(mod, False, self.params), {"gpsd"})
    FakeParams.store["GpsCheck"] = "1"
    self.assertEqual(running(mod, False, self.params), {"gpsd"})

  def test_eon_not_decided_yet_runs_neither(self):
    mod = load_process_config(eon=True)
    for started in (False, True):
      self.assertEqual(running(mod, started, self.params), set())
    FakeParams.store["OptechGpsActive"] = ""
    self.assertEqual(running(mod, True, self.params), set())

  def test_never_both(self):
    mod = load_process_config(eon=True)
    for active in ("panda", "phone", "", "junk"):
      for started in (False, True):
        for check in ("0", "1"):
          FakeParams.store = {"OptechGpsActive": active, "GpsCheck": check}
          self.assertLessEqual(len(running(mod, started, self.params)), 1, (active, started, check))

  def test_ublox_available_still_set_for_locationd(self):
    # locationd reads gpsLocationExternal only with UbloxAvailable: it must stay set for the phone GPS too
    mod = load_process_config(eon=True)
    FakeParams.store["OptechGpsActive"] = "phone"
    running(mod, True, self.params)
    self.assertTrue(self.params.get_bool("UbloxAvailable"))

  def test_unreadable_key_runs_neither(self):
    mod = load_process_config(eon=True)

    class OldParams(FakeParams):
      def get(self, key, encoding=None):
        if key == "OptechGpsActive":
          raise KeyError(key)  # params built before the key existed (UnknownKeyName)
        return super().get(key, encoding)
    self.assertEqual(running(mod, True, OldParams()), set())

  def test_not_eon_no_phone_gps(self):
    mod = load_process_config(eon=False)
    FakeParams.store["OptechGpsActive"] = "phone"
    self.assertNotIn("gpsd", running(mod, True, self.params))


if __name__ == "__main__":
  unittest.main()
