#include "selfdrive/ui/soundd/sound.h"

#include <algorithm>
#include <cmath>

#include <QAudio>
#include <QAudioDeviceInfo>
#include <QDebug>

#include "cereal/messaging/messaging.h"
#include "common/util.h"
#include "common/params.h"

// TODO: detect when we can't play sounds
// TODO: detect when we can't display the UI

Sound::Sound(QObject *parent) : sm({"controlsState", "microphone", "carState"}) {
  qInfo() << "default audio device: " << QAudioDeviceInfo::defaultOutputDevice().deviceName();

  dp_device_audible_alert_mode = std::atoi(Params().get("dp_device_audible_alert_mode").c_str());
  loadVolumeParams();
  for (auto &[alert, fn, loops] : sound_list) {
    QSoundEffect *s = new QSoundEffect(this);
    QObject::connect(s, &QSoundEffect::statusChanged, [=]() {
      assert(s->status() != QSoundEffect::Error);
    });
    s->setSource(QUrl::fromLocalFile("../../assets/sounds/" + fn));
    sounds[alert] = {s, loops};
  }
  applyVolume();

  QTimer *timer = new QTimer(this);
  QObject::connect(timer, &QTimer::timeout, this, &Sound::update);
  timer->start(1000 / UI_FREQ);
}

void Sound::update() {
  sm.update(0);

  // optech '소리' menus are read again every 2 s, so a change works while driving
  if (sm.frame % (2 * UI_FREQ) == 0) {
    loadVolumeParams();
    applyVolume();
  }

  #ifdef QCOM2
  // scale volume using ambient noise level
  if (sm.updated("microphone")) {
    float volume = util::map_val(sm["microphone"].getMicrophone().getFilteredSoundPressureWeightedDb(), 30.f, 60.f, 0.f, 1.f);
    volume = QAudio::convertVolume(volume, QAudio::LogarithmicVolumeScale, QAudio::LinearVolumeScale);
    // set volume on changes
    if (std::exchange(current_volume, std::nearbyint(volume * 10)) != current_volume) {
      Hardware::set_volume(volume);
    }
  }
  #else
  if (sm.updated("carState")) {
    float volume = util::map_val(sm["carState"].getCarState().getVEgo(), 11.f, 20.f, 0.f, 1.0f);
    volume = QAudio::convertVolume(volume, QAudio::LogarithmicVolumeScale, QAudio::LinearVolumeScale);
    speed_volume = util::map_val(volume, 0.f, 1.f, Hardware::MIN_VOLUME, Hardware::MAX_VOLUME);
    applyVolume();
  }
  #endif
  setAlert(Alert::get(sm, 0));
}

// optech '소리' (화면 탭, 2026-12-17, optech-hkg eaae9b709; carrot's SoundVolumeAdjust / SoundVolumeAdjustEngage keys,
// sunnypilot QuietMode / StarPilot per-alert volumes keep the important warnings audible). Every sound is still scaled
// with the speed as before (speed_volume), then:
// - 전체 음량 (SoundVolumeAdjust 30-100 %, default 100 = as before) multiplies all of them, but the two warnings
//   (WARNING_SOFT, WARNING_IMMEDIATE) never go under half of their normal volume (StarPilot keeps a floor too)
// - 켜짐·꺼짐 알림음 음량 (SoundVolumeAdjustEngage 10-100 %, default 100) on top for the engage / disengage chimes
// spst has no '크루즈 알림음' (optech-hkg cruise_helper LONG_ENGAGED chimes), so that part of optech-hkg is not here.
void Sound::loadVolumeParams() {
  Params params;
  auto pct = [&](const char *key, int lo, int hi) {
    const std::string v = params.get(key);
    return v.empty() ? 1.0f : std::clamp(std::atoi(v.c_str()), lo, hi) / 100.0f;
  };
  const float all = pct("SoundVolumeAdjust", 30, 100), engage = pct("SoundVolumeAdjustEngage", 10, 100);
  if (all != volume_all || engage != volume_engage || !volume_logged) {
    qInfo() << "optech sound volume: all" << all << "engage" << engage;
    volume_logged = true;
  }
  volume_all = all;
  volume_engage = engage;
}

float Sound::volumeFactor(AudibleAlert alert) const {
  switch (alert) {
    case AudibleAlert::ENGAGE:
    case AudibleAlert::DISENGAGE:
      return volume_all * volume_engage;
    case AudibleAlert::WARNING_SOFT:
    case AudibleAlert::WARNING_IMMEDIATE:
      return std::max(volume_all, 0.5f);
    default:
      return volume_all;
  }
}

void Sound::applyVolume() {
  for (auto it = sounds.begin(); it != sounds.end(); ++it) {
    it.value().first->setVolume(std::round(100 * speed_volume * volumeFactor(it.key())) / 100);
  }
}

void Sound::setAlert(const Alert &alert) {
  if (!current_alert.equal(alert)) {
    current_alert = alert;
    // stop sounds
    for (auto &[s, loops] : sounds) {
      // Only stop repeating sounds
      if (s->loopsRemaining() > 1 || s->loopsRemaining() == QSoundEffect::Infinite) {
        s->stop();
      }
    }

    // play sound
    if (shouldPlaySound(alert)) {
      auto &[s, loops] = sounds[alert.sound];
      s->setLoopCount(loops);
      s->play();
    }
  }
}

bool Sound::shouldPlaySound(const Alert &alert) {
//    tr("Standard"), tr("Warning/Alert"), tr("Off")
  if (dp_device_audible_alert_mode > 0) {
    // off - Does not emit any sound at all.
    if (dp_device_audible_alert_mode == 2) {
      return false;
    // Warning - Only emits sound when there is a warning.
    } else if (dp_device_audible_alert_mode == 1) {
      return (alert.sound == AudibleAlert::WARNING_IMMEDIATE || alert.sound == AudibleAlert::PROMPT_REPEAT || alert.sound == AudibleAlert::PROMPT_DISTRACTED);
    } else {
      return alert.sound != AudibleAlert::NONE;
    }
  } else {
    return alert.sound != AudibleAlert::NONE;
  }
}
