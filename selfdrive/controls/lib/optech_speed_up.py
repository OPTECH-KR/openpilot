"""HKG > 크루즈 속도 자동 올림 (Hyundai / Kia / Genesis, 2026-12-04, as optech-hkg's cruise_helper; same setting names):

'가속페달 속도 맞춤 상한' (AutoSyncCruiseSpeedMax, km/h, 0 off): while speed control is on and the driver drives faster
than the set speed on the accelerator, the set speed follows the car's speed (whole km/h) up to this value, so the car
keeps that speed when the accelerator is let go. Not at or under 30 km/h (hkg's 악셀로 켜지는 속도). Only ever raises
(hkg lowered a set speed above the cap to the cap).

'제한속도까지 자동 올림' (AutoSpeedUptoRoadSpeedLimit, % of the road speed limit, 0 off): while speed control is on and a
lead (radar / vision) goes faster than the set speed, the set speed follows the lead's speed up to this % of the road
limit from the phone navigation app (내비 연동; no limit from the app = nothing). Not after the driver lowered the set
speed with '-' (SET-) until '+' (RES+) or speed control goes off (hkg 2026-11-28, Santa Fe TM tester).

openpilot long: controlsd sets the set speed. The car's own SCC: controlsd hands the higher speed to the Hyundai car
controller, which presses RES+ (carcontroller.stock_scc_raise)."""
import math

from cereal import car
from openpilot.common.conversions import Conversions as CV
from openpilot.common.numpy_fast import clip

ButtonType = car.CarState.ButtonEvent.Type

SYNC_MIN_KPH = 30.  # optech-hkg AutoResumeFromGasSpeed (30): no 가속페달 속도 맞춤 at or under it
ROAD_MIN_KPH = 30.  # optech-hkg clips the road limit to 30 or more
NAVI_TIMEOUT = 3.  # s without a roadLimitSpeed message = no road limit


def read_setting(params, key):
  try:
    return max(int(params.get(key, encoding="utf8") or 0), 0)
  except ValueError:
    return 0


class OptechSpeedUp:
  def __init__(self):
    self.sync_max = 0  # 가속페달 속도 맞춤 상한, km/h (0 off)
    self.road_pct = 0  # 제한속도까지 자동 올림, % (0 off)
    self.hold = False  # the driver's '-': no 제한속도까지 자동 올림 until '+' or speed control off
    self.gas_prev = False

  def read_params(self, params):
    self.sync_max = read_setting(params, "AutoSyncCruiseSpeedMax")
    self.road_pct = read_setting(params, "AutoSpeedUptoRoadSpeedLimit")

  @property
  def on(self):
    return self.sync_max > 0 or self.road_pct > 0

  def update(self, CS, active, v_cruise_kph, road_limit_kph, lead, is_metric, v_max_kph):
    """The set speed (km/h) with both rules; never lower than v_cruise_kph. active: openpilot's speed control is on
    (openpilot long: not paused; the car's own SCC: the SCC on). road_limit_kph: from the navi app, 0 = none.
    lead: radarState.leadOne. v_max_kph: the highest set speed (openpilot long V_CRUISE_MAX)."""
    gas_prev = self.gas_prev
    self.gas_prev = CS.gasPressed
    if not active:
      self.hold = False
      return v_cruise_kph
    for be in CS.buttonEvents:
      if be.type == ButtonType.decelCruise:
        self.hold = True
      elif be.type == ButtonType.accelCruise:
        self.hold = False

    to_unit = 1. if is_metric else CV.KPH_TO_MPH
    v_ego_kph = (CS.vEgoCluster if CS.vEgoCluster > 0.1 else CS.vEgo) * CV.MS_TO_KPH
    new = v_cruise_kph

    # 가속페달 속도 맞춤 상한: on the accelerator (and the frame it is let go), the set speed goes up with the car
    if self.sync_max > SYNC_MIN_KPH and (CS.gasPressed or gas_prev):
      v_set = round(v_ego_kph * to_unit) / to_unit  # whole km/h (mph)
      if v_set > SYNC_MIN_KPH and v_set > new + 0.1:
        new = max(new, min(v_set, self.sync_max, v_max_kph))

    # 제한속도까지 자동 올림: a lead faster than the set speed takes it up, at most to the % of the road limit
    if self.road_pct > 0 and road_limit_kph > 0 and not self.hold and lead.status and lead.dRel > 0:
      road = clip(road_limit_kph, ROAD_MIN_KPH, v_max_kph) * self.road_pct / 100.
      lead_kph = v_ego_kph + lead.vRel * CV.MS_TO_KPH
      if new < road and lead_kph > new:
        up = math.floor(min(lead_kph, road, v_max_kph) * to_unit + 1e-6) / to_unit  # whole km/h (mph), not over
        new = max(new, up)
    return new
