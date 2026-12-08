"""optech 2026-12-08 (Kia Soul EV SK3 tester, drive records 12-07 + 12-08): a few times a drive the ESC drops ACC_REQ
(the car stops taking openpilot's speed control) for 1-7 s. Two thirds come with the driver's brake (openpilot then
sends ACCMode 0 itself); for the rest the 10 Hz drive record shows no brake, gas or ACCEnable change, the panda kept
controls allowed and controlsd was never late. This watch keeps the last 0.5 s frame by frame (100 Hz) and, 0.2 s
after a drop, freezes it for the drive record (carcontroller drive_record_text -> carControl.debugTextCC ->
selfdrive/carrot/tools/drivelog.py): per frame the ESC's ACC_REQ, DriverBraking, SCCReqLim, DriverOverride and the
ACCMode of the SCC12 openpilot sent that frame ('-' when none), plus how late the frame came when controlsd was slow.
Record only: nothing here changes what is sent to the car."""
from collections import deque

BEFORE = 50    # frames kept before the drop (0.5 s)
AFTER = 20     # frames after the drop before the snapshot is frozen (0.2 s)
HOLD = 100     # frames the frozen snapshot stays in the drive record text (drivelog reads it 10 times a second)
LATE_MS = 25   # a frame that came this many ms after the previous one is marked '~ms' (normal: 10 ms)
SCC12 = 1057


def sent_scc12(can_sends):
  """(ACCMode, aReqValue m/s2) of the SCC12 sent on bus 0 this frame, or None (it goes out every second frame)."""
  for msg in can_sends:
    if msg[0] == SCC12 and msg[3] == 0:
      d = msg[2]
      mode = (d[1] >> 5) & 0x3                                    # ACCMode 13|2
      accel = (((d[5] << 3) | (d[4] >> 5)) & 0x7FF) * 0.01 - 10.23  # aReqValue 37|11
      return mode, accel
  return None


def csv(values):
  return ",".join(str(v) for v in values)


class EscAccWatch:
  """esc: CarState.esc_acc_diag = (ACC_REQ, DriverBraking, SCCReqLim, DriverOverride, DCEnable, ACC_EQUIP,
  CF_VSM_Avail, TQI_SCC %, ACCEL_REF_ACC x100, aBasis x100)."""

  def __init__(self):
    self.hist = deque(maxlen=BEFORE + 1 + AFTER)
    self.prev = None       # ESC values of the previous frame
    self.prev_t = None
    self.after = -1        # frames still to collect after a drop (-1: no drop pending)
    self.drop = None       # (ESC values the frame before, at the drop, accel openpilot last sent)
    self.count = 0         # drops while engaged since controlsd started
    self.snap = None       # (number, before, at, accel, frames) of the last drop while it is held
    self.hold = 0
    self.last_accel = 0.

  def update(self, esc, sent, enabled, now):
    if esc is None:
      return
    gap = 0 if self.prev_t is None else int(round((now - self.prev_t) * 1000))
    self.prev_t = now
    if sent is not None:
      self.last_accel = sent[1]
    tok = "%d%d%d%d%s" % (esc[0], esc[1], esc[2], esc[3], "-" if sent is None else sent[0])
    if gap >= LATE_MS:
      tok += "~%d" % gap
    self.hist.append(tok)

    if self.after < 0 and enabled and self.prev is not None and self.prev[0] == 1 and esc[0] == 0:
      self.after = AFTER
      self.drop = (self.prev, esc, self.last_accel)
    elif self.after > 0:
      self.after -= 1
    if self.after == 0:
      frames = list(self.hist)
      i = max(0, len(frames) - 1 - AFTER)
      frames[i] = "|" + frames[i]  # the drop frame
      self.count += 1
      self.snap = (self.count, self.drop[0], self.drop[1], self.drop[2], ".".join(frames))
      self.hold = HOLD
      self.after = -1
    elif self.hold > 0:
      self.hold -= 1
      if self.hold == 0:
        self.snap = None
    self.prev = esc

  def text(self):
    """' xn=<drops> xe=<ESC now>' every frame, and the last drop for HOLD frames after it was frozen."""
    if self.prev is None:
      return ""
    t = " xn=%d xe=%s" % (self.count, csv(self.prev))
    if self.snap is not None:
      n, before, at, accel, frames = self.snap
      t += " xs=%d xb=%s xd=%s xa=%d xh=%s" % (n, csv(before), csv(at), int(round(accel * 100)), frames)
    return t
