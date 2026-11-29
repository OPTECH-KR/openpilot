import os
import time
from typing import Any, Dict, List

from common.params import Params
from common.basedir import BASEDIR
from selfdrive.car.fingerprints import eliminate_incompatible_cars, all_legacy_fingerprint_cars
from selfdrive.car.vin import get_vin, VIN_UNKNOWN
from selfdrive.car.fw_versions import get_fw_versions, match_fw_to_car
from selfdrive.car.optech_relay import set_idle_passthrough
from selfdrive.swaglog import cloudlog
import cereal.messaging as messaging
from selfdrive.car import gen_empty_fingerprint

from cereal import car
EventName = car.CarEvent.EventName


def get_startup_event(car_recognized, controller_available, fw_seen):

  event = EventName.startup

  if not car_recognized:
    if fw_seen:
      event = EventName.startupNoCar
    else:
      event = EventName.startupNoFw
  elif car_recognized and not controller_available:
    event = EventName.startupNoControl
  return event


def get_one_can(logcan):
  while True:
    can = messaging.recv_one_retry(logcan)
    if len(can.can) > 0:
      return can


def load_interfaces(brand_names):
  ret = {}
  for brand_name in brand_names:
    path = f'selfdrive.car.{brand_name}'
    CarInterface = __import__(path + '.interface', fromlist=['CarInterface']).CarInterface

    if os.path.exists(BASEDIR + '/' + path.replace('.', '/') + '/carstate.py'):
      CarState = __import__(path + '.carstate', fromlist=['CarState']).CarState
    else:
      CarState = None

    if os.path.exists(BASEDIR + '/' + path.replace('.', '/') + '/carcontroller.py'):
      CarController = __import__(path + '.carcontroller', fromlist=['CarController']).CarController
    else:
      CarController = None

    for model_name in brand_names[brand_name]:
      ret[model_name] = (CarInterface, CarController, CarState)
  return ret


def get_interface_attr(attr: str) -> Dict[str, Any]:
  # returns given attribute from each interface
  brand_names = {}
  for car_folder in sorted([x[0] for x in os.walk(BASEDIR + '/selfdrive/car')]):
    try:
      brand_name = car_folder.split('/')[-1]
      attr_data = getattr(__import__(f'selfdrive.car.{brand_name}.values', fromlist=[attr]), attr, None)
      brand_names[brand_name] = attr_data
    except (ImportError, OSError):
      pass
  return brand_names


def _get_interface_names() -> Dict[str, List[str]]:
  # returns a dict of brand name and its respective models
  brand_names = {}
  for brand_name, model_names in get_interface_attr("CAR").items():
    model_names = [getattr(model_names, c) for c in model_names.__dict__.keys() if not c.startswith("__")]
    brand_names[brand_name] = model_names

  return brand_names


# imports from directory selfdrive/car/<name>/
interface_names = _get_interface_names()
interfaces = load_interfaces(interface_names)


# **** for use live only ****
# optech 2026-11-29: fingerprint key for "bus 1 while the panda had bus 1 on the OBD-II lines" (bus1_on_obd_lines)
OBD_BUS1_KEY = 7


def bus1_on_obd_lines(logcan, seconds=0.5):
  """What talks on bus 1 for a moment while boardd still keeps the panda in ELM327 param 0, i.e. before CarVin is
  written: on a uno / black panda bus 1 is then on the OBD-II lines of the harness (CAN_MODE_OBD_CAN2); afterwards it
  goes back to the harness's own lines for the CAN fingerprint. A Hyundai MDPS 저속개조 wired to those pins only shows
  here (윤진상 Niro Hybrid 2018, 2026-11-29: no MDPS12 on bus 1 in normal mode; neokii / OPKR 'MDPS on OBD2 CAN')."""
  return bus1_messages(logcan, seconds)


def address_ranges(msgs):
  """{address: length} -> '832,902-905,1056' (consecutive addresses as ranges), for the diag line"""
  out, run = [], []
  for a in sorted(msgs):
    if run and a == run[-1] + 1:
      run.append(a)
    else:
      if run:
        out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
      run = [a]
  if run:
    out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
  return ",".join(out)


def bus1_messages(logcan, seconds, until=None):
  """{address: length} of what comes in on bus 1 within `seconds` (stops early once `until` shows)."""
  out = {}
  end = time.monotonic() + seconds
  while time.monotonic() < end:
    for msg in messaging.drain_sock(logcan):
      for can in msg.can:
        if can.src == 1:
          out[can.address] = len(can.dat)
    if until is not None and until in out:
      break
    time.sleep(0.01)
  return out


def fingerprint(logcan, sendcan):
  fixed_fingerprint = os.environ.get('FINGERPRINT', "")
  skip_fw_query = os.environ.get('SKIP_FW_QUERY', False)

  if not fixed_fingerprint and not skip_fw_query:
    # Vin query only reliably works thorugh OBDII
    bus = 1

    cached_params = Params().get("CarParamsCache")
    if cached_params is not None:
      cached_params = car.CarParams.from_bytes(cached_params)
      if cached_params.carName == "mock":
        cached_params = None

    if cached_params is not None and len(cached_params.carFw) > 0 and cached_params.carVin is not VIN_UNKNOWN:
      cloudlog.warning("Using cached CarParams")
      vin = cached_params.carVin
      car_fw = list(cached_params.carFw)
    else:
      cloudlog.warning("Getting VIN & FW versions")
      _, vin = get_vin(logcan, sendcan, bus)
      car_fw = get_fw_versions(logcan, sendcan)

    exact_fw_match, fw_candidates = match_fw_to_car(car_fw)
  else:
    vin = VIN_UNKNOWN
    exact_fw_match, fw_candidates, car_fw = True, set(), []

  obd_bus1 = bus1_on_obd_lines(logcan)  # before CarVin: boardd switches bus 1 back to the harness lines then

  cloudlog.warning("VIN %s", vin)
  Params().put("CarVin", vin)

  finger = gen_empty_fingerprint()
  finger[OBD_BUS1_KEY] = obd_bus1
  candidate_cars = {i: all_legacy_fingerprint_cars() for i in [0, 1]}  # attempt fingerprint on both bus 0 and 1
  frame = 0
  frame_fingerprint = 10  # 0.1s
  car_fingerprint = None
  done = False

  while not done:
    a = get_one_can(logcan)

    for can in a.can:
      # The fingerprint dict is generated for all buses, this way the car interface
      # can use it to detect a (valid) multipanda setup and initialize accordingly
      if can.src < 128:
        if can.src not in finger:
          finger[can.src] = {}
        finger[can.src][can.address] = len(can.dat)

      for b in candidate_cars:
        # Ignore extended messages and VIN query response.
        if can.src == b and can.address < 0x800 and can.address not in (0x7df, 0x7e0, 0x7e8):
          candidate_cars[b] = eliminate_incompatible_cars(can, candidate_cars[b])

    # if we only have one car choice and the time since we got our first
    # message has elapsed, exit
    for b in candidate_cars:
      if len(candidate_cars[b]) == 1 and frame > frame_fingerprint:
        # fingerprint done
        car_fingerprint = candidate_cars[b][0]

    # bail if no cars left or we've been waiting for more than 2s
    failed = (all(len(cc) == 0 for cc in candidate_cars.values()) and frame > frame_fingerprint) or frame > 200
    succeeded = car_fingerprint is not None
    done = failed or succeeded

    frame += 1

  # optech 2026-11-29: a Hyundai / Kia CAN car with no MDPS12 on bus 0 (CLU11 and WHL_SPD11 there) may be an MDPS
  # 저속개조 whose MDPS talks on bus 1: the CAN fingerprint above can end 0.1 s after CarVin, before boardd has moved bus 1
  # from the OBD lines back to the harness (윤진상 Niro Hybrid: not seen here, while OPKR sees it on bus 1). Look at
  # bus 1 a little longer, from 0.3 s on, until MDPS12 shows or 1.5 s pass.
  bus0 = finger.get(0, {})
  late = {}
  if 593 not in bus0 and 1265 in bus0 and 902 in bus0:
    bus1_on_obd_lines(logcan, 0.3)  # thrown away: bus 1 may still be on the OBD lines
    late = bus1_messages(logcan, 1.5, until=593)
    for addr, size in late.items():
      finger.setdefault(1, {})[addr] = size
  if 1265 in bus0 and 902 in bus0:  # Hyundai / Kia CAN: what the MDPS 저속개조 detection saw, for the next log
    try:
      from selfdrive.carrot.tools.drivelog import diag_write
      diag_write(f"fingerprint: bus0 MDPS12 {593 in bus0} SAS11 {688 in bus0} | bus1 {sorted(finger.get(1, {}))[:16]} | "
                 f"bus1 late {sorted(late)[:16]} | bus1 on OBD lines {sorted(obd_bus1)[:16]}")
      # every bus (2026-11-29: the Niro's MDPS was on none of bus 0 / 1 / OBD lines; is it on bus 2, the camera side?)
      where = {name: [b for b in sorted(finger) if a in finger[b]] for name, a in
               (("MDPS12", 593), ("MDPS11", 897), ("SAS11", 688), ("LKAS11", 832), ("CLU11", 1265), ("SCC11", 1056))}
      diag_write("fingerprint buses: " + " | ".join(f"bus{b} {address_ranges(finger[b])}" for b in sorted(finger)
                                                    if finger[b]) + f" | found on buses {where}")
    except Exception:  # noqa: BLE001
      pass

  exact_match = True
  source = car.CarParams.FingerprintSource.can

  # If FW query returns exactly 1 candidate, use it
  if len(fw_candidates) == 1:
    car_fingerprint = list(fw_candidates)[0]
    source = car.CarParams.FingerprintSource.fw
    exact_match = exact_fw_match

  if fixed_fingerprint:
    car_fingerprint = fixed_fingerprint
    source = car.CarParams.FingerprintSource.fixed

  cloudlog.event("fingerprinted", car_fingerprint=car_fingerprint,
                 source=source, fuzzy=not exact_match, fw_count=len(car_fw))
  return car_fingerprint, finger, vin, car_fw, source, exact_match


def get_car(logcan, sendcan):
  candidate, fingerprints, vin, car_fw, source, exact_match = fingerprint(logcan, sendcan)

  if candidate is None:
    cloudlog.warning("car doesn't match any fingerprints: %r", fingerprints)
    candidate = "mock"

  ## apilot은 롱컨만 지원하니... 항상 켜주자~
  #Params().put_bool("ExperimentalLongitudinalEnabled", True)
  Params().put_bool("DisengageOnAccelerator", False)
  
  experimental_long = Params().get_bool("ExperimentalLongitudinalEnabled")

  selected_car = Params().get("SelectedCar")
  if selected_car:
    print ("SelectedCar = ", selected_car)
    candidate = selected_car.decode("utf-8")

  if candidate != "mock":
    # optech: the panda keeps the relay off while openpilot is not in control for non Hyundai / Kia cars (boardd)
    set_idle_passthrough(candidate)

  CarInterface, CarController, CarState = interfaces[candidate]
  CP = CarInterface.get_params(candidate, fingerprints, car_fw, experimental_long)
  CP.carVin = vin
  CP.carFw = car_fw
  CP.fingerprintSource = source
  CP.fuzzyFingerprint = not exact_match

  return CarInterface(CP, CarController, CarState), CP
