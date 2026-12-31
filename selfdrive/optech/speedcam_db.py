"""Built-in Korean speed camera DB lookup (no navigation app needed).

Cameras come from the national standard data (data.go.kr 15028200, see
selfdrive/assets/speedcam/kr_speedcam.csv). Given the GPS position, travel bearing and speed,
SpeedCamFinder returns the camera ahead (limit and distance) or, after passing a section start
camera, the remaining length of the average-speed section.

The data has no usable travel direction per camera, so a camera is matched geometrically:
it must lie ahead within a narrow corridor around the travel direction. A camera for the opposite
direction on the same road can therefore still match; the result is only a slowdown to the
posted limit near that spot.

optech 2026-12-30 (optech-hkg 97abc4afb, brought to spst 12-31; testers: slows down for wrong cameras; 589 km of tester drives compared with RusiWay's cameras):
- cameras of a side road: a camera is ignored when the car has been much faster than its limit for a while
  (TOO_FAST), and a locked one is dropped when it stays off to the side while the car comes closer (LATERAL_KEEP_*).
- sections: a section start knows its end point (end_lat, end_lon). A start whose end lies behind the car belongs to
  the opposite direction, an end camera counts only when it is ours, and the section is released when the car left
  its road (further from the end point than the road that is left). Section starts are watched next to the camera ahead:
  another camera at the same spot (often the opposite direction's end) made the car miss every tenth section.
"""
import math
import os
from collections import defaultdict

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "speedcam", "kr_speedcam.csv")

KIND_POINT, KIND_SECTION_START, KIND_SECTION_END = 0, 1, 2
CELL_DEG = 0.02                 # grid cell, ~2.2 km north-south, ~1.8 km east-west in Korea
M_PER_DEG_LAT = 110540.0
M_PER_DEG_LON_EQ = 111320.0
MIN_SPEED = 2.0                 # m/s, below this the GPS bearing is not trusted
LOOKAHEAD_S = 30.0              # look this many seconds ahead
LOOKAHEAD_MIN, LOOKAHEAD_MAX = 300.0, 1200.0
LATERAL_BASE, LATERAL_GROWTH = 25.0, 0.08    # corridor half width: 25 m + 8 % of the distance ahead
# a locked camera may drift this far sideways (curves) before it is dropped: 38 m + 9 % of the distance, 60 m at most
LATERAL_KEEP_BASE, LATERAL_KEEP_GROWTH, LATERAL_KEEP_MAX = 38.0, 0.09, 60.0
# (camera limit up to, km/h): driven at least this fast for TOO_FAST_S -> the camera is not on this road
TOO_FAST = ((50, 85.0), (60, 95.0), (70, 100.0))
TOO_FAST_S = 4.0
UPDATE_GAP_S = 5.0              # not asked for this long (the navigation app gave cameras): measure the speed anew
PASSED_MARGIN = -15.0           # camera counts as passed once it is this far behind
SECTION_MAX_M = 30000.0
SECTION_OPPOSITE = -0.2         # cos(travel direction, direction to the section end) below this: opposite direction
SECTION_END_NEAR = 400.0        # an end camera this close to our end point is ours (one per lane group)
SECTION_OFF_MIN, SECTION_OFF_SHARE = 600.0, 0.08   # left the road: this much further from the end than the road left


class SpeedCam:
  __slots__ = ("lat", "lon", "limit", "kind", "section_m", "end")

  def __init__(self, lat, lon, limit, kind, section_m, end=None):
    self.lat, self.lon, self.limit, self.kind, self.section_m = lat, lon, limit, kind, section_m
    self.end = end              # section start: (lat, lon) of the section end, None when unknown


class SpeedCamResult:
  __slots__ = ("limit", "dist", "section")

  def __init__(self, limit, dist, section):
    self.limit, self.dist, self.section = limit, dist, section

  def __repr__(self):
    return f"SpeedCamResult(limit={self.limit}, dist={self.dist:.0f}, section={self.section})"


def _cell(lat, lon):
  return int(math.floor(lat / CELL_DEG)), int(math.floor(lon / CELL_DEG))


def _dist(lat, lon, point):
  """Straight distance in meters from (lat, lon) to point (lat, lon)."""
  return math.hypot((point[1] - lon) * M_PER_DEG_LON_EQ * math.cos(math.radians(lat)), (point[0] - lat) * M_PER_DEG_LAT)


def load_db(path=DB_PATH):
  cams = []
  with open(path, encoding="utf-8") as f:
    for line in f:
      if not line.strip() or line.startswith("#") or line.startswith("lat,"):
        continue
      x = line.strip().split(",")
      end = (float(x[5]), float(x[6])) if len(x) >= 7 else None
      cams.append(SpeedCam(float(x[0]), float(x[1]), int(x[2]), int(x[3]), float(x[4]), end))
  return cams


class SpeedCamFinder:
  def __init__(self, cams=None, path=DB_PATH):
    self.cams = cams if cams is not None else load_db(path)
    self.grid = defaultdict(list)
    self.start_grid = defaultdict(list)     # section starts only
    for c in self.cams:
      self.grid[_cell(c.lat, c.lon)].append(c)
      if c.kind == KIND_SECTION_START:
        self.start_grid[_cell(c.lat, c.lon)].append(c)
    self.reset()

  def _local(self, cam, lat, lon, bearing_rad):
    """(along, lateral) of the camera in meters, relative to the car and its travel direction."""
    dx = (cam.lon - lon) * M_PER_DEG_LON_EQ * math.cos(math.radians(lat))   # east
    dy = (cam.lat - lat) * M_PER_DEG_LAT                                    # north
    hx, hy = math.sin(bearing_rad), math.cos(bearing_rad)
    return dx * hx + dy * hy, dx * hy - dy * hx

  @staticmethod
  def _nearby(grid, lat, lon):
    ci, cj = _cell(lat, lon)
    for di in (-1, 0, 1):
      for dj in (-1, 0, 1):
        yield from grid.get((ci + di, cj + dj), ())

  def reset(self):
    self.target = None            # camera currently being approached
    self.next_start = None        # section start currently being approached (may be the target too)
    self.section_left = 0.0       # remaining section length after passing a section start
    self.section_limit = 0
    self.section_len = 0.0        # its whole length
    self.section_end = None       # (lat, lon) of its end, None when unknown
    self.section_end_min = 0.0    # closest distance to that end so far
    self.last_t = None
    self.slow_t = [None] * len(TOO_FAST)   # last time the car was slower than each TOO_FAST speed

  def _other_road(self, cam, b, t):
    """True: cam is not on the road the car is on, or belongs to the opposite direction."""
    for (limit, _), slow_t in zip(TOO_FAST, self.slow_t):
      if cam.limit <= limit:
        if t - slow_t >= TOO_FAST_S:
          return True
        break
    if cam.kind == KIND_SECTION_START and cam.end is not None:
      dx = (cam.end[1] - cam.lon) * M_PER_DEG_LON_EQ * math.cos(math.radians(cam.lat))
      dy = (cam.end[0] - cam.lat) * M_PER_DEG_LAT
      d = math.hypot(dx, dy)
      if d > 0.0 and (dx * math.sin(b) + dy * math.cos(b)) / d < SECTION_OPPOSITE:
        return True
    return False

  def _nearest_ahead(self, grid, lat, lon, b, t, lookahead):
    best, best_along = None, None
    for cam in self._nearby(grid, lat, lon):
      along, lateral = self._local(cam, lat, lon, b)
      if not (0.0 < along <= lookahead):
        continue
      if abs(lateral) > LATERAL_BASE + LATERAL_GROWTH * along:
        continue
      if (best is None or along < best_along) and not self._other_road(cam, b, t):
        best, best_along = cam, along
    return best

  def _lost(self, cam, along, lateral, b, t, lookahead):
    """True: a camera ahead that was picked turned out not to be on our road."""
    return (abs(lateral) > min(LATERAL_KEEP_BASE + LATERAL_KEEP_GROWTH * max(along, 0.0), LATERAL_KEEP_MAX) or
            along > lookahead * 1.5 or self._other_road(cam, b, t))

  def _start_section(self, cam, lat, lon, along):
    self.section_left = min(cam.section_m, SECTION_MAX_M) + along   # along < 0: already driven
    self.section_limit = cam.limit
    self.section_end = cam.end
    if cam.end is not None:
      # the lengths are often rounded to km: the road cannot be shorter than the straight line
      d = _dist(lat, lon, cam.end)
      self.section_left = max(self.section_left, d * 1.01)
      self.section_end_min = d
    self.section_len = self.section_left

  def _stop_section(self):
    self.section_left = 0.0
    self.section_end = None

  def _check_section(self, lat, lon):
    """Release a section whose end was passed or whose road the car has left."""
    if self.section_left <= 0.0:
      self._stop_section()
    elif self.section_end is not None:
      d = _dist(lat, lon, self.section_end)
      self.section_end_min = min(self.section_end_min, d)
      passed = self.section_end_min < 120.0 and d > self.section_end_min + 30.0
      if passed or d > self.section_left + max(SECTION_OFF_MIN, SECTION_OFF_SHARE * self.section_len):
        self._stop_section()

  def _is_our_end(self, cam):
    # the end camera of the opposite direction stands next to our section start
    if self.section_end is not None:
      return _dist(cam.lat, cam.lon, self.section_end) < SECTION_END_NEAR
    return self.section_left < 0.5 * self.section_len

  def update(self, lat, lon, bearing_deg, speed, t):
    """Return SpeedCamResult for the camera / section ahead, or None. speed in m/s, t in seconds."""
    dt = 0.0 if self.last_t is None else max(0.0, min(t - self.last_t, 2.0))
    fresh = self.last_t is None or t - self.last_t > UPDATE_GAP_S
    self.last_t = t
    for i, (_, kph) in enumerate(TOO_FAST):
      if fresh or speed * 3.6 < kph:
        self.slow_t[i] = t
    if self.section_left > 0.0:
      self.section_left -= speed * dt
      self._check_section(lat, lon)

    if speed < MIN_SPEED:
      # bearing unreliable: keep a running section, forget point targets until moving again
      self.target = self.next_start = None
      if self.section_left > 0.0:
        return SpeedCamResult(self.section_limit, self.section_left, True)
      return None

    b = math.radians(bearing_deg)
    lookahead = min(max(speed * LOOKAHEAD_S, LOOKAHEAD_MIN), LOOKAHEAD_MAX)

    # keep the locked camera until it is passed or drifts out of the corridor
    if self.target is not None:
      along, lateral = self._local(self.target, lat, lon, b)
      if along < PASSED_MARGIN:
        if self.target.kind == KIND_SECTION_END and self.section_left > 0.0 and self._is_our_end(self.target):
          self._stop_section()
        self.target = None
      elif self._lost(self.target, along, lateral, b, t, lookahead):
        self.target = None
    if self.target is None:
      self.target = self._nearest_ahead(self.grid, lat, lon, b, t, lookahead)

    if self.next_start is not None:
      along, lateral = self._local(self.next_start, lat, lon, b)
      if along < PASSED_MARGIN:
        self._start_section(self.next_start, lat, lon, along)
        self.next_start = None
      elif self._lost(self.next_start, along, lateral, b, t, lookahead):
        self.next_start = None
    if self.next_start is None:
      self.next_start = self._nearest_ahead(self.start_grid, lat, lon, b, t, lookahead)

    if self.section_left > 0.0:
      # inside an average-speed section: hold its limit; an end camera ahead just confirms it
      return SpeedCamResult(self.section_limit, self.section_left, True)
    if self.target is not None:
      along, _ = self._local(self.target, lat, lon, b)
      return SpeedCamResult(self.target.limit, max(along, 1.0), False)
    return None
