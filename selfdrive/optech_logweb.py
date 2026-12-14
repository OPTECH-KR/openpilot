#!/usr/bin/env python3
"""OPTECH 기록 받기 페이지 (ds5ajd 0814 기록판 ds5ajd-optech-log, 2026-12-14; from the OPKR fork opkr-optech-log).

On the same wifi (e.g. the phone's hotspot the C2 is connected to) open http://<C2 IP>:7000 in the phone's browser:
the list of /data/optech_dslog files (selfdrive/optech_dslog.py), each to download, '모두 받기' = one zip, and
'OPTECH로 돌아가기' = selfdrive/optech_back.sh (back to the branch the device came from, saved in
/data/optech_prev_commit by optech-spst's '저장소 · 브랜치' menu; only while the car is off).
The device's own settings (Device tab, selfdrive/ui/qt/offroad/settings.cc) show this page as a QR code and start
the way back too, through `python3 -m selfdrive.optech_logweb where|back` (a basic user cannot type the device IP).
Only Python's own library (no Flask on this branch). Top level imports stay light.
"""
import html
import os
import shutil
import subprocess
import sys
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

PORT = 7000
LOG_DIR = "/data/optech_dslog"
ZIP_TMP = "/data/optech_dslog_all.zip"
PREV = "/data/optech_prev_commit"
BACK_SH = "/data/openpilot/selfdrive/optech_back.sh"
BACK_LOG = "/data/optech_back.log"
DEFAULT_BACK = ("optech-spst", "https://github.com/OPTECH-KR/openpilot.git")


def files():
  try:
    names = [n for n in os.listdir(LOG_DIR) if n.startswith("dslog-") and n.endswith(".txt.gz")]
  except OSError:
    return []
  return sorted(names, key=lambda n: os.path.getmtime(os.path.join(LOG_DIR, n)), reverse=True)


def label(name):
  # dslog-YYYYmmdd-HHMMSS[-n].txt.gz -> 12/14 07:22 시동
  try:
    d, t = name[6:14], name[15:21]
    return f"{d[4:6]}/{d[6:8]} {t[0:2]}:{t[2:4]} 시동"
  except Exception:  # noqa: BLE001
    return name


def params():
  try:
    from common.params import Params
    return Params()
  except Exception:  # noqa: BLE001
    return None


def version():
  out = []
  p = params()
  if p is not None:
    for k in ("GitBranch", "GitCommit"):
      try:
        v = p.get(k, encoding="utf8") or ""
        out.append(v[:9] if k == "GitCommit" else v)
      except Exception:  # noqa: BLE001
        pass
  return " ".join(x for x in out if x)


def onroad():
  p = params()
  try:
    return p is not None and p.get_bool("IsOnroad")
  except Exception:  # noqa: BLE001
    return False


def back_target():
  # '<branch> <commit> <url>' written by optech-spst before it switched here
  try:
    with open(PREV) as f:
      parts = f.read().split()
    if len(parts) >= 3 and parts[0] != "ds5ajd-optech-log" and parts[2].startswith("https://github.com/"):
      return parts[0], parts[2]
  except OSError:
    pass
  return DEFAULT_BACK


# same names as optech-spst's '브랜치 바꾸기' list
BRANCH_LABELS = {"optech-spst": "spst 정식판", "optech-spst-dev": "spst 개발판", "optech-hkg": "hkg 정식판",
                 "optech-hkg-dev": "hkg 개발판", "optech-hkg-fd": "hkg-fd 정식판", "optech-hkg-fd-dev": "hkg-fd 개발판"}


def branch_label(br):
  return f"{br} ({BRANCH_LABELS[br]})" if br in BRANCH_LABELS else br


def back_running():
  try:
    with open(BACK_LOG) as f:
      text = f.read()
    return time.time() - os.path.getmtime(BACK_LOG) < 900 and "끝" not in text
  except OSError:
    return False


def start_back():
  """Start selfdrive/optech_back.sh in its own session -> ('시작' | '주행중' | '이미', branch)."""
  if onroad():
    return "주행중", ""
  if back_running():
    return "이미", back_target()[0]
  br, url = back_target()
  with open(BACK_LOG, "w") as log:
    log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 돌아가기 {br} {url}\n")
  subprocess.Popen(["/usr/bin/bash", BACK_SH, url, br], stdout=open(BACK_LOG, "a"), stderr=subprocess.STDOUT,
                   stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True)
  return "시작", br


STYLE = """body{font-family:sans-serif;margin:16px;background:#111;color:#eee}h1{font-size:22px}
.row{display:flex;justify-content:space-between;align-items:center;padding:12px 0;border-bottom:1px solid #333}
small{color:#999}.btn{background:#2a7;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none;border:0;font-size:16px}
.all{display:block;text-align:center;margin:16px 0;font-size:18px}.note{color:#bbb;line-height:1.6}
.back{background:#c63;width:100%;margin-top:28px;padding:14px;font-size:18px}"""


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
  br, url = back_target()
  where = branch_label(br) if url == DEFAULT_BACK[1] else f"{br} ({url.replace('https://github.com/', '').replace('.git', '')})"
  return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>OPTECH 주행 기록</title>
<style>{STYLE}</style></head>
<body><h1>OPTECH 주행 기록 (볼트 D 감속 시험판)</h1>
<p class="note">시동을 걸 때마다 주행 기록이 자동으로 남아요 (속도, 감속, 페달, 회생, 앞차).
받은 파일을 그대로 보내 주시면 돼요.<br>버전 {html.escape(version())} · 남은 저장 공간 {free}</p>
<a class="btn all" href="/all.zip">전체 기록 한 번에 받기 (zip)</a>{body}
<form method="post" action="/back" onsubmit="return confirm('시동을 끈 상태인가요?\\n{html.escape(where)} 으로 돌아가고 기기가 다시 켜집니다. 몇 분 걸릴 수 있어요.')">
<button class="btn back" type="submit">OPTECH로 돌아가기</button></form>
<p class="note"><small>돌아갈 곳: {html.escape(where)}<br>기록을 먼저 받은 뒤 눌러 주세요. 돌아가도 기록 파일은 기기에 남아 있어요.</small></p>
</body></html>"""


def message_page(title, text):
  return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>OPTECH</title><style>{STYLE}</style></head>
<body><h1>{html.escape(title)}</h1><p class="note">{text}</p><a class="btn" href="/">처음으로</a></body></html>"""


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
        self.send_file(ZIP_TMP, time.strftime("optech_drivelog_%Y%m%d-%H%M.zip"), "application/zip")
      else:
        self.send_text(404, "없는 페이지예요", "text/plain; charset=utf-8")
    except (BrokenPipeError, ConnectionResetError):
      pass

  def do_POST(self):
    try:
      path = unquote(self.path.split("?")[0])
      if path != "/back":
        self.send_text(404, "없는 페이지예요", "text/plain; charset=utf-8")
        return
      state, br = start_back()
      if state == "주행중":
        self.send_text(200, message_page("지금은 못 돌아가요", "시동을 끈 상태에서 다시 눌러 주세요."))
      elif state == "이미":
        self.send_text(200, message_page("돌아가는 중이에요", "이미 받는 중이에요. 끝나면 기기가 저절로 다시 켜져요."))
      else:
        self.send_text(200, message_page("돌아가는 중이에요",
                                         f"{html.escape(br)} 를 받고 있어요. 받는 동안 기기가 꺼지지 않고, 다 받으면 "
                                         "저절로 다시 켜져요 (몇 분 걸릴 수 있어요).<br>받기에 실패하면 그대로 이 시험판에 "
                                         "남아요 (인터넷 연결을 확인하고 다시 눌러 주세요)."))
    except (BrokenPipeError, ConnectionResetError):
      pass


def main():
  while True:
    try:
      ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except Exception:  # noqa: BLE001  (port busy, network not up yet: try again, never stop)
      time.sleep(10.)


if __name__ == "__main__":
  if sys.argv[1:] == ["where"]:     # the device settings button: where '돌아가기' goes
    print(branch_label(back_target()[0]))
  elif sys.argv[1:] == ["back"]:    # the device settings button: start it
    print(" ".join(start_back()))
  else:
    main()
