import crcmod
from openpilot.selfdrive.car.hyundai.values import CAR, CHECKSUM, CAMERA_SCC_CAR

hyundai_checksum = crcmod.mkCrcFun(0x11D, initCrc=0xFD, rev=False, xorOut=0xdf)

def create_lkas11(packer, frame, car_fingerprint, apply_steer, steer_req,
                  torque_fault, lkas11, sys_warning, sys_state, enabled,
                  left_lane, right_lane,
                  left_lane_depart, right_lane_depart, ldws_car=False, stock_display=False, lka_icon=None,
                  noact_warning=False):
  # stock_display (optech-hkg 2026-11-26, K7 HEV tester): openpilot off and no warning -> keep the stock camera's
  # display fields (lane state, car icon, lane lines), so the cluster / HUD looks like the car without openpilot.
  # Before, a faint white car + lanes (SysState 1, FcwOpt_USM 1) showed on the HUD before SCC was set.
  # ... but a camera that reports 15 (= not available; the K5 2021 camera always does) has nothing to show:
  # forwarding it lit an amber lane icon on the K5 cluster, so then the values from before are sent
  if stock_display and int(lkas11["CF_Lkas_LdwsSysState"]) == 15:
    stock_display = False
  values = {s: lkas11[s] for s in [
    "CF_Lkas_LdwsActivemode",
    "CF_Lkas_LdwsSysState",
    "CF_Lkas_SysWarning",
    "CF_Lkas_LdwsLHWarning",
    "CF_Lkas_LdwsRHWarning",
    "CF_Lkas_HbaLamp",
    "CF_Lkas_FcwBasReq",
    "CF_Lkas_HbaSysState",
    "CF_Lkas_FcwOpt",
    "CF_Lkas_HbaOpt",
    "CF_Lkas_FcwSysState",
    "CF_Lkas_FcwCollisionWarning",
    "CF_Lkas_FusionState",
    "CF_Lkas_FcwOpt_USM",
    "CF_Lkas_LdwsOpt_USM",
  ]}
  if not stock_display:
    values["CF_Lkas_LdwsSysState"] = sys_state
  values["CF_Lkas_SysWarning"] = 3 if sys_warning else 0
  values["CF_Lkas_LdwsLHWarning"] = left_lane_depart
  values["CF_Lkas_LdwsRHWarning"] = right_lane_depart
  values["CR_Lkas_StrToqReq"] = apply_steer
  values["CF_Lkas_ActToi"] = steer_req
  values["CF_Lkas_ToiFlt"] = torque_fault  # seems to allow actuation on CR_Lkas_StrToqReq
  values["CF_Lkas_MsgCount"] = frame % 0x10

  lfa_mfa_car = car_fingerprint in (CAR.SONATA, CAR.PALISADE, CAR.KIA_NIRO_EV, CAR.KIA_NIRO_HEV_2021, CAR.SANTA_FE,
                         CAR.IONIQ_EV_2020, CAR.IONIQ_PHEV, CAR.KIA_SELTOS, CAR.ELANTRA_2021, CAR.GENESIS_G70_2020,
                         CAR.ELANTRA_HEV_2021, CAR.SONATA_HYBRID, CAR.KONA_EV, CAR.KONA_HEV, CAR.KONA_EV_2022,
                         CAR.SANTA_FE_2022, CAR.KIA_K5_2021, CAR.IONIQ_HEV_2022, CAR.SANTA_FE_HEV_2022,
                         CAR.SANTA_FE_PHEV_2022, CAR.KIA_STINGER_2022, CAR.KIA_K5_HEV_2020, CAR.KIA_CEED,
                         CAR.AZERA_6TH_GEN, CAR.AZERA_HEV_6TH_GEN, CAR.CUSTIN_1ST_GEN,
                         CAR.GRANDEUR_IG_FL, CAR.GRANDEUR_IG_FL_HEV, CAR.NEXO,
                         CAR.TUCSON_TL_SCC, CAR.KIA_SOUL_EV_SK3)  # optech: as optech-hkg send_lfa_mfa
  if lfa_mfa_car and stock_display:
    pass  # the stock camera's lane / car icon fields stay as they are
  elif lfa_mfa_car:
    values["CF_Lkas_LdwsActivemode"] = int(left_lane) + (int(right_lane) << 1)
    values["CF_Lkas_LdwsOpt_USM"] = 2

    # FcwOpt_USM 5 = Orange blinking car + lanes
    # FcwOpt_USM 4 = Orange car + lanes
    # FcwOpt_USM 3 = Green blinking car + lanes
    # FcwOpt_USM 2 = Green car + lanes
    # FcwOpt_USM 1 = White car + lanes
    # FcwOpt_USM 0 = No car + lanes
    values["CF_Lkas_FcwOpt_USM"] = 2 if enabled else 1

    # SysWarning 4 = keep hands on wheel
    # SysWarning 5 = keep hands on wheel (red)
    # SysWarning 6 = keep hands on wheel (red) + beep
    # Note: the warning is hidden while the blinkers are on
    values["CF_Lkas_SysWarning"] = 4 if sys_warning else 0

  # Likely cars lacking the ability to show individual lane lines in the dash
  elif car_fingerprint in (CAR.KIA_OPTIMA_G4, CAR.KIA_OPTIMA_G4_FL, CAR.KONA_NON_SCC):  # optech-hkg: Kona without SCC too
    # SysWarning 4 = keep hands on wheel + beep
    values["CF_Lkas_SysWarning"] = 4 if sys_warning else 0

    # SysState 0 = no icons
    # SysState 1-2 = white car + lanes
    # SysState 3 = green car + lanes, green steering wheel
    # SysState 4 = green car + lanes
    values["CF_Lkas_LdwsSysState"] = 3 if enabled else 1
    values["CF_Lkas_LdwsOpt_USM"] = 2  # non-2 changes above SysState definition

    # these have no effect
    values["CF_Lkas_LdwsActivemode"] = 0
    values["CF_Lkas_FcwOpt_USM"] = 0

  elif car_fingerprint == CAR.HYUNDAI_GENESIS:
    # This field is actually LdwsActivemode
    # Genesis and Optima fault when forwarding while engaged
    values["CF_Lkas_LdwsActivemode"] = 2

  # optech 토글 'LDWS 차량' (OPKR LdwsCarFix, optech-hkg): a car with lane departure warning only, no LKAS
  if ldws_car and not stock_display:
    values["CF_Lkas_LdwsOpt_USM"] = 3

  # KIA SOUL EV (SK3), carrot e5cf102 via optech-hkg: steering is on but the MDPS has not taken our torque for 1 s while
  # moving -> the car's own 'keep hands on wheel' cluster warning (display only; carcontroller SK3_NOACT_WARN_FRAMES)
  if noact_warning:
    values["CF_Lkas_SysWarning"] = 4

  # Kia Ray EV (HyundaiFlags.SEND_LFA_8BYTE, optech-hkg 2026-11-29): the cluster's LKA icon as carrot sets it (1 ready,
  # 2 openpilot on), not the camera's value (4 = orange car + lanes while someone else steers)
  if lka_icon is not None:
    values["CF_Lkas_FcwOpt_USM"] = lka_icon

  dat = packer.make_can_msg("LKAS11", 0, values)[2]

  if car_fingerprint in CHECKSUM["crc8"]:
    # CRC Checksum as seen on 2019 Hyundai Santa Fe
    dat = dat[:6] + dat[7:8]
    checksum = hyundai_checksum(dat)
  elif car_fingerprint in CHECKSUM["6B"]:
    # Checksum of first 6 Bytes, as seen on 2018 Kia Sorento
    checksum = sum(dat[:6]) % 256
  else:
    # Checksum of first 6 Bytes and last Byte as seen on 2018 Kia Stinger
    checksum = (sum(dat[:6]) + dat[7]) % 256

  values["CF_Lkas_Chksum"] = checksum

  return packer.make_can_msg("LKAS11", 0, values)


def create_clu11(packer, frame, clu11, button, car_fingerprint, camera_scc=False, next_counter=False):
  values = {s: clu11[s] for s in [
    "CF_Clu_CruiseSwState",
    "CF_Clu_CruiseSwMain",
    "CF_Clu_SldMainSW",
    "CF_Clu_ParityBit1",
    "CF_Clu_VanzDecimal",
    "CF_Clu_Vanz",
    "CF_Clu_SPEED_UNIT",
    "CF_Clu_DetentOut",
    "CF_Clu_RheostatLevel",
    "CF_Clu_CluInfo",
    "CF_Clu_AmpInfo",
    "CF_Clu_AliveCnt1",
  ]}
  values["CF_Clu_CruiseSwState"] = button
  # next_counter (optech, apilot): the counter right after the cluster's own message, so the SCC takes this one next
  values["CF_Clu_AliveCnt1"] = (int(clu11["CF_Clu_AliveCnt1"]) + 1) % 0x10 if next_counter else frame % 0x10
  # send buttons to camera on camera-scc based cars
  bus = 2 if (car_fingerprint in CAMERA_SCC_CAR or camera_scc) else 0
  return packer.make_can_msg("CLU11", bus, values)


def create_lfahda_mfc_8byte(lat_active):
  """Kia Ray EV: its 8-byte LFAHDA_MFC as carrot sends it (optech-hkg 2026-11-29, a tester's rlogs): HDA_USM 2, and while
  steering HDA_Icon_Wheel 1 + LFA_Icon_State 2 (green), otherwise all off. Raw bytes (our DBC has the 4-byte message)."""
  return [0x485, 0, bytes([2, 0, 0x10 if lat_active else 0, 2 if lat_active else 0, 0, 0, 0, 0]), 0]


def optech_hda_values(hda, blink, mode):
  """optech HKG > 카메라 구간 HUD 깜박임 (OptechHudBlink, 2026-12-04, optech-hkg's create_lfahda_mfc values): the car's HDA
  'AUTO' on the cluster / HUD. hda: 0 nothing, 1 '카메라 감속' handles the speed (AUTO lit), 2 slowing for a camera.
  blink: the 'off' half of the 1 Hz blink (the car controller leaves it False while stopped).
  mode: 0 'AUTO' and the HDA lane icon blink, 1 only 'AUTO' (HDA_Active; OPKR: 1 AUTO, 0 HDA) blinks, 2 no blink,
  3 사용 안 함 (spst's start value): {} = the message as before (HDA all 0)"""
  if mode not in (0, 1, 2):
    return {}
  blink_off = hda > 1 and blink and mode != 2
  icon_off = blink_off and mode == 0
  return {
    "HDA_USM": 2,
    "HDA_Active": 0 if blink_off else 1 if hda > 0 else 0,
    "HDA_Icon_State": 0 if icon_off else 2 if hda > 0 else 0,
    "HDA_VSetReq": 1 if hda > 0 else 0,
  }


def create_lfahda_mfc(packer, enabled, hda_set_speed=0, optech_hda=None):
  values = {
    "LFA_Icon_State": 2 if enabled else 0,
    "HDA_Active": 1 if hda_set_speed else 0,
    "HDA_Icon_State": 2 if hda_set_speed else 0,
    "HDA_VSetReq": hda_set_speed,
  }
  if optech_hda:  # optech_hda_values (카메라 구간 HUD 깜박임 on)
    values.update(optech_hda)
  return packer.make_can_msg("LFAHDA_MFC", 0, values)

def create_acc_commands(packer, enabled, accel, upper_jerk, idx, lead_visible, set_speed, stopping, long_override, use_fca):
  commands = []

  scc11_values = {
    "MainMode_ACC": 1,
    "TauGapSet": 4,
    "VSetDis": set_speed if enabled else 0,
    "AliveCounterACC": idx % 0x10,
    "ObjValid": 1, # close lead makes controls tighter
    "ACC_ObjStatus": 1, # close lead makes controls tighter
    "ACC_ObjLatPos": 0,
    "ACC_ObjRelSpd": 0,
    "ACC_ObjDist": 1, # close lead makes controls tighter
    }
  commands.append(packer.make_can_msg("SCC11", 0, scc11_values))

  scc12_values = {
    "ACCMode": 2 if enabled and long_override else 1 if enabled else 0,
    "StopReq": 1 if stopping else 0,
    "aReqRaw": accel,
    "aReqValue": accel,  # stock ramps up and down respecting jerk limit until it reaches aReqRaw
    "CR_VSM_Alive": idx % 0xF,
  }

  # show AEB disabled indicator on dash with SCC12 if not sending FCA messages.
  # these signals also prevent a TCS fault on non-FCA cars with alpha longitudinal
  if not use_fca:
    scc12_values["CF_VSM_ConfMode"] = 1
    scc12_values["AEB_Status"] = 1  # AEB disabled

  scc12_dat = packer.make_can_msg("SCC12", 0, scc12_values)[2]
  scc12_values["CR_VSM_ChkSum"] = 0x10 - sum(sum(divmod(i, 16)) for i in scc12_dat) % 0x10

  commands.append(packer.make_can_msg("SCC12", 0, scc12_values))

  scc14_values = {
    "ComfortBandUpper": 0.0, # stock usually is 0 but sometimes uses higher values
    "ComfortBandLower": 0.0, # stock usually is 0 but sometimes uses higher values
    "JerkUpperLimit": upper_jerk, # stock usually is 1.0 but sometimes uses higher values
    "JerkLowerLimit": 5.0, # stock usually is 0.5 but sometimes uses higher values
    "ACCMode": 2 if enabled and long_override else 1 if enabled else 4, # stock will always be 4 instead of 0 after first disengage
    "ObjGap": 2 if lead_visible else 0, # 5: >30, m, 4: 25-30 m, 3: 20-25 m, 2: < 20 m, 0: no lead
  }
  commands.append(packer.make_can_msg("SCC14", 0, scc14_values))

  # Only send FCA11 on cars where it exists on the bus
  if use_fca:
    # note that some vehicles most likely have an alternate checksum/counter definition
    # https://github.com/commaai/opendbc/commit/9ddcdb22c4929baf310295e832668e6e7fcfa602
    fca11_values = {
      "CR_FCA_Alive": idx % 0xF,
      "PAINT1_Status": 1,
      "FCA_DrvSetStatus": 1,
      "FCA_Status": 1,  # AEB disabled
    }
    fca11_dat = packer.make_can_msg("FCA11", 0, fca11_values)[2]
    fca11_values["CR_FCA_ChkSum"] = hyundai_checksum(fca11_dat[:7])
    commands.append(packer.make_can_msg("FCA11", 0, fca11_values))

  return commands

def create_acc_opt(packer):
  commands = []

  scc13_values = {
    "SCCDrvModeRValue": 2,
    "SCC_Equip": 1,
    "Lead_Veh_Dep_Alert_USM": 2,
  }
  commands.append(packer.make_can_msg("SCC13", 0, scc13_values))

  # TODO: this needs to be detected and conditionally sent on unsupported long cars
  fca12_values = {
    "FCA_DrvSetState": 2,
    "FCA_USM": 1, # AEB disabled
  }
  commands.append(packer.make_can_msg("FCA12", 0, fca12_values))

  return commands

def create_acc_commands_scc2(packer, CS, enabled, accel, upper_jerk, idx, set_speed, stopping, long_override):
  """optech '롱컨' (SCC 롱컨 개조; optech-hkg create_acc_commands_mix_scc with sccBus 2, 2026-12-03).

  The radar keeps running behind the harness mod on the camera side. Its own SCC11 / SCC12 / SCC14 go to the car with
  openpilot's speed control written in, and the panda holds the radar's back meanwhile. The rest stays the radar's
  (lead object, gap, warnings), so the cluster shows what the radar sees. While the radar's SCC12 asks for emergency
  braking openpilot sends no SCC12: the panda lets the radar's own through then (openpilot may never send AEB)."""
  commands = []

  scc11 = dict(CS.scc11)
  scc11["MainMode_ACC"] = 1 if enabled or scc11["MainMode_ACC"] == 1 else 0
  scc11["VSetDis"] = set_speed if enabled else 0
  scc11["AliveCounterACC"] = idx % 0x10
  if enabled:
    scc11["SCCInfoDisplay"] = 0
    scc11["DriverAlertDisplay"] = 0
  commands.append(packer.make_can_msg("SCC11", 0, scc11))

  if not CS.radar_aeb:
    scc12 = dict(CS.scc12)
    scc12["ACCMode"] = 2 if enabled and long_override else 1 if enabled else 0
    scc12["StopReq"] = 1 if enabled and stopping else 0
    scc12["aReqRaw"] = accel if enabled else 0.
    scc12["aReqValue"] = accel if enabled else 0.
    scc12["CR_VSM_Alive"] = idx % 0xF
    scc12["CR_VSM_ChkSum"] = 0
    scc12_dat = packer.make_can_msg("SCC12", 0, scc12)[2]
    scc12["CR_VSM_ChkSum"] = 0x10 - sum(sum(divmod(i, 16)) for i in scc12_dat) % 0x10
    commands.append(packer.make_can_msg("SCC12", 0, scc12))

  if CS.scc14 is not None:
    scc14 = dict(CS.scc14)
    scc14["ComfortBandUpper"] = 0.
    scc14["ComfortBandLower"] = 0.
    scc14["JerkUpperLimit"] = upper_jerk
    scc14["JerkLowerLimit"] = 5.0
    if enabled:
      scc14["ACCMode"] = 2 if long_override else 1
    elif scc14["ACCMode"] in (1, 2):
      scc14["ACCMode"] = 4  # the radar's own cruise is never used: as the stock car after a disengage
    commands.append(packer.make_can_msg("SCC14", 0, scc14))

  return commands


def create_scc13_copy(packer, scc13):
  return packer.make_can_msg("SCC13", 0, scc13)


def create_frt_radar_opt(packer):
  frt_radar11_values = {
    "CF_FCA_Equip_Front_Radar": 1,
  }
  return packer.make_can_msg("FRT_RADAR11", 0, frt_radar11_values)


def create_clu11_to_mdps(packer, clu11, counter, speed):
  """optech MDPS 저속개조 (from optech-hkg, OPKR enabled_speed): a copy of the car's CLU11 for the MDPS on bus 1 with the
  speed replaced; its own alive counter (one step per message). The car's own copy keeps its buttons and speed."""
  values = dict(clu11)
  values["CF_Clu_Vanz"] = speed
  values["CF_Clu_AliveCnt1"] = counter
  return packer.make_can_msg("CLU11", 1, values)


def create_mdps12(packer, frame, mdps12):
  """optech MDPS 저속개조 (from optech-hkg, OPKR "send mdps12 to LKAS to prevent LKAS error"): the MDPS's MDPS12 for the
  camera with 'not taking torque' (ToiActive 0 / ToiUnavail 1): the MDPS now steers at low speed, which the stock camera
  must not see. The panda gives the camera this one instead of the real one while openpilot sends it."""
  values = dict(mdps12)
  values["CF_Mdps_ToiActive"] = 0
  values["CF_Mdps_ToiUnavail"] = 1
  values["CF_Mdps_MsgCount2"] = frame % 0x100
  values["CF_Mdps_Chksum2"] = 0

  dat = packer.make_can_msg("MDPS12", 2, values)[2]
  values["CF_Mdps_Chksum2"] = sum(dat) % 256

  return packer.make_can_msg("MDPS12", 2, values)
