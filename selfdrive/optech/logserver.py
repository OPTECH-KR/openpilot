#!/usr/bin/env python3
"""optech '주행 기록 내려받기' (설정 > 고급 > 주행 기록): a small web page on the device for the driver's phone.

The menu button sets the param OptechLogServer to 1 and shows a QR code of http://<device ip>:8088. Then, for
SERVE_S, this serves the drive records in /data/drivelog (selfdrive/optech/drivelog.py) to a phone on the same
Wi-Fi / hotspot: a list of drives, each one as a .zip (its drive record + detail record + crash files), and
everything as one .zip (user 2026-11-29: "주행 기록이랑 상세 기록 전부 하나로 묶어서"). The zips are built on disk, not in
memory (all detail records can be hundreds of MB), and removed after sending. Read only, only that folder, no other
files. Afterwards the server stops and the param goes back to 0.
"""
import datetime
import html
import os
import shutil
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

LOG_DIR = "/data/drivelog"
PORT = 8088
SERVE_S = 15 * 60
PARAM = "OptechLogServer"
DETAIL_SUFFIX = ".bb.gz"  # blackbox.py: the 10-rows-a-second detail record of each drive
ZIP_TMP_DIR = "/data/drivelog_zip"  # zips for download are built here and removed after sending
KEEP_RECENT_S = 60.  # '모두 삭제' keeps files written this recently (the drive running now)


def log_files():
  """Drive records (newest first), then crash tracebacks and diag.txt."""
  try:
    names = [f for f in os.listdir(LOG_DIR) if f.endswith(".txt") and os.path.isfile(os.path.join(LOG_DIR, f))]
  except OSError:
    return [], []
  # newest first by when each was last written: a name from 1970 (clock not set yet) says nothing about its age
  drives = sorted([f for f in names if f[:1].isdigit()], key=lambda f: os.path.getmtime(os.path.join(LOG_DIR, f)),
                  reverse=True)
  others = sorted([f for f in names if not f[:1].isdigit()], reverse=True)
  return drives, others


def detail_files():
  """Detail records (blackbox.py), newest first."""
  try:
    names = [f for f in os.listdir(LOG_DIR) if f.endswith(DETAIL_SUFFIX) and os.path.isfile(os.path.join(LOG_DIR, f))]
  except OSError:
    return []
  return sorted(names, key=lambda f: os.path.getmtime(os.path.join(LOG_DIR, f)), reverse=True)


CANLOG_PREFIX = "canlog-"  # selfdrive/optech_canlog.py (2026-12-01, MDPS 저속개조 cars): start-up CAN record


def canlog_files():
  """Start-up CAN records (optech_canlog.py), newest first."""
  try:
    names = [f for f in os.listdir(LOG_DIR) if f.startswith(CANLOG_PREFIX) and f.endswith(".txt.gz")
             and os.path.isfile(os.path.join(LOG_DIR, f))]
  except OSError:
    return []
  return sorted(names, key=lambda f: os.path.getmtime(os.path.join(LOG_DIR, f)), reverse=True)


def drive_start(name):
  """Start time of a drive from its name 20261129-133000[-n].txt; a 1970 name (clock not set) -> None"""
  try:
    t = datetime.datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
    return t.timestamp() if t.year >= 2024 else None
  except ValueError:
    return None


def all_names():
  """Everything in the folder: drive records, detail records, start-up CAN records, diag.txt and crash tracebacks."""
  drives, others = log_files()
  return drives + detail_files() + canlog_files() + others


def drive_names(txt):
  """One drive: its record, its detail record, its start-up CAN record, the crash tracebacks written while it ran, and
  diag.txt."""
  end = os.path.getmtime(os.path.join(LOG_DIR, txt)) + 120.
  start = drive_start(txt) or end - 6 * 3600.
  out = [txt]
  bb = txt[:-4] + DETAIL_SUFFIX
  if os.path.isfile(os.path.join(LOG_DIR, bb)):
    out.append(bb)
  # the CAN record starts with the car's CAN and is last written when it stops (car off): about this drive's end
  for f in canlog_files():
    if start - 120. <= os.path.getmtime(os.path.join(LOG_DIR, f)) <= end:
      out.append(f)
  _, others = log_files()
  for f in others:
    if f.startswith("crash-") and start - 60. <= os.path.getmtime(os.path.join(LOG_DIR, f)) <= end:
      out.append(f)
  if "diag.txt" in others:
    out.append("diag.txt")
  return out


def delete_all():
  """'모두 삭제' (user 2026-11-29): every drive record, detail record, diag.txt and crash traceback, except the files
  written in the last KEEP_RECENT_S (the drive running now keeps its files). Returns (deleted, kept)."""
  deleted = kept = 0
  now = time.time()
  for n in all_names():
    p = os.path.join(LOG_DIR, n)
    try:
      if now - os.path.getmtime(p) < KEEP_RECENT_S:
        kept += 1
        continue
      os.remove(p)
      deleted += 1
    except OSError:
      pass
  return deleted, kept


def delete_result_text(deleted, kept):
  return f"기록 {deleted}개를 지웠어요." + (f" 지금 쓰고 있는 {kept}개는 남겼어요." if kept else "")


def write_zip(names):
  """The named files of LOG_DIR -> a zip file on disk (detail records are gzip already: stored). The caller sends it and
  removes it. A zip can't hold a time before 1980: z.write() of a file last written while the clock was at 1970 raised
  ValueError and stopped the whole download (2026-11-24, Soul EV tester: '다운로드 받을 수 없다'); such a file goes in
  dated 1980-01-01, and one that can't be read is skipped."""
  os.makedirs(ZIP_TMP_DIR, exist_ok=True)
  for f in os.listdir(ZIP_TMP_DIR):  # left by a download that broke off
    try:
      if os.path.getmtime(os.path.join(ZIP_TMP_DIR, f)) < time.time() - 3600:
        os.remove(os.path.join(ZIP_TMP_DIR, f))
    except OSError:
      pass
  fd, tmp = tempfile.mkstemp(suffix=".zip", dir=ZIP_TMP_DIR)
  with os.fdopen(fd, "wb") as fh, zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED) as z:
    for n in names:
      p = os.path.join(LOG_DIR, n)
      try:
        t = time.localtime(os.path.getmtime(p))
        info = zipfile.ZipInfo(n, date_time=tuple(t[:6]) if t.tm_year >= 1980 else (1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_STORED if n.endswith(".gz") else zipfile.ZIP_DEFLATED
        with open(p, "rb") as src, z.open(info, "w") as dst:
          shutil.copyfileobj(src, dst, 1 << 20)
      except (OSError, ValueError):
        pass
  return tmp


def drive_label(name, mtime):
  """20261121-143005.txt written until 14:52 -> '11/21 14:30 ~ 14:52 주행'. A drive that started with the clock at 1970
  (no network time, no GPS fix yet; drivelog renames it once the clock is set) shows what is known."""
  end = datetime.datetime.fromtimestamp(mtime)
  if len(name) >= 15 and name[8] == "-" and not name.startswith("19"):
    return f"{name[4:6]}/{name[6:8]} {name[9:11]}:{name[11:13]} ~ {end:%H:%M} 주행"
  if end.year >= 2024:
    return f"{end:%m/%d} ? ~ {end:%H:%M} 주행 (시작 시각 모름)"
  return f"날짜 모르는 주행 ({name})"


def size_bytes(n):
  return f"{n / 1e6:.1f}MB" if n >= 1e5 else f"{max(1, n // 1000)}KB"


def size_text(path):
  return size_bytes(os.path.getsize(path))


def page(msg=""):
  drives, others = log_files()
  details = set(detail_files())
  rows = []
  for f in drives:
    p = os.path.join(LOG_DIR, f)
    n = os.path.getsize(p)
    if f[:-4] + DETAIL_SUFFIX in details:
      n += os.path.getsize(os.path.join(LOG_DIR, f[:-4] + DETAIL_SUFFIX))
    rows.append(f'<a class="b" href="/d/{html.escape(f)}">{html.escape(drive_label(f, os.path.getmtime(p)))}'
                f'<small>{size_bytes(n)}</small></a>')
  extra = "".join(f'<a class="s" href="/f/{html.escape(f)}">{html.escape(f)} ({size_text(os.path.join(LOG_DIR, f))})</a>'
                  for f in others)
  total = sum(os.path.getsize(os.path.join(LOG_DIR, f)) for f in all_names() if os.path.isfile(os.path.join(LOG_DIR, f)))
  body = "".join(rows) if rows else "<p>아직 주행 기록이 없어요.</p>"
  return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>OPTECH 주행 기록</title>
<style>
body{{font-family:sans-serif;margin:16px;background:#111;color:#eee}}
h1{{font-size:22px}} p{{color:#aaa;line-height:1.5}}
a.all{{display:block;background:#2e7d32;color:#fff;text-align:center;padding:18px;border-radius:10px;font-size:20px;
text-decoration:none;margin:16px 0}}
a.b{{display:flex;justify-content:space-between;background:#333;color:#fff;padding:16px;border-radius:8px;margin:8px 0;
text-decoration:none;font-size:18px}}
a.b small{{color:#aaa}} a.s{{display:block;color:#9ad;margin:6px 0;font-size:14px}}
button.del{{display:block;width:100%;background:#b73d3d;color:#fff;border:0;padding:14px;border-radius:10px;font-size:17px;
margin:0 0 16px}} p.msg{{background:#2e3b2e;color:#cfc;padding:10px;border-radius:8px}}
</style></head><body>
<h1>OPTECH 주행 기록</h1>
{f'<p class="msg">{html.escape(msg)}</p>' if msg else ''}
<p>아래 초록 버튼 하나만 받아서 카카오톡 등으로 보내 주세요. 모든 주행의 주행 기록과 상세 기록, 진단 기록이 전부 한
파일에 들어 있어요. 주행 하나만 보내려면 그 주행을 누르세요 (그 주행의 기록만 묶여 있어요).
상세 기록에는 GPS 위치(좌표)와 그때의 설정 값이 들어 있어요. 문제가 난 곳과 원인을 찾는 데만 씁니다.</p>
<a class="all" href="/all.zip">전체 기록 한 번에 받기 (zip, {size_bytes(total)})</a>
<form method="post" action="/delete_all"
 onsubmit="return confirm('모든 주행 기록과 상세 기록, 진단 기록을 지울까요? 되돌릴 수 없어요. 먼저 받아 두었는지 확인하세요.')">
<button class="del" type="submit">모두 삭제</button></form>
{body}
<p style="margin-top:24px">기타 기록 (전체 받기에 들어 있어요)</p>{extra or '<p>없음</p>'}
</body></html>"""


class Handler(BaseHTTPRequestHandler):
  def send(self, code, ctype, data, filename=None):
    self.send_response(code)
    self.send_header("Content-Type", ctype)
    self.send_header("Content-Length", str(len(data)))
    if filename:
      self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    self.end_headers()
    self.wfile.write(data)

  def send_path(self, path, ctype, filename):
    """A file on disk in 1 MB pieces (a zip of all records can be hundreds of MB)."""
    self.send_response(200)
    self.send_header("Content-Type", ctype)
    self.send_header("Content-Length", str(os.path.getsize(path)))
    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    self.end_headers()
    with open(path, "rb") as f:
      shutil.copyfileobj(f, self.wfile, 1 << 20)

  def send_zip(self, names, filename):
    tmp = write_zip(names)
    try:
      self.send_path(tmp, "application/zip", filename)
    finally:
      try:
        os.remove(tmp)
      except OSError:
        pass

  def do_GET(self):  # noqa: N802
    try:
      self.get()
    except Exception as e:  # noqa: BLE001  (an error otherwise just drops the connection: the phone says nothing useful)
      try:
        self.send(500, "text/plain; charset=utf-8", f"기록을 보내지 못했어요: {type(e).__name__}: {e}".encode())
      except Exception:  # noqa: BLE001
        pass

  def get(self):
    path = unquote(self.path.split("?")[0])
    if path in ("/", "/index.html"):
      self.send(200, "text/html; charset=utf-8", page().encode())
    elif path == "/all.zip":
      self.send_zip(all_names(), datetime.datetime.now().strftime("optech_drivelog_%Y%m%d-%H%M.zip"))
    elif path.startswith("/d/"):
      name = path[3:]
      drives, _ = log_files()
      if name in drives:  # only names listed in the folder: no other paths
        self.send_zip(drive_names(name), "optech_drive_" + name[:-4] + ".zip")
      else:
        self.send(404, "text/plain; charset=utf-8", "없는 파일이에요.".encode())
    elif path.startswith("/f/"):
      name = path[3:]
      drives, others = log_files()
      if name in drives or name in others:  # only names listed in the folder: no other paths
        with open(os.path.join(LOG_DIR, name), "rb") as f:
          self.send(200, "text/plain; charset=utf-8", f.read(), "optech_" + name)
      elif name in detail_files():
        with open(os.path.join(LOG_DIR, name), "rb") as f:
          self.send(200, "application/gzip", f.read(), "optech_" + name)
      else:
        self.send(404, "text/plain; charset=utf-8", "없는 파일이에요.".encode())
    else:
      self.send(404, "text/plain; charset=utf-8", "없는 페이지예요.".encode())

  def do_POST(self):  # noqa: N802
    try:
      n = int(self.headers.get("Content-Length") or 0)
      if n:
        self.rfile.read(min(n, 4096))
      if unquote(self.path.split("?")[0]) == "/delete_all":
        self.send(200, "text/html; charset=utf-8", page(delete_result_text(*delete_all())).encode())
      else:
        self.send(404, "text/plain; charset=utf-8", "없는 페이지예요.".encode())
    except Exception as e:  # noqa: BLE001
      try:
        self.send(500, "text/plain; charset=utf-8", f"지우지 못했어요: {type(e).__name__}: {e}".encode())
      except Exception:  # noqa: BLE001
        pass

  def log_message(self, *args):
    pass


def serve_for(seconds, should_stop):
  server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
  server.daemon_threads = True
  t = threading.Thread(target=server.serve_forever, daemon=True)
  t.start()
  end = time.monotonic() + seconds
  try:
    while time.monotonic() < end and not should_stop():
      time.sleep(1)
  finally:
    server.shutdown()
    server.server_close()


def main():
  from openpilot.common.params import Params
  params = Params()
  params.put(PARAM, "0")
  while True:
    if params.get(PARAM, encoding="utf8") == "1":
      try:
        # pressing the button again while serving keeps it at 1: the 15 minutes count from the first press
        serve_for(SERVE_S, lambda: params.get(PARAM, encoding="utf8") != "1")
      except OSError:  # port in use: try again on the next press
        pass
      params.put(PARAM, "0")
    time.sleep(2)


if __name__ == "__main__":
  main()
