"""optech '앞차와의 거리 더하기' (OptechFollowExtra, 1/100 s, 2026-12-22, Bolt EV pedal tester 엘살: 15-20 m more to the lead).
Seconds added to the following time of 주행 성향 (가깝게 1.25 / 보통 1.45 / 멀리 1.75 s), so the gap grows with the speed:
0.8 s = +18 m at 80 km/h, nothing at a standstill ('앞차 뒤 정지 거리' sets that one). As carrot's TFollowGap1-4 and
StarPilot's own following times, but one value on top of the three. 0 (the first value) = as before on every car.
Only while openpilot does the speed. Both planners (models from 0.9 and the old 0.8.13.1) use it."""
FOLLOW_EXTRA_PARAM = "OptechFollowExtra"
FOLLOW_EXTRA_MAX = 150  # 1.5 s
RAMP = 0.01             # s per plan (20 Hz): 0.2 s each second, so a change while driving does not brake at once


class FollowExtra:
  def __init__(self):
    self.target = 0.
    self.value = None  # None: before the first plan, starts at the target

  def read(self, params):
    try:
      extra = int(params.get(FOLLOW_EXTRA_PARAM) or 0)
    except Exception:  # noqa: BLE001  bad text, or a params build that does not know the key yet: never stop plannerd
      extra = 0
    self.target = min(max(extra, 0), FOLLOW_EXTRA_MAX) / 100.

  def step(self):
    """Once per plan: seconds to add now"""
    if self.value is None:
      self.value = self.target
    self.value = min(max(self.target, self.value - RAMP), self.value + RAMP)
    return self.value
