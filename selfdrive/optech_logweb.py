#!/usr/bin/env python3
"""OPTECH 통신 기록 받기 페이지 (OPKR fork opkr-optech-log, 2026-12-01).

On the same wifi (e.g. the phone's hotspot the C2 is connected to) open http://<C2 IP>:7000 in the phone's browser:
the list of /data/optech_canlog files (selfdrive/optech_canlog.py), each to download, and '모두 받기' = one zip.
Only Python's own library (no Flask on OPKR). Top level imports stay light (the manager imports it at start).
"""
import html
import os
import shutil
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

PORT = 7000
LOG_DIR = "/data/optech_canlog"
ZIP_TMP = "/data/optech_canlog_all.zip"


def files():
  try:
    names = [n for n in os.listdir(LOG_DIR) if n.startswith("canlog-") and n.endswith(".txt.gz")]
  except OSError:
    return []
  return sorted(names, key=lambda n: os.path.getmtime(os.path.join(LOG_DIR, n)), reverse=True)


def label(name):
  # canlog-YYYYmmdd-HHMMSS[-n].txt.gz -> 12/01 17:22 시동
  try:
    d, t = name[7:15], name[16:22]
    return f"{d[4:6]}/{d[6:8]} {t[0:2]}:{t[2:4]} 시동"
  except Exception:  # noqa: BLE001
    return name


def version():
  out = []
  try:
    from common.params import Params
    p = Params()
    for k in ("GitBranch", "GitCommit"):
      try:
        v = p.get(k, encoding="utf8") or ""
        out.append(v[:9] if k == "GitCommit" else v)
      except Exception:  # noqa: BLE001
        pass
  except Exception:  # noqa: BLE001
    pass
  return " ".join(x for x in out if x)


def page():
  rows = []
  for n in files():
    p = os.path.join(LOG_DIR, n)
    try:
      size = os.path.getsize(p) / 1024.
    except OSError:
      continue
    rows.append(f'<div class="row"><span>{html.escape(label(n))}<br><small>{html.escape(n)} · {size:.0f} KB</small></span>'
                f'<a class="btn" href="/f/{html.escape(n)}">받기</a></div>')
  body = "".join(rows) if rows else '<p class="note">아직 기록이 없어요. 시동을 걸면 자동으로 남아요.</p>'
  try:
    st = os.statvfs("/data")
    free = f"{st.f_bavail * st.f_frsize / 1e9:.1f} GB"
  except OSError:
    free = "-"
  return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>OPTECH 통신 기록</title>
<style>body{{font-family:sans-serif;margin:16px;background:#111;color:#eee}}h1{{font-size:22px}}
.row{{display:flex;justify-content:space-between;align-items:center;padding:12px 0;border-bottom:1px solid #333}}
small{{color:#999}}.btn{{background:#2a7;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none}}
.all{{display:block;text-align:center;margin:16px 0;font-size:18px}}.note{{color:#bbb;line-height:1.6}}</style></head>
<body><h1>OPTECH 통신 기록</h1>
<p class="note">시동을 걸 때마다 처음 2분 동안의 차 통신과 판다 상태가 자동으로 남아요.
받은 파일을 그대로 보내 주시면 돼요.<br>버전 {html.escape(version())} · 남은 저장 공간 {free}</p>
<a class="btn all" href="/all.zip">모두 받기 (zip)</a>{body}</body></html>"""


class Handler(BaseHTTPRequestHandler):
  def log_message(self, fmt, *args):  # quiet
    pass

  def send_text(self, code, text, ctype="text/html; charset=utf-8"):
    data = text.encode("utf8")
    self.send_response(code)
    self.send_header("Content-Type", ctype)
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def send_file(self, path, name, ctype):
    size = os.path.getsize(path)
    self.send_response(200)
    self.send_header("Content-Type", ctype)
    self.send_header("Content-Length", str(size))
    self.send_header("Content-Disposition", f'attachment; filename="{name}"')
    self.end_headers()
    with open(path, "rb") as f:
      shutil.copyfileobj(f, self.wfile)

  def do_GET(self):
    try:
      path = unquote(self.path.split("?")[0])
      if path in ("/", "/index.html"):
        self.send_text(200, page())
      elif path.startswith("/f/"):
        name = path[3:]
        if name not in files():  # only a listed file name (no paths)
          self.send_text(404, "없는 파일이에요", "text/plain; charset=utf-8")
          return
        self.send_file(os.path.join(LOG_DIR, name), name, "application/gzip")
      elif path == "/all.zip":
        names = files()
        if not names:
          self.send_text(404, "아직 기록이 없어요", "text/plain; charset=utf-8")
          return
        with zipfile.ZipFile(ZIP_TMP, "w", zipfile.ZIP_STORED) as z:  # the files are gzip already
          for n in names:
            z.write(os.path.join(LOG_DIR, n), n)
        self.send_file(ZIP_TMP, time.strftime("optech_canlog_%Y%m%d-%H%M.zip"), "application/zip")
      else:
        self.send_text(404, "없는 페이지예요", "text/plain; charset=utf-8")
    except (BrokenPipeError, ConnectionResetError):
      pass


def main():
  while True:
    try:
      ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except Exception:  # noqa: BLE001  (port busy, network not up yet: try again, never stop)
      time.sleep(10.)


if __name__ == "__main__":
  main()
