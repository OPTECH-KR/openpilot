// ***** optech 2026-12-06: MDPS 저속개조 found by the panda itself, from power-on (from optech-hkg, OPKR way) *****
//
// Ported from optech-hkg panda/board/safety/safety_mdps_probe.h (hkg-dev 8299f4de7, car-tested 12-05 on 윤진상 Niro
// Hybrid 2018: 5 of 5 starts clean). The reasons for each rule are written there; in short:
//
// A Hyundai / Kia MDPS cut from the car's C-CAN and wired to the harness box (바오트레이드 style: RJ45 pins 2/4 = the
// panda's OBD-II lines; or the harness bus 1) talks only to the panda. The panda must ACK it and join it to the car
// (ESC's VSM11 handshake, CLU11 speed) from the first ms after power-on, or the cluster shows the FCA lamp and the
// wheel goes heavy. So:
//  - idle (silent / no output, before or without openpilot) on a board with OBD-II switching: bus 1 stays on the OBD-II
//    lines from boot (main.c mdps_probe_apply_can_mode); back to the harness lines when those lines carry car
//    messages (comma power on the car's OBD-II port), MDPS12 shows on bus 0 (an ordinary car), the MDPS was found on
//    the harness bus 1, or openpilot told the panda the car is another brand (mdps_probe_set_off, main_comms.h);
//  - fast join: the OBD-II lines carry ONLY MDPS12 / MDPS11 / SAS11, 2 MDPS frames there (MDPS12 among them, live),
//    bus 0 live with a Hyundai / Kia id and 3 bus-0 frames since the first MDPS frame, no MDPS12 / MDPS11 on bus 0;
//  - old rule: 20 MDPS frames on the OBD-II lines once bus 0 showed CLU11 + WHL_SPD11 + EMS;
//  - harness bus 1: 20 MDPS frames there (no L-CAN 1296 / 524, no car message) once bus 0 settled for 0.5 s;
//  - MDPS12 / MDPS11 on bus 0 at any time -> an ordinary car: never (and no longer) joined.
//
// spst differences (newer comma panda): the panda boots in SILENT (all CAN controllers silent) and goes back to
// SILENT when openpilot's heartbeat stops. The MDPS needs the panda's ACK on bus 1 and the join needs bus 0 to send,
// so in SILENT those two controllers stay live while the panda looks (bus 1 on the OBD-II lines, nothing decided)
// and after it found the MDPS (main.c mdps_probe_silent_mask). An ordinary Hyundai / Kia shows MDPS12 on bus 0
// within 10 ms and is silent again from the next tick; another brand once openpilot named it (boardd sends
// NOOUTPUT with param bit 0 = OptechMdpsProbeOff).
// The panda reports when it joined in pandaState.gmlanSendErrs (no GMLAN on a comma two; mdps_probe_report below).
// Included at the end of safety.h (after the safety globals and the Hyundai flags); declared in safety_declarations.h.

bool mdps_probe_obd = false;         // MDPS on the OBD-II lines
bool mdps_probe_bus1 = false;        // MDPS on the harness bus 1
bool mdps_probe_car = false;         // MDPS12 / MDPS11 on bus 0: an ordinary car
bool mdps_probe_lcan = false;        // L-CAN on the harness bus 1: no MDPS bus there
bool mdps_probe_obd_carbus = false;  // car messages on the OBD-II lines: they are the car's bus, no MDPS line
bool mdps_probe_bus1_carbus = false; // car messages on the harness bus 1
bool mdps_probe_obd_lines = false;   // where bus 1 is now (main.c mdps_probe_apply_can_mode)
bool mdps_probe_off = false;         // openpilot named another brand (main_comms.h, NOOUTPUT param bit 0): never look
bool mdps_probe_clu11 = false;       // Hyundai CAN on bus 0 ...
bool mdps_probe_whl = false;
bool mdps_probe_ems = false;
bool mdps_probe_waiting = false;     // ... all three seen (since mdps_probe_ts)
bool mdps_probe_settled = false;     // ... for 0.5 s
uint32_t mdps_probe_ts = 0;          // when bus 0 first showed all three
uint32_t mdps_probe_bus0_ts = 0;     // last bus 0 message
uint8_t mdps_probe_hits_obd = 0U;
uint8_t mdps_probe_hits_bus1 = 0U;
// fast join (OPKR speed): an OBD-II line with nothing but the MDPS on it
bool mdps_probe_obd_other = false;   // anything but MDPS12 / MDPS11 / SAS11 seen on the OBD-II lines
bool mdps_probe_obd_593 = false;     // MDPS12 / MDPS11 / SAS11 seen there
bool mdps_probe_obd_897 = false;
bool mdps_probe_obd_688 = false;
uint8_t mdps_probe_hits_fast = 0U;   // MDPS12 / MDPS11 there since the first one
uint16_t mdps_probe_bus0_cnt = 0U;   // bus 0 frames since then
uint32_t mdps_probe_fast_last = 0U;  // the last one (the line must be live at the join)
bool mdps_probe_hkg_id = false;      // a Hyundai / Kia id seen on bus 0 (the fast join's sign)
// for openpilot's log (mdps_probe_report): ms after the panda's power-on
uint32_t mdps_probe_first_ms = 0U;   // first MDPS12 / MDPS11 on bus 1 (0 = none yet)
uint32_t mdps_probe_join_ms = 0U;    // the panda joined it (0 = not by the panda)
uint8_t mdps_probe_how = 0U;         // 1 fast (MDPS-only line), 2 OBD-II lines after CLU11 + WHL_SPD11 + EMS, 3 harness bus 1

// main.c sets this to its board CAN mode switch (mdps_probe_board_can_mode); the PC tests / libpanda have no board
void (*mdps_probe_can_mode_hook)(void) = NULL;

static void mdps_probe_apply_can_mode(void) {
  if (mdps_probe_can_mode_hook != NULL) {
    mdps_probe_can_mode_hook();
  }
}

bool mdps_probe_found(void) {
  return (mdps_probe_obd || mdps_probe_bus1) && !mdps_probe_car;
}

static bool mdps_probe_obd_found(void) {
  return mdps_probe_obd && !mdps_probe_car;
}

// joining bus 1 to the car would loop: the MDPS is on the car's bus, or the line bus 1 is on carries car messages
bool mdps_probe_loop(void) {
  return mdps_probe_car || (mdps_probe_obd_lines ? mdps_probe_obd_carbus : mdps_probe_bus1_carbus);
}

static bool mdps_probe_allowed(void) {
  return !mdps_probe_off;
}

// main_comms.h: NOOUTPUT from boardd with param bit 0 = openpilot drives another brand here (OptechMdpsProbeOff).
// Sticky until the panda powers off; never turns off an MDPS already found (that car IS a Hyundai / Kia).
void mdps_probe_set_off(bool off) {
  if (off && !mdps_probe_found()) {
    mdps_probe_off = true;
  }
}

static bool mdps_probe_idle(void) {
  return (current_safety_mode == SAFETY_NOOUTPUT) || (current_safety_mode == SAFETY_SILENT);
}

// safety_defaults.h default_fwd_hook: join bus 0 <-> bus 1 in the modes with the relay off (idle, VIN / FW query)
bool mdps_probe_idle_join(void) {
  return mdps_probe_found() && !mdps_probe_loop() && (mdps_probe_idle() || (current_safety_mode == SAFETY_ELM327));
}

// bus 1 on the OBD-II lines for the current mode (main.c sets the board's CAN mode from this)
bool mdps_probe_wants_obd(void) {
  bool obd = false;
  if (mdps_probe_idle()) {
    // OPKR: the RJ45 2/4 line connected from boot, so an MDPS there always has the panda's ACK
    obd = mdps_probe_obd_found() ||
          (mdps_probe_allowed() && !mdps_probe_obd_carbus && !mdps_probe_bus1 && !mdps_probe_car);
  } else if (current_safety_mode == SAFETY_ELM327) {
    // param 0: openpilot's VIN / FW query on the OBD-II port (as before), but never away from an MDPS found on the
    // harness bus 1 (its wheel would go heavy during the query)
    obd = mdps_probe_obd_found() || ((current_safety_param == 0U) && !(mdps_probe_bus1 && !mdps_probe_car));
  } else if ((current_safety_mode == SAFETY_HYUNDAI) || (current_safety_mode == SAFETY_HYUNDAI_LEGACY)) {
    obd = hyundai_mdps_obd || mdps_probe_obd_found();
  } else if (current_safety_mode == SAFETY_MAZDA) {
    obd = true;  // as before
  } else {
    obd = false;  // other brands: as before
  }
  return obd;
}

// SILENT: keep bus 0 and bus 1 live while the panda looks (bus 1 on the OBD-II lines, nothing decided yet) and once
// it joined the MDPS (main.c mdps_probe_silent_mask)
bool mdps_probe_keep_live(void) {
  bool joined = mdps_probe_found() && !mdps_probe_loop();
  bool looking = mdps_probe_allowed() && mdps_probe_obd_lines && !mdps_probe_found() && !mdps_probe_car &&
                 !mdps_probe_obd_carbus;
  return joined || looking;
}

static void mdps_probe_restart(void) {
  mdps_probe_clu11 = false;
  mdps_probe_whl = false;
  mdps_probe_ems = false;
  mdps_probe_waiting = false;
  mdps_probe_settled = false;
  mdps_probe_hits_obd = 0U;
  mdps_probe_hits_bus1 = 0U;
  mdps_probe_obd_593 = false;
  mdps_probe_obd_897 = false;
  mdps_probe_obd_688 = false;
  mdps_probe_hits_fast = 0U;
  mdps_probe_bus0_cnt = 0U;
  mdps_probe_hkg_id = false;
  mdps_probe_first_ms = 0U;
}

static void mdps_probe_joined(uint8_t how, uint32_t now) {
  mdps_probe_how = how;
  mdps_probe_join_ms = MAX(now / 1000U, 1U);
}

// pandaState.gmlanSendErrs (main_comms.h; a comma two has no GMLAN): bit 31 = this report, 28-30 how it was joined
// (mdps_probe_how), 27 MDPS12 on bus 0 (ordinary car), 26 car messages on the OBD-II lines, 25 other ids there,
// 24 bus 1 on the OBD-II lines now, 12-23 first MDPS frame (10 ms after power-on, 4095 = later / none),
// 0-11 joined how long after that (10 ms, 4095 = not joined by the panda)
uint32_t mdps_probe_report(void) {
  uint32_t first = MIN(mdps_probe_first_ms / 10U, 4095U);
  uint32_t delay = 4095U;
  if ((mdps_probe_join_ms != 0U) && (mdps_probe_join_ms >= mdps_probe_first_ms)) {
    delay = MIN((mdps_probe_join_ms - mdps_probe_first_ms) / 10U, 4094U);
  }
  uint32_t r = 0x80000000U | ((uint32_t)(mdps_probe_how & 7U) << 28U) | (first << 12U) | delay;
  r |= mdps_probe_car ? (1UL << 27U) : 0U;
  r |= mdps_probe_obd_carbus ? (1UL << 26U) : 0U;
  r |= mdps_probe_obd_other ? (1UL << 25U) : 0U;
  r |= mdps_probe_obd_lines ? (1UL << 24U) : 0U;
  return r;
}

// fast join (OPKR speed), checked after every frame: an MDPS-only OBD-II line (MDPS12 or MDPS11 seen, 2 MDPS frames,
// live), bus 0 live with a Hyundai / Kia id on it, 3 bus-0 frames since the first MDPS frame and no MDPS12 / MDPS11 there
// 2026-12-22 (optech-hkg bffc040a7, K7 2016 canlog, confirmed in the car): this MDPS sends SAS11 + MDPS11 first and
// MDPS12 only after ESC's VSM11 handshake; ESC sent VSM11 4 times, then gave up -> waiting for MDPS12 joined late or
// never (canError at the start). So MDPS11 is enough now and SAS11 (5 bytes) counts as an MDPS-line frame too
static void mdps_probe_fast_join(uint32_t now, bool learn) {
  bool ready = learn && mdps_probe_obd_lines && mdps_probe_hkg_id && (mdps_probe_obd_593 || mdps_probe_obd_897) &&
               (mdps_probe_hits_fast >= 2U) && (mdps_probe_bus0_cnt >= 3U) &&
               !mdps_probe_obd && !mdps_probe_obd_carbus && !mdps_probe_obd_other && !mdps_probe_car;
  bool live = ready && (mdps_probe_bus0_ts != 0U) && (get_ts_elapsed(now, mdps_probe_bus0_ts) < 20000U) &&
              (get_ts_elapsed(now, mdps_probe_fast_last) < 20000U);  // bus 0 and the MDPS line both talking now
  if (live) {
    mdps_probe_obd = true;
    mdps_probe_bus1 = false;
    mdps_probe_joined(1U, now);
    mdps_probe_apply_can_mode();  // keep bus 1 there in every Hyundai mode too
  }
}

// safety.h safety_rx_hook, in SILENT / NOOUTPUT / ELM327 / HYUNDAI / HYUNDAI_LEGACY only
void mdps_probe_rx(const CANPacket_t *to_push) {
  int bus = GET_BUS(to_push);
  int addr = GET_ADDR(to_push);
  int len = GET_LEN(to_push);
  uint32_t now = microsecond_timer_get();
  bool mdps_msg = ((addr == 593) || (addr == 897)) && (len == 8);  // MDPS12 / MDPS11
  bool car_msg = (addr == 1265) || (addr == 902) || (addr == 608) || (addr == 881);  // CLU11 / WHL_SPD11 / EMS
  bool learn = mdps_probe_allowed() && (mdps_probe_idle() || (current_safety_mode == SAFETY_ELM327));

  if (bus == 0) {
    // the car was off for 3 s (a panda kept powered): learn bus 0 again at the next start, if nothing found
    if (!mdps_probe_found() && mdps_probe_waiting && (get_ts_elapsed(now, mdps_probe_bus0_ts) > 3000000U)) {
      mdps_probe_restart();
    }
    mdps_probe_bus0_ts = now;
    if ((mdps_probe_hits_fast > 0U) && (mdps_probe_bus0_cnt < 0xFFFFU)) {
      mdps_probe_bus0_cnt += 1U;
    }

    if (mdps_msg && !mdps_probe_car) {
      // the MDPS is on the car's own bus: an ordinary car (also when the OBD-II lines carry the car's C-CAN)
      mdps_probe_car = true;
      mdps_probe_obd = false;
      mdps_probe_bus1 = false;
      if (mdps_probe_obd_lines) {
        mdps_probe_apply_can_mode();  // idle: bus 1 back to the harness lines, as for every ordinary car
      }
    }
    if ((addr == 1265) && (len == 4)) {
      mdps_probe_clu11 = true;
    }
    if ((addr == 902) && (len == 8)) {
      mdps_probe_whl = true;
    }
    if (((addr == 608) || (addr == 881)) && (len == 8)) {
      mdps_probe_ems = true;
    }
    if ((((addr == 1265) || (addr == 356)) && (len == 4)) ||
        (((addr == 902) || (addr == 544) || (addr == 608) || (addr == 881)) && (len == 8))) {
      mdps_probe_hkg_id = true;  // CLU11 / VSM11 (4 bytes), WHL_SPD11 / ESP12 / EMS16 / E_EMS11 (8)
    }
    if (mdps_probe_clu11 && mdps_probe_whl && mdps_probe_ems) {
      if (!mdps_probe_waiting) {
        mdps_probe_waiting = true;
        mdps_probe_ts = now;
      } else if (!mdps_probe_settled && (get_ts_elapsed(now, mdps_probe_ts) > 500000U)) {
        mdps_probe_settled = true;
      } else {
      }
    }
  }

  bool seen = mdps_probe_waiting && !mdps_probe_car;     // bus 0: Hyundai CAN, no MDPS there so far
  bool watch = mdps_probe_settled && !mdps_probe_car;    // ... for 0.5 s (harness bus 1: more careful)

  if ((bus == 1) && mdps_msg && (mdps_probe_first_ms == 0U)) {
    mdps_probe_first_ms = MAX(now / 1000U, 1U);
  }

  if (bus == 1) {
    if (mdps_probe_obd_lines) {
      if (car_msg && !mdps_probe_obd_carbus) {
        // the OBD-II lines are the car's C-CAN (an ordinary car with comma power): never joined. Also after a join -
        // the panda never receives what it forwards itself, so car messages here mean a second path to the car.
        mdps_probe_obd_carbus = true;
        mdps_probe_obd = false;
        mdps_probe_apply_can_mode();  // idle: bus 1 back to the harness lines
      }
      // what the line holds: only MDPS12 / MDPS11 / SAS11 (an MDPS 저속개조 line) or anything else
      if (mdps_msg || ((addr == 688) && (len == 5))) {
        mdps_probe_obd_593 = mdps_probe_obd_593 || (addr == 593);
        mdps_probe_obd_897 = mdps_probe_obd_897 || (addr == 897);
        mdps_probe_obd_688 = mdps_probe_obd_688 || (addr == 688);
      } else {
        mdps_probe_obd_other = true;
      }
      // fast join: count the MDPS frames on an MDPS-only line (also before bus 0 talks; mdps_probe_fast_join decides);
      // SAS11 (688, 5 bytes) too since 2026-12-22 (the K7's MDPS line starts with SAS11 + MDPS11)
      if (learn && (mdps_msg || ((addr == 688) && (len == 5))) && !mdps_probe_obd && !mdps_probe_obd_carbus && !mdps_probe_obd_other && !mdps_probe_car) {
        if ((mdps_probe_hits_fast > 0U) && (get_ts_elapsed(now, mdps_probe_fast_last) > 1000000U)) {
          mdps_probe_hits_fast = 0U;  // the MDPS was silent 1 s (car off, panda kept powered): count this start anew
          mdps_probe_bus0_cnt = 0U;
        }
        mdps_probe_fast_last = now;
        if (mdps_probe_hits_fast < 255U) {
          mdps_probe_hits_fast += 1U;
        }
      }
      // MDPS12 / MDPS11 on the OBD-II lines: idle (from boot on), or openpilot's VIN / FW query (ELM327 param 0)
      if (learn && seen && mdps_msg && !mdps_probe_obd && !mdps_probe_obd_carbus) {
        mdps_probe_hits_obd += 1U;
        if (mdps_probe_hits_obd >= 20U) {  // 0.1 s of MDPS12 + MDPS11 with no car message among them
          mdps_probe_obd = true;
          mdps_probe_bus1 = false;
          mdps_probe_joined(2U, now);
          mdps_probe_apply_can_mode();  // keep bus 1 there in every Hyundai mode too
        }
      }
    } else {
      if ((addr == 1296) || (addr == 524)) {  // L-CAN on bus 1 (OPKR): no MDPS bus
        mdps_probe_lcan = true;
        mdps_probe_bus1 = false;
      }
      if (car_msg) {
        mdps_probe_bus1_carbus = true;
        mdps_probe_bus1 = false;
      }
      if (learn && watch && mdps_msg && !mdps_probe_bus1 && !mdps_probe_obd && !mdps_probe_lcan && !mdps_probe_bus1_carbus) {
        mdps_probe_hits_bus1 += 1U;
        if (mdps_probe_hits_bus1 >= 20U) {
          mdps_probe_bus1 = true;  // idle from now on: bus 1 on the harness lines (mdps_probe_wants_obd)
          mdps_probe_joined(3U, now);
        }
      }
    }
  }

  mdps_probe_fast_join(now, learn);
}
