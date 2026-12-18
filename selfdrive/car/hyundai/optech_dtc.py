"""MDPS 저속개조 cars only (optech-hkg 2026-12-09 321621bd3, 희동이 Niro HEV 2018; spst 2026-12-13): the stored
trouble codes, read at every start.

From 12-08 on the Niro's ESC (TCS13 ACCEnable 3, 'SCC permanent fault, communication issue') and radar (SCC12
AEB_Failinfo / ACCFailInfo 3) faulted 2 - 7 minutes into a drive ('크루즈 장치 오류: 시동을 다시 거세요'), once
parked in P with openpilot off. The canlog keeps only 1 sample a second after 120 s, so what was lost cannot be seen;
the code the ESC stores with that fault names it (steering angle sensor, radar, engine ...).

What it does: once, in CarInterface.init - before ControlsReady, while the panda is still in ELM327 mode, the only
time it lets diagnostic messages out, and while it keeps the MDPS joined (safety_mdps_probe.h) - ask the ESC, the SCC
radar and the cluster (bus 0), the MDPS (bus 1) and the LKAS camera (bus 2) for their codes with UDS 0x19 02 FF in the
default session. Read only: no session change, nothing written or cleared. One line goes to diag.txt, which the drive
log zip carries (selfdrive/optech/drivelog.py). No ECU answering costs 0.2 s a bus. Never raises."""
import time

from panda.python.uds import get_dtc_num_as_str
from openpilot.selfdrive.car.isotp_parallel_query import IsoTpParallelQuery

READ_DTC_REQUEST = b'\x19\x02\xff'  # ReadDTCInformation, reportDTCByStatusMask, every status bit
ECUS = (  # (bus, request address, name in the diag line)
  (0, 0x7D1, "제동장치(ESC)"),
  (0, 0x7D0, "레이더(SCC)"),
  (0, 0x7C6, "계기판"),
  (1, 0x7D4, "MDPS"),
  (2, 0x7C4, "카메라(LKAS)"),
)
# ISO 14229 status bits worth showing (the 'not tested yet' ones are left out)
STATUS_BITS = ((0x01, "지금고장"), (0x02, "이번시동고장"), (0x04, "확인중"), (0x08, "저장됨"),
               (0x20, "지운뒤고장"), (0x80, "경고등"))


def status_text(status):
  names = [name for bit, name in STATUS_BITS if status & bit]
  return f"{'+'.join(names) or '-'} 0x{status:02X}"


def describe(dat):
  """One ECU's raw answer (the whole UDS response) -> its codes in words."""
  if not dat:
    return "응답 없음"
  if dat[0] == 0x7F:
    return f"거절(부정 응답 0x{dat[2]:02X})" if len(dat) > 2 else "거절"
  if dat[:2] != b'\x59\x02' or len(dat) < 3:
    return f"알 수 없는 응답 {dat.hex()}"
  codes = []
  for i in range(3, len(dat) - 3, 4):
    num = get_dtc_num_as_str(dat[i:i + 3])  # e.g. U012600: code U0126, failure type 00
    codes.append(f"{num[:5]}-{num[5:]}({status_text(dat[i + 3])})")
  text = "없음" if not codes else f"{len(codes)}개 " + " ".join(codes)
  rest = (len(dat) - 3) % 4
  return text + (f" (잘린 끝 {dat[-rest:].hex()})" if rest else "")


def read_trouble_codes(logcan, sendcan, timeout=0.2):
  """{name: answer in words} for every ECU in ECUS."""
  out = {}
  for bus in sorted({b for b, _, _ in ECUS}):
    ecus = [(addr, name) for b, addr, name in ECUS if b == bus]
    try:
      # empty expected answer: take whatever comes, a refusal (7F 19 ..) as well, to show it
      query = IsoTpParallelQuery(sendcan, logcan, bus, [addr for addr, _ in ecus], [READ_DTC_REQUEST], [b''])
      res = query.get_data(timeout)
    except Exception as e:  # noqa: BLE001
      res = {}
      out[f"bus{bus}"] = f"오류 {e}"
    for addr, name in ecus:
      out[name] = describe(res.get((addr, None)))
  return out


def log_trouble_codes(logcan, sendcan):
  try:
    from openpilot.selfdrive.optech.drivelog import diag_write
    t0 = time.monotonic()
    out = read_trouble_codes(logcan, sendcan)
    diag_write("고장 코드(시동 때 읽음, 읽기만): " + " | ".join(f"{k} {v}" for k, v in out.items()) +
               f" | {time.monotonic() - t0:.1f}초")
  except Exception:  # noqa: BLE001
    pass
