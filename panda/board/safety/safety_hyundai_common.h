#ifndef SAFETY_HYUNDAI_COMMON_H
#define SAFETY_HYUNDAI_COMMON_H

const int HYUNDAI_PARAM_EV_GAS = 1;
const int HYUNDAI_PARAM_HYBRID_GAS = 2;
const int HYUNDAI_PARAM_LONGITUDINAL = 4;
const int HYUNDAI_PARAM_CAMERA_SCC = 8;
const int HYUNDAI_PARAM_CANFD_HDA2 = 16;
const int HYUNDAI_PARAM_ALT_LIMITS = 64; // TODO: shift this down with the rest of the common flags
// optech (optech-hkg / StarPilot): cars without SCC, only the regular cruise control (Kia Ray EV, Porter II EV and the
// trims without smart cruise). 32 / 128 are taken by the CAN FD modes.
const int HYUNDAI_PARAM_NON_SCC = 256;
// ... with a comma pedal: openpilot does the speed through GAS_COMMAND (0x200), engaged with SET / RES like op long
const int HYUNDAI_PARAM_NON_SCC_PEDAL = 512;
// ... Ray EV with carrot's strong pedal scaling (PR 570): command 0.70 is raw 795 / 1572 instead of 530 / 1035 (menu up to 1.00 = 1023 / 2033)
const int HYUNDAI_PARAM_NON_SCC_PEDAL_STRONG = 1024;
// ... and no TCS13 (Porter II EV): the brake comes from E_EMS11
const int HYUNDAI_PARAM_NON_SCC_NO_TCS = 2048;
// optech HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (2026-12-04, as optech-hkg): after the driver's brake took the
// speed control away while openpilot stays on (steering), openpilot may bring it back by itself (CAN with SCC, not
// the cars without SCC). Set only while one of those menus is on (selfdrive/car/hyundai/interface.py); without it
// nothing below changes. See hyundai_optech_resume_update
const int HYUNDAI_PARAM_OPTECH_RESUME = 4096;
// MDPS 저속개조 (optech 2026-12-06, from optech-hkg 2026-11-29..12-05): the MDPS is cut from the car's C-CAN and wired
// to the panda bus 1 only (OPKR mdpsBus). The panda joins the two (car + camera <-> MDPS), takes the driver torque from
// bus 1, and openpilot sends LKAS11 and CLU11 (speed shown as 60 km/h below 60 while steering, so the MDPS steers at
// low speed) to bus 1
const int HYUNDAI_PARAM_MDPS_BUS1 = 8192;
// ... wired to the harness pins of the OBD-II lines: bus 1 stays in CAN_MODE_OBD_CAN2 in the Hyundai car modes
const int HYUNDAI_PARAM_MDPS_OBD = 16384;
// optech 2026-12-13 (optech-hkg / carrot-wip 0a99089dc): K7 / K7 HEV / K9 / G90 - openpilot's MDPS12 copy (not taking
// torque) goes to the camera instead of the car's, or the camera sees the MDPS steer for openpilot and faults (LKAS /
// FCA warnings). The car's own MDPS12 (bus 0) is held back from the camera for 0.2 s after openpilot's
const int HYUNDAI_PARAM_MDPS12_CAM = 32768;
const uint32_t HYUNDAI_RESUME_ARM_WINDOW = 1000000U;  // us: the brake may show up to 1 s after controls went off

const uint8_t HYUNDAI_PREV_BUTTON_SAMPLES = 8;  // roughly 160 ms
const uint32_t HYUNDAI_STANDSTILL_THRSLD = 12;  // 0.375 kph

enum {
  HYUNDAI_BTN_NONE = 0,
  HYUNDAI_BTN_RESUME = 1,
  HYUNDAI_BTN_SET = 2,
  HYUNDAI_BTN_CANCEL = 4,
};

// common state
bool hyundai_ev_gas_signal = false;
bool hyundai_hybrid_gas_signal = false;
bool hyundai_longitudinal = false;
bool hyundai_camera_scc = false;
bool hyundai_canfd_hda2 = false;
bool hyundai_alt_limits = false;
bool hyundai_non_scc = false;
bool hyundai_non_scc_pedal = false;
bool hyundai_non_scc_pedal_strong = false;
bool hyundai_non_scc_no_tcs = false;
bool hyundai_optech_resume = false;
bool hyundai_mdps_bus1 = false;  // MDPS 저속개조 (HYUNDAI_PARAM_MDPS_BUS1, or found by the panda: safety_mdps_probe.h)
bool hyundai_mdps_obd = false;   // ... on the OBD-II lines (HYUNDAI_PARAM_MDPS_OBD)
bool hyundai_mdps12_cam = false; // MDPS12 to the camera without the MDPS 저속개조 (HYUNDAI_PARAM_MDPS12_CAM)
bool hyundai_resume_armed = false;      // controls went off with the brake while openpilot stayed on
bool hyundai_resume_blocked = true;     // the driver's CANCEL / cruise button, or openpilot off, since controls came on
bool hyundai_resume_allowed_prev = false;
uint32_t hyundai_resume_allowed_ts = 0;  // when controls were last allowed
uint8_t hyundai_last_button_interaction;  // button messages since the user pressed an enable button

uint16_t hyundai_canfd_crc_lut[256];

void hyundai_common_init(uint16_t param) {
  hyundai_ev_gas_signal = GET_FLAG(param, HYUNDAI_PARAM_EV_GAS);
  hyundai_hybrid_gas_signal = !hyundai_ev_gas_signal && GET_FLAG(param, HYUNDAI_PARAM_HYBRID_GAS);
  hyundai_camera_scc = GET_FLAG(param, HYUNDAI_PARAM_CAMERA_SCC);
  hyundai_canfd_hda2 = GET_FLAG(param, HYUNDAI_PARAM_CANFD_HDA2);
  hyundai_alt_limits = GET_FLAG(param, HYUNDAI_PARAM_ALT_LIMITS);
  hyundai_non_scc = GET_FLAG(param, HYUNDAI_PARAM_NON_SCC);
  hyundai_non_scc_pedal = hyundai_non_scc && GET_FLAG(param, HYUNDAI_PARAM_NON_SCC_PEDAL);
  hyundai_non_scc_pedal_strong = hyundai_non_scc_pedal && GET_FLAG(param, HYUNDAI_PARAM_NON_SCC_PEDAL_STRONG);
  hyundai_non_scc_no_tcs = hyundai_non_scc && GET_FLAG(param, HYUNDAI_PARAM_NON_SCC_NO_TCS);
  hyundai_optech_resume = !hyundai_non_scc && GET_FLAG(param, HYUNDAI_PARAM_OPTECH_RESUME);
  // openpilot's flag, or the panda found the MDPS itself at power-on (safety_mdps_probe.h): keep it joined to the car
  hyundai_mdps_bus1 = GET_FLAG(param, HYUNDAI_PARAM_MDPS_BUS1) || mdps_probe_found();
  hyundai_mdps_obd = GET_FLAG(param, HYUNDAI_PARAM_MDPS_BUS1) && GET_FLAG(param, HYUNDAI_PARAM_MDPS_OBD);
  hyundai_mdps12_cam = !hyundai_mdps_bus1 && GET_FLAG(param, HYUNDAI_PARAM_MDPS12_CAM);
  hyundai_resume_armed = false;
  hyundai_resume_blocked = true;
  hyundai_resume_allowed_prev = false;
  hyundai_resume_allowed_ts = 0;

  hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;

#ifdef ALLOW_DEBUG
  hyundai_longitudinal = GET_FLAG(param, HYUNDAI_PARAM_LONGITUDINAL);
#else
  hyundai_longitudinal = false;
#endif
}

void hyundai_common_cruise_state_check(const int cruise_engaged) {
  // some newer HKG models can re-enable after spamming cancel button,
  // so keep track of user button presses to deny engagement if no interaction

  // enter controls on rising edge of ACC and recent user button press, exit controls when ACC off
  // optech: ... or after a brake pause with HYUNDAI_PARAM_OPTECH_RESUME (openpilot's own RES / SET turned the SCC on)
  if (!hyundai_longitudinal) {
    if (cruise_engaged && !cruise_engaged_prev &&
        ((hyundai_last_button_interaction < HYUNDAI_PREV_BUTTON_SAMPLES) || hyundai_resume_armed)) {
      controls_allowed = true;
    }

    if (!cruise_engaged) {
      controls_allowed = false;
    }
    cruise_engaged_prev = cruise_engaged;
  }
}

void hyundai_common_cruise_buttons_check(const int cruise_button, const int main_button) {
  if ((cruise_button == HYUNDAI_BTN_RESUME) || (cruise_button == HYUNDAI_BTN_SET) || (cruise_button == HYUNDAI_BTN_CANCEL) ||
      (main_button != 0)) {
    hyundai_last_button_interaction = 0U;
  } else {
    hyundai_last_button_interaction = MIN(hyundai_last_button_interaction + 1U, HYUNDAI_PREV_BUTTON_SAMPLES);
  }

  // optech: the driver's CANCEL or cruise (main) button: no automatic comeback until controls come on again
  if ((cruise_button == HYUNDAI_BTN_CANCEL) || (main_button != 0)) {
    hyundai_resume_blocked = true;
    hyundai_resume_armed = false;
  }

  if (hyundai_longitudinal) {
    // enter controls on falling edge of resume or set
    bool set = (cruise_button != HYUNDAI_BTN_SET) && (cruise_button_prev == HYUNDAI_BTN_SET);
    bool res = (cruise_button != HYUNDAI_BTN_RESUME) && (cruise_button_prev == HYUNDAI_BTN_RESUME);
    if (set || res) {
      controls_allowed = true;
      // optech 2026-12-22 (optech-hkg 2789780a8, Soul EV '제어 판단 불일치'; StarPilot resets here too): after all off by
      // the cruise (main) button controls_allowed stays on (steering-only rule) while main.c counts 1 Hz ticks of
      // controls_allowed && !heartbeat_engaged. A SET / RES within ~3 s then met the 3rd tick before openpilot's
      // heartbeat said engaged, and the panda dropped what the button had just allowed: start the count again
      heartbeat_engaged_mismatches = 0U;
    }

    // exit controls on cancel press
    if (cruise_button == HYUNDAI_BTN_CANCEL) {
      controls_allowed = false;
    }

    cruise_button_prev = cruise_button;
  }
}

// optech HKG > 브레이크 후 다시 켜기 / 악셀로 다시 켜기 (HYUNDAI_PARAM_OPTECH_RESUME), after every bus 0 message (once
// generic_rx_checks has run). Controls that go off with the brake pressed (within 1 s, the SCC may go off first) while
// openpilot stays engaged (heartbeat) arm a comeback, unless the driver pressed CANCEL / the cruise button since
// controls came on. Armed:
//  - openpilot long: controls come back as soon as the brake is let go (openpilot decides when the speed control
//    really resumes; nothing moves without its commands, which keep the usual checks: no accel with the gas)
//  - stock SCC: openpilot's RES / SET may go to the car while the brake is off (hyundai_tx_hook), and the SCC coming on
//    then allows controls without the driver's own button (hyundai_common_cruise_state_check)
// CANCEL / the cruise button, openpilot off, or controls on again disarm it
bool hyundai_resume_tx_ok(void) {
  return hyundai_optech_resume && hyundai_resume_armed && !brake_pressed && !hyundai_longitudinal;
}

void hyundai_optech_resume_update(void) {
  if (!hyundai_optech_resume) {
    hyundai_resume_armed = false;
  } else if (controls_allowed) {
    if (!hyundai_resume_allowed_prev) {
      hyundai_resume_blocked = false;  // controls just came on: a new engagement
    }
    hyundai_resume_allowed_ts = microsecond_timer_get();
    hyundai_resume_armed = false;
  } else {
    if (!heartbeat_engaged) {
      hyundai_resume_blocked = true;
      hyundai_resume_armed = false;
    }
    uint32_t since_allowed = get_ts_elapsed(microsecond_timer_get(), hyundai_resume_allowed_ts);
    if (!hyundai_resume_blocked && brake_pressed && (since_allowed < HYUNDAI_RESUME_ARM_WINDOW)) {
      hyundai_resume_armed = true;
    }
    if (hyundai_resume_armed && hyundai_longitudinal && !brake_pressed) {
      controls_allowed = true;
      hyundai_resume_armed = false;
      hyundai_resume_allowed_ts = microsecond_timer_get();
    }
  }
  hyundai_resume_allowed_prev = controls_allowed;
}

uint32_t hyundai_common_canfd_compute_checksum(const CANPacket_t *to_push) {
  int len = GET_LEN(to_push);
  uint32_t address = GET_ADDR(to_push);

  uint16_t crc = 0;

  for (int i = 2; i < len; i++) {
    crc = (crc << 8U) ^ hyundai_canfd_crc_lut[(crc >> 8U) ^ GET_BYTE(to_push, i)];
  }

  // Add address to crc
  crc = (crc << 8U) ^ hyundai_canfd_crc_lut[(crc >> 8U) ^ ((address >> 0U) & 0xFFU)];
  crc = (crc << 8U) ^ hyundai_canfd_crc_lut[(crc >> 8U) ^ ((address >> 8U) & 0xFFU)];

  if (len == 24) {
    crc ^= 0x819dU;
  } else if (len == 32) {
    crc ^= 0x9f5bU;
  } else {

  }

  return crc;
}

#endif
