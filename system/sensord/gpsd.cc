// optech 2026-12-05 (optech-hkg selfdrive/sensord/gpsd.cc, 2026-11-17): phone built-in GPS (LePro3 / OnePlus 3
// msm8996 on EON and C2) through the Android GPS HAL. User: every spst drive record had no GPS fix at all (K5 on a LePro3
// and on a C2, Ray EV), while optech-hkg, which uses this program, gets one. spst only had the panda uBlox path
// (boardd pigeon_thread -> ubloxd); on EON that is now off and this program is the only publisher of
// (2026-12-06: only when 고급 > 'GPS 종류' picks the phone GPS - 자동 does when the panda has no uBlox - since a Bolt EUV
// tester's device saw 0-2 satellites here but 11-17 with its panda uBlox; then ubloxd does not run, see process_config.py):
//   gpsLocationExternal: same message ubloxd sends, so locationd (UbloxAvailable -> gpsLocationExternal), the speed
//                        camera, the screen, the drive records and their GPS clock work unchanged
//   ubloxGnss.measurementReport: satellites seen with cno = HAL snr (dB-Hz), only for the screen GPS summary
// The engine runs only while onroad or while GpsCheck is set, to save battery.
// Based on commaai/openpilot v0.7.10 selfdrive/sensord/gpsd.cc.
//
// optech 2026-12-05 (optech-hkg 01d7b1293, same day): hkg testers' drive logs had whole drives without a single
// HAL report (K5 JF 3 days, Niro, Seltos 2 drives) while other drives of the same devices worked. Before, a failed HAL init left gpsd idle until the next
// boot, and an engine that never reported was never touched. Now:
//  - HAL init failed: tried again every 10 s;
//  - engine on but no report (satellite list or location): 60 s after a start (working devices: first report after
//    2-31 s), 30 s after the last one (gaps up to 16 s seen): stop + start, twice; then the HAL is closed and opened
//    again (init), and the same from the start. In the Niro logs the first report came 1-2 s after the clock was set
//    from the network (the Android location service then kicks the engine), never before - a restart may do the same;
//  - every step, and 5 minutes on the road with 0 satellites (antenna?), goes to /data/drivelog/diag.txt (in the
//    drive log zip), at most 40 lines a boot.
#include <pthread.h>
#include <sys/resource.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <mutex>
#include <string>

#include <hardware/gps.h>

#include "cereal/messaging/messaging.h"
#include "common/params.h"
#include "common/swaglog.h"
#include "common/timing.h"
#include "common/util.h"

ExitHandler do_exit;

namespace {

const double INIT_RETRY_MS = 10000.;    // HAL init failed: try again after this
const double FIRST_REPORT_MS = 60000.;  // engine (re)started, no report at all for this long: restart it
const double SILENT_MS = 30000.;        // reports stopped for this long: restart it
const int RESTARTS_BEFORE_REOPEN = 2;   // stop + start this many times, then close and open the HAL again
const double ZERO_SATS_MS = 300000.;    // engine on this long and never a satellite: note it once (antenna?)
const char *DIAG_FILE = "/data/drivelog/diag.txt";  // selfdrive/optech/drivelog.py DIAG_FILE

PubMaster *pm = nullptr;
std::mutex pm_lock;  // HAL callbacks may come from different HAL threads
const GpsInterface *gps_iface = nullptr;
hw_device_t *gps_dev = nullptr;
std::atomic<double> last_report_ms{0.};  // last satellite list or location from the HAL
std::atomic<int> max_sats{0};            // most satellites in one list since the engine started

// one line for diag.txt, same time format as drivelog.diag_write; the text goes through fputs, not a format string
// (NEOS printf cuts a format at Korean text)
void diag(const std::string &text) {
  static int lines = 0;
  if (++lines > 40) return;
  FILE *f = fopen(DIAG_FILE, "a");
  if (f == nullptr) return;
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  struct tm tm;
  localtime_r(&ts.tv_sec, &tm);
  char stamp[32];
  strftime(stamp, sizeof(stamp), "%m-%d %H:%M:%S", &tm);
  fprintf(f, "%s.%03ld ", stamp, ts.tv_nsec / 1000000L);
  fputs(text.c_str(), f);
  fputs("\n", f);
  fclose(f);
}

// the clock is set (network / GPS time) or still the 1970 one after a boot without network
std::string clock_text() {
  return time(nullptr) > 1600000000 ? "시계 맞음" : "시계 1970";
}

void send(const char *name, MessageBuilder &msg) {
  std::lock_guard<std::mutex> lk(pm_lock);
  if (pm) pm->send(name, msg);
}

void location_cb(GpsLocation *location) {
  last_report_ms = millis_since_boot();
  MessageBuilder msg;
  auto loc = msg.initEvent().initGpsLocationExternal();
  const bool has_fix = location->flags & GPS_LOCATION_HAS_LAT_LONG;
  const float speed = (location->flags & GPS_LOCATION_HAS_SPEED) ? location->speed : 0.0f;
  const float bearing = (location->flags & GPS_LOCATION_HAS_BEARING) ? location->bearing : 0.0f;
  const float acc = (location->flags & GPS_LOCATION_HAS_ACCURACY) ? location->accuracy : 100.0f;
  loc.setSource(cereal::GpsLocationData::SensorSource::ANDROID);
  loc.setFlags(has_fix ? 1 : 0);  // bit 0 = valid fix, like ublox NAV-PVT gnssFixOK (locationd: flags % 2)
  loc.setLatitude(location->latitude);
  loc.setLongitude(location->longitude);
  loc.setAltitude(location->altitude);
  loc.setSpeed(speed);
  loc.setBearingDeg(bearing);
  loc.setAccuracy(acc);
  loc.setUnixTimestampMillis(location->timestamp);
  const float rad = bearing * M_PI / 180.0f;
  float vned[] = {speed * cosf(rad), speed * sinf(rad), 0.0f};
  loc.setVNED(vned);
  // the HAL has no vertical/speed/bearing accuracy: rough values so locationd's sanity checks accept the fix
  loc.setVerticalAccuracy(acc * 1.5f);
  loc.setSpeedAccuracy(1.0f);
  loc.setBearingAccuracyDeg(speed > 2.0f ? 10.0f : 180.0f);
  send("gpsLocationExternal", msg);
}

void sv_status_cb(GpsSvStatus *sv_status) {
  last_report_ms = millis_since_boot();
  const int num = std::max(0, std::min<int>(sv_status->num_svs, GPS_MAX_SVS));
  if (num > max_sats) max_sats = num;
  MessageBuilder msg;
  auto mr = msg.initEvent().initUbloxGnss().initMeasurementReport();
  mr.setNumMeas(num);
  auto meas = mr.initMeasurements(num);
  for (int i = 0; i < num; i++) {
    meas[i].setSvId(sv_status->sv_list[i].prn);
    meas[i].setCno(std::max(0, std::min(255, (int)lroundf(sv_status->sv_list[i].snr))));
  }
  send("ubloxGnss", msg);
}

void status_cb(GpsStatus *status) { LOGD("gpsd status %d", status->status); }
void nmea_cb(GpsUtcTime, const char *, int) {}
void set_capabilities_cb(uint32_t capabilities) { LOGD("gpsd capabilities %08x", capabilities); }
void acquire_wakelock_cb() {}
void release_wakelock_cb() {}
void request_utc_time_cb() {}

pthread_t create_thread_cb(const char *name, void (*start)(void *), void *arg) {
  LOG("gpsd creating thread: %s", name);
  pthread_t thread;
  pthread_create(&thread, nullptr, (void *(*)(void *))start, arg);
  return thread;
}

GpsCallbacks gps_callbacks = {
  sizeof(GpsCallbacks), location_cb, status_cb, sv_status_cb, nmea_cb, set_capabilities_cb,
  acquire_wakelock_cb, release_wakelock_cb, create_thread_cb, request_utc_time_cb,
};

void gps_close() {
  if (gps_iface != nullptr) gps_iface->cleanup();
  gps_iface = nullptr;
  if (gps_dev != nullptr && gps_dev->close != nullptr) gps_dev->close(gps_dev);
  gps_dev = nullptr;
}

bool gps_init() {
  hw_module_t *module = nullptr;
  if (hw_get_module(GPS_HARDWARE_MODULE_ID, (hw_module_t const **)&module) != 0 || module == nullptr) {
    LOGE("gpsd: no GPS HAL module");
    return false;
  }
  module->methods->open(module, GPS_HARDWARE_MODULE_ID, &gps_dev);
  if (gps_dev == nullptr) {
    LOGE("gpsd: GPS HAL open failed");
    return false;
  }
  gps_device_t *gps_device = (gps_device_t *)gps_dev;
  gps_iface = gps_device->get_gps_interface(gps_device);
  if (gps_iface == nullptr || gps_iface->init(&gps_callbacks) != 0) {
    LOGE("gpsd: GPS HAL init failed");
    gps_iface = nullptr;  // no cleanup for an interface that never came up
    if (gps_dev->close != nullptr) gps_dev->close(gps_dev);
    gps_dev = nullptr;
    return false;
  }
  gps_iface->set_position_mode(GPS_POSITION_MODE_STANDALONE, GPS_POSITION_RECURRENCE_PERIODIC, 100, 0, 0);
  return true;
}

void engine_start() {
  max_sats = 0;
  gps_iface->start();
}

}  // namespace

int main() {
  setpriority(PRIO_PROCESS, 0, -13);
  pm = new PubMaster({"gpsLocationExternal", "ubloxGnss"});

  Params params;
  bool ready = gps_init();
  int init_tries = 1;
  double next_init_ms = millis_since_boot() + INIT_RETRY_MS;
  if (!ready) diag("gpsd: GPS 장치 열기 실패 - 10초마다 다시 시도");

  bool running = false;
  double start_ms = 0.;    // engine started (or restarted) at
  double drive_ms = 0.;    // engine started for this drive (onroad / GPS 확인) at
  int restarts = 0;        // stop + start since the HAL was opened, without a report
  int kicks = 0;           // stop + start or HAL reopen since the last report
  bool told_first = false; // first report of this drive written
  bool told_zero = false;  // 'no satellite in 5 minutes' written for this engine run
  while (!do_exit) {
    const double now = millis_since_boot();
    if (!ready) {
      if (!params.getBool("IsOnroad") && !params.getBool("GpsCheck")) {
        kicks = 0;  // the drive ended while the HAL was closed: the next start is a new drive
      }
      if (now >= next_init_ms) {
        init_tries += 1;
        ready = gps_init();
        next_init_ms = now + INIT_RETRY_MS;
        if (ready) diag("gpsd: GPS 장치 열림 (" + std::to_string(init_tries) + "번째 시도)");
      }
      util::sleep_for(1000);
      continue;
    }

    const bool want = params.getBool("IsOnroad") || params.getBool("GpsCheck");
    if (want && !running) {
      LOGW("gpsd: starting phone GPS");
      engine_start();
      running = true;
      start_ms = now;
      if (kicks == 0) {  // a new drive (not the restart after a HAL reopen)
        drive_ms = now;
        told_first = false;
      }
      told_zero = false;
    } else if (!want && running) {
      LOGW("gpsd: stopping phone GPS");
      gps_iface->stop();
      running = false;
      restarts = 0;
      kicks = 0;
    } else if (running) {
      const bool heard = last_report_ms.load() > start_ms;  // a report since this (re)start
      if (heard && !told_first) {
        diag("gpsd: 첫 GPS 보고 " + std::to_string((int)((last_report_ms.load() - drive_ms) / 1000.)) + "초 뒤 (" +
             clock_text() + ")");
        told_first = true;
      }
      if (heard && kicks > 0) {
        diag("gpsd: GPS 보고 다시 옴 (깨우기 " + std::to_string(kicks) + "번 뒤)");
        kicks = 0;
        restarts = 0;
      }
      const bool silent = heard ? (now - last_report_ms.load() > SILENT_MS) : (now - start_ms > FIRST_REPORT_MS);
      if (silent) {
        kicks += 1;
        restarts += 1;
        if (restarts <= RESTARTS_BEFORE_REOPEN) {
          diag(std::string("gpsd: ") + (heard ? "30초 동안 GPS 보고 끊김" : "켠 지 60초 동안 GPS 보고 없음") +
               " - GPS 껐다 켬 (" + std::to_string(kicks) + "번째, " + clock_text() + ")");
          gps_iface->stop();
          util::sleep_for(1000);
          engine_start();
          start_ms = millis_since_boot();
        } else {
          diag("gpsd: 껐다 켜도 GPS 보고 없음 - GPS 장치 다시 엶 (" + std::to_string(kicks) + "번째)");
          gps_iface->stop();
          gps_close();
          running = false;  // the next loop starts the engine again (want), kicks kept
          restarts = 0;
          ready = gps_init();
          init_tries = 1;
          next_init_ms = millis_since_boot() + INIT_RETRY_MS;
          if (!ready) diag("gpsd: GPS 장치 다시 열기 실패 - 10초마다 다시 시도");
        }
      } else if (!told_zero && heard && max_sats.load() == 0 && now - start_ms > ZERO_SATS_MS) {
        diag("gpsd: GPS 켠 지 5분 동안 위성 0개 (보고는 옴: 안테나 연결 확인 필요)");
        told_zero = true;
      }
    }
    util::sleep_for(1000);
  }

  if (running) gps_iface->stop();
  gps_close();
  std::lock_guard<std::mutex> lk(pm_lock);
  delete pm;
  pm = nullptr;
  return 0;
}
