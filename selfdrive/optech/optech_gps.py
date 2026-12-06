#!/usr/bin/env python3
"""OPTECH GPS 자동 선택 for optech-spst (2026-12-06, user: "hkg 방식 + 메뉴 유지"; optech-hkg 6bad99cdb
selfdrive/optech_gps.py with the spst 'GPS 종류' menu kept).

EON / C2 have two GPS receivers: the phone's own (system/sensord/gpsd.cc, Android HAL) and the panda's uBlox (grey /
black panda, the C2's uno: boardd pigeon_thread -> ubloxd). Which one works differs per device: the user's C2 gets
nothing from its uno uBlox (and the 12-05 K5 testers' devices .140 / .112 never had a fix on the panda path), while the
Bolt EUV tester's device saw 0-2 satellites with the phone GPS for 19 minutes but 11-17 with its panda uBlox. Both
publish the same gpsLocationExternal (flags bit 0 = fix), so this program only watches that.

고급 > 'GPS 종류' (OptechGpsSource, read once at start like before: the menu says to restart):
  1 판다 GPS / 2 폰 내장 GPS: that one, always (nothing learned, nothing switched)
  0 자동 (default):
  - start with the GPS that last had a fix (OptechGpsLearned, kept across boots); none yet: the panda one when the panda
    has a uBlox (the spst rule before: Bolt EUV gets its fix at once), else the phone one
  - on the road (deviceState.started; both GPS engines run only then) without any fix for SWITCH_S (LEARNED_SWITCH_S for
    the learned one: a garage start), try the other one, at most MAX_SWITCHES times a boot
  - a GPS that had a fix this boot is never left (a tunnel or a garage is no reason to switch)
  - the panda one only when the panda has a uBlox (OptechGpsPandaHw, boardd) and it answered (boardd sets
    OptechGpsPandaDead when its init gets no answer, ~17 s, and switches OptechGpsActive back to the phone itself)
It writes OptechGpsActive ("panda" / "phone"): the manager runs ubloxd or gpsd from it (process_config.py ublox /
phone_gps), boardd powers the uBlox from it. Nothing here touches driving: controlsd never counts ubloxd / gpsd / this
program as a stopped process (IGNORE_PROCESSES), and every error here only ends in the phone GPS. Each choice and switch
goes to diag.txt.
"""
import time

SWITCH_S = 120.            # on the road without a single fix: try the other GPS
LEARNED_SWITCH_S = 300.    # the same for the GPS that had a fix on an earlier drive (a garage start takes longer)
MAX_SWITCHES = 6           # a boot; neither one ever gets a fix (no antenna at all): settle on the phone GPS
FIX_HOLD_S = 2.            # gpsLocationExternal older than this = no fix
START_WAIT_S = 15.         # wait this long for boardd to say whether the panda has a uBlox before the first choice
NAMES = {"panda": "판다 GPS", "phone": "폰 내장 GPS"}
FORCED = {"1": "panda", "2": "phone"}  # 'GPS 종류' 판다 GPS / 폰 내장 GPS


class GpsSelector:
  """The 자동 decision only (no messaging / params), so tests can drive it."""

  def __init__(self, learned):
    self.learned = learned if learned in ("panda", "phone") else ""
    self.active = "phone"
    self.had_fix = {"panda": False, "phone": False}
    self.no_fix_s = 0.
    self.switches = 0
    self.started = False  # the first choice is made once the panda is known (or after START_WAIT_S)

  @staticmethod
  def other(src):
    return "phone" if src == "panda" else "panda"

  def step(self, dt, onroad, fix, panda_ok):
    """dt: seconds since the last step, onroad: GPS engines on, fix: the running GPS has a fix now,
    panda_ok: the panda has a uBlox that has not failed this boot. Returns a list of (new_active, reason) changes."""
    out = []
    if not self.started:
      self.started = True
      if self.learned:
        want = "panda" if self.learned == "panda" and panda_ok else "phone"
        reason = "지난번에 위치를 잡은 GPS로 시작" if want == self.learned else "지난번 GPS(판다)를 쓸 수 없음 - 폰으로 시작"
      else:
        want = "panda" if panda_ok else "phone"
        reason = "처음 - 판다에 GPS가 있어 판다 GPS로 시작" if panda_ok else "처음 - 판다에 GPS가 없어 폰 내장 GPS로 시작"
      self.active = want
      self.no_fix_s = 0.
      out.append((want, reason))
      return out
    if self.active == "panda" and not panda_ok:
      self.active = "phone"
      self.no_fix_s = 0.
      out.append(("phone", "판다 GPS를 쓸 수 없음"))
      return out
    if fix:
      if not self.had_fix[self.active]:
        self.had_fix[self.active] = True
        if self.learned != self.active:
          self.learned = self.active
          out.append((self.active, "위치 잡힘 - 다음부터 이 GPS로 시작"))
      self.no_fix_s = 0.
      return out
    if not onroad or self.had_fix[self.active]:
      return out
    self.no_fix_s += dt
    limit = LEARNED_SWITCH_S if self.active == self.learned else SWITCH_S
    other = self.other(self.active)
    if self.no_fix_s >= limit and (other == "phone" or panda_ok):
      if self.switches >= MAX_SWITCHES:
        if self.active != "phone":
          self.active = "phone"
          out.append(("phone", f"둘 다 위치를 못 잡음 ({self.switches}번 바꿈) - 폰 내장 GPS로 둠"))
        self.no_fix_s = 0.
        return out
      self.switches += 1
      self.active = other
      self.no_fix_s = 0.
      out.append((other, f"주행 중 {int(limit)}초 동안 위치 못 잡음 - 바꿔 봄 ({self.switches}번째)"))
    return out


def main():
  import cereal.messaging as messaging
  from openpilot.common.params import Params
  from openpilot.selfdrive.optech.drivelog import diag_write

  params = Params()

  def get(key):
    try:
      return params.get(key, encoding="utf8") or ""
    except Exception:  # noqa: BLE001
      return ""

  forced = FORCED.get(get("OptechGpsSource"))
  sel = GpsSelector(get("OptechGpsLearned"))
  saved_learned = sel.learned
  sm = messaging.SubMaster(["deviceState", "gpsLocationExternal"])
  t_start = time.monotonic()
  last_step = time.monotonic()
  last_fix_t = -100.
  written = None
  errors = 0
  while True:
    try:
      sm.update(1000)
      now = time.monotonic()
      if forced is not None:  # 'GPS 종류' 판다 GPS / 폰 내장 GPS: just that one
        if written != forced:
          params.put("OptechGpsActive", forced)
          written = forced
          diag_write(f"GPS: {NAMES[forced]} (GPS 종류 메뉴에서 고름)")
        continue
      if sm.updated["gpsLocationExternal"] and sm["gpsLocationExternal"].flags & 1:
        last_fix_t = now
      if now - last_step < 1.:  # the decision once a second (gpsLocationExternal comes up to 10 times a second)
        continue
      dt, last_step = now - last_step, now
      hw = get("OptechGpsPandaHw")  # boardd: "1" the panda has a uBlox, "0" not; "" no panda seen yet
      if not sel.started and hw == "" and now - t_start < START_WAIT_S:
        continue
      panda_ok = hw == "1" and get("OptechGpsPandaDead") != "1"
      # boardd switches to the phone itself when the uBlox does not answer
      if sel.active == "panda" and get("OptechGpsActive") == "phone":
        panda_ok = False
      before = sel.active
      for new, reason in sel.step(dt, sm["deviceState"].started, now - last_fix_t < FIX_HOLD_S, panda_ok):
        diag_write(f"GPS 자동: {NAMES[new]} - {reason}")
      if sel.active != before:
        last_fix_t = -100.  # the other receiver starts without a fix
      if sel.learned != saved_learned:
        params.put("OptechGpsLearned", sel.learned)
        saved_learned = sel.learned
      if written != sel.active:
        params.put("OptechGpsActive", sel.active)
        written = sel.active
    except Exception as e:  # noqa: BLE001  (never stops: the manager would not start it again)
      errors += 1
      if errors <= 5:
        try:
          diag_write(f"GPS 자동: 오류 {type(e).__name__}: {e}")
        except Exception:  # noqa: BLE001
          pass
      time.sleep(5)


if __name__ == "__main__":
  main()
