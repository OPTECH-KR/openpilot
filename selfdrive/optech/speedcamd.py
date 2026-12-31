#!/usr/bin/env python3
"""OPTECH speed camera daemon (same idea as optech-hkg's built-in camera DB).

Finds the Korean fixed speed camera ahead from the GPS position (selfdrive/optech/speedcam_db.py) and
publishes optechSpeedCam: the camera limit, the distance to it and the speed the car should drive now.
The slowdown profile is the one optech-hkg uses (road_speed_limiter.get_max_speed): it starts
OptechCamDecelStart seconds before the camera, reaches limit x OptechCamSafetyFactor % at
OptechCamDecelEnd seconds before it, and holds the limit inside an average-speed section.
The planner only uses targetSpeed when OptechSpeedCamDecel is on and openpilot controls the speed.
With a navigation app linked (OptechNaviLinkMode 1 RusiWay / 2 당근내비, selfdrive/optech/road_speed_limiter.py -> roadLimitSpeed) its
camera is used first, the built-in DB (OptechSpeedCam) only while the app gives none, as on optech-hkg.
Last comes the car's own navigation (HKG '순정 내비 사용', carState.optechNaviLimit from Navi_HU): it gives only the
limit, so the distance is a guess (StockNaviCam, as optech-hkg).
"""
import time
from collections import namedtuple

import cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.realtime import Ratekeeper
from openpilot.selfdrive.optech.speedcam_db import SpeedCamFinder

MIN_LIMIT, MAX_LIMIT = 10, 120  # km/h; other values in the data are ignored
GPS_MAX_ACCURACY = 50.0  # m
NAVI_TIMEOUT = 3.0  # s without roadLimitSpeed -> the app is gone

NaviCam = namedtuple("NaviCam", ["limit", "dist", "section"])

# optech 2026-12-31 (optech-hkg 9946ffebf): rear cameras (Tmap SDI 75 speed, 76 signal + speed) photograph the number
# plate after the car has passed them, so the limit stays for a while behind them. carrot-wip: AutoNaviRearCameraHoldDistance,
# 100 m
REAR_CAMS = (75, 76)
REAR_CAM_ARM_M = 50.0       # remembered on the final approach: the app may drop the camera a little before it
REAR_CAM_SAME_M = 40.0      # reports whose camera point is this close are the same camera (its point must not move on)
REAR_CAM_HOLD_M = 100.0


def navi_camera(road):
  """the camera the navigation app reports (same order as the optech-hkg HUD), None without one; bumps are skipped"""
  if road.xSignType == 124 or road.camType == 22:
    return None
  if road.camLimitSpeed > 0 and road.camLimitSpeedLeftDist > 0:
    return NaviCam(road.camLimitSpeed, road.camLimitSpeedLeftDist, False)
  if road.sectionLimitSpeed > 0 and road.sectionLeftDist > 0:
    return NaviCam(road.sectionLimitSpeed, road.sectionLeftDist, True)
  if road.xSpdLimit > 0 and road.xSpdDist > 0:
    return NaviCam(road.xSpdLimit, road.xSpdDist, road.xSignType == 165 or road.camType == 4)
  return None


class RearCamHold:
  def __init__(self):
    self.cams = []            # [odometer at the camera (m), limit]

  def update(self, odo, cam_type, cam):
    """The limit (km/h) of a rear camera right ahead or up to 100 m behind the car, 0 without one. cam: the app's
    camera now."""
    self.cams = [c for c in self.cams if -2 * REAR_CAM_ARM_M < odo - c[0] < REAR_CAM_HOLD_M]
    if cam is not None and cam_type in REAR_CAMS and MIN_LIMIT <= cam.limit <= MAX_LIMIT and cam.dist <= REAR_CAM_ARM_M:
      point = odo + cam.dist
      same = next((c for c in self.cams if abs(c[0] - point) <= REAR_CAM_SAME_M), None)
      if same is None:
        self.cams.append([point, cam.limit])
      else:
        same[1] = min(same[1], cam.limit)
    return min((c[1] for c in self.cams), default=0)


class StockNaviCam:
  """optech-hkg carstate speedLimitDistance: the car navigation (Navi_HU) shows a camera's limit but not how far it
  is, so it counts as limit x 6 m ahead when it appears (the navigation warns about then), then counts down with the
  distance driven and stays at 1 m (= hold the limit) until the navigation drops it. The gas pedal cancels it; once
  the pedal is released and the limit is still shown it starts again from limit x 6 m, as on optech-hkg."""
  def __init__(self):
    self.dist = 0.

  def update(self, limit, v_ego, gas, dt):
    if limit <= 0 or gas:
      self.dist = 0.
      return None
    self.dist = limit * 6. if self.dist <= 0. else max(self.dist - v_ego * dt, 1.)
    return NaviCam(limit, self.dist, False)


class SlowdownProfile:
  def __init__(self):
    self.slowing_down = False
    self.started_dist = 0.0

  def reset(self):
    self.slowing_down = False

  def target(self, v_ego, limit, dist, section, start_s, end_s, factor):
    """km/h the car should drive now (0 = no slowdown). v_ego in m/s, dist in m."""
    if not (MIN_LIMIT <= limit <= MAX_LIMIT) or dist <= 0:
      self.slowing_down = False
      return 0.0
    if section:
      self.slowing_down = True
      return limit * factor

    cur_kph = v_ego * 3.6
    diff_speed = cur_kph - limit * factor
    starting_dist = v_ego * start_s
    safe_dist = v_ego * end_s
    if not (self.slowing_down or dist < starting_dist):
      return 0.0
    if not self.slowing_down:
      self.started_dist = dist
      self.slowing_down = True

    td = self.started_dist - safe_dist
    d = dist - safe_dist
    pp = (d / td) ** 0.6 if d > 0. and td > 0. and diff_speed > 0. else 0.
    return limit * factor + pp * max(diff_speed, 0.)


def main():
  params = Params()
  finder = SpeedCamFinder()
  profile = SlowdownProfile()
  stock_navi = StockNaviCam()
  rear_cam = RearCamHold()
  sm = messaging.SubMaster(['gpsLocationExternal', 'carState', 'roadLimitSpeed'])
  pm = messaging.PubMaster(['optechSpeedCam'])
  rk = Ratekeeper(5, print_delay_threshold=None)

  start_s, end_s, factor = 22., 6., 1.05
  use_db, navi_mode = True, 0
  navi_seen = 0.
  odo, odo_time = 0., time.monotonic()  # distance driven (m), for the rear cameras
  frame = 0
  while True:
    sm.update(0)
    now = time.monotonic()
    if frame % 25 == 0:  # settings every 5 s
      try:
        start_s = float(params.get("OptechCamDecelStart", encoding="utf8") or 22)
        end_s = float(params.get("OptechCamDecelEnd", encoding="utf8") or 6)
        factor = float(params.get("OptechCamSafetyFactor", encoding="utf8") or 105) / 100.
        use_db = params.get_bool("OptechSpeedCam")
        navi_mode = int(params.get("OptechNaviLinkMode", encoding="utf8") or 0)
      except (TypeError, ValueError):
        pass
    frame += 1

    cam = None
    if sm.updated['roadLimitSpeed']:
      navi_seen = now
    if navi_mode > 0 and now - navi_seen < NAVI_TIMEOUT:
      cam = navi_camera(sm['roadLimitSpeed'])
    cs = sm['carState']
    odo += max(cs.vEgo, 0.) * min(max(now - odo_time, 0.), 1.)
    odo_time = now
    rear_limit = rear_cam.update(odo, sm['roadLimitSpeed'].camType, cam)
    gps = sm['gpsLocationExternal']
    if cam is not None or not use_db:
      finder.reset()
    elif sm.alive['gpsLocationExternal'] and (gps.flags & 1) and 0 < gps.accuracy < GPS_MAX_ACCURACY:
      try:
        cam = finder.update(gps.latitude, gps.longitude, gps.bearingDeg, gps.speed, now)
      except Exception:
        finder.reset()
    else:
      finder.reset()
    navi = stock_navi.update(int(cs.optechNaviLimit), cs.vEgo, cs.gasPressed, 1. / 5.)
    if cam is None:
      cam = navi
    if rear_limit > 0 and (cam is None or cam.limit > rear_limit):
      cam = NaviCam(rear_limit, 1., False)  # shown like a camera right ahead until it is 100 m behind

    msg = messaging.new_message('optechSpeedCam')
    out = msg.optechSpeedCam
    if cam is not None:
      target = profile.target(sm['carState'].vEgo, cam.limit, cam.dist, cam.section, start_s, end_s, factor)
      if rear_limit > 0:  # a slower camera further ahead must not end the hold
        target = min(target, rear_limit * factor) if target > 0 else rear_limit * factor
      out.camLimit = int(cam.limit)
      out.camDist = float(cam.dist)
      out.section = bool(cam.section)
      out.targetSpeed = float(target)
      out.active = target > 0
    else:
      profile.reset()
    pm.send('optechSpeedCam', msg)
    rk.keep_time()


if __name__ == "__main__":
  main()
