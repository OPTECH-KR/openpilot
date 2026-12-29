"""The car's own navigation signals as they come in, for the drive log (drivelog.py), optech 2026-12-29.

K7 HEV tester 2026-12-28: '순정 내비 사용' on, the car's navigation warns of a speed camera, the C2 shows nothing. The
drive record only had what openpilot made of the signal, not the signal itself. So with that menu on, the raw bytes of
the known navigation messages are written when they change, and once a minute how many came and the current value:
a car that never puts the camera limit on this bus shows '제한 0' past every camera.

Record only: nothing here reaches the driving code. With the menu off this is not even created.
"""
import time

import cereal.messaging as messaging

# 1348 Navi_HU: what carstate.py reads (limit, camera flag). 1332 NAVI and 1260 Sign_Detection: other camera / sign
# messages known from OPKR's lists; only written if the car sends them
NAVI_HU = 1348
ADDRS = (NAVI_HU, 1332, 1260)
# how the address looks inside a raw 'can' message (capnp: 32 bit little endian): batches without any of them (almost
# all of the 100 a second) are dropped by this byte search, without decoding them
NEEDLES = tuple(a.to_bytes(4, "little") for a in ADDRS)
CHANGE_EVERY_S = 0.5   # at most one change line per message this often (a counter inside a message must not flood the log)
SUMMARY_EVERY_S = 60.


def stock_navi_wanted():
  """'순정 내비 사용' (OptechStockNavi), read once when the drive starts like interface.py does"""
  try:
    from common.params import Params
    return Params().get_bool("OptechStockNavi")
  except Exception:  # noqa: BLE001
    return False


def describe(addr, dat):
  """1348 decoded like the DBC: byte 0 limit, byte 3 bit 6 camera, bit 5 general"""
  if addr == NAVI_HU and len(dat) >= 4:
    return f"{dat.hex()} (제한 {dat[0]}, 카메라 {dat[3] >> 6 & 1}, 일반 {dat[3] >> 5 & 1})"
  return dat.hex()


class StockNaviLog:
  def __init__(self, event, sock=None):
    self.event = event  # DriveLog.event
    self.sock = messaging.sub_sock("can") if sock is None else sock
    self.value = {}     # (bus, address) -> newest bytes
    self.written = {}   # (bus, address) -> bytes of the last line
    self.next_change = {}
    self.count = {}     # frames since the last summary
    self.next_summary = time.monotonic() + SUMMARY_EVERY_S

  def step(self):
    now = time.monotonic()
    for raw in messaging.drain_sock_raw(self.sock):
      if not any(n in raw for n in NEEDLES):
        continue
      for m in messaging.log_from_bytes(raw).can:
        # only the car's own bus, the one carstate.py reads: on the K7 HEV bus 1 1332 is radar data, 20 changes a second
        if m.address in ADDRS and m.src == 0:
          key = (m.src, m.address)
          self.value[key] = bytes(m.dat)
          self.count[key] = self.count.get(key, 0) + 1

    for key, dat in self.value.items():
      if dat != self.written.get(key) and now >= self.next_change.get(key, 0.):
        self.written[key] = dat
        self.next_change[key] = now + CHANGE_EVERY_S
        self.event(f"순정 내비 신호 {key[1]} 버스{key[0]}: {describe(key[1], dat)}")

    if now >= self.next_summary:
      self.next_summary = now + SUMMARY_EVERY_S
      parts = [f"{a} 버스{b} {n}번, 지금 {describe(a, self.value[(b, a)])}" for (b, a), n in sorted(self.count.items())]
      if not any(a == NAVI_HU for _, a in self.count):
        parts.append(f"{NAVI_HU} 안 들어옴")
      self.event(f"순정 내비 신호 {SUMMARY_EVERY_S:.0f}초 동안: " + " / ".join(parts))
      self.count = {}
