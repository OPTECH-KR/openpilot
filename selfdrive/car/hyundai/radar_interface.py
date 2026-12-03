import math

from cereal import car
from opendbc.can.parser import CANParser
from openpilot.selfdrive.car.interfaces import RadarInterfaceBase
from openpilot.selfdrive.car.hyundai.values import DBC, HyundaiFlags

RADAR_START_ADDR = 0x500
RADAR_MSG_COUNT = 32
MANDO_RADAR_DBC = 'hyundai_kia_mando_front_radar_generated'

# POC for parsing corner radars: https://github.com/commaai/openpilot/pull/24221/

def get_radar_can_parser(CP):
  # optech 2026-12-03 (interface sets the flags): the radar's tracks on bus 1 - comma's (the car's DBC has a radar) or
  # '레이더 트랙 사용' (Mando radars, the same DBC as optech-hkg / carrot); with '롱컨' and no tracks the radar's own
  # SCC11 object on the camera side, as optech-hkg
  if CP.flags & HyundaiFlags.RADAR_TRACKS:
    messages = [(f"RADAR_TRACK_{addr:x}", 50) for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT)]
    return CANParser(DBC[CP.carFingerprint]['radar'] or MANDO_RADAR_DBC, messages, 1)
  if CP.flags & HyundaiFlags.SCC2_LONG:
    return CANParser(DBC[CP.carFingerprint]['pt'], [("SCC11", 50)], 2)
  return None


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP):
    super().__init__(CP)
    self.updated_messages = set()
    self.scc_object = bool(CP.flags & HyundaiFlags.SCC2_LONG) and not CP.flags & HyundaiFlags.RADAR_TRACKS
    self.trigger_msg = 0x420 if self.scc_object else RADAR_START_ADDR + RADAR_MSG_COUNT - 1
    self.track_id = 0

    self.radar_off_can = CP.radarUnavailable
    self.rcp = get_radar_can_parser(CP)

  def update(self, can_strings):
    if self.radar_off_can or (self.rcp is None):
      return super().update(None)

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

    if self.scc_object:
      self._update_scc_object()
      ret.points = list(self.pts.values())
      return ret

    for addr in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT):
      msg = self.rcp.vl[f"RADAR_TRACK_{addr:x}"]

      if addr not in self.pts:
        self.pts[addr] = car.RadarData.RadarPoint.new_message()
        self.pts[addr].trackId = self.track_id
        self.track_id += 1

      valid = msg['STATE'] in (3, 4)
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

  def _update_scc_object(self):
    # optech '롱컨' without tracks: the one object the radar's SCC follows (optech-hkg radar_interface, SCC11)
    msg = self.rcp.vl["SCC11"]
    if not msg["ACC_ObjStatus"]:
      self.pts.pop(0, None)
      return
    d_rel = msg["ACC_ObjDist"]
    # a new object (none before, or a jump of more than 10 m: the radar switched cars) gets a new track
    if 0 not in self.pts or abs(self.pts[0].dRel - d_rel) > 10.:
      self.pts[0] = car.RadarData.RadarPoint.new_message()
      self.pts[0].trackId = self.track_id
      self.track_id += 1
    pt = self.pts[0]
    pt.dRel = d_rel  # from the front of the car
    pt.yRel = -msg["ACC_ObjLatPos"]  # in the car frame's y axis, left is negative
    pt.vRel = msg["ACC_ObjRelSpd"]
    pt.aRel = float('nan')
    pt.yvRel = float('nan')
    pt.measured = True
