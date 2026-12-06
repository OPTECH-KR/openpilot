"""Device freeze watch for the drive record (optech 2026-12-06).

K5 JF tester: '기기 내부 통신 느림' turned openpilot off now and then. Every such moment in his records fell inside a
time when the drive record itself wrote nothing for 7-89 s, also before any recent change, with the device CPU at its
usual ~80 %: something stopped the whole device. This thread (inside the drive record process, drivelog.py) finds out
what. It wakes every second, reads /proc/stat and keeps the newest procLog (proclogd's per-process CPU, every 2 s, so
no process list of its own: reading 470 /proc/<pid>/stat files took 145 ms on a C2). When it was held up STALL_S or
more past its 1 s sleep, it writes one line to the diag file about that time:
  * CPU use of all cores and the share spent waiting for storage (iowait),
  * memory pages read back from storage (major page faults: memory running short), free memory, swap,
  * processes waiting for storage (count from /proc/stat, names of user processes in state D from procLog) and the
    processes that used the most CPU between the procLog before and the first one after.
It only reads and writes this one line: nothing in driving changes.
"""
import threading
import time

STALL_S = 3.0       # held up this long past the 1 s sleep -> one line
MIN_LINE_S = 10.0   # at most one line this often
AFTER_WAIT_S = 3.0  # wait this long for the first procLog after a freeze
STATE_D = ord("D")


def read_cpu():
  """(busy, iowait, total) jiffies of all CPUs together and the processes blocked on storage now (/proc/stat)"""
  busy = iow = total = 0
  blocked = -1
  with open("/proc/stat") as f:
    for line in f:
      if line.startswith("cpu "):
        v = [int(x) for x in line.split()[1:9]]
        iow = v[4] if len(v) > 4 else 0
        total = sum(v)
        busy = total - v[3] - iow
      elif line.startswith("procs_blocked"):
        blocked = int(line.split()[1])
  return busy, iow, total, blocked


def read_meminfo():
  """(available MB, swap used MB)"""
  info = {}
  with open("/proc/meminfo") as f:
    for line in f:
      k, _, v = line.partition(":")
      try:
        info[k] = int(v.split()[0])
      except (IndexError, ValueError):
        pass
  avail = info.get("MemAvailable", info.get("MemFree", 0) + info.get("Cached", 0))
  return avail // 1024, (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) // 1024


def read_majflt():
  with open("/proc/vmstat") as f:
    for line in f:
      if line.startswith("pgmajfault "):
        return int(line.split()[1])
  return 0


def procs_of(pl):
  """{pid: (name, cpu seconds, state, ppid)} from a procLog"""
  return {p.pid: (p.name, p.cpuUser + p.cpuSystem, p.state, p.ppid) for p in pl.procs}


def stall_text(stall, cpu0, cpu1, majflt, mem, before, after):
  """The diag line for a freeze of `stall` seconds. cpu0 / cpu1: read_cpu() before / after; before / after:
  (time, procs_of()) of the newest procLog before the freeze and the first after (None when there is none)."""
  dt = cpu1[2] - cpu0[2]
  busy = 100. * (cpu1[0] - cpu0[0]) / dt if dt > 0 else -1.
  iow = 100. * (cpu1[1] - cpu0[1]) / dt if dt > 0 else -1.
  text = (f"기기 멈춤 {stall:.1f}초: 그동안 CPU 전체 사용 {busy:.0f}%, 저장 장치 기다림 {iow:.0f}%, "
          f"메모리 다시 읽기 {majflt}번 | 남은 메모리 {mem[0]} MB")
  if mem[1] > 0:
    text += f", 스왑 {mem[1]} MB"
  text += f" | 저장 장치 기다리는 프로그램 {cpu1[3]}개"
  if after is not None:
    # user processes only: kernel threads (ppid 2) sit in D while idle on this kernel
    waiting = sorted({n for pid, (n, _, st, pp) in after[1].items() if st == STATE_D and pp != 2 and pid != 2})
    if waiting:
      text += " (" + ", ".join(waiting[:6]) + ")"
  if before is not None and after is not None and after[0] > before[0]:
    span = after[0] - before[0]
    use = sorted(((n, (c - before[1][pid][1]) / span * 100.) for pid, (n, c, _, _) in after[1].items()
                  if pid in before[1]), key=lambda x: -x[1])
    text += f" | {span:.0f}초 동안 CPU 많이 쓴 프로그램: " + ", ".join(f"{n} {u:.0f}%" for n, u in use[:6])
  else:
    text += " | 프로그램별 CPU 정보 없음"
  return text


class StallWatch:
  def __init__(self, write):
    self.write = write  # one line to the diag file (drivelog.diag_write)

  def start(self):
    t = threading.Thread(target=self.run, name="stallwatch", daemon=True)
    t.start()
    return t

  def newest_proclog(self):
    """(publish time in s since boot, the procLog) of the newest procLog, None when none came since the last call.
    Not unpacked here: only when a freeze line is written (unpacking every procLog cost 0.9 % of a core)"""
    msg = self.messaging.recv_one_or_none(self.sock)
    return None if msg is None else (msg.logMonoTime / 1e9, msg.procLog)

  def run(self):
    import cereal.messaging as messaging
    from common.realtime import sec_since_boot  # the clock of logMonoTime
    self.messaging = messaging
    self.sec_since_boot = sec_since_boot
    self.sock = messaging.sub_sock("procLog", conflate=True)
    errors = 0
    last_t = time.monotonic()
    cpu = read_cpu()
    maj = read_majflt()
    before = None
    next_line = 0.
    while True:
      time.sleep(1.)
      try:
        now = time.monotonic()
        stall = now - last_t - 1.
        cpu_now = read_cpu()
        maj_now = read_majflt()
        if stall >= STALL_S and now >= next_line:
          # the first procLog published after the freeze (one queued from before it does not count)
          woke = self.sec_since_boot() - 0.5
          after = None
          for _ in range(int(AFTER_WAIT_S / 0.2)):
            snap = self.newest_proclog()
            if snap is not None and snap[0] >= woke:
              after = snap
              break
            time.sleep(0.2)
          self.write(stall_text(stall, cpu, cpu_now, maj_now - maj, read_meminfo(),
                                None if before is None else (before[0], procs_of(before[1])),
                                None if after is None else (after[0], procs_of(after[1]))))
          next_line = time.monotonic() + MIN_LINE_S
          before = after if after is not None else before
        else:
          snap = self.newest_proclog()
          if snap is not None:
            before = snap
        last_t, cpu, maj = time.monotonic(), cpu_now, maj_now
      except Exception as e:  # noqa: BLE001  (never stops the drive record; a few lines at most)
        errors += 1
        last_t = time.monotonic()
        if errors <= 3:
          self.write(f"기기 멈춤 감시 오류: {type(e).__name__}: {e}")
