from collections import defaultdict
from dataclasses import dataclass
from enum import Enum, IntFlag#, StrEnum
from strenum import StrEnum
from typing import Dict, List, Union

from cereal import car
from openpilot.selfdrive.car import dbc_dict
from openpilot.selfdrive.car.docs_definitions import CarFootnote, CarHarness, CarInfo, CarParts, Column
Ecu = car.CarParams.Ecu


class CarControllerParams:
  STEER_MAX = 300  # GM limit is 3Nm. Used by carcontroller to generate LKA output
  STEER_STEP = 3  # Active control frames per command (~33hz)
  INACTIVE_STEER_STEP = 10  # Inactive control frames per command (10hz)
  STEER_DELTA_UP = 10  # Delta rates require review due to observed EPS weakness
  STEER_DELTA_DOWN = 15
  STEER_DRIVER_ALLOWANCE = 65
  STEER_DRIVER_MULTIPLIER = 4
  STEER_DRIVER_FACTOR = 100
  NEAR_STOP_BRAKE_PHASE = 0.5  # m/s

  # Heartbeat for dash "Service Adaptive Cruise" and "Service Front Camera"
  ADAS_KEEPALIVE_STEP = 100
  CAMERA_KEEPALIVE_STEP = 100

  # Allow small margin below -3.5 m/s^2 from ISO 15622:2018 since we
  # perform the closed loop control, and might need some
  # to apply some more braking if we're on a downhill slope.
  # Our controller should still keep the 2 second average above
  # -3.5 m/s^2 as per planner limits
  ACCEL_MAX = 2.  # m/s^2
  ACCEL_MIN = -4.  # m/s^2

  def __init__(self, CP):
    # optech: Bolt EV 2017 - StarPilot GM_BOLT_2017_STEERING_LIMITS (the panda checks the same with FLAG_GM_BOLT_2017)
    if CP.flags & GMFlags.BOLT_2017:
      self.STEER_MAX = 450
      self.STEER_DELTA_UP = 15
      self.STEER_DELTA_DOWN = 34
      self.STEER_DRIVER_ALLOWANCE = 78
      self.STEER_DRIVER_MULTIPLIER = 6

    # Gas/brake lookups
    self.ZERO_GAS = 2048  # Coasting
    self.MAX_BRAKE = 400  # ~ -4.0 m/s^2 with regen

    if CP.carFingerprint in CAMERA_ACC_CAR:
      self.MAX_GAS = 3400
      self.MAX_ACC_REGEN = 1514
      self.INACTIVE_REGEN = 1554
      # Camera ACC vehicles have no regen while enabled.
      # Camera transitions to MAX_ACC_REGEN from ZERO_GAS and uses friction brakes instantly
      max_regen_acceleration = 0.

    else:
      self.MAX_GAS = 3072  # Safety limit, not ACC max. Stock ACC >4096 from standstill.
      self.MAX_ACC_REGEN = 1404  # Max ACC regen is slightly less than max paddle regen
      self.INACTIVE_REGEN = 1404
      # ICE has much less engine braking force compared to regen in EVs,
      # lower threshold removes some braking deadzone
      max_regen_acceleration = -1. if CP.carFingerprint in EV_CAR else -0.1

    self.GAS_LOOKUP_BP = [max_regen_acceleration, 0., self.ACCEL_MAX]
    self.GAS_LOOKUP_V = [self.MAX_ACC_REGEN, self.ZERO_GAS, self.MAX_GAS]

    self.BRAKE_LOOKUP_BP = [self.ACCEL_MIN, max_regen_acceleration]
    self.BRAKE_LOOKUP_V = [self.MAX_BRAKE, 0.]


class CAR(StrEnum):
  HOLDEN_ASTRA = "HOLDEN ASTRA RS-V BK 2017"
  VOLT = "CHEVROLET VOLT PREMIER 2017"
  CADILLAC_ATS = "CADILLAC ATS Premium Performance 2018"
  MALIBU = "CHEVROLET MALIBU PREMIER 2017"
  ACADIA = "GMC ACADIA DENALI 2018"
  BUICK_LACROSSE = "BUICK LACROSSE 2017"
  BUICK_REGAL = "BUICK REGAL ESSENCE 2018"
  ESCALADE = "CADILLAC ESCALADE 2017"
  ESCALADE_ESV = "CADILLAC ESCALADE ESV 2016"
  ESCALADE_ESV_2019 = "CADILLAC ESCALADE ESV 2019"
  BOLT_EUV = "CHEVROLET BOLT EUV 2022"
  SILVERADO = "CHEVROLET SILVERADO 1500 2020"
  EQUINOX = "CHEVROLET EQUINOX 2019"
  TRAILBLAZER = "CHEVROLET TRAILBLAZER 2021"
  # optech: camera harness, stock ACC (StarPilot CHEVROLET_TRAX / CHEVROLET_SUBURBAN_CAMERA); chosen in 차종 선택, no fingerprints
  TRAX = "CHEVROLET TRAX 2024"
  SUBURBAN = "CHEVROLET SUBURBAN 2016"
  # optech: cars without ACC (regular cruise only), camera harness; openpilot steers while the car's cruise is on.
  # No CAN fingerprints: chosen in OPTECH > 시작 > 차종 선택. Specs and tunes from StarPilot / FrogPilot (via optech-hkg).
  VOLT_CC = "CHEVROLET VOLT NO ACC"
  BOLT_CC = "CHEVROLET BOLT EV NO ACC"
  TRAILBLAZER_CC = "CHEVROLET TRAILBLAZER NO ACC"
  EQUINOX_CC = "CHEVROLET EQUINOX NO ACC"
  MALIBU_CC = "CHEVROLET MALIBU NO ACC"
  SILVERADO_CC = "CHEVROLET SILVERADO 1500 NO ACC"
  SUBURBAN_CC = "CHEVROLET SUBURBAN NO ACC"
  YUKON_CC = "GMC YUKON NO ACC"
  CT6_CC = "CADILLAC CT6 NO ACC"
  XT4_CC = "CADILLAC XT4 NO ACC"
  XT5_CC = "CADILLAC XT5 NO ACC"


class Footnote(Enum):
  OBD_II = CarFootnote(
    'Requires a <a href="https://github.com/commaai/openpilot/wiki/GM#hardware" target="_blank">community built ASCM harness</a>. ' +
    '<b><i>NOTE: disconnecting the ASCM disables Automatic Emergency Braking (AEB).</i></b>',
    Column.MODEL)


@dataclass
class GMCarInfo(CarInfo):
  package: str = "Adaptive Cruise Control (ACC)"

  def init_make(self, CP: car.CarParams):
    if CP.networkLocation == car.CarParams.NetworkLocation.fwdCamera:
      self.car_parts = CarParts.common([CarHarness.gm])
    else:
      self.car_parts = CarParts.common([CarHarness.obd_ii])
      self.footnotes.append(Footnote.OBD_II)


CAR_INFO: Dict[str, Union[GMCarInfo, List[GMCarInfo]]] = {
  CAR.HOLDEN_ASTRA: GMCarInfo("Holden Astra 2017"),
  CAR.VOLT: GMCarInfo("Chevrolet Volt 2017-18", min_enable_speed=0, video_link="https://youtu.be/QeMCN_4TFfQ"),
  CAR.CADILLAC_ATS: GMCarInfo("Cadillac ATS Premium Performance 2018"),
  CAR.MALIBU: GMCarInfo("Chevrolet Malibu Premier 2017"),
  CAR.ACADIA: GMCarInfo("GMC Acadia 2018", video_link="https://www.youtube.com/watch?v=0ZN6DdsBUZo"),
  CAR.BUICK_LACROSSE: GMCarInfo("Buick LaCrosse 2017-19", "Driver Confidence Package 2"),
  CAR.BUICK_REGAL: GMCarInfo("Buick Regal Essence 2018"),
  CAR.ESCALADE: GMCarInfo("Cadillac Escalade 2017", "Driver Assist Package"),
  CAR.ESCALADE_ESV: GMCarInfo("Cadillac Escalade ESV 2016", "Adaptive Cruise Control (ACC) & LKAS"),
  CAR.ESCALADE_ESV_2019: GMCarInfo("Cadillac Escalade ESV 2019", "Adaptive Cruise Control (ACC) & LKAS"),
  CAR.BOLT_EUV: [
    GMCarInfo("Chevrolet Bolt EUV 2022-23", "Premier or Premier Redline Trim without Super Cruise Package", video_link="https://youtu.be/xvwzGMUA210"),
    GMCarInfo("Chevrolet Bolt EV 2022-23", "2LT Trim with Adaptive Cruise Control Package"),
  ],
  CAR.SILVERADO: [
    GMCarInfo("Chevrolet Silverado 1500 2020-21", "Safety Package II"),
    GMCarInfo("GMC Sierra 1500 2020-21", "Driver Alert Package II", video_link="https://youtu.be/5HbNoBLzRwE"),
  ],
  CAR.EQUINOX: GMCarInfo("Chevrolet Equinox 2019-22"),
  CAR.TRAILBLAZER: GMCarInfo("Chevrolet Trailblazer 2021-22"),
  CAR.TRAX: GMCarInfo("Chevrolet Trax 2024-25"),
  CAR.SUBURBAN: GMCarInfo("Chevrolet Suburban Premier 2016-20", "Adaptive Cruise Control (ACC) & LKAS"),
  CAR.VOLT_CC: GMCarInfo("Chevrolet Volt 2017-18 (no ACC)", "Regular cruise control"),
  CAR.BOLT_CC: GMCarInfo("Chevrolet Bolt EV 2017-21 (no ACC)", "Regular cruise control"),
  CAR.TRAILBLAZER_CC: GMCarInfo("Chevrolet Trailblazer 2021-22 (no ACC)", "Regular cruise control"),
  CAR.EQUINOX_CC: GMCarInfo("Chevrolet Equinox 2019-22 (no ACC)", "Regular cruise control"),
  CAR.MALIBU_CC: GMCarInfo("Chevrolet Malibu 2016-23 (no ACC)", "Regular cruise control"),
  CAR.SILVERADO_CC: GMCarInfo("Chevrolet Silverado 1500 2020-21 (no ACC)", "Regular cruise control"),
  CAR.SUBURBAN_CC: GMCarInfo("Chevrolet Suburban 2016-20 (no ACC)", "Regular cruise control"),
  CAR.YUKON_CC: GMCarInfo("GMC Yukon 2019-20 (no ACC)", "Regular cruise control"),
  CAR.CT6_CC: GMCarInfo("Cadillac CT6 2017-18 (no ACC)", "Regular cruise control"),
  CAR.XT4_CC: GMCarInfo("Cadillac XT4 2023 (no ACC)", "Regular cruise control"),
  CAR.XT5_CC: GMCarInfo("Cadillac XT5 2018 (no ACC)", "Regular cruise control"),
}


class CruiseButtons:
  INIT = 0
  UNPRESS = 1
  RES_ACCEL = 2
  DECEL_SET = 3
  MAIN = 5
  CANCEL = 6

class AccState:
  OFF = 0
  ACTIVE = 1
  FAULTED = 3
  STANDSTILL = 4

class CanBus:
  POWERTRAIN = 0
  OBSTACLE = 1
  CAMERA = 2
  CHASSIS = 2
  LOOPBACK = 128
  DROPPED = 192


GM_RX_OFFSET = 0x400

DBC: Dict[str, Dict[str, str]] = defaultdict(lambda: dbc_dict('gm_global_a_powertrain_generated', 'gm_global_a_object', chassis_dbc='gm_global_a_chassis'))

EV_CAR = {CAR.VOLT, CAR.BOLT_EUV, CAR.VOLT_CC, CAR.BOLT_CC}

# optech: no ACC (regular cruise only)
CC_ONLY_CAR = {CAR.VOLT_CC, CAR.BOLT_CC, CAR.TRAILBLAZER_CC, CAR.EQUINOX_CC, CAR.MALIBU_CC, CAR.SILVERADO_CC,
               CAR.SUBURBAN_CC, CAR.YUKON_CC, CAR.CT6_CC, CAR.XT4_CC, CAR.XT5_CC}

# We're integrated at the camera with VOACC on these cars (instead of ASCM w/ OBD-II harness)
CAMERA_ACC_CAR = {CAR.BOLT_EUV, CAR.SILVERADO, CAR.EQUINOX, CAR.TRAILBLAZER, CAR.TRAX, CAR.SUBURBAN} | CC_ONLY_CAR

# optech: different ACC status on the camera (StarPilot ALT_ACCS): stock ACC only, no openpilot longitudinal
ALT_ACC_CAR = {CAR.SUBURBAN}


class GMFlags(IntFlag):
  NO_ACCELERATOR_POS_MSG = 1  # optech: no ECMAcceleratorPos (0xBE); brake position from EBCMBrakePedalPosition
  BOLT_2017 = 2  # optech: Bolt EV 2017 without ACC (볼트 EV 설정): StarPilot's 2017 steering tune and limits
  BOLT_PEDAL_DRIVE = 4  # optech 2026-12-11: comma pedal also in D ('D 모드에서도 사용'), D-mode pedal map (bolt_pedal.py)


def gm_cruise_rule(CP) -> bool:
  """optech 2026-12-13, the owner's rule for every car (shared spec D:/Workspace Claude/조향켜짐_공통기준.md, as the
  Hyundai cruise button rule, hyundai/values.optech_cruise_rule): the cruise main button turns steering only on, SET /
  RES speed control (the car's ACC / regular cruise, or openpilot long). A short CANCEL or the brake: speed control off,
  steering stays. CANCEL held 0.4 s, the main pressed while on or the main off: all off.
  openpilot stays on for steering while speed control is off, so the driver monitoring keeps running (dragonpilot's
  ALKA, '사용 방식: 메인만 켜도 조향', steers with openpilot off: no driver monitoring). The panda steers through its
  ALKA allowance (safety.h steer_torque_cmd_checks; controlsd sets it).
  Every GM car. gm/interface.py cruise_rule_events, controlsd optech_steer_engage.
  2026-12-18 the Bolt EV with the comma pedal too (tester 엘살, the ds5ajd 0814 way): the car's cruise main = steering
  only, SET / RES with the main OFF = openpilot's speed control (the pedal). openpilot's own main is always on there
  (carstate car_main_on keeps the car's).
  2026-12-26 (tester ZoRo, the owner's choice, as carrot / StarPilot): SET / RES with the main ON = the pedal as well.
  The car's own regular cruise that they start is cancelled (gm/interface.py pedal_cruise_step). Before, that cruise kept
  the speed. The Kia Ray EV pedal keeps carrot's Ray rule: the stock cruise control has the speed there."""
  return CP.carName == "gm"


def gm_bolt_pedal(CP) -> bool:
  """Bolt EV 2017-21 without ACC with the comma pedal (the only GM car with enableGasInterceptor here)"""
  return CP.carName == "gm" and bool(CP.enableGasInterceptor)

STEER_THRESHOLD = 1.0
