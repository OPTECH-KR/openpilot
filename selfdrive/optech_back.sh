#!/usr/bin/bash
# OPTECH 기록 웹 'OPTECH로 돌아가기' (ds5ajd 0814 기록판 ds5ajd-optech-log, 2026-12-14)
#   optech_back.sh <주소> <브랜치>   그 브랜치를 받아 바꾸고 다시 켬 (optech-spst optech_git.sh switch 와 같은 방법)
# 받기에 실패하면 아무것도 바꾸지 않고 이 시험판에 그대로 남음. 마지막 줄에 '끝 <결과>'를 남김 (웹이 진행 중인지 봄).

export LD_LIBRARY_PATH=/data/data/com.termux/files/usr/lib
export HOME=/data/data/com.termux/files/home
export PATH=/usr/local/bin:/data/data/com.termux/files/usr/bin:/data/data/com.termux/files/usr/sbin:/data/data/com.termux/files/usr/bin/applets:/bin:/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
# NEOS cannot verify current GitHub TLS chains
export GIT_SSL_NO_VERIFY=true

URL="$1"; BR="$2"
# 도는 동안 기기가 저절로 꺼지지 않게 표시 (thermald.py optech_back_running, 20분 지나면 무시됨).
# 실패로 끝나면 지움; 성공하면 다시 켜기 직전까지 남겨 둠 (지운 뒤 다시 켜기 사이에 꺼지지 않게)
FLAG=/data/optech_back.running
touch "$FLAG"
KEEP_FLAG=0
trap '[ "$KEEP_FLAG" = 1 ] || rm -f "$FLAG"' EXIT
cd /data/openpilot || { echo "끝 폴더없음"; exit 1; }
{ [ -n "$URL" ] && [ -n "$BR" ]; } || { echo "끝 인자없음"; exit 2; }

# origin = that repository, fetching only that branch (devices are set up single-branch)
use_branch() {
  git remote set-url origin "$1"
  git config --replace-all remote.origin.fetch "+refs/heads/$2:refs/remotes/origin/$2"
}

OLD_URL=$(git remote get-url origin)
OLD_BR=$(git rev-parse --abbrev-ref HEAD)
echo "지금 $OLD_BR $(git rev-parse --short HEAD) $OLD_URL"

if ! timeout 20 git ls-remote --exit-code --heads "$URL" "$BR" > /dev/null 2>&1; then
  echo "끝 연결실패 (인터넷 또는 브랜치 없음)"
  exit 3
fi
use_branch "$URL" "$BR"
if ! timeout 600 git fetch origin; then
  use_branch "$OLD_URL" "$OLD_BR"
  echo "끝 받기실패"
  exit 4
fi
if ! git checkout -f -B "$BR" "origin/$BR"; then
  use_branch "$OLD_URL" "$OLD_BR"
  echo "끝 바꾸기실패"
  exit 5
fi
git branch --set-upstream-to="origin/$BR" "$BR" > /dev/null 2>&1
echo "바꿈 $BR $(git rev-parse --short HEAD)"

# other code now: build it on the next start; drop comma's overlay update of this test branch so the next start
# cannot swap the test branch back in
rm -f /data/openpilot/prebuilt /data/openpilot/.prebuilt_commit /data/openpilot/.overlay_init
rm -rf /data/safe_staging/finalized
echo "끝 다시켬"
KEEP_FLAG=1
touch "$FLAG"
sync
if [ -f /EON ]; then reboot; else sudo reboot; fi
