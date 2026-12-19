#!/usr/bin/bash

if [ -z "$BASEDIR" ]; then
  BASEDIR="/data/openpilot"
fi

source "$BASEDIR/launch_env.sh"

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null && pwd )"

# optech 2026-12-06 (Niro HEV tester: Korean Wi-Fi names were boxes in Android's 'Select Wi-Fi'): Android's own screens
# (Wi-Fi / tethering settings, opened from the 네트워크 menu) draw with /system/fonts, and NEOS has no Korean font there
# (openpilot's own screens use their own fonts). Like OPKR launch_openpilot.sh: copy the Korean font + OPKR's fonts.xml
# (NEOS's list plus the ko / ar families; the files are in selfdrive/assets/addon/font since the apilot base) once, when
# /system/etc/fonts.xml has no Korean font yet (OPKR users already have it). /system must be writable (called inside
# two_init's remount). Fonts first, each copied to .tmp and renamed; fonts.xml last and only when every font is in place;
# NEOS's own fonts.xml kept as fonts.xml.neos. Android reads its fonts at boot: shows from the next reboot.
function android_korean_fonts {
  local src="$BASEDIR/selfdrive/assets/addon/font"
  [ -f "$src/fonts.xml" ] || return 0
  grep -q "KaiGenGothicKR" /system/etc/fonts.xml 2>/dev/null && return 0
  local free_kb=$(df -k /system | awk 'NR==2 {print $4}')
  if [ "${free_kb:-0}" -lt 51200 ]; then
    echo "Korean fonts for Android: not enough space on /system (${free_kb} KB)"
    return 0
  fi
  echo "Installing Korean fonts for Android..."
  local f n ok=1
  for f in "$src"/KaiGenGothicKR-*.ttf "$src"/NotoSansArabic-*.ttf; do
    n=$(basename "$f")
    [ "$(stat -c %s "$f")" = "$(stat -c %s "/system/fonts/$n" 2>/dev/null)" ] && continue
    if cp -f "$f" "/system/fonts/$n.tmp" && chmod 644 "/system/fonts/$n.tmp" && mv -f "/system/fonts/$n.tmp" "/system/fonts/$n"; then
      :
    else
      rm -f "/system/fonts/$n.tmp"
      ok=0
    fi
  done
  if [ $ok = 1 ]; then
    [ -f /system/etc/fonts.xml.neos ] || { cp -f /system/etc/fonts.xml /system/etc/fonts.xml.neos; chmod 644 /system/etc/fonts.xml.neos; }
    cp -f "$src/fonts.xml" /system/etc/fonts.xml.tmp && chmod 644 /system/etc/fonts.xml.tmp && \
      mv -f /system/etc/fonts.xml.tmp /system/etc/fonts.xml
  fi
  sync
}

function two_init {

  # mount -o remount,rw /system
  if [ ! -f /ONEPLUS ] && ! $(grep -q "letv" /proc/cmdline); then
    mount -o remount,rw /system
    sed -i -e 's#/dev/input/event1#/dev/input/event2#g' ~/.bash_profile
    touch /ONEPLUS
    mount -o remount,r /system
  else
    if [ ! -f /LEECO ]; then
      mount -o remount,rw /system
      touch /LEECO
      mount -o remount,r /system 
    fi
  fi
  # mount -o remount,r /system  
  
  neos=`cat /VERSION`
  if [ -f /ONEPLUS ] && [ $neos != 20 ] ; then
    mount -o remount,rw /system
    echo -n 20 > /VERSION
    mount -o remount,r /system
  fi

  # set IO scheduler
  setprop sys.io.scheduler noop
  for f in /sys/block/*/queue/scheduler; do
    echo noop > $f
  done

  # android gets two cores
  echo 0-1 > /dev/cpuset/background/cpus
  echo 0-1 > /dev/cpuset/system-background/cpus
  echo 0-1 > /dev/cpuset/foreground/cpus
  echo 0-1 > /dev/cpuset/foreground/boost/cpus
  echo 0-1 > /dev/cpuset/android/cpus

  # openpilot gets all the cores
  echo 0-3 > /dev/cpuset/app/cpus

  # mask off 2-3 from RPS and XPS - Receive/Transmit Packet Steering
  echo 3 | tee  /sys/class/net/*/queues/*/rps_cpus
  echo 3 | tee  /sys/class/net/*/queues/*/xps_cpus

  # *** set up governors ***

  # +50mW offroad, +500mW onroad for 30% more RAM bandwidth
#  echo "performance" > /sys/class/devfreq/soc:qcom,cpubw/governor
  echo 1056000 > /sys/class/devfreq/soc:qcom,m4m/max_freq

  # *** set up IRQ affinities ***

  # Collect RIL and other possibly long-running I/O interrupts onto CPU 1
  echo 1 > /proc/irq/78/smp_affinity_list # qcom,smd-modem (LTE radio)
  echo 1 > /proc/irq/33/smp_affinity_list # ufshcd (flash storage)
  echo 1 > /proc/irq/35/smp_affinity_list # wifi (wlan_pci)
  echo 1 > /proc/irq/6/smp_affinity_list  # MDSS

  # USB traffic needs realtime handling on cpu 3
  [ -d "/proc/irq/733" ] && echo 3 > /proc/irq/733/smp_affinity_list

  # GPU and camera get cpu 2
  #CAM_IRQS="177 178 179 180 181 182 183 184 185 186 192"
  CAM_IRQS="177 178 179 180 181 182 183 192"
  for irq in $CAM_IRQS; do
    echo 2 > /proc/irq/$irq/smp_affinity_list
  done
  echo 2 > /proc/irq/193/smp_affinity_list # GPU

  # give GPU threads RT priority
  for pid in $(pgrep "kgsl"); do
    chrt -f -p 52 $pid
  done

  # the flippening!
  #LD_LIBRARY_PATH="" content insert --uri content://settings/system --bind name:s:user_rotation --bind value:i:1

  # disable bluetooth
  service call bluetooth_manager 8

  # wifi scan
  wpa_cli IFNAME=wlan0 SCAN

  # install missing libs
  LIB_PATH="/data/openpilot/selfdrive/hardware/eon/libs"
  PY_LIB_DEST="/system/comma/usr/lib/python3.8/site-packages"
  mount -o remount,rw /system
  # mapd
  if [ ! -f "/system/comma/usr/lib/libgfortran.so.5.0.0" ]; then
    echo "Installing libgfortran..."
    tar -zxvf "$LIB_PATH/libgfortran.tar.gz" -C /system/comma/usr/lib/
  fi
  # mapd
  MODULE="opspline"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  MODULE="overpy"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  # laika
  MODULE="hatanaka"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  if [ ! -f "$PY_LIB_DEST/ncompress.cpython-38.so" ]; then
    echo "Installing ncompress.cpython-38.so..."
    cp -f "$LIB_PATH/ncompress.cpython-38.so" "$PY_LIB_DEST/"
  fi
  MODULE="importlib_resources"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  if [ ! -f "$PY_LIB_DEST/zipp.py" ]; then
    echo "Installing zipp.py..."
    cp -f "$LIB_PATH/zipp.py" "$PY_LIB_DEST/"
  fi
  # updated
  MODULE="markdown_it"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  MODULE="mdurl"
  if [ ! -d "$PY_LIB_DEST/$MODULE" ]; then
    echo "Installing $MODULE..."
    tar -zxvf "$LIB_PATH/$MODULE.tar.gz" -C "$PY_LIB_DEST/"
  fi
  # Korean font for Android's own screens (Wi-Fi names), see android_korean_fonts above
  android_korean_fonts
  mount -o remount,r /system


  # One-time fix for a subset of OP3T with gyro orientation offsets.
  # Remove and regenerate qcom sensor registry. Only done on OP3T mainboards.
  # Performed exactly once. The old registry is preserved just-in-case, and
  # doubles as a flag denoting we've already done the reset.
  if [ -f /ONEPLUS ] && [ ! -f "/persist/comma/op3t-sns-reg-backup" ]; then
    echo "Performing OP3T sensor registry reset"
    mv /persist/sensors/sns.reg /persist/comma/op3t-sns-reg-backup &&
      rm -f /persist/sensors/sensors_settings /persist/sensors/error_log /persist/sensors/gyro_sensitity_cal &&
      echo "restart" > /sys/kernel/debug/msm_subsys/slpi &&
      sleep 5  # Give Android sensor subsystem a moment to recover
  fi

  if [ ! -f "/data/ntune/common.json" ]; then
    mkdir /data/ntune
  fi

  if [ ! -f "/data/ntune/lat_torque_v4.json" ]; then
    cp /data/openpilot/ntune/lat_torque_v4.json /data/ntune/lat_torque_v4.json
  fi

  if [ ! -f "/data/ntune/common.json" ]; then
    cp /data/openpilot/ntune/common.json /data/ntune/common.json
  fi

  if [ ! -f "/data/ntune/scc.json" ]; then
    cp /data/openpilot/ntune/scc.json /data/ntune/scc.json
  fi

  if [ ! -f "/data/ntune/option.json" ]; then
    cp /data/openpilot/ntune/option.json /data/ntune/option.json
  fi

  if [ ! -f "/data/ntune/lat_lqr.json" ]; then
    cp /data/openpilot/ntune/lat_lqr.json /data/ntune/lat_lqr.json
  fi

}

function launch {
  # Remove orphaned git lock if it exists on boot
  [ -f "$DIR/.git/index.lock" ] && rm -f $DIR/.git/index.lock

  # Pull time from panda
  $DIR/selfdrive/boardd/set_time.py

  # optech (2026-11-27, like OPKR '부팅 시 Git Pull'): 소프트웨어 > '켤 때마다 자동 업데이트'. When a new version
  # came in, start this script again from the top so the new launch script runs (once: OPTECH_BOOT_PULLED)
  if [ "$(cat /data/params/d/OptechGitPullOnBoot 2>/dev/null)" = "1" ] && [ -z "$OPTECH_BOOT_PULLED" ]; then
    export OPTECH_BOOT_PULLED=1
    if /usr/bin/bash $DIR/selfdrive/assets/addon/sh/optech_git.sh bootpull; then
      exec /usr/bin/bash $DIR/launch_chffrplus.sh
    fi
  fi

  # handle pythonpath
  ln -sfn $(pwd) /data/pythonpath
  export PYTHONPATH="$PWD:$PWD/pyextra"

  two_init

  # optech 2026-12-18: C2 최신 오픈파일럿 (브랜치 바꾸기에서 고른 써니·스타·당근, NEOS 안 우분투에서 돎). 켜기 표시가
  # 있으면 기기 설정 바로 뒤에 그쪽으로 넘김 (/data/c2op/bin/c2_boot.sh, 일은 모두 그쪽에서). 그쪽이 띄우지 않기로 하면
  # (설치가 없거나 연달아 못 뜸) 여기로 돌아와 그대로 켜짐
  if [ -s /data/c2op/boot ] && [ -f /data/c2op/bin/c2_boot.sh ]; then
    /data/data/com.termux/files/usr/bin/bash /data/c2op/bin/c2_boot.sh
  fi

  # write tmux scrollback to a file
  #tmux capture-pane -pq -S-1000 > /tmp/launch_log

  # OPTECH release with the build inside (2026-12-11, testers: the first install builds for too long): the release
  # branch tip carries the built files and the tracked mark .optech_prebuilt, so its commit counts as built here.
  # '빠른 부팅' off (OpkrPrebuiltOn 0) still builds; a branch without the mark (the -dev branches) builds as before.
  if [ -f "$BASEDIR/.optech_prebuilt" ] && [ "$(cat /data/params/d/OpkrPrebuiltOn 2>/dev/null)" != "0" ] && \
     git -C "$BASEDIR" ls-files --error-unmatch .optech_prebuilt > /dev/null 2>&1; then
    git -C "$BASEDIR" rev-parse HEAD > "$BASEDIR/.prebuilt_commit" 2>/dev/null && touch "$BASEDIR/prebuilt"
  fi

  # fast boot: keep prebuilt only while the code is the same commit that was built
  if [ -f "$BASEDIR/prebuilt" ]; then
    CUR_COMMIT=$(git -C "$BASEDIR" rev-parse HEAD 2>/dev/null)
    BUILT_COMMIT=$(cat "$BASEDIR/.prebuilt_commit" 2>/dev/null)
    if [ -z "$CUR_COMMIT" ] || [ "$CUR_COMMIT" != "$BUILT_COMMIT" ]; then
      rm -f "$BASEDIR/prebuilt"
    fi
  fi

  if [ -f "$BASEDIR/prebuilt" ]; then
    python /data/openpilot/common/spinner.py &
  fi

  dongleid=`cat /data/params/d/DongleId`

  if [[ $dongleid == *"Unregistered"* ]]; then
    echo -en "000000" > /data/params/d/DongleId
  fi

  # start manager
  # build.py does nothing when prebuilt exists, so skip its python start too
  cd selfdrive/manager
  if [ -f "$BASEDIR/prebuilt" ]; then
    ./manager.py
  else
    ./build.py && ./manager.py
  fi
}

launch
