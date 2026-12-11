#!/usr/bin/env python3
"""optech 2026-12-06 GPS: exactly one GPS program runs on EON / C2, the one selfdrive/optech/optech_gps.py picked.

optech_gps.py reads 고급 > 'GPS 종류' (OptechGpsSource 0 자동 / 1 판다 / 2 폰) at start and writes OptechGpsActive =
"panda" (panda uBlox -> ubloxd) or "phone" (phone built-in GPS -> gpsd); 자동 switches after 2 minutes on the road
without a fix and remembers the one that got a fix (OptechGpsLearned; user 12-06 "hkg 방식 + 메뉴 유지"). Both programs
publish gpsLocationExternal / ubloxGnss, so they must never run together. Bolt EUV tester 12-06: the phone GPS saw 0-2
satellites where its panda uBlox had 11-17 on 12-01; the user's C2 gets nothing from its uno uBlox.

process_config.py / optech_gps.py are loaded with small stand-ins for Params / hardware / the process classes, so this
runs on the PC (no params build) and on the device alike.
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

  def test_selector_runs_always_on_eon_only(self):
    p = {x.name: x for x in load_process_config(eon=True).procs}["optech_gps"]
    self.assertTrue(p.enabled and p.onroad and p.offroad, "optech_gps runs with the car on and off")
    p = {x.name: x for x in load_process_config(eon=False).procs}["optech_gps"]
    self.assertFalse(p.enabled)

  def test_controlsd_never_counts_gps_programs(self):
    # controlsd itself needs the device; its rule is a plain set in the source
    with open(os.path.join(HERE, "..", "..", "controls", "controlsd.py"), encoding="utf8") as f:
      src = f.read()
    self.assertIn('IGNORE_PROCESSES |= {"ubloxd", "gpsd", "optech_gps"}', src)


OPTECH_GPS = os.path.join(HERE, "..", "..", "optech", "optech_gps.py")


def load_optech_gps():
  spec = importlib.util.spec_from_file_location("optech_gps_under_test", OPTECH_GPS)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)  # plain Python at import (messaging / params only inside main)
  return mod


class TestGpsAuto(unittest.TestCase):
  """GpsSelector (자동) in each situation, 1 s steps like main()."""

  def setUp(self):
    self.g = load_optech_gps()

  def run_s(self, sel, seconds, onroad=True, fix=False, panda_ok=True):
    out = []
    for t in range(int(seconds)):
      f = fix(t, sel.active) if callable(fix) else fix
      out += sel.step(1., onroad, f, panda_ok)
    return out

  def test_first_time_panda_with_ublox_starts_panda(self):
    # Bolt EUV: panda uBlox works, phone weak -> fix at once, learned
    s = self.g.GpsSelector("")
    ch = self.run_s(s, 1)
    self.assertEqual((s.active, len(ch)), ("panda", 1))
    self.run_s(s, 600, fix=lambda t, a: a == "panda" and t >= 30)
    self.assertEqual((s.active, s.learned, s.switches), ("panda", "panda", 0))

  def test_first_time_panda_without_fix_goes_phone_and_learns(self):
    # the user's C2 / the 12-05 K5 testers: uBlox answers but never fixes, the phone does
    s = self.g.GpsSelector("")
    self.run_s(s, 1)
    self.run_s(s, 119, fix=lambda t, a: a == "phone")
    self.assertEqual(s.active, "panda", "119 s without a fix: not switched yet")
    self.run_s(s, 1, fix=lambda t, a: a == "phone")
    self.assertEqual(s.active, "phone", "120 s without a fix: switched to the phone")
    self.run_s(s, 600, fix=lambda t, a: a == "phone")
    self.assertEqual((s.active, s.learned, s.switches), ("phone", "phone", 1))
    s2 = self.g.GpsSelector(s.learned)  # next boot
    self.run_s(s2, 1)
    self.assertEqual(s2.active, "phone", "next boot starts with the learned phone GPS")

  def test_first_time_no_ublox_phone(self):
    s = self.g.GpsSelector("")
    self.run_s(s, 3000, panda_ok=False)
    self.assertEqual((s.active, s.switches), ("phone", 0))

  def test_learned_panda_but_panda_has_none_now(self):
    s = self.g.GpsSelector("panda")
    self.run_s(s, 1, panda_ok=False)
    self.assertEqual(s.active, "phone")

  def test_panda_dead_back_to_phone_never_again(self):
    s = self.g.GpsSelector("panda")
    self.run_s(s, 1)
    self.assertEqual(s.active, "panda")
    ch = self.run_s(s, 1, panda_ok=False)
    self.assertEqual((s.active, len(ch)), ("phone", 1))
    self.run_s(s, 2000, panda_ok=False)
    self.assertEqual(s.active, "phone")

  def test_had_fix_never_left(self):
    s = self.g.GpsSelector("")
    self.run_s(s, 1)
    self.run_s(s, 10, fix=True)
    self.run_s(s, 3000)  # tunnel / garage
    self.assertEqual((s.active, s.switches), ("panda", 0))

  def test_learned_waits_300_s(self):
    s = self.g.GpsSelector("phone")
    self.run_s(s, 1)
    self.run_s(s, 299)
    self.assertEqual(s.active, "phone", "learned phone, 299 s without a fix (garage): not switched")
    self.run_s(s, 1)
    self.assertEqual(s.active, "panda", "300 s: tries the panda GPS")
    self.run_s(s, 120)
    self.assertEqual(s.active, "phone", "panda not learned: back after 120 s")

  def test_parked_never_switches(self):
    s = self.g.GpsSelector("")
    self.run_s(s, 1)
    self.run_s(s, 5000, onroad=False)
    self.assertEqual((s.active, s.switches), ("panda", 0))

  def test_neither_fixes_settles_on_phone(self):
    s = self.g.GpsSelector("")
    self.run_s(s, 1)
    self.run_s(s, 120 * (self.g.MAX_SWITCHES + 3))
    self.assertEqual((s.switches, s.active), (self.g.MAX_SWITCHES, "phone"))
    self.run_s(s, 3000)
    self.assertEqual((s.switches, s.active), (self.g.MAX_SWITCHES, "phone"))

  def test_every_change_has_a_reason(self):
    s = self.g.GpsSelector("")
    ch = self.run_s(s, 400)
    self.assertTrue(ch and all(new in ("panda", "phone") and reason for new, reason in ch))


if __name__ == "__main__":
  unittest.main()
