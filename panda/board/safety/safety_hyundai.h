#include "safety_hyundai_common.h"

const SteeringLimits HYUNDAI_STEERING_LIMITS = {
  .max_steer = 509,
  .max_rt_delta = 300, //112,
  .max_rt_interval = 250000,
  .max_rate_up = 30,
  .max_rate_down = 30,
  .driver_torque_allowance = 350,
  .driver_torque_factor = 2,
  .type = TorqueDriverLimited,

  // the EPS faults when the steering angle is above a certain threshold for too long. to prevent this,
  // we allow setting CF_Lkas_ActToi bit to 0 while maintaining the requested torque value for two consecutive frames
  .min_valid_request_frames = 89,
  .max_invalid_request_frames = 2,
  .min_valid_request_rt_interval = 810000,  // 810ms; a ~10% buffer on cutting every 90 frames
  .has_steer_req_tolerance = true,
};

const int HYUNDAI_MAX_ACCEL = 250;  // 1/100 m/s2
const int HYUNDAI_MIN_ACCEL = -400; // -350; // 1/100 m/s2

const CanMsg HYUNDAI_TX_MSGS[] = {
  {0x200, 0, 6},                            // comma pedal GAS_COMMAND, cars without SCC with a pedal only (tx hook)
  {593, 2, 8},                              // MDPS12, Bus 2
  {832, 0, 8},                              // LKAS11, Bus 0
  {1056, 0, 8},                             // SCC11, Bus 0
  {1057, 0, 8},                             // SCC12, Bus 0
  {1290, 0, 8},                             // SCC13, Bus 0
  {905, 0, 8},                              // SCC14, Bus 0
  {909, 0, 8},                              // FCA11 Bus 0
  {1155, 0, 8},                             // FCA12 Bus 0
  {1157, 0, 4},                             // LFAHDA_MFC, Bus 0
  {1186, 0, 8},                             // FRT_RADAR11, Bus 0
  {1265, 0, 4}, {1265, 2, 4},               // CLU11, Bus 0, 2
  {832, 1, 8}, {1265, 1, 4},                // LKAS11, CLU11 to the MDPS on bus 1 (MDPS 저속개조 only, tx hook)
  {1157, 0, 8},                             // LFAHDA_MFC 8 bytes: Kia Ray EV only (cars without SCC, tx hook)
  {2000, 0, 8},                             // radar UDS tester present: 공짜롱컨 only (HYUNDAI_PARAM_FREE_LONG, tx hook)
};

const CanMsg HYUNDAI_LONG_TX_MSGS[] = {
  {593, 2, 8},  // MDPS12, Bus 2
  {832, 0, 8},  // LKAS11 Bus 0
  {1265, 0, 4}, {1265, 2, 4},               // CLU11, Bus 0, 2
  {832, 1, 8}, {1265, 1, 4},                // LKAS11, CLU11 to the MDPS on bus 1 (MDPS 저속개조 only, tx hook)
  {1157, 0, 4}, // LFAHDA_MFC Bus 0
  {1056, 0, 8}, // SCC11 Bus 0
  {1057, 0, 8}, // SCC12 Bus 0
  {1290, 0, 8}, // SCC13 Bus 0
  {905, 0, 8},  // SCC14 Bus 0
  {1186, 0, 2}, // FRT_RADAR11 Bus 0
  {909, 0, 8},  // FCA11 Bus 0
  {1155, 0, 8}, // FCA12 Bus 0
  {2000, 0, 8}, // radar UDS TX addr Bus 0 (for radar disable)
};

const CanMsg HYUNDAI_CAMERA_SCC_TX_MSGS[] = {
  {593, 2, 8},                              // MDPS12, Bus 2
  {832, 0, 8},                              // LKAS11, Bus 0
  {1056, 0, 8},                             // SCC11, Bus 0
  {1057, 0, 8},                             // SCC12, Bus 0
  {1290, 0, 8},                             // SCC13, Bus 0
  {905, 0, 8},                              // SCC14, Bus 0
  {909, 0, 8},                              // FCA11 Bus 0
  {1155, 0, 8},                             // FCA12 Bus 0
  {1157, 0, 4},                             // LFAHDA_MFC, Bus 0
  {1186, 0, 8},                             // FRT_RADAR11, Bus 0
  {1265, 0, 4}, {1265, 2, 4},               // CLU11, Bus 0, 2
  {832, 1, 8}, {1265, 1, 4},                // LKAS11, CLU11 to the MDPS on bus 1 (MDPS 저속개조 only, tx hook)
 };

AddrCheckStruct hyundai_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{916, 0, 8, .check_checksum = true, .max_counter = 7U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{1057, 0, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 20000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_ADDR_CHECK_LEN (sizeof(hyundai_addr_checks) / sizeof(hyundai_addr_checks[0]))

AddrCheckStruct hyundai_cam_scc_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{916, 0, 8, .check_checksum = true, .max_counter = 7U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{1057, 2, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 20000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_CAM_SCC_ADDR_CHECK_LEN (sizeof(hyundai_cam_scc_addr_checks) / sizeof(hyundai_cam_scc_addr_checks[0]))

AddrCheckStruct hyundai_long_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{916, 0, 8, .check_checksum = true, .max_counter = 7U, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{1265, 0, 4, .check_checksum = false, .max_counter = 15U, .expected_timestep = 20000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_LONG_ADDR_CHECK_LEN (sizeof(hyundai_long_addr_checks) / sizeof(hyundai_long_addr_checks[0]))

// older hyundai models have less checks due to missing counters and checksums
AddrCheckStruct hyundai_legacy_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{916, 0, 8, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  //{.msg = {{1057, 0, 8, .check_checksum = true, .max_counter = 15U, .expected_timestep = 20000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_LEGACY_ADDR_CHECK_LEN (sizeof(hyundai_legacy_addr_checks) / sizeof(hyundai_legacy_addr_checks[0]))

// cars without SCC (Kia Ray EV, Porter II EV): no SCC message to wait for, and TCS13 may be missing (Porter)
AddrCheckStruct hyundai_non_scc_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .expected_timestep = 10000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_NON_SCC_ADDR_CHECK_LEN (sizeof(hyundai_non_scc_addr_checks) / sizeof(hyundai_non_scc_addr_checks[0]))

// ... with a comma pedal: its GAS_SENSOR (0x201, 50 Hz) must keep coming
AddrCheckStruct hyundai_non_scc_pedal_addr_checks[] = {
  {.msg = {{608, 0, 8, .check_checksum = true, .max_counter = 3U, .expected_timestep = 10000U},
           {881, 0, 8, .expected_timestep = 10000U}, { 0 }}},
  {.msg = {{902, 0, 8, .expected_timestep = 10000U}, { 0 }, { 0 }}},
  {.msg = {{0x201, 0, 6, .expected_timestep = 20000U}, { 0 }, { 0 }}},
};
#define HYUNDAI_NON_SCC_PEDAL_ADDR_CHECK_LEN (sizeof(hyundai_non_scc_pedal_addr_checks) / sizeof(hyundai_non_scc_pedal_addr_checks[0]))

// pedal state kept apart from gas_pressed / brake_pressed, which apilot clears for every Hyundai below
bool hyundai_pedal_gas_pressed = false;
bool hyundai_pedal_brake_pressed = false;
bool hyundai_pedal_tcs13_seen = false;

static uint8_t hyundai_pedal_checksum(CANPacket_t *msg) {
  uint8_t crc = 0xFFU;
  for (int i = 4; i >= 0; i--) {
    crc ^= GET_BYTE(msg, i);
    for (int j = 0; j < 8; j++) {
      crc = ((crc & 0x80U) != 0U) ? (uint8_t)((crc << 1U) ^ 0xD5U) : (uint8_t)(crc << 1U);
    }
  }
  return crc;
}

bool hyundai_legacy = false;

addr_checks hyundai_rx_checks = {hyundai_addr_checks, HYUNDAI_ADDR_CHECK_LEN};

static uint8_t hyundai_get_counter(CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t cnt;
  if (addr == 608) {
    cnt = (GET_BYTE(to_push, 7) >> 4) & 0x3U;
  } else if (addr == 902) {
    cnt = ((GET_BYTE(to_push, 3) >> 6) << 2) | (GET_BYTE(to_push, 1) >> 6);
  } else if (addr == 916) {
    cnt = (GET_BYTE(to_push, 1) >> 5) & 0x7U;
  } else if (addr == 1057) {
    cnt = GET_BYTE(to_push, 7) & 0xFU;
  } else if (addr == 1265) {
    cnt = (GET_BYTE(to_push, 3) >> 4) & 0xFU;
  } else {
    cnt = 0;
  }
  return cnt;
}

static uint8_t hyundai_get_checksum(CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t chksum;
  if (addr == 608) {
    chksum = GET_BYTE(to_push, 7) & 0xFU;
  } else if (addr == 902) {
    chksum = ((GET_BYTE(to_push, 7) >> 6) << 2) | (GET_BYTE(to_push, 5) >> 6);
  } else if (addr == 916) {
    chksum = GET_BYTE(to_push, 6) & 0xFU;
  } else if (addr == 1057) {
    chksum = GET_BYTE(to_push, 7) >> 4;
  } else {
    chksum = 0;
  }
  return chksum;
}

static uint8_t hyundai_compute_checksum(CANPacket_t *to_push) {
  int addr = GET_ADDR(to_push);

  uint8_t chksum = 0;
  if (addr == 902) {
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
      if ((addr == 916) && (i == 7)) {
        continue; // exclude
      }
      uint8_t b = GET_BYTE(to_push, i);
      if (((addr == 608) && (i == 7)) || ((addr == 916) && (i == 6)) || ((addr == 1057) && (i == 7))) {
        b &= (addr == 1057) ? 0x0FU : 0xF0U; // remove checksum
      }
      chksum += (b % 16U) + (b / 16U);
    }
    chksum = (16U - (chksum %  16U)) % 16U;
  }

  return chksum;
}

static int hyundai_rx_hook(CANPacket_t *to_push) {

  mdps_probe_rx(to_push);  // optech: MDPS12 on the car's own bus / car messages on bus 1 -> stop joining (safety_mdps_probe.h)

  bool valid = addr_safety_check(to_push, &hyundai_rx_checks,
                                 hyundai_get_checksum, hyundai_compute_checksum,
                                 hyundai_get_counter);

  int bus = GET_BUS(to_push);
  int addr = GET_ADDR(to_push);

  // SCC12 is on bus 2 for camera-based SCC cars, bus 0 on all others
  /*if (valid && (addr == 1057) && (((bus == 0 || bus == 2) && !hyundai_camera_scc) )) {
    // 2 bits: 13-14
    int cruise_engaged = (GET_BYTES(to_push, 0, 4) >> 13) & 0x3U;
    hyundai_common_cruise_state_check(cruise_engaged);
  }*/

  // comma pedal: the driver's pedal (raw tracks, StarPilot Ray firmware thresholds) and the brake, for the pedal command checks
  if (valid && hyundai_non_scc_pedal && (bus == 0)) {
    if (addr == 0x201) {
      const uint32_t track1 = ((uint32_t)GET_BYTE(to_push, 0) << 8) | GET_BYTE(to_push, 1);
      const uint32_t track2 = ((uint32_t)GET_BYTE(to_push, 2) << 8) | GET_BYTE(to_push, 3);
      hyundai_pedal_gas_pressed = (track1 > 272U) || (track2 > 513U);
    }
    if (addr == 916) {
      hyundai_pedal_tcs13_seen = true;
      hyundai_pedal_brake_pressed = GET_BIT(to_push, 55U) != 0U;
    }
    if ((addr == 881) && !hyundai_pedal_tcs13_seen) {
      hyundai_pedal_brake_pressed = GET_BYTE(to_push, 0) != 0U;  // E_EMS11 Brake_Pedal_Pos (Porter has no TCS13)
    }
  }

  // no SCC: like the SCC cars here (apilot keeps controls allowed), the wheel speed message stands in for SCC11
  if (valid && hyundai_non_scc && (bus == 0) && (addr == 902)) {
    hyundai_common_cruise_state_check(1);
  }

  if (valid && (addr == 1056)) { //  MainMode_ACC
    // 1 bits: 0
    int cruise_available = GET_BIT(to_push, 0U);
    hyundai_common_cruise_state_check(cruise_available);
  }

  // driver torque from MDPS12: on bus 1 when the MDPS is wired to the panda only (MDPS 저속개조)
  if (valid && (addr == 593) && (bus == (hyundai_mdps_bus1 ? 1 : 0))) {
    int torque_driver_new = ((int)(GET_BYTES(to_push, 0, 4) & 0x7ffU) - 982) * 0.4;
    // update array of samples
    update_sample(&torque_driver, torque_driver_new);
  }

  if (valid && (bus == 0)) {

    // ACC steering wheel buttons
    if (addr == 1265) {
      int cruise_button = GET_BYTE(to_push, 0) & 0x7U;
      int main_button = GET_BIT(to_push, 3U);
      hyundai_common_cruise_buttons_check(cruise_button, main_button);
    }

    // gas press, different for EV, hybrid, and ICE models
    if ((addr == 881) && hyundai_ev_gas_signal) {
      gas_pressed = (((GET_BYTE(to_push, 4) & 0x7FU) << 1) | GET_BYTE(to_push, 3) >> 7) != 0U;
    } else if ((addr == 881) && hyundai_hybrid_gas_signal) {
      gas_pressed = GET_BYTE(to_push, 7) != 0U;
    } else if ((addr == 608) && !hyundai_ev_gas_signal && !hyundai_hybrid_gas_signal) {
      gas_pressed = (GET_BYTE(to_push, 7) >> 6) != 0U;
    } else {
    }

    // sample wheel speed, averaging opposite corners
    if (addr == 902) {
      uint32_t front_left_speed = GET_BYTES(to_push, 0, 2) & 0x3FFFU;
      uint32_t rear_right_speed = GET_BYTES(to_push, 6, 2) & 0x3FFFU;
      vehicle_moving = (front_left_speed > HYUNDAI_STANDSTILL_THRSLD) || (rear_right_speed > HYUNDAI_STANDSTILL_THRSLD);
    }

    if (addr == 916) {
      brake_pressed = GET_BIT(to_push, 55U) != 0U;
    }

    gas_pressed = brake_pressed = false;

    bool stock_ecu_detected = (addr == 832);

    // If openpilot is controlling longitudinal we need to ensure the radar is turned off
    // Enforce by checking we don't see SCC12
    if (hyundai_longitudinal && (addr == 1057)) {
      stock_ecu_detected = true;
    }
    generic_rx_checks(stock_ecu_detected);
  }

  return valid;
}

uint32_t last_ts_lkas11_from_op = 0;
uint32_t last_ts_scc12_from_op = 0;
uint32_t last_ts_mdps12_from_op = 0;
uint32_t last_ts_fca11_from_op = 0;
uint32_t last_ts_clu11_mdps_from_op = 0;  // CLU11 openpilot sends to the MDPS on bus 1 (MDPS 저속개조)
uint32_t last_ts_lfahda_from_op = 0;      // LFAHDA_MFC openpilot sends (cars without SCC: fwd hook)

static int hyundai_tx_hook(CANPacket_t *to_send, bool longitudinal_allowed) {

  int tx = 1;
  int addr = GET_ADDR(to_send);
  int bus = GET_BUS(to_send);

  if (hyundai_longitudinal) {
    tx = msg_allowed(to_send, HYUNDAI_LONG_TX_MSGS, sizeof(HYUNDAI_LONG_TX_MSGS)/sizeof(HYUNDAI_LONG_TX_MSGS[0]));
  } else if (hyundai_camera_scc) {
    tx = msg_allowed(to_send, HYUNDAI_CAMERA_SCC_TX_MSGS, sizeof(HYUNDAI_CAMERA_SCC_TX_MSGS)/sizeof(HYUNDAI_CAMERA_SCC_TX_MSGS[0]));
  } else {
    tx = msg_allowed(to_send, HYUNDAI_TX_MSGS, sizeof(HYUNDAI_TX_MSGS)/sizeof(HYUNDAI_TX_MSGS[0]));
  }

  if (addr == 1056 && hyundai_auto_engage) {
      int mainModeACC = GET_BYTE(to_send, 0) & 0x1U;

      if (mainModeACC == 1) {
          controls_allowed = 1;
          hyundai_auto_engage = 0;
      }
  }

  // comma pedal command (StarPilot Ray pedal checks): only on a car without SCC with the pedal flag; enabled commands stay
  // in the calibrated range (track2 follows track1), disabled ones are all zero, and no throttle without controls allowed
  // or while the driver presses the gas or the brake
  if (addr == 0x200) {
    if (!hyundai_non_scc_pedal) {
      tx = 0;
    } else {
      const int track1 = (GET_BYTE(to_send, 0) << 8) | GET_BYTE(to_send, 1);
      const int track2 = (GET_BYTE(to_send, 2) << 8) | GET_BYTE(to_send, 3);
      const bool enabled = (GET_BYTE(to_send, 4) & 0x80U) != 0U;
      const int expected_track2 = 497 + (2 * (track1 - 264));
      bool violation = (GET_BYTE(to_send, 4) & 0x70U) != 0U;
      violation |= GET_BYTE(to_send, 5) != hyundai_pedal_checksum(to_send);
      if (enabled) {
        const int track1_max = hyundai_non_scc_pedal_strong ? 795 : 530;
        const int track2_max = hyundai_non_scc_pedal_strong ? 1572 : 1035;
        violation |= (track1 < 264) || (track1 > track1_max) || (track2 < 497) || (track2 > track2_max);
        violation |= ABS(track2 - expected_track2) > 40;
        violation |= !controls_allowed || hyundai_pedal_gas_pressed || hyundai_pedal_brake_pressed;
      } else {
        violation |= (track1 != 0) || (track2 != 0);
      }
      if (violation) {
        tx = 0;
      }
    }
  }

  // FCA11: Block any potential actuation
  if (addr == 909) {
    int CR_VSM_DecCmd = GET_BYTE(to_send, 1);
    int FCA_CmdAct = GET_BIT(to_send, 20U);
    int CF_VSM_DecCmdAct = GET_BIT(to_send, 31U);

    if ((CR_VSM_DecCmd != 0) || (FCA_CmdAct != 0) || (CF_VSM_DecCmdAct != 0)) {
      tx = 0;
      puts("violation[FCA11, 909]\n");
    }
  }

  // ACCEL: safety check
  if (addr == 1057) {
    int desired_accel_raw = (((GET_BYTE(to_send, 4) & 0x7U) << 8) | GET_BYTE(to_send, 3)) - 1023U;
    int desired_accel_val = ((GET_BYTE(to_send, 5) << 3) | (GET_BYTE(to_send, 4) >> 5)) - 1023U;

    //int aeb_decel_cmd = GET_BYTE(to_send, 2);
    //int aeb_req = GET_BIT(to_send, 54U);

    bool violation = 0;

    if (!longitudinal_allowed) {
      if ((desired_accel_raw != 0) || (desired_accel_val != 0)) {
          violation = 1;
      }
    }
    violation |= max_limit_check(desired_accel_raw, HYUNDAI_MAX_ACCEL, HYUNDAI_MIN_ACCEL);  
    violation |= max_limit_check(desired_accel_val, HYUNDAI_MAX_ACCEL, HYUNDAI_MIN_ACCEL);

    //violation |= (aeb_decel_cmd != 0);
    //violation |= (aeb_req != 0);

    if (violation) {
      tx = 0;
    }
  }

  // bus 1 (LKAS11 / CLU11 to the MDPS) only on a car with the MDPS 저속개조
  if ((bus == 1) && !hyundai_mdps_bus1) {
    tx = 0;
  }

  // the 8-byte LFAHDA_MFC (Kia Ray EV, like carrot) only on a car without SCC
  if ((addr == 1157) && (GET_LEN(to_send) == 8U) && !hyundai_non_scc) {
    tx = 0;
  }

  // LKA STEER: safety check (the bus 1 copy for the MDPS is the same message)
  if ((addr == 832) && (bus == 0)) {
    int desired_torque = ((GET_BYTES(to_send, 0, 4) >> 16) & 0x7ffU) - 1024U;
    bool steer_req = GET_BIT(to_send, 27U) != 0U;

    if (steer_torque_cmd_checks(desired_torque, steer_req, HYUNDAI_STEERING_LIMITS)) {
      //tx = 0;
      puts("violation[LKAS11, 832]\n");
    }
  }

  // the radar's UDS address outside the long mode (HYUNDAI_TX_MSGS): only for 공짜롱컨, as before for every other car
  if ((addr == 2000) && !hyundai_longitudinal && !hyundai_free_long) {
    tx = 0;
  }

  // UDS: Only tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00") allowed on diagnostics address
  if (addr == 2000) {
    if ((GET_BYTES(to_send, 0, 4) != 0x00803E02U) || (GET_BYTES(to_send, 4, 4) != 0x0U)) {
      tx = 0;
    }
  }

  // BUTTONS: used for resume spamming and cruise cancellation. Not the CLU11 for the MDPS on bus 1: a copy of the
  // car's own (its buttons as the driver presses them), only the speed changed
  if ((addr == 1265) && !hyundai_longitudinal && (bus != 1)) {
    int button = GET_BYTE(to_send, 0) & 0x7U;

    bool allowed_resume = (button == 1) && controls_allowed;
    bool allowed_set_decel = (button == 2) && controls_allowed;
    bool allowed_cancel = (button == 4) && cruise_engaged_prev;
    bool allowed_gap_dist = (button == 3) && controls_allowed;
    if (!(allowed_resume || allowed_set_decel || allowed_cancel || allowed_gap_dist)) {
      tx = 0;
    }
  }

  if(addr == 832)
    last_ts_lkas11_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  else if(addr == 1057)
    last_ts_scc12_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  else if(addr == 593)
    last_ts_mdps12_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  else if(addr == 909)
    last_ts_fca11_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  if ((addr == 1265) && (bus == 1)) {
    last_ts_clu11_mdps_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  }
  if (addr == 1157) {
    last_ts_lfahda_from_op = (tx == 0 ? 0 : microsecond_timer_get());
  }

  return tx;
}

static int hyundai_fwd_hook(int bus_num, CANPacket_t *to_fwd) {

  int bus_fwd = -1;
  int addr = GET_ADDR(to_fwd);

  uint32_t now = microsecond_timer_get();

  // forward cam to ccan and viceversa, except lkas cmd
  if (bus_num == 0) {
    bus_fwd = 2;

    if(addr == 593) {
      if(now - last_ts_mdps12_from_op < 200000) {
        bus_fwd = -1;
      }
    }
  }

  if (bus_num == 2) {
    bool is_lkas_msg = addr == 832;
    bool is_lfahda_msg = addr == 1157;
    bool is_scc_msg = addr == 1056 || addr == 1057 || addr == 1290 || addr == 905;
    bool is_fca_msg = addr == 909 || addr == 1155;

    bool block_msg = is_lkas_msg || is_lfahda_msg || is_scc_msg; //|| is_fca_msg;
    if (!block_msg) {
      bus_fwd = 0;
    }
    else {
      if(is_lkas_msg || is_lfahda_msg) {
        // cars without SCC only (Ray EV, Porter II EV, NON-SCC trims; optech 2026-11-29): the camera's LFAHDA_MFC is held
        // back only while openpilot sends its own, carrot's rule. The Ray's is 8 bytes and openpilot sends none, so the
        // old rule (held back while openpilot sends LKAS11, i.e. always) left the cluster without it: '차로 유지 보조
        // 시스템을 점검하십시오' even parked. Every other car keeps the LKAS11 rule.
        uint32_t last_ts = (is_lfahda_msg && hyundai_non_scc) ? last_ts_lfahda_from_op : last_ts_lkas11_from_op;
        if(now - last_ts >= 200000) {
          bus_fwd = 0;
        }
      }
      else if(is_scc_msg) {
        if(now - last_ts_scc12_from_op >= 400000)
          bus_fwd = 0;
      }
      else if(is_fca_msg) {
        if(now - last_ts_fca11_from_op >= 400000)
          bus_fwd = 0;
      }
    }
  }

  // MDPS 저속개조: the MDPS (bus 1) is cut from the car, so what the car and the camera send goes to it too, and what it
  // sends goes to the car and the camera. The car's CLU11 is held back from it while openpilot sends its own (speed shown
  // as 60 km/h at low speed); if openpilot stops sending, the car's goes through again.
  // 2026-12-03: held back for 0.4 s after openpilot's last one, like OPKR (20 of the car's 50 Hz CLU11). It was 0.1 s:
  // openpilot's CLU11 on a C2 comes irregularly (desk test: 9 - 44 a second instead of 50), so in a longer gap the car's
  // real low speed reached the MDPS between the 60 km/h ones - an MDPS 저속개조 refuses to steer below 60 km/h.
  if (hyundai_mdps_bus1 && !mdps_probe_loop()) {
    if (bus_num == 0) {
      bool op_clu11 = (addr == 1265) && (now - last_ts_clu11_mdps_from_op < 400000);
      if (!op_clu11) {
        bus_fwd = (bus_fwd == 2) ? 12 : 1;  // 12: to bus 1 and 2
      }
    }
    if (bus_num == 1) {
      bus_fwd = 20;  // to bus 2 and 0
      if ((addr == 593) && (now - last_ts_mdps12_from_op < 200000)) {
        bus_fwd = 0;  // openpilot sends its own MDPS12 to the camera
      }
    }
    if ((bus_num == 2) && (bus_fwd == 0)) {
      bus_fwd = 10;  // to bus 1 and 0 (blocked camera messages stay blocked for both)
    }
  }

  return bus_fwd;
}

static const addr_checks* hyundai_init(int16_t param) {
  hyundai_common_init(param);
  hyundai_legacy = false;

  if (hyundai_camera_scc) {
    hyundai_longitudinal = false;
  }

  if (hyundai_longitudinal) {
    hyundai_rx_checks = (addr_checks){hyundai_long_addr_checks, HYUNDAI_LONG_ADDR_CHECK_LEN};
  } else if (hyundai_camera_scc) {
    hyundai_rx_checks = (addr_checks){hyundai_cam_scc_addr_checks, HYUNDAI_CAM_SCC_ADDR_CHECK_LEN};
  } else {
    hyundai_rx_checks = (addr_checks){hyundai_addr_checks, HYUNDAI_ADDR_CHECK_LEN};
  }
  return &hyundai_rx_checks;
}

static const addr_checks* hyundai_legacy_init(int16_t param) {
  hyundai_common_init(param);
  hyundai_legacy = true;
  hyundai_longitudinal = false;
  hyundai_camera_scc = false;

  hyundai_pedal_gas_pressed = false;
  hyundai_pedal_brake_pressed = false;
  hyundai_pedal_tcs13_seen = false;
  if (hyundai_non_scc_pedal) {
    hyundai_rx_checks = (addr_checks){hyundai_non_scc_pedal_addr_checks, HYUNDAI_NON_SCC_PEDAL_ADDR_CHECK_LEN};
  } else if (hyundai_non_scc) {
    hyundai_rx_checks = (addr_checks){hyundai_non_scc_addr_checks, HYUNDAI_NON_SCC_ADDR_CHECK_LEN};
  } else {
    hyundai_rx_checks = (addr_checks){hyundai_legacy_addr_checks, HYUNDAI_LEGACY_ADDR_CHECK_LEN};
  }
  return &hyundai_rx_checks;
}

const safety_hooks hyundai_hooks = {
  .init = hyundai_init,
  .rx = hyundai_rx_hook,
  .tx = hyundai_tx_hook,
  .tx_lin = nooutput_tx_lin_hook,
  .fwd = hyundai_fwd_hook,
};

const safety_hooks hyundai_legacy_hooks = {
  .init = hyundai_legacy_init,
  .rx = hyundai_rx_hook,
  .tx = hyundai_tx_hook,
  .tx_lin = nooutput_tx_lin_hook,
  .fwd = hyundai_fwd_hook,
};
