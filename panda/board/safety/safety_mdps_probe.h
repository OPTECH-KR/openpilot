// ***** optech 2026-11-29: MDPS 저속개조 found by the panda itself, from power-on (OPKR way) *****
//
// A Hyundai / Kia MDPS cut from the car's C-CAN and wired to the harness box (바오트레이드 style: RJ45 pins 2/4 = CAN3 =
// the panda's OBD-II lines; or the harness bus 1) talks only to the panda.
//
// 2026-11-29 evening, 윤진상 Niro Hybrid on optech-hkg 72d70ce53: still nothing on the OBD-II lines, neither in the
// panda's 0.3 s look right after power-on nor in openpilot's VIN query (ELM327 param 0, 2 s) about 40 s later. OPKR_C2,
// which steers that car, does not look at all: its uno.h set_can_mode forces CAN_MODE_OBD_CAN2 always, so on a comma
// two bus 1 IS the RJ45 2/4 line from the panda's boot on and the MDPS has a partner (the panda's ACK) from its first
// frame. Ours left the line without anyone for the first moments (and tens of seconds) - an MDPS whose frames get no ACK
// at its start can stop talking. So now, like OPKR while the panda is idle:
//  - idle (no output / silent, before or without openpilot) on a board with OBD-II switching: bus 1 stays on the OBD-II
//    lines all the time, from boot (main.c mdps_probe_apply_can_mode); back to the harness lines only when those lines
//    carry car messages (comma power on the car's OBD-II port), MDPS12 shows on bus 0 (an ordinary car), the MDPS was
//    found on the harness bus 1, or openpilot keeps the car in relay passthrough (other brands);
//  - MDPS12 / MDPS11 on the OBD-II lines (20 frames, no car message there), once bus 0 has shown Hyundai CAN (CLU11
//    4 bytes + WHL_SPD11 + EMS16 / E_EMS11) without MDPS12 / MDPS11 -> mdps_probe_obd: bus 1 stays on the OBD-II lines
//    (idle / ELM327 / Hyundai modes) and car + camera <-> MDPS are joined (default_fwd_hook in safety_defaults.h, the
//    Hyundai modes in safety_hyundai.h);
//  - MDPS12 / MDPS11 on the harness bus 1 (no L-CAN 1296 / 524 there), bus 0 settled for 0.5 s -> mdps_probe_bus1;
//  - MDPS12 / MDPS11 on bus 0 at any time -> an ordinary car: never (and no longer) joined; car messages (CLU11 /
//    WHL_SPD11 / EMS) on the line where the MDPS shows -> that line is the car's own bus: never joined.
// Defined after the safety globals (current_safety_mode, Hyundai flags); declared in safety_defaults.h.

bool mdps_probe_obd = false;         // MDPS on the OBD-II lines
bool mdps_probe_bus1 = false;        // MDPS on the harness bus 1
bool mdps_probe_car = false;         // MDPS12 / MDPS11 on bus 0: an ordinary car
bool mdps_probe_lcan = false;        // L-CAN on the harness bus 1: no MDPS bus there
bool mdps_probe_obd_carbus = false;  // car messages on the OBD-II lines: they are the car's bus, no MDPS line
bool mdps_probe_bus1_carbus = false; // car messages on the harness bus 1
bool mdps_probe_obd_lines = false;   // where bus 1 is now (main.c mdps_probe_apply_can_mode)
bool mdps_probe_clu11 = false;       // Hyundai CAN on bus 0 ...
bool mdps_probe_whl = false;
bool mdps_probe_ems = false;
bool mdps_probe_waiting = false;     // ... all three seen (since mdps_probe_ts)
bool mdps_probe_settled = false;     // ... for 0.5 s
uint32_t mdps_probe_ts = 0;          // when bus 0 first showed all three
uint32_t mdps_probe_bus0_ts = 0;     // last bus 0 message
uint8_t mdps_probe_hits_obd = 0U;
uint8_t mdps_probe_hits_bus1 = 0U;

// main.c: the board and the relay setting
bool mdps_probe_has_obd(void);       // the board can put bus 1 on the OBD-II lines
bool mdps_probe_allowed(void);       // not a car openpilot leaves in relay passthrough (other brands)
void mdps_probe_apply_can_mode(void);

bool mdps_probe_found(void) {
  return (mdps_probe_obd || mdps_probe_bus1) && !mdps_probe_car;
}

bool mdps_probe_obd_found(void) {
  return mdps_probe_obd && !mdps_probe_car;
}

// joining bus 1 to the car would loop: the MDPS is on the car's bus, or the line bus 1 is on carries car messages
bool mdps_probe_loop(void) {
  return mdps_probe_car || (mdps_probe_obd_lines ? mdps_probe_obd_carbus : mdps_probe_bus1_carbus);
}

static bool mdps_probe_idle(void) {
  return (current_safety_mode == SAFETY_NOOUTPUT) || (current_safety_mode == SAFETY_SILENT);
}

// bus 1 on the OBD-II lines for the current mode (main.c sets the board's CAN mode from this)
bool mdps_probe_wants_obd(void) {
  bool obd = false;
  if (mdps_probe_idle()) {
    // OPKR: the RJ45 2/4 line connected from boot, so an MDPS there always has the panda's ACK
    obd = mdps_probe_obd_found() ||
          (mdps_probe_allowed() && !mdps_probe_obd_carbus && !mdps_probe_bus1 && !mdps_probe_car);
  } else if (current_safety_mode == SAFETY_ELM327) {
    obd = (current_safety_param == 0) || mdps_probe_obd_found();  // param 0: openpilot's VIN / FW query
  } else if ((current_safety_mode == SAFETY_HYUNDAI) || (current_safety_mode == SAFETY_HYUNDAI_LEGACY)) {
    obd = hyundai_mdps_obd || mdps_probe_obd_found();
  } else {
    obd = false;  // other brands: as before
  }
  return obd;
}

static void mdps_probe_restart(void) {
  mdps_probe_clu11 = false;
  mdps_probe_whl = false;
  mdps_probe_ems = false;
  mdps_probe_waiting = false;
  mdps_probe_settled = false;
  mdps_probe_hits_obd = 0U;
  mdps_probe_hits_bus1 = 0U;
}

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

  if (bus == 1) {
    if (mdps_probe_obd_lines) {
      if (car_msg && !mdps_probe_obd_carbus) {
        // the OBD-II lines are the car's C-CAN (an ordinary car with comma power): never joined. Also after a join -
        // the panda never receives what it forwards itself, so car messages here mean a second path to the car.
        mdps_probe_obd_carbus = true;
        mdps_probe_obd = false;
        mdps_probe_apply_can_mode();  // idle: bus 1 back to the harness lines
      }
      // MDPS12 / MDPS11 on the OBD-II lines: idle (from boot on), or openpilot's VIN / FW query (ELM327 param 0)
      if (learn && seen && mdps_msg && !mdps_probe_obd && !mdps_probe_obd_carbus) {
        mdps_probe_hits_obd += 1U;
        if (mdps_probe_hits_obd >= 20U) {  // 0.1 s of MDPS12 + MDPS11 with no car message among them
          mdps_probe_obd = true;
          mdps_probe_bus1 = false;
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
        }
      }
    }
  }
}
