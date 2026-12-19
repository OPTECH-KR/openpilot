#!/usr/bin/bash
# OPTECH 소프트웨어 메뉴 '저장소 · 브랜치' (2026-11-27, 테스터가 보낸 OPKR 'Git 리포지토리/브랜치' 메뉴처럼)
#   optech_git.sh check  <주소> <브랜치>  그 저장소에 그 브랜치가 있으면 0 (없거나 연결이 안 되면 0이 아님)
#   optech_git.sh switch <주소> <브랜치>  그 브랜치를 받아 바꾸고 다시 켬 (처음 켤 때 몇 분 빌드)
#   optech_git.sh reset                    기기에서 바뀐 프로그램 파일만 지금 버전 그대로 되돌리고 다시 켬 (설정값 그대로)
#   optech_git.sh restore                  마지막 업데이트 / 브랜치 바꾸기 전으로 되돌리고 다시 켬
#   optech_git.sh bootpull                 켤 때 자동 업데이트: 새 버전을 받았으면 0 (launch_chffrplus.sh가 처음부터 다시 시작)
#   optech_git.sh list                     이 브랜치의 지난 버전 목록 (최신부터 40개): 커밋<탭>날짜 시간<탭>지금이면 1<탭>제목
#   optech_git.sh goto <커밋>              목록의 그 버전으로 되돌리고 다시 켬 ('켤 때마다 자동 업데이트'는 끔)
#   optech_git.sh c2op <일> ...            C2 최신 오픈파일럿(써니·스타·당근): /data/c2op/bin/c2op.sh 에 넘김 (install <갈래> 등)
# 되돌릴 곳은 /data/optech_prev_commit 에 '브랜치 커밋 주소' 한 줄로 남김 (gitpull.sh도 업데이트 전에 씀)

export LD_LIBRARY_PATH=/data/data/com.termux/files/usr/lib
export HOME=/data/data/com.termux/files/home
export PATH=/usr/local/bin:/data/data/com.termux/files/usr/bin:/data/data/com.termux/files/usr/sbin:/data/data/com.termux/files/usr/bin/applets:/bin:/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin:/data/data/com.termux/files/usr/bin/python
export PYTHONPATH=/data/openpilot
# NEOS cannot verify current GitHub TLS chains
export GIT_SSL_NO_VERIFY=true

cd /data/openpilot || exit 1
PREV=/data/optech_prev_commit

save_prev() {
  echo "$(git rev-parse --abbrev-ref HEAD) $(git rev-parse HEAD) $(git remote get-url origin)" > $PREV
}

# origin = that repository, fetching only that branch (devices are set up single-branch)
use_branch() {
  git remote set-url origin "$1"
  git config --replace-all remote.origin.fetch "+refs/heads/$2:refs/remotes/origin/$2"
}

# other code now: build it on the next start (an older launch script would trust the 'prebuilt' mark)
drop_prebuilt() {
  rm -f /data/openpilot/prebuilt /data/openpilot/.prebuilt_commit
}

do_reboot() {
  sync
  if [ -f /EON ]; then reboot; else sudo reboot; fi
}

# '날짜를 골라 되돌리기' (2026-12-07, a Soul EV tester asked how to go back to an older version by its date): the
# branch's own history as this device knows it. origin/<branch> when the version in use is part of it (so after going
# back, the newer versions are still in the list), otherwise the version in use (a rewritten release branch).
history_ref() {
  local br
  br=$(git rev-parse --abbrev-ref HEAD)
  if git rev-parse --verify -q "origin/$br" > /dev/null && git merge-base --is-ancestor HEAD "origin/$br" 2> /dev/null; then
    echo "origin/$br"
  else
    echo HEAD
  fi
}

case "$1" in
  check)
    timeout 20 git ls-remote --exit-code --heads "$2" "$3" > /dev/null 2>&1
    exit $?
    ;;

  switch)
    URL="$2"; BR="$3"
    { [ -n "$URL" ] && [ -n "$BR" ]; } || exit 2
    timeout 20 git ls-remote --exit-code --heads "$URL" "$BR" > /dev/null 2>&1 || exit 3
    OLD_URL=$(git remote get-url origin)
    OLD_BR=$(git rev-parse --abbrev-ref HEAD)
    save_prev
    use_branch "$URL" "$BR"
    if ! timeout 600 git fetch origin; then
      use_branch "$OLD_URL" "$OLD_BR"   # could not download: leave everything as it was
      exit 4
    fi
    if ! git checkout -f -B "$BR" "origin/$BR"; then
      use_branch "$OLD_URL" "$OLD_BR"
      exit 5
    fi
    git branch --set-upstream-to="origin/$BR" "$BR" > /dev/null 2>&1
    drop_prebuilt
    do_reboot
    ;;

  reset)
    git reset --hard HEAD > /dev/null 2>&1
    do_reboot
    ;;

  restore)
    [ -f $PREV ] || exit 6
    read -r P_BR P_HASH P_URL < $PREV
    { [ -n "$P_BR" ] && git cat-file -e "$P_HASH^{commit}" 2>/dev/null; } || exit 6
    save_prev   # pressing it again comes back to where we are now
    [ -n "$P_URL" ] && use_branch "$P_URL" "$P_BR"
    git checkout -f -B "$P_BR" "$P_HASH" || exit 7
    git branch --set-upstream-to="origin/$P_BR" "$P_BR" > /dev/null 2>&1
    drop_prebuilt
    do_reboot
    ;;

  bootpull)
    # wait up to 15 s for a wifi address (no wifi in the car: the device starts 15 s later while this is on)
    i=0
    while [ $i -lt 15 ] && ! ip -4 addr show wlan0 2>/dev/null | grep -q inet; do sleep 1; i=$((i+1)); done
    ip -4 addr show wlan0 2>/dev/null | grep -q inet || exit 1
    BR=$(git rev-parse --abbrev-ref HEAD)
    timeout 60 git fetch origin > /dev/null 2>&1 || exit 1
    REMOTE=$(git rev-parse --verify -q "origin/$BR") || exit 1
    [ "$REMOTE" != "$(git rev-parse HEAD)" ] || exit 1
    save_prev
    # release branches are published as rewritten release commits: take them as they are (like gitpull.sh)
    git reset --hard "origin/$BR" > /dev/null 2>&1 || exit 1
    exit 0
    ;;

  list)
    # the newest versions too (wifi only, short waits). Devices are installed as a shallow copy (only the history since
    # then), so reach back far enough for a full list.
    if ip -4 addr show wlan0 2> /dev/null | grep -q inet; then
      timeout 20 git fetch -q origin > /dev/null 2>&1
      if [ -f .git/shallow ]; then
        N=$(git rev-list --first-parent --count "$(history_ref)" 2> /dev/null)
        [ "${N:-0}" -lt 40 ] && timeout 30 git fetch -q --deepen=$((40 - ${N:-0})) origin > /dev/null 2>&1
      fi
    fi
    # release branches: one commit per 배포 ("OPTECH C2 2026.12.05"); the date is the commit's own (made in Korea)
    NOW=$(git rev-parse HEAD)
    git log --first-parent -n 40 --date=format:'%Y-%m-%d %H:%M' --format='%H%x09%ad%x09%s' "$(history_ref)" 2> /dev/null |
      while IFS=$'\t' read -r H D S; do
        [ "$H" = "$NOW" ] && M=1 || M=0
        printf '%s\t%s\t%s\t%s\n' "$H" "$D" "$M" "$S"
      done
    exit 0
    ;;

  goto)
    H="$2"
    echo "$H" | grep -Eq '^[0-9a-f]{7,40}$' || exit 2
    BR=$(git rev-parse --abbrev-ref HEAD)
    [ -n "$BR" ] && [ "$BR" != "HEAD" ] || exit 10
    # only a version of this branch's own history (the list above), never any other commit
    git merge-base --is-ancestor "$H" "$(history_ref)" 2> /dev/null || exit 8
    [ "$(git rev-parse "$H^{commit}")" != "$(git rev-parse HEAD)" ] || exit 9
    save_prev   # '이전 버전으로 되돌리기' comes back to the version in use now
    git checkout -f -B "$BR" "$H" || exit 7
    git branch --set-upstream-to="origin/$BR" "$BR" > /dev/null 2>&1
    # '켤 때마다 자동 업데이트' would take the newest version again at the next start
    [ -d /data/params/d ] && printf '0' > /data/params/d/OptechGitPullOnBoot
    drop_prebuilt
    do_reboot
    ;;
  c2op)
    # 2026-12-18 C2 최신 오픈파일럿: 설치·되돌리기 일은 모두 기기 쪽 관리 스크립트(/data/c2op/bin/c2op.sh)가 함 (한 곳에서
    # 관리하고 여기는 넘기기만). 깔 때는 받을 곳(/data/c2op/url)이나 PC 가 보낸 /data/c2inst 의 새 스크립트를 먼저 씀
    shift
    S=/data/c2op/bin/c2op.sh
    mkdir -p /data/c2op/bin
    if [ "$1" = install ]; then
      C2U=$(cat /data/c2op/url 2>/dev/null)
      rm -f $S.dl
      if [ -n "$C2U" ] && curl -fsSL -m 60 -o $S.dl "$C2U/c2op.sh" && head -1 $S.dl | grep -q bash; then
        :
      elif [ -f /data/c2inst/c2op.sh ]; then
        cp -f /data/c2inst/c2op.sh $S.dl
      fi
      [ -s $S.dl ] && chmod 755 $S.dl && mv -f $S.dl $S
      rm -f $S.dl
    fi
    [ -f $S ] || exit 6
    exec /data/data/com.termux/files/usr/bin/bash $S "$@"
    ;;
esac
exit 1
