"""Build the compact speed camera DB for the C2 from the national standard data (data.go.kr 15028200).

Usage: python selfdrive/carrot/tools/build_speedcam_db.py <cameras_15028200.csv (cp949)> <output csv>

Keeps only cameras that enforce a speed limit (limit > 0, speed / signal+speed / section types) and writes
lat,lon,limit,kind,section_m with kind 0 = point camera, 1 = section start, 2 = section end. A section start whose
end camera is known gets two more columns, end_lat,end_lon (optech 2026-12-30).
"""
import csv
import math
import sys
from collections import Counter

src, dst = sys.argv[1], sys.argv[2]
rows = list(csv.DictReader(open(src, encoding="cp949")))


def norm(code):
  return "+".join(c.lstrip("0") or "0" for c in code.strip().split("+"))


def section_length(text):
  """Section length in meters. The column is in km, but about 70 rows give meters (1392 = 1.4 km, not 1392 km)."""
  value = float(text)
  return int(value if value > 30 else value * 1000)


def distance(a, b):
  return math.hypot((b["lon"] - a["lon"]) * 111320 * math.cos(math.radians(a["lat"])), (b["lat"] - a["lat"]) * 110540)


def find_end(start, ends):
  """The end camera of a section start: same limit and length, a straight distance that fits the length, best on the
  same road. The road name may change within a section, so a second pass goes by limit and length only."""
  length = start["section_m"]
  for same_road_only in (True, False):
    best = None
    for end in ends:
      if end["limit"] != start["limit"]:
        continue
      if end["section_m"] > 0:
        if abs(end["section_m"] - length) > max(300, 0.08 * length):
          continue
      elif not same_road_only:
        continue
      d = distance(start, end)
      same_length = end["section_m"] == length
      same_way = end["way"] == start["way"]
      if same_road_only:
        same = (end["road"] == start["road"]) + (end["route"] == start["route"] and end["route"] not in ("", "9999"))
        if not same and not (same_length and length % 1000):
          continue
        if not 0.45 * length <= d <= 1.08 * length + 150:
          continue
        score = abs(d / length - 0.95) + (0 if same_length else 0.1) + (0 if same_way else 0.15) - 0.1 * same
      else:
        if not 0.6 * length <= d <= 1.08 * length + 600:
          continue
        score = abs(d / length - 0.97) + (0 if same_length else 0.1) + (0 if same_way else 0.1)
      if best is None or score < best[0]:
        best = (score, end)
    if best is not None:
      return best[1]
  return None


SPEED_TYPES = {"1", "2", "1+2", "99"}  # 3 = lane/passage, 4 = parking/bus lane (no speed limit)
out, skipped = [], Counter()
for r in rows:
  t = norm(r["단속구분"])
  try:
    limit = int(float(r["제한속도"] or 0))
    lat, lon = float(r["위도"]), float(r["경도"])
  except ValueError:
    skipped["bad number"] += 1
    continue
  if t not in SPEED_TYPES:
    skipped[f"type {t}"] += 1
    continue
  if not 10 <= limit <= 130:
    skipped["no speed limit"] += 1
    continue
  if not (33.0 <= lat <= 38.7 and 124.5 <= lon <= 131.0):
    skipped["outside Korea"] += 1
    continue
  pos = norm(r["단속구간위치구분"]) if r["단속구간위치구분"].strip() else ""
  kind = {"1": 1, "2": 2}.get(pos, 0)
  try:
    section_m = section_length(r["과속단속구간길이"]) if kind and r["과속단속구간길이"].strip() else 0
  except ValueError:
    section_m = 0
  if kind == 1 and section_m <= 0:
    kind = 0  # section start without a length: treat as a point camera
  out.append({"lat": round(lat, 6), "lon": round(lon, 6), "limit": limit, "kind": kind, "section_m": section_m,
              "road": r["도로노선명"], "route": r["도로노선번호"], "way": r["도로노선방향"].lstrip("0")})

ends = [c for c in out if c["kind"] == 2]
rows_out, paired = set(), 0
for c in out:
  row = (c["lat"], c["lon"], c["limit"], c["kind"], c["section_m"])
  end = find_end(c, ends) if c["kind"] == 1 else None
  if end is not None:
    paired += 1
    row += (end["lat"], end["lon"])
  rows_out.add(row)

# identical entries (same spot, same limit) appear once per direction; keep one
uniq = sorted(rows_out)
dates = Counter(r["데이터기준일자"][:7] for r in rows)
with open(dst, "w", encoding="utf-8", newline="\n") as f:
  f.write("# Korean fixed speed cameras for openpilot C2 (speed / signal+speed / section only)\n")
  f.write("# Source: 공공데이터포털 전국무인교통단속카메라표준데이터 (data.go.kr 15028200), 경찰청 / 지방자치단체\n")
  f.write(f"# Data reference month (most rows): {dates.most_common(1)[0][0]}; rows: {len(uniq)}\n")
  f.write("# kind: 0 point camera, 1 section start, 2 section end; section_m: section length in meters\n")
  f.write("# a section start may have two more columns: end_lat,end_lon, the position of its end camera\n")
  f.write("lat,lon,limit,kind,section_m\n")
  for row in uniq:
    f.write(",".join(str(v) for v in row) + "\n")

print("input rows", len(rows), "kept", len(out), "unique", len(uniq))
print("section starts", sum(c["kind"] == 1 for c in out), "with their end", paired)
print("skipped", dict(skipped))
print("kinds", Counter(r[3] for r in uniq))
print("limits", Counter(r[2] for r in uniq).most_common(8))
