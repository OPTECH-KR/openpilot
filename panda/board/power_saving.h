// WARNING: To stay in compliance with the SIL2 rules laid out in STM UM1840, we should never implement any of the available hardware low power modes.
// See rule: CoU_3

#define POWER_SAVE_STATUS_DISABLED 0
#define POWER_SAVE_STATUS_ENABLED 1

int power_save_status = POWER_SAVE_STATUS_DISABLED;

// optech: MDPS 저속개조 (safety/safety_mdps_probe.h, main.c; defined after this file is included)
bool mdps_probe_found(void);
bool mdps_probe_has_obd(void);

// optech 2026-11-30 (Niro Hybrid tester 희동이): openpilot asks for power save when the car is turned off, and power save
// turns off every transceiver but the two relay sides - also the MDPS line (bus 1: transceiver 2 on the harness lines, 4
// on the OBD-II lines). The device then shuts down, so at the next start the panda stayed in power save until openpilot
// was up again (~40 s): the MDPS was cut off from the car all that time and the radar latched '전방 충돌방지 보조 시스템
// 점검' (FCA fault) for the whole drive. With an MDPS found by the panda, its line stays on, so the panda joins the MDPS
// to the car from the first moment of the next start. No MDPS found (every other car): as before.
static void mdps_keep_line_on(bool power_save) {
  if (power_save && mdps_probe_found()) {
    current_board->enable_can_transceiver(2U, true);
    if (mdps_probe_has_obd()) {
      current_board->enable_can_transceiver(4U, true);
    }
  }
}

void set_power_save_state(int state) {

  bool is_valid_state = (state == POWER_SAVE_STATUS_ENABLED) || (state == POWER_SAVE_STATUS_DISABLED);
  if (is_valid_state && (state != power_save_status)) {
    bool enable = false;
    if (state == POWER_SAVE_STATUS_ENABLED) {
      puts("enable power savings\n");
      if (current_board->has_gps) {
        const char UBLOX_SLEEP_MSG[] = "\xb5\x62\x06\x04\x04\x00\x01\x00\x08\x00\x17\x78";
        uart_ring *ur = get_ring_by_number(1);
        for (unsigned int i = 0; i < sizeof(UBLOX_SLEEP_MSG) - 1U; i++) while (!putc(ur, UBLOX_SLEEP_MSG[i]));
      }
    } else {
      puts("disable power savings\n");
      if (current_board->has_gps) {
        const char UBLOX_WAKE_MSG[] = "\xb5\x62\x06\x04\x04\x00\x01\x00\x09\x00\x18\x7a";
        uart_ring *ur = get_ring_by_number(1);
        for (unsigned int i = 0; i < sizeof(UBLOX_WAKE_MSG) - 1U; i++) while (!putc(ur, UBLOX_WAKE_MSG[i]));
      }
      enable = true;
    }

    current_board->enable_can_transceivers(enable);
    mdps_keep_line_on(!enable);

    // Switch EPS/GPS
    if (enable) {
      current_board->set_gps_mode(GPS_ENABLED);
    } else {
      current_board->set_gps_mode(GPS_DISABLED);
    }

    if(current_board->has_hw_gmlan){
      // turn on GMLAN
      set_gpio_output(GPIOB, 14, enable);
      set_gpio_output(GPIOB, 15, enable);
    }

    if(current_board->has_lin){
      // turn on LIN
      set_gpio_output(GPIOB, 7, enable);
      set_gpio_output(GPIOA, 14, enable);
    }

    // Switch off IR when in power saving
    if(!enable){
      current_board->set_ir_power(0U);
    }

    power_save_status = state;
  }
}
