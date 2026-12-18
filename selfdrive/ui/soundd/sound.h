#pragma once

#include <tuple>

#include <QMap>
#include <QSoundEffect>
#include <QString>

#include "system/hardware/hw.h"
#include "selfdrive/ui/ui.h"

const std::tuple<AudibleAlert, QString, int> sound_list[] = {
  // AudibleAlert, file name, loop count
  {AudibleAlert::ENGAGE, "engage.wav", 0},
  {AudibleAlert::DISENGAGE, "disengage.wav", 0},
  {AudibleAlert::REFUSE, "refuse.wav", 0},

  {AudibleAlert::PROMPT, "prompt.wav", 0},
  {AudibleAlert::PROMPT_REPEAT, "prompt.wav", QSoundEffect::Infinite},
  {AudibleAlert::PROMPT_DISTRACTED, "prompt_distracted.wav", QSoundEffect::Infinite},

  {AudibleAlert::WARNING_SOFT, "warning_soft.wav", QSoundEffect::Infinite},
  {AudibleAlert::WARNING_IMMEDIATE, "warning_immediate.wav", QSoundEffect::Infinite},
};

class Sound : public QObject {
public:
  explicit Sound(QObject *parent = 0);

protected:
  void update();
  void setAlert(const Alert &alert);
  bool shouldPlaySound(const Alert &alert);
  // optech '소리' menus (화면 탭, 2026-12-17): SoundVolumeAdjust / SoundVolumeAdjustEngage
  void loadVolumeParams();
  float volumeFactor(AudibleAlert alert) const;
  void applyVolume();

  SubMaster sm;
  Alert current_alert = {};
  QMap<AudibleAlert, QPair<QSoundEffect *, int>> sounds;
  int current_volume = -1;
  int dp_device_audible_alert_mode = 0;
  float speed_volume = 1.0f;   // the speed-scaled volume; 1.0 = QSoundEffect's own until the first carState (as before)
  float volume_all = 1.0f;     // 전체 음량
  float volume_engage = 1.0f;  // 켜짐·꺼짐 알림음 음량
  bool volume_logged = false;
};
