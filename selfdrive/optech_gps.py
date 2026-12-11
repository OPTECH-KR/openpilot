#!/usr/bin/env python3
"""OPTECH GPS 자동 선택 (2026-12-06, user: GPS는 주행에 영향을 주면 안 되고, 알아서 자동으로 바뀌어야 함).

EON / C2 have two GPS receivers: the phone's own (selfdrive/sensord/gpsd.cc, Android HAL) and the panda's uBlox (grey /
black panda, the C2's uno: boardd pigeon_thread -> ubloxd). Which one works differs per device: the user's C2 gets
nothing from its uno uBlox (11-18 hkg pinned the phone GPS), a Bolt EUV tester's device (optech-spst) saw 0-2 satellites
with the phone GPS for 19 minutes but 11-17 with its panda uBlox. Both publish the same gpsLocationExternal (flags bit 0
= fix), so this program only watches that and picks:

  - start with the GPS that last had a fix (OptechGpsLearned, kept across boots); none yet: the phone GPS (as 11-18 on)
  - on the road (deviceState.started; both GPS engines run only then) without any fix for SWITCH_S (LEARNED_SWITCH_S for
    the learned one: a garage start), try the other one, at most MAX_SWITCHES times a boot
  - a GPS that had a fix this boot is never left (a tunnel or a garage is no reason to switch)
  - the panda one only when the panda has a uBlox (LastPeripheralPandaType) and it answered (boardd sets
    OptechGpsPandaDead when its init gets no answer, ~17 s, and switches OptechGpsActive back to the phone itself)

It writes OptechGpsActive ("panda" / "phone"): the manager runs ubloxd or gpsd from it (process_config.gps_not_run),
boardd powers the uBlox from it. Nothing here touches driving: controlsd never counts ubloxd / gpsd / this program as a
stopped process, and every error here only ends in the phone GPS. Each switch goes to diag.txt.
"""
import time

GPS_HW_PANDAS = (2, 3, 5)  # log.PandaState.PandaType greyPanda, blackPanda, uno
SWITCH_S = 120.            # on the road without a single fix: try the other GPS
LEARNED_SWITCH_S = 300.    # the same for the GPS that had a fix on an earlier drive (a garage start takes longer)
MAX_SWITCHES = 6           # a boot; neither one ever gets a fix (no antenna at all): settle on the phone GPS
FIX_HOLD_S = 2.            # gpsLocationExternal older than this = no fix
NAMES = {"panda": "판다 GPS", "phone": "폰 내장 GPS"}


class GpsSelector:
  """The decision only (no messaging / params), so tests can drive it."""
  def __init__(self, learned):
    self.learned = learned if learned in ("panda", "phone") else ""
    self.active = "phone"
    self.had_fix = {"panda": False, "phone": False}
    self.no_fix_s = 0.
    self.switches = 0
    self.started = False  # the first choice is made once the panda type is known (or after START_WAIT_S)

  def other(self, src):
    return "phone" if src == "panda" else "panda"

  def step(self, dt, onroad, fix, panda_ok):
    """dt: seconds since the last step, onroad: GPS engines on, fix: the running GPS has a fix now,
    panda_ok: the panda has a uBlox that has not failed this boot. Returns a list of (new_active, reason) changes."""
    out = []
    if not self.started:
      self.started = True
      want = "panda" if self.learned == "panda" and panda_ok else "phone"
      if want != self.active:
        self.active = want
        out.append((want, "지난번에 위치를 잡은 GPS로 시작"))
      self.no_fix_s = 0.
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


START_WAIT_S = 15.  # wait this long for boardd to report the panda type before the first choice


def main():
  import cereal.messaging as messaging
  from common.params import Params
  from selfdrive.carrot.tools.drivelog import diag_write

  params = Params()

  def get(key):
    try:
      return params.get(key, encoding="utf8") or ""
    except Exception:  # noqa: BLE001
      return ""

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
      if sm.updated["gpsLocationExternal"] and sm["gpsLocationExternal"].flags & 1:
        last_fix_t = now
      if now - last_step < 1.:  # the decision once a second (gpsLocationExternal comes up to 10 times a second)
        continue
      dt, last_step = now - last_step, now
      try:
        ptype = int(get("LastPeripheralPandaType") or -1)
      except ValueError:
        ptype = -1
      if not sel.started and ptype < 0 and now - t_start < START_WAIT_S:
        continue
      panda_ok = ptype in GPS_HW_PANDAS and get("OptechGpsPandaDead") != "1"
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
        diag_write(f"GPS 자동: 오류 {type(e).__name__}: {e}")
      time.sleep(5)


if __name__ == "__main__":
  main()
