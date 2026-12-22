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

Storage stalls (optech 2026-12-18, DN8 HEV tester: '기기 내부 통신 느림' once at 22:20, right after the drive record's
main loop had been stuck 28 s in a file write; such stalls took 19 % of that drive, 1-2 % before, while this thread
never saw a freeze = only storage was stuck, not the device). The drive record's main loop tells this thread when each
loop starts (loop_t0). This thread also reads /proc/diskstats every second and keeps the procLogs of the last ~80 s
(not unpacked). When the main loop has been stuck MID_S, it notes in memory (no file write while storage hangs) the
data waiting to be written (Dirty / Writeback), the requests in flight and the user processes waiting for storage. After
a main loop of 5 s or more, drivelog writes storage_line(): what the storage did meanwhile (writes / reads, MB, how busy,
average time of one write), that note and the processes that used the most CPU; 10 s later cpu_after_line() for the
CPU jump right after such a stall (22:20: CPU 88-97 for 8 s, camera frames dropped -> the warning).
"""
import re
import threading
import time
from collections import deque

STALL_S = 3.0       # held up this long past the 1 s sleep -> one line
MIN_LINE_S = 10.0   # at most one line this often
AFTER_WAIT_S = 3.0  # wait this long for the first procLog after a freeze
STATE_D = ord("D")
MID_S = 4.0         # drive record main loop stuck this long -> note the storage state (in memory)
HIST_N = 120        # seconds of /proc/stat + /proc/diskstats samples kept
PL_HIST_N = 45      # procLogs kept (proclogd: one every 2 s -> ~90 s)
DISK_RE = re.compile(r"^(sd[a-z]+|mmcblk\d+)$")  # whole disks only (partitions would count twice)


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


def read_disk(path="/proc/diskstats"):
  """{disk: (reads, read sectors, read ms, writes, written sectors, write ms, requests in flight, busy ms)}"""
  out = {}
  with open(path) as f:
    for line in f:
      v = line.split()
      if len(v) >= 14 and DISK_RE.match(v[2]):
        n = [int(x) for x in v[3:14]]
        # rd_ios rd_merges rd_sectors rd_ticks wr_ios wr_merges wr_sectors wr_ticks in_flight io_ticks time_in_queue
        out[v[2]] = (n[0], n[2], n[3], n[4], n[6], n[7], n[8], n[9])
  return out


def read_dirty(path="/proc/meminfo"):
  """(MB waiting to be written, MB being written now)"""
  dirty = wb = 0
  with open(path) as f:
    for line in f:
      if line.startswith("Dirty:"):
        dirty = int(line.split()[1]) // 1024
      elif line.startswith("Writeback:"):
        wb = int(line.split()[1]) // 1024
  return dirty, wb


def top_use(before, after, n=6):
  """'name 12%, ...' of the processes that used the most CPU between two (time, procs_of()) snapshots, '' if none"""
  if before is None or after is None or after[0] <= before[0]:
    return ""
  span = after[0] - before[0]
  use = sorted(((name, (c - before[1][pid][1]) / span * 100.) for pid, (name, c, _, _) in after[1].items()
                if pid in before[1]), key=lambda x: -x[1])
  return ", ".join(f"{name} {u:.0f}%" for name, u in use[:n])


def waiting_names(procs):
  """user processes in state D (kernel threads, ppid 2, sit in D while idle on this kernel)"""
  return sorted({name for pid, (name, _, st, pp) in procs.items() if st == STATE_D and pp != 2 and pid != 2})


def storage_text(span, cpu0, cpu1, disk0, disk1, mid, top):
  """The diag line after the drive record's main loop was stuck `span` s. cpu0 / cpu1, disk0 / disk1: read_cpu() /
  read_disk() before and after; mid: the note taken MID_S into it (dict, None when this thread had none); top: top_use()
  over that time."""
  dt = cpu1[2] - cpu0[2]
  iow = 100. * (cpu1[1] - cpu0[1]) / dt if dt > 0 else -1.
  d = {k: tuple(b - a for a, b in zip(disk0[k], disk1[k])) for k in disk1 if k in disk0}
  reads = sum(v[0] for v in d.values())
  writes = sum(v[3] for v in d.values())
  read_mb = sum(v[1] for v in d.values()) * 512 / 1e6
  write_mb = sum(v[4] for v in d.values()) * 512 / 1e6
  text = (f"저장 장치 ({span:.1f}초 동안): 쓰기 {writes}번 {write_mb:.1f} MB, 읽기 {reads}번 {read_mb:.1f} MB, "
          f"CPU 저장 대기 " + (f"{iow:.0f}%" if iow >= 0 else "-"))
  if d:
    name, v = max(d.items(), key=lambda kv: kv[1][7])
    busy = 100. * v[7] / (span * 1000.) if span > 0 else -1.
    text += f", 가장 바쁜 {name} {min(busy, 100.):.0f}%"
    avg = [f"{what} {ms / n:.0f} ms" for what, n, ms in (("쓰기", v[3], v[5]), ("읽기", v[0], v[2])) if n > 0]
    if avg:
      text += " (한 번 평균 " + ", ".join(avg) + ")"
  if mid is not None:
    text += (f" | 멈춘 지 {mid['at']:.0f}초 때: 쓸 데이터 {mid['dirty']} MB, 쓰는 중 {mid['wb']} MB, 처리 중 요청 "
             f"{mid['inflight']}개, 저장 장치 기다리는 프로그램 {mid['blocked']}개")
    if mid["waiting"]:
      text += " (" + ", ".join(mid["waiting"][:8]) + ")"
  else:
    text += " | 멈춘 동안 상태 기록 없음"
  text += f" | CPU 많이 쓴 프로그램: {top}" if top else " | 프로그램별 CPU 정보 없음"
  return text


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
    self.loop_t0 = None  # time.monotonic() the drive record's main loop started its current round (None: between)
    self.lock = threading.Lock()
    self.hist = deque(maxlen=HIST_N)        # (monotonic, read_cpu(), read_disk()) every second
    self.pl_hist = deque(maxlen=PL_HIST_N)  # (monotonic when received, (logMonoTime s, procLog))
    self.mid = None      # the storage note of the current stuck round
    self.mid_for = None  # loop_t0 that note belongs to

  def _sample_before(self, t):
    """the newest (cpu, disk) sample taken at or before monotonic t (the oldest kept when all are later)"""
    with self.lock:
      hist = list(self.hist)
    best = None
    for s in hist:
      if s[0] <= t:
        best = s
    return best if best is not None else (hist[0] if hist else None)

  def _proclog_at(self, t, before=True):
    """(logMonoTime s, procs_of()) of the procLog received last at or before t (before=True) or the newest one"""
    with self.lock:
      pls = list(self.pl_hist)
    pick = None
    for rt, snap in pls:
      if not before or rt <= t:
        pick = snap
    return None if pick is None else (pick[0], procs_of(pick[1]))

  def storage_line(self, t0, t3):
    """drivelog main thread, after a main loop round t0..t3 (monotonic) of 5 s or more: storage_text()"""
    start = self._sample_before(t0)
    cpu1, disk1 = read_cpu(), read_disk()
    mid = self.mid if self.mid_for == t0 else None
    if start is None:
      return storage_text(t3 - t0, cpu1, cpu1, disk1, disk1, mid, "")
    top = top_use(self._proclog_at(t0), self._proclog_at(t3, before=False))
    return storage_text(time.monotonic() - start[0], start[1], cpu1, start[2], disk1, mid, top)

  def cpu_after_line(self, t_from):
    """drivelog main thread, ~10 s after a long stall ended at t_from: who used the CPU since"""
    top = top_use(self._proclog_at(t_from), self._proclog_at(time.monotonic(), before=False))
    start = self._sample_before(t_from)
    busy = ""
    if start is not None:
      cpu1 = read_cpu()
      dt = cpu1[2] - start[1][2]
      if dt > 0:
        busy = f"CPU 전체 {100. * (cpu1[0] - start[1][0]) / dt:.0f}%, "
    return f"저장 멈춤 뒤 {time.monotonic() - t_from:.0f}초 동안: {busy}CPU 많이 쓴 프로그램: {top or '정보 없음'}"

  def _note_mid(self, now, snap):
    """MID_S into a stuck main loop round: the storage state now, in memory only"""
    lt = self.loop_t0
    if lt is None or now - lt < MID_S or self.mid_for == lt:
      return
    self.mid_for = lt
    dirty, wb = read_dirty()
    disk = read_disk()
    self.mid = {"at": now - lt, "dirty": dirty, "wb": wb, "inflight": sum(v[6] for v in disk.values()),
                "blocked": read_cpu()[3], "waiting": waiting_names(procs_of(snap[1])) if snap is not None else []}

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
    errors = storage_errors = 0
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
        # storage stall notes (2026-12-18): samples for drivelog's storage_line(), never a file write here; an error
        # here never stops the freeze watch above
        try:
          now2 = time.monotonic()
          with self.lock:
            self.hist.append((now2, cpu_now, read_disk()))
            if before is not None and (not self.pl_hist or self.pl_hist[-1][1] is not before):
              self.pl_hist.append((now2, before))
          self._note_mid(now2, before)
        except Exception as e:  # noqa: BLE001
          storage_errors += 1
          if storage_errors == 1:
            self.write(f"저장 멈춤 기록 오류: {type(e).__name__}: {e}")
        last_t, cpu, maj = time.monotonic(), cpu_now, maj_now
      except Exception as e:  # noqa: BLE001  (never stops the drive record; a few lines at most)
        errors += 1
        last_t = time.monotonic()
        if errors <= 3:
          self.write(f"기기 멈춤 감시 오류: {type(e).__name__}: {e}")
