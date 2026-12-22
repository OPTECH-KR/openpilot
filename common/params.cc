#include "common/params.h"

#include <dirent.h>
#include <sys/file.h>

#include <algorithm>
#include <csignal>
#include <unordered_map>

#include "common/swaglog.h"
#include "common/util.h"
#include "system/hardware/hw.h"

namespace {

volatile sig_atomic_t params_do_exit = 0;
void params_sig_handler(int signal) {
  params_do_exit = 1;
}

int fsync_dir(const std::string &path) {
  int result = -1;
  int fd = HANDLE_EINTR(open(path.c_str(), O_RDONLY, 0755));
  if (fd >= 0) {
    result = fsync(fd);
    close(fd);
  }
  return result;
}

bool create_params_path(const std::string &param_path, const std::string &key_path) {
  // Make sure params path exists
  if (!util::file_exists(param_path) && !util::create_directories(param_path, 0775)) {
    return false;
  }

  // See if the symlink exists, otherwise create it
  if (!util::file_exists(key_path)) {
    // 1) Create temp folder
    // 2) Symlink it to temp link
    // 3) Move symlink to <params>/d

    std::string tmp_path = param_path + "/.tmp_XXXXXX";
    // this should be OK since mkdtemp just replaces characters in place
    char *tmp_dir = mkdtemp((char *)tmp_path.c_str());
    if (tmp_dir == NULL) {
      return false;
    }

    std::string link_path = std::string(tmp_dir) + ".link";
    if (symlink(tmp_dir, link_path.c_str()) != 0) {
      return false;
    }

    // don't return false if it has been created by other
    if (rename(link_path.c_str(), key_path.c_str()) != 0 && errno != EEXIST) {
      return false;
    }
  }

  return true;
}

std::string ensure_params_path(const std::string &prefix, const std::string &path = {}) {
  std::string params_path = path.empty() ? Path::params() : path;
  if (!create_params_path(params_path, params_path + prefix)) {
    throw std::runtime_error(util::string_format("Failed to ensure params path, errno=%d", errno));
  }
  return params_path;
}

class FileLock {
public:
  FileLock(const std::string &fn) {
    fd_ = HANDLE_EINTR(open(fn.c_str(), O_CREAT, 0775));
    if (fd_ < 0 || HANDLE_EINTR(flock(fd_, LOCK_EX)) < 0) {
      LOGE("Failed to lock file %s, errno=%d", fn.c_str(), errno);
    }
  }
  ~FileLock() { close(fd_); }

private:
  int fd_ = -1;
};

std::unordered_map<std::string, uint32_t> keys = {
    {"AccessToken", CLEAR_ON_MANAGER_START | DONT_LOG},
    {"ApiCache_Device", PERSISTENT},
    {"ApiCache_DriveStats", PERSISTENT},
    {"ApiCache_NavDestinations", PERSISTENT},
    {"AssistNowToken", PERSISTENT},
    {"AthenadPid", PERSISTENT},
    {"AthenadUploadQueue", PERSISTENT},
    {"CalibrationParams", PERSISTENT},
    {"CameraDebugExpGain", CLEAR_ON_MANAGER_START},
    {"CameraDebugExpTime", CLEAR_ON_MANAGER_START},
    {"CarBatteryCapacity", PERSISTENT},
    {"CarParams", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"CarParamsCache", CLEAR_ON_MANAGER_START},
    {"CarParamsPersistent", PERSISTENT},
    {"CarParamsPrevRoute", PERSISTENT},
    {"CarVin", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"CompletedTrainingVersion", PERSISTENT},
    {"ControlsReady", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"CurrentBootlog", PERSISTENT},
    {"CurrentRoute", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"DisableLogging", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"DisablePowerDown", PERSISTENT},
    {"DisableUpdates", PERSISTENT},
    {"DisengageOnAccelerator", PERSISTENT},
    {"DmModelInitialized", CLEAR_ON_ONROAD_TRANSITION},
    {"DongleId", PERSISTENT},
    {"DoReboot", CLEAR_ON_MANAGER_START},
    {"DoShutdown", CLEAR_ON_MANAGER_START},
    {"DoUninstall", CLEAR_ON_MANAGER_START},
    {"ExperimentalLongitudinalEnabled", PERSISTENT},
    {"ExperimentalMode", PERSISTENT},
    {"ExperimentalModeConfirmed", PERSISTENT},
    {"FirmwareQueryDone", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"ForcePowerDown", PERSISTENT},
    {"GitBranch", PERSISTENT},
    {"GitCommit", PERSISTENT},
    {"GitCommitRemote", PERSISTENT},
    {"GitCommitDate", PERSISTENT},
    {"GitDiff", PERSISTENT},
    {"GithubSshKeys", PERSISTENT},
    {"GithubUsername", PERSISTENT},
    {"GitRemote", PERSISTENT},
    {"GsmApn", PERSISTENT},
    {"GsmMetered", PERSISTENT},
    {"GsmRoaming", PERSISTENT},
    {"HardwareSerial", PERSISTENT},
    {"HasAcceptedTerms", PERSISTENT},
    {"IMEI", PERSISTENT},
    {"InstallDate", PERSISTENT},
    {"IsDriverViewEnabled", CLEAR_ON_MANAGER_START},
    {"IsEngaged", PERSISTENT},
    {"IsLdwEnabled", PERSISTENT},
    {"IsMetric", PERSISTENT},
    {"IsOffroad", CLEAR_ON_MANAGER_START},
    {"IsOnroad", PERSISTENT},
    {"IsRhdDetected", PERSISTENT},
    {"IsReleaseBranch", CLEAR_ON_MANAGER_START},
    {"IsTakingSnapshot", CLEAR_ON_MANAGER_START},
    {"IsTestedBranch", CLEAR_ON_MANAGER_START},
    {"IsUpdateAvailable", CLEAR_ON_MANAGER_START},
    {"JoystickDebugMode", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"LaikadEphemerisV3", PERSISTENT | DONT_LOG},
    {"LanguageSetting", PERSISTENT},
    {"LastAthenaPingTime", CLEAR_ON_MANAGER_START},
    {"LastGPSPosition", PERSISTENT},
    {"LastManagerExitReason", CLEAR_ON_MANAGER_START},
    {"LastOffroadStatusPacket", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"LastPowerDropDetected", CLEAR_ON_MANAGER_START},
    {"LastSystemShutdown", CLEAR_ON_MANAGER_START},
    {"LastUpdateException", CLEAR_ON_MANAGER_START},
    {"LastUpdateTime", PERSISTENT},
    {"LiveParameters", PERSISTENT},
    {"LiveTorqueCarParams", PERSISTENT},
    {"LiveTorqueParameters", PERSISTENT | DONT_LOG},
    {"LongitudinalPersonality", PERSISTENT},
    {"NavDestination", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"NavDestinationWaypoints", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"NavSettingLeftSide", PERSISTENT},
    {"NavSettingTime24h", PERSISTENT},
    {"NavdRender", PERSISTENT},
    {"ObdMultiplexingChanged", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"ObdMultiplexingEnabled", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"Offroad_BadNvme", CLEAR_ON_MANAGER_START},
    {"Offroad_CarUnrecognized", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"Offroad_ConnectivityNeeded", CLEAR_ON_MANAGER_START},
    {"Offroad_ConnectivityNeededPrompt", CLEAR_ON_MANAGER_START},
    {"Offroad_InvalidTime", CLEAR_ON_MANAGER_START},
    {"Offroad_IsTakingSnapshot", CLEAR_ON_MANAGER_START},
    {"Offroad_NeosUpdate", CLEAR_ON_MANAGER_START},
    {"Offroad_NoFirmware", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"Offroad_Recalibration", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"Offroad_StorageMissing", CLEAR_ON_MANAGER_START},
    {"Offroad_TemperatureTooHigh", CLEAR_ON_MANAGER_START},
    {"Offroad_UnofficialHardware", CLEAR_ON_MANAGER_START},
    {"Offroad_UpdateFailed", CLEAR_ON_MANAGER_START},
    {"OpenpilotEnabledToggle", PERSISTENT},
    {"PandaHeartbeatLost", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"PandaLogState", PERSISTENT},
    {"PandaSignatures", CLEAR_ON_MANAGER_START},
    {"Passive", PERSISTENT},
    {"PrimeType", PERSISTENT},
    {"RecordFront", PERSISTENT},
    {"RecordFrontLock", PERSISTENT},  // for the internal fleet
    {"ReplayControlsState", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"ShouldDoUpdate", CLEAR_ON_MANAGER_START},
    {"SnoozeUpdate", CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION},
    {"SshEnabled", PERSISTENT},
    {"SubscriberInfo", PERSISTENT},
    {"TermsVersion", PERSISTENT},
    {"Timezone", PERSISTENT},
    {"TrainingVersion", PERSISTENT},
    {"UbloxAvailable", PERSISTENT},
    {"UpdateAvailable", CLEAR_ON_MANAGER_START | CLEAR_ON_ONROAD_TRANSITION},
    {"UpdateFailedCount", CLEAR_ON_MANAGER_START},
    {"UpdaterAvailableBranches", CLEAR_ON_MANAGER_START},
    {"UpdaterCurrentDescription", CLEAR_ON_MANAGER_START},
    {"UpdaterCurrentReleaseNotes", CLEAR_ON_MANAGER_START},
    {"UpdaterFetchAvailable", CLEAR_ON_MANAGER_START},
    {"UpdaterNewDescription", CLEAR_ON_MANAGER_START},
    {"UpdaterNewReleaseNotes", CLEAR_ON_MANAGER_START},
    {"UpdaterState", CLEAR_ON_MANAGER_START},
    {"UpdaterTargetBranch", CLEAR_ON_MANAGER_START},
    {"Version", PERSISTENT},
    {"VisionRadarToggle", PERSISTENT},
    {"WheeledBody", PERSISTENT},

    {"dp_0813", PERSISTENT},
    {"dp_no_gps_ctrl", PERSISTENT},
    {"dp_no_fan_ctrl", PERSISTENT},
    {"dp_logging", PERSISTENT},
    {"dp_lat_controller", PERSISTENT},

    // dp - car selector
    {"dp_car_assigned", PERSISTENT},
    {"dp_car_list", PERSISTENT},
    {"dp_device_no_ir_ctrl", PERSISTENT},
    {"dp_alka", PERSISTENT},
    {"dp_mapd", PERSISTENT},
    {"dp_lat_lane_priority_mode", PERSISTENT},
    {"dp_0813", PERSISTENT},
    {"dp_device_auto_shutdown", PERSISTENT},
    {"dp_device_auto_shutdown_in", PERSISTENT},
    {"dp_toyota_sng", PERSISTENT},
    {"dp_toyota_enhanced_bsm", PERSISTENT},
    {"dp_toyota_auto_lock", PERSISTENT},
    {"dp_toyota_auto_unlock", PERSISTENT},
    {"dp_device_audible_alert_mode", PERSISTENT},
    {"dp_device_disable_temp_check", PERSISTENT},
    {"dp_car_dashcam_mode_removal", PERSISTENT},
    {"dp_device_enable_comma_registration", PERSISTENT},
    {"dp_long_accel_profile", PERSISTENT},
    {"OptechHud", PERSISTENT},
    {"OptechShowDeviceState", PERSISTENT},
    {"OptechSpeedCam", PERSISTENT},
    {"OptechSpeedCamDecel", PERSISTENT},
    {"OptechCamDecelStart", PERSISTENT},
    {"OptechCamDecelEnd", PERSISTENT},
    {"OptechCamSafetyFactor", PERSISTENT},
    {"BoltPedal", PERSISTENT},
    {"BoltPedalMax", PERSISTENT},
    {"BoltPedalDrive", PERSISTENT},
    {"BoltYear2017", PERSISTENT},
    {"OptechHkgCameraScc", PERSISTENT},
    {"SccConnectedBus2", PERSISTENT},
    {"EnableRadarTracks", PERSISTENT},
    {"OptechRadarTracksSet", PERSISTENT},
    {"OptechRadarTracksResult", PERSISTENT},
    {"OptechCruiseSetCurrent", PERSISTENT},
    {"OptechAutoHoldKeep", PERSISTENT},  // HKG > 오토홀드 때 오픈파일럿 유지 (2026-12-04)
    {"OptechStockSccSpeed", PERSISTENT},  // HKG > 순정 SCC 자동 감속 (카메라·커브, 2026-12-04)
    {"OptechHudBlink", PERSISTENT},  // HKG > 카메라 구간 HUD 깜박임 (0 AUTO+차선 그림, 1 AUTO만, 2 깜박이지 않음, 3 사용 안 함; 2026-12-04)
    {"AutoSyncCruiseSpeedMax", PERSISTENT},  // HKG > 가속페달 속도 맞춤 상한 (optech-hkg name, 2026-12-04)
    {"AutoSpeedUptoRoadSpeedLimit", PERSISTENT},  // HKG > 제한속도까지 자동 올림 (optech-hkg name, 2026-12-04)
    {"OptechFromHkg", PERSISTENT},  // "1": this device came from optech-hkg (manager.py, checked once)
    {"OptechBrakeResumeMode", PERSISTENT},  // HKG > 브레이크 후 다시 켜기 (optech-hkg name, 2026-12-04; 2 off on spst)
    {"OptechGasResume", PERSISTENT},  // HKG > 악셀로 다시 켜기
    {"OptechGasResumeSpeed", PERSISTENT},  // HKG > 악셀로 켜지는 속도 (km/h)
    {"OptechGasResumeTarget", PERSISTENT},  // HKG > 악셀로 켜질 때 속도
    // optech-hkg menu items (토글 / OPTECH tabs)
    {"OptechDmMode", PERSISTENT},
    {"OptechLdwsCar", PERSISTENT},
    {"OptechOffShutdown", PERSISTENT},
    {"OptechSettingsTimeout", PERSISTENT},
    {"OptechDriveDim", PERSISTENT},
    {"OpkrHotspotOnBoot", PERSISTENT},
    {"OptechLatMethod", PERSISTENT},
    {"OptechStockNavi", PERSISTENT},  // HKG > 순정 내비 사용 (hyundai interface STOCK_NAVI, optech-hkg naviCluster)
    {"OptechSteerMax", PERSISTENT},  // HKG > 최대 조향 힘 (hyundai values.optech_steer_max, optech-hkg 86f925e35)
    {"OptechPidKp", PERSISTENT},
    {"OptechPidKi", PERSISTENT},
    {"OptechPidKf", PERSISTENT},
    {"OptechIndiInner", PERSISTENT},
    {"OptechIndiOuter", PERSISTENT},
    {"OptechIndiTime", PERSISTENT},
    {"OptechIndiAct", PERSISTENT},
    {"OptechLqrScale", PERSISTENT},
    {"OptechLqrKi", PERSISTENT},
    {"OptechLqrDcGain", PERSISTENT},
    {"SteerRatioApply", PERSISTENT},
    {"LiveSteerRatioApply", PERSISTENT},
    {"SteerActuatorDelay", PERSISTENT},
    {"LateralTorqueCustom", PERSISTENT},
    {"LateralTorqueAccelFactor", PERSISTENT},
    {"LateralTorqueFriction", PERSISTENT},
    // optech-hkg stage 2 (주행 화면, 신호등, APM, GPS 확인, NNFF, 주행 기록, 녹화)
    {"OptechNaviLinkMode", PERSISTENT},
    {"OptechNaviLinkVer", PERSISTENT},  // "2": 내비 연동 방식 has the 2026-11-25 meaning (manager.py optech_navi_link_migrate)
    {"HapticFeedbackWhenSpeedCamera", PERSISTENT},
    {"OptechSignalEnable", PERSISTENT},
    {"OptechGreenAlert", PERSISTENT},
    {"GpsCheck", CLEAR_ON_MANAGER_START},
    {"ShowTpms", PERSISTENT},
    {"ShowGpsInfo", PERSISTENT},
    {"ShowBlindSpot", PERSISTENT},
    {"ShowRadarInfo", PERSISTENT},
    {"ShowConnInfo", PERSISTENT},
    {"OptechShowRecordBtn", PERSISTENT},
    {"OptechWebServer", PERSISTENT},  // 고급 > 웹 접속 (selfdrive/optech_web/server.py, port 7000)
    {"OptechShowGpsSpeed", PERSISTENT},  // 화면 > GPS 속도 (the box under the set speed, optech-hkg)
    {"OptechShowGapBox", PERSISTENT},  // 화면 > 차간 거리 표시 (optech-hkg 2026-12-02): the steps above the gear tile
    {"OptechLeadSource", PERSISTENT},  // 화면 > 앞차 인식 표시 (optech-hkg 2026-12-04): '레이더' / '카메라' by the lead
    {"OptechCamTargetBlink", PERSISTENT},  // 주행 > 과속카메라 > 감속목표 깜박임 (2026-12-04): 카메라 감속 중 화면 '감속목표' 칸 1Hz
    {"OpkrBattLess", PERSISTENT},  // 화면 > 배터리리스 사용 (optech-hkg 2026-11-28, OPKR same name): no battery boxes
    {"OptechGitPullOnBoot", PERSISTENT},  // 소프트웨어 > 켤 때마다 자동 업데이트 (launch_chffrplus.sh, optech_git.sh bootpull)
    {"PathOffset", PERSISTENT},
    {"OptechBlinkerSteerPause", PERSISTENT},  // 조향 > 깜빡이 켜면 조향 잠시 멈춤 (optech-hkg 12-10, 2026-12-11)
    {"LaneChangeNeedTorque", PERSISTENT},     // 조향 > 차선변경 방식 -1 끄기 / 0 즉시 / 1 넛지 (당근 키, 2026-12-17)
    {"LaneChangeDelay", PERSISTENT},          // 조향 > 차선변경 지연 시간 x0.1 s (당근 키, 2026-12-17)
    {"SoundVolumeAdjust", PERSISTENT},        // 화면 > 소리 > 전체 음량 % (당근 키, 2026-12-17)
    {"SoundVolumeAdjustEngage", PERSISTENT},  // 화면 > 소리 > 켜짐·꺼짐 알림음 음량 % (당근 키, 2026-12-17)
    {"OptechSteerButton", PERSISTENT},  // HKG > 조향 버튼으로 조향 켜기 (optech-hkg 12-13, optech_steer_engage.py)
    {"OptechAutoSteer", PERSISTENT},    // HKG > 자동 조향 (optech-hkg 12-13)
    {"OptechLaneCentering", PERSISTENT},  // 조향 > 차선 가운데 맞추기 (StarPilot lane centering, 2026-12-05)
    {"OptechLaneCenteringStrength", PERSISTENT},  // 조향 > 차선 가운데 맞추기 세기 (0.1 단위, 15 = 1.5)
    {"OptechMdpsProbeOff", PERSISTENT},  // 2026-12-06 MDPS 저속개조: another brand here -> the panda never looks (boardd)
    {"OptechGpsSource", PERSISTENT},  // 고급 > GPS 종류: 0 자동, 1 판다 GPS, 2 폰 내장 GPS (2026-12-06, read at start)
    // GPS 자동 (selfdrive/optech/optech_gps.py, 2026-12-06, same keys as optech-hkg): the GPS in use "panda" / "phone"
    // (boardd, manager read it), the one that last had a fix (start with it next boot), the panda uBlox did not answer
    // this boot (boardd), the panda has a uBlox "1" / "0" (boardd, spst only)
    {"OptechGpsActive", CLEAR_ON_MANAGER_START},
    {"OptechGpsLearned", PERSISTENT},
    {"OptechGpsPandaDead", CLEAR_ON_MANAGER_START},
    // 팬 방식 (2026-12-15, optech-hkg, thermald fan_controller.mode): "uno" / "eon" (EON 케이스 팬 보드) / "none" (팬 제어 없음)
    {"OptechFanMode", CLEAR_ON_MANAGER_START},
    {"OptechGpsPandaHw", CLEAR_ON_MANAGER_START},
    {"NNFF", PERSISTENT},
    {"NNFFLite", PERSISTENT},
    {"JerkStartLimit", PERSISTENT},
    {"StartAccelApply", PERSISTENT},
    {"StopAccelApply", PERSISTENT},
    {"StopDistance", PERSISTENT},
    {"OptechE2EStopPull", PERSISTENT},
    {"OptechFollowExtra", PERSISTENT},
    {"RayPedal", PERSISTENT},
    {"RayPedalMax", PERSISTENT},
    {"RayPedalStrong", PERSISTENT},
    {"RayPedalKi", PERSISTENT},
    {"RayPedalKiV", PERSISTENT},
    {"RayAutoEngage", PERSISTENT},
    {"PorterPedal", PERSISTENT},
    {"PorterPedalMax", PERSISTENT},
    {"OptechLogServer", CLEAR_ON_MANAGER_START},
    {"ShowDmInfo", PERSISTENT},
    {"dp_long_use_df_tune", PERSISTENT},
    {"dp_long_de2e", PERSISTENT},
    {"dp_mapd_vision_turn_control", PERSISTENT},
    {"dp_hkg_min_steer_speed_bypass", PERSISTENT},
    {"dp_lat_lane_priority_mode_speed_based", PERSISTENT},
    {"dp_reset_conf", CLEAR_ON_MANAGER_START},
    {"dp_long_use_krkeegen_tune", PERSISTENT},
    {"dp_toyota_zss", PERSISTENT},
    {"dp_long_accel_btn", PERSISTENT},
    {"dp_long_personality_btn", PERSISTENT},
    {"dp_vag_timebomb_bypass", PERSISTENT},
    {"dp_lat_lane_change_assist_speed", PERSISTENT},
};

} // namespace


Params::Params(const std::string &path) {
  prefix = "/" + util::getenv("OPENPILOT_PREFIX", "d");
  params_path = ensure_params_path(prefix, path);
}

std::vector<std::string> Params::allKeys() const {
  std::vector<std::string> ret;
  for (auto &p : keys) {
    ret.push_back(p.first);
  }
  return ret;
}

bool Params::checkKey(const std::string &key) {
  return keys.find(key) != keys.end();
}

ParamKeyType Params::getKeyType(const std::string &key) {
  return static_cast<ParamKeyType>(keys[key]);
}

int Params::put(const char* key, const char* value, size_t value_size) {
  // Information about safely and atomically writing a file: https://lwn.net/Articles/457667/
  // 1) Create temp file
  // 2) Write data to temp file
  // 3) fsync() the temp file
  // 4) rename the temp file to the real name
  // 5) fsync() the containing directory
  std::string tmp_path = params_path + "/.tmp_value_XXXXXX";
  int tmp_fd = mkstemp((char*)tmp_path.c_str());
  if (tmp_fd < 0) return -1;

  int result = -1;
  do {
    // Write value to temp.
    ssize_t bytes_written = HANDLE_EINTR(write(tmp_fd, value, value_size));
    if (bytes_written < 0 || (size_t)bytes_written != value_size) {
      result = -20;
      break;
    }

    // fsync to force persist the changes.
    if ((result = fsync(tmp_fd)) < 0) break;

    FileLock file_lock(params_path + "/.lock");

    // Move temp into place.
    if ((result = rename(tmp_path.c_str(), getParamPath(key).c_str())) < 0) break;

    // fsync parent directory
    result = fsync_dir(getParamPath());
  } while (false);

  close(tmp_fd);
  ::unlink(tmp_path.c_str());
  return result;
}

int Params::remove(const std::string &key) {
  FileLock file_lock(params_path + "/.lock");
  int result = unlink(getParamPath(key).c_str());
  if (result != 0) {
    return result;
  }
  return fsync_dir(getParamPath());
}

std::string Params::get(const std::string &key, bool block) {
  if (!block) {
    return util::read_file(getParamPath(key));
  } else {
    // blocking read until successful
    params_do_exit = 0;
    void (*prev_handler_sigint)(int) = std::signal(SIGINT, params_sig_handler);
    void (*prev_handler_sigterm)(int) = std::signal(SIGTERM, params_sig_handler);

    std::string value;
    while (!params_do_exit) {
      if (value = util::read_file(getParamPath(key)); !value.empty()) {
        break;
      }
      util::sleep_for(100);  // 0.1 s
    }

    std::signal(SIGINT, prev_handler_sigint);
    std::signal(SIGTERM, prev_handler_sigterm);
    return value;
  }
}

std::map<std::string, std::string> Params::readAll() {
  FileLock file_lock(params_path + "/.lock");
  return util::read_files_in_dir(getParamPath());
}

void Params::clearAll(ParamKeyType key_type) {
  FileLock file_lock(params_path + "/.lock");

  // delete params of key_type.
  // optech 2026-12-03: files of keys this build does not know are KEPT (comma 0.9.5 deleted them at every manager start,
  // so switching optech-hkg -> optech-spst with '저장소 · 브랜치' wiped about 320 hkg / OPKR settings and going back to
  // hkg started from defaults). optech-hkg keeps unknown keys too. The write temp files are in params_path, not here.
  if (DIR *d = opendir(getParamPath().c_str())) {
    struct dirent *de = NULL;
    while ((de = readdir(d))) {
      if (de->d_type != DT_DIR) {
        auto it = keys.find(de->d_name);
        if (it != keys.end() && (it->second & key_type)) {
          unlink(getParamPath(de->d_name).c_str());
        }
      }
    }
    closedir(d);
  }

  fsync_dir(getParamPath());
}
