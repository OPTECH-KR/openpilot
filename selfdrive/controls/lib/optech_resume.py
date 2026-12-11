"""optech 정지 중 재출발 신호 (optech-hkg d7e4e4b6a, 2026-12-09, K7 HEV 18 tester; spst 2026-12-11).

Stock SCC cars (no openpilot long): controlsd asks the car controller to press RES while the car's SCC holds a standstill
and the long planner's last speed is above 0.1 m/s. The planner stops StopDistance behind the lead, but on these cars the
car's radar picks the gap. With StopDistance 400 the K7 HEV's SCC stopped 4.6 m behind a stopped lead, the planner wanted
to creep 0.6 m, and openpilot sent RES bursts every ~3 s for 16 s; each one took the SCC out of its standstill state
(SCC11 SCCInfoDisplay 4 -> 0) and the cluster message blinked (drive record 20261209-080426, 08:08:27-43).

sunnypilot / StarPilot resume only when the planner does not say 'should stop'; carrot-wip has the same speeds[-1] rule
as here. This gate keeps the planner rule and only holds RES while a lead is in front and has not moved off:
  - no lead for LEAD_GONE_FRAMES: RES as before (green light, the lead turned away)
  - lead faster than LEAD_MOVING_SPEED, or LEAD_MOVED_DIST further than its closest gap during this stop: RES
  - otherwise (a stopped lead in front): no RES
spst: Hyundai / Kia / Genesis with the car's own SCC only (controlsd); openpilot long cars and other brands as before.
"""

LEAD_MOVING_SPEED = 0.5   # m/s (1.8 km/h): the lead has started to move off
LEAD_MOVED_DIST = 1.0     # m further than the closest gap of this stop
LEAD_GONE_FRAMES = 50     # 0.5 s at controlsd's 100 Hz: one lost lead frame is not a departure


class StandstillResumeGate:
  def __init__(self):
    self.closest = None
    self.no_lead_frames = 0
    self.logged = False   # controlsd writes one diag line per stop

  def update(self, standstill, lead_status, lead_d, lead_v):
    """Call every frame. True if RES may be pressed (the caller keeps its own standstill / planner rule)."""
    if not standstill:
      self.closest = None
      self.no_lead_frames = 0
      self.logged = False
      return True
    if not lead_status:
      self.no_lead_frames += 1
      return self.no_lead_frames >= LEAD_GONE_FRAMES
    self.no_lead_frames = 0
    if self.closest is None or lead_d < self.closest:
      self.closest = lead_d
    return lead_v > LEAD_MOVING_SPEED or lead_d > self.closest + LEAD_MOVED_DIST
