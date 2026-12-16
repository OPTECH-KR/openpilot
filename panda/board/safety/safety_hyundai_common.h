#ifndef SAFETY_HYUNDAI_COMMON_H
#define SAFETY_HYUNDAI_COMMON_H

const int HYUNDAI_PARAM_EV_GAS = 1;
const int HYUNDAI_PARAM_HYBRID_GAS = 2;
const int HYUNDAI_PARAM_LONGITUDINAL = 4;
const int HYUNDAI_PARAM_CAMERA_SCC = 8;
const int HYUNDAI_PARAM_ALT_LIMITS = 64; // TODO: shift this down with the rest of the common flags
const int HYUNDAI_PARAM_AUTO_ENGAGE = 128;
// no SCC, stock cruise control only (Kia Ray EV, Porter II EV); 256 / 512 are taken by CAN FD alt / angle steering
const int HYUNDAI_PARAM_NON_SCC = 1024;
// ... with a comma pedal (Ray EV / Porter II EV): openpilot sends GAS_COMMAND 0x200 (StarPilot Ray pedal checks)
const int HYUNDAI_PARAM_NON_SCC_PEDAL = 2048;
// ... Ray EV with carrot's strong pedal scaling (PR 570): command 0.70 is raw 795/1572 instead of 530/1035
const int HYUNDAI_PARAM_NON_SCC_PEDAL_STRONG = 4096;
// MDPS 저속개조 (optech 2026-11-29): the MDPS is cut from the car's C-CAN and wired to the panda bus 1 only (OPKR mdpsBus).
// The panda joins the two (car + camera <-> MDPS), takes the driver torque from bus 1, and openpilot sends LKAS11 and
// CLU11 (speed shown as 60 km/h below 60 while steering, so the MDPS steers at low speed) to bus 1
const int HYUNDAI_PARAM_MDPS_BUS1 = 8192;
// ... wired to the harness pins of the OBD-II lines: main.c keeps bus 1 in CAN_MODE_OBD_CAN2 in the Hyundai car modes
const int HYUNDAI_PARAM_MDPS_OBD = 16384;
// 공짜롱컨 (optech 2026-12-01, K7 Hybrid tester): openpilot long on a car without the SCC harness mod, the radar switched
// off by UDS at start and kept off with a 1 Hz tester present (0x7D0). The legacy mode never allowed 0x7D0, so the radar
// woke up after ~5 s and both sent SCC (cluster: cruise / FCA / auto hold unavailable). Only with this flag
const int HYUNDAI_PARAM_FREE_LONG = 32768;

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
bool hyundai_alt_limits = false;
bool hyundai_auto_engage = false;
bool hyundai_non_scc = false;
bool hyundai_non_scc_pedal = false;
bool hyundai_non_scc_pedal_strong = false;
bool hyundai_mdps_bus1 = false;
bool hyundai_mdps_obd = false;
bool hyundai_free_long = false;
uint8_t hyundai_last_button_interaction;  // button messages since the user pressed an enable button

void hyundai_common_init(uint16_t param) {
  hyundai_ev_gas_signal = GET_FLAG(param, HYUNDAI_PARAM_EV_GAS);
  hyundai_hybrid_gas_signal = !hyundai_ev_gas_signal && GET_FLAG(param, HYUNDAI_PARAM_HYBRID_GAS);
  hyundai_camera_scc = GET_FLAG(param, HYUNDAI_PARAM_CAMERA_SCC);
  hyundai_alt_limits = GET_FLAG(param, HYUNDAI_PARAM_ALT_LIMITS);

  hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;

#ifdef ALLOW_DEBUG
  hyundai_longitudinal = GET_FLAG(param, HYUNDAI_PARAM_LONGITUDINAL);
#else
  hyundai_longitudinal = false;
#endif
  hyundai_auto_engage = GET_FLAG(param, HYUNDAI_PARAM_AUTO_ENGAGE);
  hyundai_non_scc = GET_FLAG(param, HYUNDAI_PARAM_NON_SCC);
  hyundai_non_scc_pedal = hyundai_non_scc && GET_FLAG(param, HYUNDAI_PARAM_NON_SCC_PEDAL);
  hyundai_non_scc_pedal_strong = hyundai_non_scc_pedal && GET_FLAG(param, HYUNDAI_PARAM_NON_SCC_PEDAL_STRONG);
  // openpilot's flag, or the panda found the MDPS itself at power-on (safety_mdps_probe.h): keep it joined to the car
  hyundai_mdps_bus1 = GET_FLAG(param, HYUNDAI_PARAM_MDPS_BUS1) || mdps_probe_found();
  hyundai_mdps_obd = GET_FLAG(param, HYUNDAI_PARAM_MDPS_BUS1) && GET_FLAG(param, HYUNDAI_PARAM_MDPS_OBD);
  hyundai_free_long = GET_FLAG(param, HYUNDAI_PARAM_FREE_LONG);
}

void hyundai_common_cruise_state_check(const int cruise_engaged) {
  // some newer HKG models can re-enable after spamming cancel button,
  // so keep track of user button presses to deny engagement if no interaction

  // enter controls on rising edge of ACC and recent user button press, exit controls when ACC off
  if (!hyundai_longitudinal) {
    if (cruise_engaged && !cruise_engaged_prev && (hyundai_last_button_interaction < HYUNDAI_PREV_BUTTON_SAMPLES)) {
      controls_allowed = true;
    }

    //if (!cruise_engaged) {
    //  controls_allowed = false;
    //}
    controls_allowed = true;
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

  if (hyundai_longitudinal) {
    // enter controls on falling edge of resume or set
    bool set = (cruise_button != HYUNDAI_BTN_SET) && (cruise_button_prev == HYUNDAI_BTN_SET);
    bool res = (cruise_button != HYUNDAI_BTN_RESUME) && (cruise_button_prev == HYUNDAI_BTN_RESUME);
    if (set || res) {
      controls_allowed = true;
      // optech 2026-12-16 (Soul EV 12-08 / 12-15 '제어 판단 불일치'): cancel does not exit controls here (steering-only
      // rule), so after a full disengage controls_allowed stays on while main.c counts 1 Hz ticks of
      // controls_allowed && !heartbeat_engaged. A SET / RES within ~3 s then met the 3rd tick before openpilot's
      // heartbeat said engaged, and the panda dropped what the button had just allowed. Start the count again on the
      // button, like comma's reset on the rising edge of controls_allowed (which never happens here after a cancel)
      heartbeat_engaged_mismatches = 0U;
    }

    // exit controls on cancel press
    //if (cruise_button == HYUNDAI_BTN_CANCEL) {
    //  controls_allowed = false;
    //}

    cruise_button_prev = cruise_button;
  }
}

#endif
