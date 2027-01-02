#include "safety_hyundai_common.h"

#define HYUNDAI_LIMITS(steer, rate_up, rate_down) { \
  .max_steer = (steer), \
  .max_rate_up = (rate_up), \
  .max_rate_down = (rate_down), \
  .max_rt_delta = 112, \
  .max_rt_interval = 250000, \
  .driver_torque_allowance = 50, \
  .driver_torque_factor = 2, \
  .type = TorqueDriverLimited, \
   /* the EPS faults when the steering angle is above a certain threshold for too long. to prevent this, */ \
   /* we allow setting CF_Lkas_ActToi bit to 0 while maintaining the requested torque value for two consecutive frames */ \
  .min_valid_request_frames = 89, \
  .max_invalid_request_frames = 2, \
  .min_valid_request_rt_interval = 810000,  /* 810ms; a ~10% buffer on cutting every 90 frames */ \
  .has_steer_req_tolerance = true, \
}

const SteeringLimits HYUNDAI_STEERING_LIMITS = HYUNDAI_LIMITS(384, 3, 7);
const SteeringLimits HYUNDAI_STEERING_LIMITS_ALT = HYUNDAI_LIMITS(270, 2, 3);

const LongitudinalLimits HYUNDAI_LONG_LIMITS = {
  .max_accel = 200,   // 1/100 m/s2
  .min_accel = -350,  // 1/100 m/s2
};

const CanMsg HYUNDAI_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 0, 4}, // CLU11 Bus 0
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
};

const CanMsg HYUNDAI_LONG_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 0, 4}, // CLU11 Bus 0
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
  {0x420, 0, 8}, // SCC11 Bus 0
  {0x421, 0, 8}, // SCC12 Bus 0
  {0x50A, 0, 8}, // SCC13 Bus 0
  {0x389, 0, 8}, // SCC14 Bus 0
  {0x4A2, 0, 2}, // FRT_RADAR11 Bus 0
  {0x38D, 0, 8}, // FCA11 Bus 0
  {0x483, 0, 8}, // FCA12 Bus 0
  {0x7D0, 0, 8}, // radar UDS TX addr Bus 0 (for radar disable)
};

// optech: no SCC + comma pedal: GAS_COMMAND instead of the SCC messages (CLU11 cancels the car's own cruise)
const CanMsg HYUNDAI_NON_SCC_PEDAL_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 0, 4}, // CLU11 Bus 0
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
  {0x485, 0, 8}, // LFAHDA_MFC 8 bytes Bus 0: Kia Ray EV (optech-hkg 2026-11-29, carrot)
  {0x200, 0, 6}, // comma pedal GAS_COMMAND Bus 0
};

// optech: no SCC, no pedal: HYUNDAI_TX_MSGS + the Kia Ray EV's 8-byte LFAHDA_MFC (only these cars may send it)
const CanMsg HYUNDAI_NON_SCC_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 0, 4}, // CLU11 Bus 0
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
  {0x485, 0, 8}, // LFAHDA_MFC 8 bytes Bus 0: Kia Ray EV (optech-hkg 2026-11-29, carrot)
};

const CanMsg HYUNDAI_CAMERA_SCC_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 2, 4}, // CLU11 Bus 2
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
};

// optech (optech-hkg SccConnectedBus2, 2026-12-03): SCC 롱컨 개조 - the radar's SCC is wired to the camera side (bus 2)
// and openpilot does the speed: it sends the radar's own SCC messages to the car with its accel (the radar's are held
// back in the fwd hook meanwhile). No radar UDS (the radar keeps running), no FCA: the radar's FCA (AEB) goes through.
const CanMsg HYUNDAI_SCC2_LONG_TX_MSGS[] = {
  {0x340, 0, 8}, // LKAS11 Bus 0
  {0x340, 1, 8}, // LKAS11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x4F1, 1, 4}, // CLU11 Bus 1: to the MDPS (MDPS 저속개조 only, tx hook)
  {0x251, 2, 8}, // MDPS12 Bus 2: to the camera (MDPS 저속개조 only, tx hook)
  {0x4F1, 0, 4}, // CLU11 Bus 0
  {0x485, 0, 4}, // LFAHDA_MFC Bus 0
  {0x420, 0, 8}, // SCC11 Bus 0
  {0x421, 0, 8}, // SCC12 Bus 0
  {0x50A, 0, 8}, // SCC13 Bus 0
  {0x389, 0, 8}, // SCC14 Bus 0
};

#define HYUNDAI_COMMON_RX_CHECKS(legacy)                                                                                              \
  {.msg = {{0x260, 0, 8, .check_checksum = true, .max_counter = 3U, .frequency = 100U},                                       \
           {0x371, 0, 8, .frequency = 100U}, { 0 }}},                                                                         \
  {.msg = {{0x386, 0, 8, .check_checksum = !(legacy), .max_counter = (legacy) ? 0U : 15U, .frequency = 100U}, { 0 }, { 0 }}}, \
  {.msg = {{0x394, 0, 8, .check_checksum = !(legacy), .max_counter = (legacy) ? 0U : 7U, .frequency = 100U}, { 0 }, { 0 }}},  \

#define HYUNDAI_SCC12_ADDR_CHECK(scc_bus)                                                                                  \
  {.msg = {{0x421, (scc_bus), 8, .check_checksum = true, .max_counter = 15U, .frequency = 50U}, { 0 }, { 0 }}}, \

RxCheck hyundai_rx_checks[] = {
   HYUNDAI_COMMON_RX_CHECKS(false)
   HYUNDAI_SCC12_ADDR_CHECK(0)
};

RxCheck hyundai_cam_scc_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(false)
  HYUNDAI_SCC12_ADDR_CHECK(2)
};

#define HYUNDAI_CLU11_ADDR_CHECK \
  {.msg = {{0x4F1, 0, 4, .check_checksum = false, .max_counter = 15U, .frequency = 50U}, { 0 }, { 0 }}},

RxCheck hyundai_long_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(false)
  // Use CLU11 (buttons) to manage controls allowed instead of SCC cruise state
  HYUNDAI_CLU11_ADDR_CHECK
};

// optech 2026-12-03: older models (legacy checks) with the SCC on the camera side (bus 2): SCC 롱컨 개조 harness, found on
// the road and remembered (OptechHkgCameraScc). Stock SCC: SCC12 from bus 2; openpilot long (SCC 롱컨 개조): buttons
RxCheck hyundai_legacy_cam_scc_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_SCC12_ADDR_CHECK(2)
};

RxCheck hyundai_legacy_scc2_long_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_CLU11_ADDR_CHECK
};

// older hyundai models have less checks due to missing counters and checksums
// optech: no SCC (legacy checks, no SCC12): the cruise state comes from EMS16 (gas cars, in the common checks), LABEL11
// (0x592, EVs) or E_CRUISE_CONTROL (0x595, hybrids) - StarPilot's non-SCC messages
#define HYUNDAI_NON_SCC_NO_TCS_RX_CHECKS                                                                       \
  {.msg = {{0x260, 0, 8, .check_checksum = true, .max_counter = 3U, .frequency = 100U},                       \
           {0x371, 0, 8, .frequency = 100U}, { 0 }}},                                                         \
  {.msg = {{0x386, 0, 8, .check_checksum = false, .max_counter = 0U, .frequency = 100U}, { 0 }, { 0 }}},      \

#define HYUNDAI_NON_SCC_EV_RX_CHECK \
  {.msg = {{0x592, 0, 8, .frequency = 10U}, { 0 }, { 0 }}},
#define HYUNDAI_NON_SCC_HEV_RX_CHECK \
  {.msg = {{0x595, 0, 8, .frequency = 10U}, { 0 }, { 0 }}},
// ... with a comma pedal: the buttons (SET / RES engage) and the pedal's GAS_SENSOR (0x201, 50 Hz)
#define HYUNDAI_NON_SCC_PEDAL_RX_CHECKS \
  {.msg = {{0x4F1, 0, 4, .check_checksum = false, .max_counter = 15U, .frequency = 50U}, { 0 }, { 0 }}}, \
  {.msg = {{0x201, 0, 6, .check_checksum = true, .max_counter = 15U, .frequency = 50U}, { 0 }, { 0 }}},

RxCheck hyundai_non_scc_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
};

RxCheck hyundai_non_scc_ev_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_NON_SCC_EV_RX_CHECK
};

RxCheck hyundai_non_scc_hev_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_NON_SCC_HEV_RX_CHECK
};

RxCheck hyundai_non_scc_ev_no_tcs_rx_checks[] = {
  HYUNDAI_NON_SCC_NO_TCS_RX_CHECKS
  HYUNDAI_NON_SCC_EV_RX_CHECK
};

RxCheck hyundai_non_scc_pedal_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_NON_SCC_PEDAL_RX_CHECKS
};

RxCheck hyundai_non_scc_pedal_no_tcs_rx_checks[] = {
  HYUNDAI_NON_SCC_NO_TCS_RX_CHECKS
  HYUNDAI_NON_SCC_PEDAL_RX_CHECKS
};

RxCheck hyundai_legacy_rx_checks[] = {
  HYUNDAI_COMMON_RX_CHECKS(true)
  HYUNDAI_SCC12_ADDR_CHECK(0)
};

bool hyundai_legacy = false;
// optech: SCC 롱컨 개조 (camera-side SCC + openpilot long, see HYUNDAI_SCC2_LONG_TX_MSGS)
bool hyundai_scc2_long = false;
// when openpilot last sent SCC11 / SCC12 (SCC 롱컨 개조: the radar's SCC is held back from the car for 0.4 s after it,
// like optech-hkg)
uint32_t last_ts_scc_from_op = 0;
// SCC 롱컨 개조: the radar's last SCC12 (camera side) asked for emergency braking (AEB). openpilot may never send that
// itself (tx hook), so then the radar's own SCC12 goes to the car (fwd hook) and its AEB brakes as on the stock car
bool hyundai_radar_aeb = false;


static uint8_t hyundai_get_counter(const CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t cnt = 0;
  if (addr == 0x260) {
    cnt = (GET_BYTE(to_push, 7) >> 4) & 0x3U;
  } else if (addr == 0x386) {
    cnt = ((GET_BYTE(to_push, 3) >> 6) << 2) | (GET_BYTE(to_push, 1) >> 6);
  } else if (addr == 0x394) {
    cnt = (GET_BYTE(to_push, 1) >> 5) & 0x7U;
  } else if (addr == 0x421) {
    cnt = GET_BYTE(to_push, 7) & 0xFU;
  } else if (addr == 0x4F1) {
    cnt = (GET_BYTE(to_push, 3) >> 4) & 0xFU;
  } else if (addr == 0x201) {
    cnt = GET_BYTE(to_push, 4) & 0xFU;  // comma pedal COUNTER_PEDAL
  } else {
  }
  return cnt;
}

static uint32_t hyundai_get_checksum(const CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t chksum = 0;
  if (addr == 0x260) {
    chksum = GET_BYTE(to_push, 7) & 0xFU;
  } else if (addr == 0x386) {
    chksum = ((GET_BYTE(to_push, 7) >> 6) << 2) | (GET_BYTE(to_push, 5) >> 6);
  } else if (addr == 0x394) {
    chksum = GET_BYTE(to_push, 6) & 0xFU;
  } else if (addr == 0x421) {
    chksum = GET_BYTE(to_push, 7) >> 4;
  } else if (addr == 0x201) {
    chksum = GET_BYTE(to_push, 5);  // comma pedal CHECKSUM_PEDAL
  } else {
  }
  return chksum;
}

// comma pedal CRC8 (poly 0xD5) over the first 5 bytes, as in selfdrive/car crc8_pedal
static uint8_t hyundai_pedal_checksum(const CANPacket_t *msg) {
  uint8_t crc = 0xFFU;
  for (int i = 4; i >= 0; i--) {
    crc ^= GET_BYTE(msg, i);
    for (int j = 0; j < 8; j++) {
      crc = ((crc & 0x80U) != 0U) ? (uint8_t)((crc << 1U) ^ 0xD5U) : (uint8_t)(crc << 1U);
    }
  }
  return crc;
}

static uint32_t hyundai_compute_checksum(const CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t chksum = 0;
  if (addr == 0x201) {
    chksum = hyundai_pedal_checksum(to_push);
  } else if (addr == 0x386) {
    // count the bits
    for (int i = 0; i < 8; i++) {
      uint8_t b = GET_BYTE(to_push, i);
      for (int j = 0; j < 8; j++) {
        uint8_t bit = 0;
        // exclude checksum and counter
        if (((i != 1) || (j < 6)) && ((i != 3) || (j < 6)) && ((i != 5) || (j < 6)) && ((i != 7) || (j < 6))) {
          bit = (b >> (uint8_t)j) & 1U;
        }
        chksum += bit;
      }
    }
    chksum = (chksum ^ 9U) & 15U;
  } else {
    // sum of nibbles
    for (int i = 0; i < 8; i++) {
      if ((addr == 0x394) && (i == 7)) {
        continue; // exclude
      }
      uint8_t b = GET_BYTE(to_push, i);
      if (((addr == 0x260) && (i == 7)) || ((addr == 0x394) && (i == 6)) || ((addr == 0x421) && (i == 7))) {
        b &= (addr == 0x421) ? 0x0FU : 0xF0U; // remove checksum
      }
      chksum += (b % 16U) + (b / 16U);
    }
    chksum = (16U - (chksum %  16U)) % 16U;
  }

  return chksum;
}

static void hyundai_rx_hook(const CANPacket_t *to_push) {
  int bus = GET_BUS(to_push);
  int addr = GET_ADDR(to_push);

  // SCC12 is on bus 2 for camera-based SCC cars, bus 0 on all others
  if (!hyundai_non_scc && (addr == 0x421) && (((bus == 0) && !hyundai_camera_scc) || ((bus == 2) && hyundai_camera_scc))) {
    // 2 bits: 13-14
    int cruise_engaged = (GET_BYTES(to_push, 0, 4) >> 13) & 0x3U;
    hyundai_common_cruise_state_check(cruise_engaged);
  }

  // optech SCC 롱컨 개조: does the radar's SCC12 ask for AEB (CR_VSM_DecCmd, AEB_CmdAct, CF_VSM_DecCmdAct)?
  if (hyundai_scc2_long && (bus == 2) && (addr == 0x421)) {
    hyundai_radar_aeb = (GET_BYTE(to_push, 2) != 0U) || GET_BIT(to_push, 54U) || GET_BIT(to_push, 1U);
  }

  // optech 2026-12-06 MDPS 저속개조: the driver torque comes from the MDPS on bus 1
  if ((addr == 0x251) && (bus == (hyundai_mdps_bus1 ? 1 : 0))) {
    int torque_driver_new = (GET_BYTES(to_push, 0, 2) & 0x7ffU) - 1024U;
    // update array of samples
    update_sample(&torque_driver, torque_driver_new);
  }

  if (bus == 0) {
    // ACC steering wheel buttons
    if (addr == 0x4F1) {
      int cruise_button = GET_BYTE(to_push, 0) & 0x7U;
      int main_button = GET_BIT(to_push, 3U);
      hyundai_common_cruise_buttons_check(cruise_button, main_button);
    }

    // gas press, different for EV, hybrid, and ICE models
    // optech: no SCC: the car's own cruise control (set with its SET button) engages openpilot (StarPilot non-SCC);
    // with a comma pedal openpilot does the speed and the buttons engage instead (hyundai_longitudinal)
    if (hyundai_non_scc && !hyundai_longitudinal) {
      if ((addr == 0x592) && hyundai_ev_gas_signal) {
        hyundai_common_cruise_state_check(GET_BIT(to_push, 35U));  // LABEL11 CC_Engaged
      } else if ((addr == 0x595) && hyundai_hybrid_gas_signal) {
        hyundai_common_cruise_state_check(GET_BIT(to_push, 51U));  // E_CRUISE_CONTROL CRUISE_LAMP_S
      } else if ((addr == 0x260) && !hyundai_ev_gas_signal && !hyundai_hybrid_gas_signal) {
        hyundai_common_cruise_state_check(GET_BIT(to_push, 26U));  // EMS16 CRUISE_LAMP_S
      } else {
      }
    }

    // comma pedal: the car's accelerator signal is openpilot's command, the driver's own pedal is in GAS_SENSOR
    // (raw tracks, StarPilot Ray pedal thresholds)
    if (hyundai_non_scc_pedal && (addr == 0x201)) {
      uint32_t track1 = (GET_BYTE(to_push, 0) << 8) | GET_BYTE(to_push, 1);
      uint32_t track2 = (GET_BYTE(to_push, 2) << 8) | GET_BYTE(to_push, 3);
      gas_pressed = (track1 > 272U) || (track2 > 513U);
    } else if (hyundai_non_scc_pedal && (addr == 0x371)) {
      // not the driver's pedal here
    } else if ((addr == 0x371) && hyundai_ev_gas_signal) {
      gas_pressed = (((GET_BYTE(to_push, 4) & 0x7FU) << 1) | GET_BYTE(to_push, 3) >> 7) != 0U;
    } else if ((addr == 0x371) && hyundai_hybrid_gas_signal) {
      gas_pressed = GET_BYTE(to_push, 7) != 0U;
    } else if ((addr == 0x260) && !hyundai_ev_gas_signal && !hyundai_hybrid_gas_signal) {
      gas_pressed = (GET_BYTE(to_push, 7) >> 6) != 0U;
    } else {
    }

    // sample wheel speed, averaging opposite corners
    if (addr == 0x386) {
      uint32_t front_left_speed = GET_BYTES(to_push, 0, 2) & 0x3FFFU;
      uint32_t rear_right_speed = GET_BYTES(to_push, 6, 2) & 0x3FFFU;
      vehicle_moving = (front_left_speed > HYUNDAI_STANDSTILL_THRSLD) || (rear_right_speed > HYUNDAI_STANDSTILL_THRSLD);
    }

    if ((addr == 0x394) && !hyundai_non_scc_no_tcs) {
      brake_pressed = ((GET_BYTE(to_push, 5) >> 5U) & 0x3U) == 0x2U;
    }
    // optech: no TCS13 (Porter II EV): E_EMS11 Brake_Pedal_Pos
    if ((addr == 0x371) && hyundai_non_scc_no_tcs) {
      brake_pressed = GET_BYTE(to_push, 0) != 0U;
    }

    bool stock_ecu_detected = (addr == 0x340);

    // If openpilot is controlling longitudinal we need to ensure the radar is turned off
    // Enforce by checking we don't see SCC12
    if (hyundai_longitudinal && (addr == 0x421)) {
      stock_ecu_detected = true;
    }
    generic_rx_checks(stock_ecu_detected);
    hyundai_optech_resume_update();  // optech HKG > 브레이크 후 다시 켜기 (HYUNDAI_PARAM_OPTECH_RESUME only)
  }
}

// optech (optech-hkg 2026-11-29): when openpilot last sent LFAHDA_MFC (cars without SCC: fwd hook)
uint32_t last_ts_lfahda_from_op = 0;
// optech 2026-12-06 MDPS 저속개조 (from optech-hkg): openpilot's CLU11 to the MDPS (bus 1) and MDPS12 to the camera
uint32_t last_ts_clu11_mdps_from_op = 0;
uint32_t last_ts_mdps12_from_op = 0;
// ... the LKAS11 copy for the MDPS must be the one just checked on bus 0 (same torque and request, allowed)
bool hyundai_mdps_lkas_ok = false;
int hyundai_mdps_lkas_torque = 0;
bool hyundai_mdps_lkas_req = false;

static bool hyundai_tx_hook(const CANPacket_t *to_send) {
  bool tx = true;
  int addr = GET_ADDR(to_send);
  int bus = GET_BUS(to_send);

  // optech 2026-12-06: bus 1 (LKAS11 / CLU11 to the MDPS) and MDPS12 to the camera only on a car with the MDPS 저속개조
  // (2026-12-13: MDPS12 to the camera also on K7 / K7 HEV / K9 / G90, HYUNDAI_PARAM_MDPS12_CAM)
  if (((bus == 1) || (addr == 0x251)) && !hyundai_mdps_bus1 && !((addr == 0x251) && hyundai_mdps12_cam)) {
    tx = false;
  }

  // optech: the 8-byte LFAHDA_MFC (Kia Ray EV, like carrot) only on a car without SCC
  if ((addr == 0x485) && (GET_LEN(to_send) == 8U) && !hyundai_non_scc) {
    tx = false;
  }
  if ((addr == 0x485) && tx) {
    last_ts_lfahda_from_op = microsecond_timer_get();
  }

  // FCA11: Block any potential actuation
  if (addr == 0x38D) {
    int CR_VSM_DecCmd = GET_BYTE(to_send, 1);
    int FCA_CmdAct = GET_BIT(to_send, 20U);
    int CF_VSM_DecCmdAct = GET_BIT(to_send, 31U);

    if ((CR_VSM_DecCmd != 0) || (FCA_CmdAct != 0) || (CF_VSM_DecCmdAct != 0)) {
      tx = false;
    }
  }

  // ACCEL: safety check
  if (addr == 0x421) {
    int desired_accel_raw = (((GET_BYTE(to_send, 4) & 0x7U) << 8) | GET_BYTE(to_send, 3)) - 1023U;
    int desired_accel_val = ((GET_BYTE(to_send, 5) << 3) | (GET_BYTE(to_send, 4) >> 5)) - 1023U;

    int aeb_decel_cmd = GET_BYTE(to_send, 2);
    int aeb_req = GET_BIT(to_send, 54U);

    bool violation = false;

    violation |= longitudinal_accel_checks(desired_accel_raw, HYUNDAI_LONG_LIMITS);
    violation |= longitudinal_accel_checks(desired_accel_val, HYUNDAI_LONG_LIMITS);
    violation |= (aeb_decel_cmd != 0);
    violation |= (aeb_req != 0);

    if (violation) {
      tx = false;
    } else {
      last_ts_scc_from_op = microsecond_timer_get();
    }
  }

  // optech SCC 롱컨 개조: openpilot's SCC11 (sent all the time, also while the radar's SCC12 has the AEB)
  if (addr == 0x420) {
    last_ts_scc_from_op = microsecond_timer_get();
  }

  // LKA STEER: safety check (on bus 0; the MDPS 저속개조 copy on bus 1 must be the one just checked)
  if ((addr == 0x340) && (bus == 0)) {
    int desired_torque = ((GET_BYTES(to_send, 0, 4) >> 16) & 0x7ffU) - 1024U;
    bool steer_req = GET_BIT(to_send, 27U) != 0U;

    const SteeringLimits limits = hyundai_alt_limits ? HYUNDAI_STEERING_LIMITS_ALT : HYUNDAI_STEERING_LIMITS;
    if (steer_torque_cmd_checks(desired_torque, steer_req, limits)) {
      tx = false;
    }
    hyundai_mdps_lkas_ok = tx;
    hyundai_mdps_lkas_torque = desired_torque;
    hyundai_mdps_lkas_req = steer_req;
  }
  if ((addr == 0x340) && (bus == 1)) {
    int desired_torque = ((GET_BYTES(to_send, 0, 4) >> 16) & 0x7ffU) - 1024U;
    bool steer_req = GET_BIT(to_send, 27U) != 0U;
    if (!hyundai_mdps_lkas_ok || (desired_torque != hyundai_mdps_lkas_torque) || (steer_req != hyundai_mdps_lkas_req)) {
      tx = false;
    }
  }

  // optech: comma pedal command (StarPilot Ray pedal checks): only with the pedal flag; an enabled command stays in the
  // calibrated range (track2 follows track1), a disabled one is all zero, and no throttle unless openpilot may do the
  // speed (controls allowed, no gas) and the brake is not pressed
  if (addr == 0x200) {
    if (!hyundai_non_scc_pedal) {
      tx = false;
    } else {
      int track1 = (GET_BYTE(to_send, 0) << 8) | GET_BYTE(to_send, 1);
      int track2 = (GET_BYTE(to_send, 2) << 8) | GET_BYTE(to_send, 3);
      bool enabled = (GET_BYTE(to_send, 4) & 0x80U) != 0U;
      int expected_track2 = 497 + (2 * (track1 - 264));
      // strong (Ray EV): the menu's 100 % (2027-01-02, was 795 / 1572 = 70 %); still under the driver's own full pedal
      int track1_max = hyundai_non_scc_pedal_strong ? 1023 : 530;
      int track2_max = hyundai_non_scc_pedal_strong ? 2033 : 1035;
      bool violation = (GET_BYTE(to_send, 4) & 0x70U) != 0U;
      violation |= GET_BYTE(to_send, 5) != hyundai_pedal_checksum(to_send);
      if (enabled) {
        violation |= (track1 < 264) || (track1 > track1_max) || (track2 < 497) || (track2 > track2_max);
        violation |= ABS(track2 - expected_track2) > 40;
        violation |= !get_longitudinal_allowed() || brake_pressed_prev;
      } else {
        violation |= (track1 != 0) || (track2 != 0);
      }
      if (violation) {
        tx = false;
      }
    }
  }

  // UDS: Only tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00") allowed on diagnostics address
  if (addr == 0x7D0) {
    if ((GET_BYTES(to_send, 0, 4) != 0x00803E02U) || (GET_BYTES(to_send, 4, 4) != 0x0U)) {
      tx = false;
    }
  }

  // BUTTONS: used for resume spamming and cruise cancellation. Not the CLU11 for the MDPS on bus 1: a copy of the
  // car's own (its buttons as the driver presses them), only the speed changed
  if ((addr == 0x4F1) && !hyundai_longitudinal && (bus != 1)) {
    int button = GET_BYTE(to_send, 0) & 0x7U;

    // optech HKG > 브레이크 후 다시 켜기: RES / SET also after a brake pause (HYUNDAI_PARAM_OPTECH_RESUME, brake off)
    bool resume_ok = controls_allowed || hyundai_resume_tx_ok();
    bool allowed_resume = (button == 1) && resume_ok;
    // optech: SET- too while engaged, to bring the stock cruise set speed down to the current speed after engaging
    bool allowed_set_decel = (button == 2) && resume_ok;
    bool allowed_cancel = (button == 4) && cruise_engaged_prev;
    if (!(allowed_resume || allowed_set_decel || allowed_cancel)) {
      tx = false;
    }
  }

  if ((addr == 0x4F1) && (bus == 1) && tx) {
    last_ts_clu11_mdps_from_op = microsecond_timer_get();
  }
  if ((addr == 0x251) && tx) {
    last_ts_mdps12_from_op = microsecond_timer_get();
  }

  return tx;
}

static int hyundai_fwd_hook(int bus_num, int addr) {

  int bus_fwd = -1;

  // forward cam to ccan and viceversa, except lkas cmd
  if (bus_num == 0) {
    bus_fwd = 2;
  }
  if ((bus_num == 2) && (addr != 0x340) && (addr != 0x485)) {
    bus_fwd = 0;
  }

  // optech (optech-hkg, 2026-12-03): openpilot does the speed -> the car must hear one SCC only
  bool is_scc_msg = (addr == 0x420) || (addr == 0x421) || (addr == 0x50A) || (addr == 0x389);
  if ((bus_num == 2) && is_scc_msg) {
    if (hyundai_scc2_long) {
      // SCC 롱컨 개조: the radar's SCC (camera side) is held back while openpilot sends its own (0.4 s after openpilot's
      // last SCC11 / SCC12, as optech-hkg); if openpilot stops sending, the radar's SCC reaches the car again. The
      // radar's SCC12 with AEB always goes through (openpilot does not send one then: carcontroller)
      bool op_sends = (microsecond_timer_get() - last_ts_scc_from_op) < 400000U;
      bool radar_aeb = (addr == 0x421) && hyundai_radar_aeb;
      if (op_sends && !radar_aeb) {
        bus_fwd = -1;
      }
    } else if (hyundai_longitudinal && !hyundai_camera_scc && !hyundai_non_scc) {
      // openpilot long with the radar switched off: no SCC belongs on the camera side. If one shows there, a radar is
      // wired there (SCC 롱컨 개조, not remembered yet): never let it reach the car next to openpilot's
      bus_fwd = -1;
    } else {
    }
  }

  // optech (optech-hkg 2026-11-29, a Kia Ray EV tester: '차로 유지 보조 시스템을 점검하십시오' on the cluster even
  // parked): cars without SCC only - the camera's LFAHDA_MFC is held back only while openpilot sends its own (carrot's
  // rule). Openpilot does not send one on every such car (the Ray's is 8 bytes), and the cluster warns without it.
  // Every other car keeps the camera's held back always.
  if ((bus_num == 2) && (addr == 0x485) && hyundai_legacy && hyundai_non_scc) {
    if ((microsecond_timer_get() - last_ts_lfahda_from_op) >= 200000U) {
      bus_fwd = 0;
    }
  }

  // optech 2026-12-13 K7 / K7 HEV / K9 / G90 (HYUNDAI_PARAM_MDPS12_CAM, optech-hkg hyundai_fwd_hook): the car's MDPS12
  // is held back from the camera for 0.2 s after openpilot's own; if openpilot stops sending, the car's goes through again
  if (hyundai_mdps12_cam && (bus_num == 0) && (addr == 0x251) &&
      ((microsecond_timer_get() - last_ts_mdps12_from_op) < 200000U)) {
    bus_fwd = -1;
  }

  // optech 2026-12-06 MDPS 저속개조 (optech-hkg, car-tested 12-05): the MDPS (bus 1) is cut from the car, so what the
  // car and the camera send goes to it too, and what it sends goes to the car and the camera. The car's CLU11 is held
  // back from it for 0.4 s after openpilot's own (speed shown as 60 km/h at low speed while steering; openpilot's comes
  // irregularly on a C2); openpilot's MDPS12 for the camera replaces the MDPS's for 0.2 s. Two buses: 12 = bus 1 and 2,
  // 20 = bus 2 and 0, 10 = bus 1 and 0 (drivers/bxcan.h).
  if (hyundai_mdps_bus1 && !mdps_probe_loop()) {
    uint32_t now = microsecond_timer_get();
    if (bus_num == 0) {
      bool op_clu11 = (addr == 0x4F1) && ((now - last_ts_clu11_mdps_from_op) < 400000U);
      if (!op_clu11) {
        bus_fwd = (bus_fwd == 2) ? 12 : 1;
      }
    }
    if (bus_num == 1) {
      bus_fwd = 20;
      if ((addr == 0x251) && ((now - last_ts_mdps12_from_op) < 200000U)) {
        bus_fwd = 0;  // openpilot sends its own MDPS12 to the camera
      }
    }
    if ((bus_num == 2) && (bus_fwd == 0)) {
      bus_fwd = 10;  // blocked camera messages (its LKAS11) stay blocked for both
    }
  }

  return bus_fwd;
}

static safety_config hyundai_init(uint16_t param) {
  hyundai_common_init(param);
  hyundai_legacy = false;

  // optech: camera-side SCC + openpilot long = SCC 롱컨 개조 (openpilot never asks for long on the cars whose camera
  // does the SCC itself, CAMERA_SCC_CAR)
  hyundai_scc2_long = hyundai_camera_scc && hyundai_longitudinal;
  hyundai_radar_aeb = false;
  last_ts_scc_from_op = 0;
  last_ts_clu11_mdps_from_op = 0;
  last_ts_mdps12_from_op = 0;
  hyundai_mdps_lkas_ok = false;

  safety_config ret;
  if (hyundai_scc2_long) {
    ret = BUILD_SAFETY_CFG(hyundai_long_rx_checks, HYUNDAI_SCC2_LONG_TX_MSGS);
  } else if (hyundai_longitudinal) {
    ret = BUILD_SAFETY_CFG(hyundai_long_rx_checks, HYUNDAI_LONG_TX_MSGS);
  } else if (hyundai_camera_scc) {
    ret = BUILD_SAFETY_CFG(hyundai_cam_scc_rx_checks, HYUNDAI_CAMERA_SCC_TX_MSGS);
  } else {
    ret = BUILD_SAFETY_CFG(hyundai_rx_checks, HYUNDAI_TX_MSGS);
  }
  return ret;
}

static safety_config hyundai_legacy_init(uint16_t param) {
  hyundai_common_init(param);
  hyundai_legacy = true;
  // optech 2026-12-03: older models may have the SCC on the camera side too (SCC 롱컨 개조 harness): it was always
  // switched off here, so the panda waited for SCC12 on bus 0 and never allowed controls on such a car
  if (hyundai_non_scc) {
    hyundai_camera_scc = false;
  }
  // ... and with openpilot long that is SCC 롱컨 개조 (the radar stays on; openpilot sends its SCC messages)
  hyundai_scc2_long = hyundai_camera_scc && hyundai_longitudinal;
  hyundai_radar_aeb = false;
  last_ts_scc_from_op = 0;
  last_ts_clu11_mdps_from_op = 0;
  last_ts_mdps12_from_op = 0;
  hyundai_mdps_lkas_ok = false;
  // optech: no SCC (optech-hkg's 11 cars, legacy checks): engage on the car's own cruise control; with a comma pedal
  // openpilot does the speed (SET / RES engage like op long, no SCC messages to send)
  hyundai_longitudinal = hyundai_non_scc_pedal || hyundai_scc2_long;
  enable_gas_interceptor = false;  // the pedal's gas is read here, not by the generic interceptor code
  safety_config ret;
  if (hyundai_scc2_long) {
    ret = BUILD_SAFETY_CFG(hyundai_legacy_scc2_long_rx_checks, HYUNDAI_SCC2_LONG_TX_MSGS);
  } else if (hyundai_camera_scc) {
    ret = BUILD_SAFETY_CFG(hyundai_legacy_cam_scc_rx_checks, HYUNDAI_CAMERA_SCC_TX_MSGS);
  } else if (hyundai_non_scc_pedal) {
    ret = hyundai_non_scc_no_tcs ? BUILD_SAFETY_CFG(hyundai_non_scc_pedal_no_tcs_rx_checks, HYUNDAI_NON_SCC_PEDAL_TX_MSGS)
                                 : BUILD_SAFETY_CFG(hyundai_non_scc_pedal_rx_checks, HYUNDAI_NON_SCC_PEDAL_TX_MSGS);
  } else if (hyundai_non_scc && hyundai_ev_gas_signal) {
    ret = hyundai_non_scc_no_tcs ? BUILD_SAFETY_CFG(hyundai_non_scc_ev_no_tcs_rx_checks, HYUNDAI_NON_SCC_TX_MSGS)
                                 : BUILD_SAFETY_CFG(hyundai_non_scc_ev_rx_checks, HYUNDAI_NON_SCC_TX_MSGS);
  } else if (hyundai_non_scc && hyundai_hybrid_gas_signal) {
    ret = BUILD_SAFETY_CFG(hyundai_non_scc_hev_rx_checks, HYUNDAI_NON_SCC_TX_MSGS);
  } else if (hyundai_non_scc) {
    ret = BUILD_SAFETY_CFG(hyundai_non_scc_rx_checks, HYUNDAI_NON_SCC_TX_MSGS);
  } else {
    ret = BUILD_SAFETY_CFG(hyundai_legacy_rx_checks, HYUNDAI_TX_MSGS);
  }
  return ret;
}

const safety_hooks hyundai_hooks = {
  .init = hyundai_init,
  .rx = hyundai_rx_hook,
  .tx = hyundai_tx_hook,
  // rick - keep it for legacy support
  .tx_lin = nooutput_tx_lin_hook,
  .fwd = hyundai_fwd_hook,
  .get_counter = hyundai_get_counter,
  .get_checksum = hyundai_get_checksum,
  .compute_checksum = hyundai_compute_checksum,
};

const safety_hooks hyundai_legacy_hooks = {
  .init = hyundai_legacy_init,
  .rx = hyundai_rx_hook,
  .tx = hyundai_tx_hook,
  // rick - keep it for legacy support
  .tx_lin = nooutput_tx_lin_hook,
  .fwd = hyundai_fwd_hook,
  .get_counter = hyundai_get_counter,
  .get_checksum = hyundai_get_checksum,
  .compute_checksum = hyundai_compute_checksum,
};
