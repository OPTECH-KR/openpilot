#!/usr/bin/env python3
import math

from cereal import car
from opendbc.can.parser import CANParser
from selfdrive.car.interfaces import RadarInterfaceBase
from selfdrive.car.hyundai.values import DBC, HyundaiFlags, CAMERA_SCC_CAR
from common.params import Params
from common.filter_simple import StreamingMovingAverage

RADAR_START_ADDR = 0x500
RADAR_MSG_COUNT = 32


def get_radar_can_parser(CP):

  if CP.openpilotLongitudinalControl and (CP.sccBus == 0 or Params().get_bool("EnableRadarTracks")):

    signals = []
    checks = []

    for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT):
      msg = f"RADAR_TRACK_{addr:x}"
      signals += [
        ("STATE", msg),
        ("AZIMUTH", msg),
        ("LONG_DIST", msg),
        ("REL_ACCEL", msg),
        ("REL_SPEED", msg),
      ]
      checks += [(msg, 50)]
    print("RadarInterface: RadarTracks..")
    #return CANParser(DBC[CP.carFingerprint]['radar'], signals, checks, 1)
    return CANParser('hyundai_kia_mando_front_radar_generated', signals, checks, 1)

  else:
    signals = [
      # sig_name, sig_address, default
      ("ObjValid", "SCC11"),
      ("ACC_ObjStatus", "SCC11"),
      ("ACC_ObjLatPos", "SCC11"),
      ("ACC_ObjDist", "SCC11"),
      ("ACC_ObjRelSpd", "SCC11"),
    ]
    checks = [
      ("SCC11", 50),
    ]
    print("RadarInterface: SCCRadar...")
    # the camera-SCC cars send SCC11 from the camera (bus 2) also without '롱컨' (optech 2026-11-29, carstate cam parser)
    bus = 2 if CP.carFingerprint in CAMERA_SCC_CAR else CP.sccBus
    return CANParser(DBC[CP.carFingerprint]['pt'], signals, checks, bus)


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    # 공짜롱컨 (HyundaiFlags.FREE_LONG, optech 2026-12-01): the radar is switched off and gives no tracks either
    free_long = bool(CP.flags & HyundaiFlags.FREE_LONG.value)
    self.new_radar = CP.openpilotLongitudinalControl and (CP.sccBus == 0 or Params().get_bool("EnableRadarTracks")) \
                     and not free_long
    self.updated_messages = set()
    self.trigger_msg = 0x420 if not self.new_radar else RADAR_START_ADDR + RADAR_MSG_COUNT - 1
    self.track_id = 0

    self.radar_off_can = CP.radarUnavailable
    # optech 2026-11-29 (a Ray EV / Porter II EV comma pedal tester: '레이더 오류' from the start, openpilot could not be
    # turned on): cars without SCC (Ray EV, Porter II EV, the NON-SCC trims) have no front radar at all. They waited
    # for SCC11 (0x420) or, with the pedal (openpilot long, sccBus 0), radar track 0x51F that never comes -> update()
    # always None -> radarState never sent -> radarFault. Like comma / carrot / StarPilot (radar_off_can), they get an
    # empty radar list at the radar rate and radard runs on the camera lead. Only these cars: radarUnavailable (below,
    # commented out) is set for every car without radar tracks on bus 1, whose lead comes from SCC11 / SCC12 here.
    # 공짜롱컨 the same way: the radar is off, so an empty list at the radar rate and the camera lead
    self.no_radar = bool(CP.flags & HyundaiFlags.NON_SCC.value) or free_long
    self.rcp = None if free_long else get_radar_can_parser(CP)

    self.dRelFilter = StreamingMovingAverage(2)
    self.vRelFilter = StreamingMovingAverage(4)
    self.valid_prev = False

  def update(self, can_strings):
    if self.no_radar:
      return super().update(None)
    # This one causes my radar points to not work
    # if self.radar_off_can or (self.rcp is None):
    #   return super().update(None)

    vls = self.rcp.update_strings(can_strings)
    self.updated_messages.update(vls)

    if self.trigger_msg not in self.updated_messages:
      return None

    rr = self._update(self.updated_messages)
    self.updated_messages.clear()

    return rr

  def _update(self, updated_messages):
    ret = car.RadarData.new_message()
    if self.rcp is None:
      return ret

    errors = []

    if not self.rcp.can_valid:
      errors.append("canError")
    ret.errors = errors

    if self.new_radar:
      for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT):
        msg = self.rcp.vl[f"RADAR_TRACK_{addr:x}"]

        if addr not in self.pts:
          self.pts[addr] = car.RadarData.RadarPoint.new_message()
          self.pts[addr].trackId = self.track_id
          self.track_id += 1

        valid = msg['STATE'] in [3, 4]
        if valid:
          azimuth = math.radians(msg['AZIMUTH'])
          self.pts[addr].measured = True
          self.pts[addr].dRel = math.cos(azimuth) * msg['LONG_DIST']
          self.pts[addr].yRel = 0.5 * -math.sin(azimuth) * msg['LONG_DIST']
          self.pts[addr].vRel = msg['REL_SPEED']
          self.pts[addr].aRel = msg['REL_ACCEL']
          self.pts[addr].yvRel = float('nan')

        else:
          del self.pts[addr]

      ret.points = list(self.pts.values())
      return ret

    else:
      cpt = self.rcp.vl

      valid = cpt["SCC11"]['ACC_ObjStatus']

      for ii in range(1):
        if valid:
          if ii not in self.pts:
            self.pts[ii] = car.RadarData.RadarPoint.new_message()
            self.pts[ii].trackId = self.track_id
            self.track_id += 1

          if not self.valid_prev:
            dRel = self.dRelFilter.set(cpt["SCC11"]['ACC_ObjDist'])
            vRel = self.vRelFilter.set(cpt["SCC11"]['ACC_ObjRelSpd'])
          else:
            dRel = self.dRelFilter.process(cpt["SCC11"]['ACC_ObjDist'])
            vRel = self.vRelFilter.process(cpt["SCC11"]['ACC_ObjRelSpd'])
          self.pts[ii].dRel = dRel #cpt["SCC11"]['ACC_ObjDist']  # from front of car
          self.pts[ii].yRel = -cpt["SCC11"]['ACC_ObjLatPos']  # in car frame's y axis, left is negative
          self.pts[ii].vRel = vRel #cpt["SCC11"]['ACC_ObjRelSpd']
          self.pts[ii].aRel = float('nan')
          self.pts[ii].yvRel = float('nan')
          self.pts[ii].measured = True

        else:
          if ii in self.pts:
            del self.pts[ii]

      self.valid_prev = valid
      ret.points = list(self.pts.values())
      return ret
