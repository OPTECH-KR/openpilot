#include "selfdrive/ui/soundd/sound.h"

#include <algorithm>
#include <cmath>

#include <QAudio>
#include <QAudioDeviceInfo>
#include <QDebug>

#include "cereal/messaging/messaging.h"
#include "selfdrive/common/params.h"
#include "selfdrive/common/util.h"

// TODO: detect when we can't play sounds
// TODO: detect when we can't display the UI

Sound::Sound(QObject *parent) : sm({"carState", "controlsState", "deviceState"}) {
  qInfo() << "default audio device: " << QAudioDeviceInfo::defaultOutputDevice().deviceName();

  loadVolumeParams();
  for (auto &[alert, fn, loops] : sound_list) {
    QSoundEffect *s = new QSoundEffect(this);
    QObject::connect(s, &QSoundEffect::statusChanged, [=]() {
      assert(s->status() != QSoundEffect::Error);
    });
    s->setVolume(std::round(100 * Hardware::MIN_VOLUME * volumeFactor(alert)) / 100);
    s->setSource(QUrl::fromLocalFile("../../assets/sounds/" + fn));
    sounds[alert] = {s, loops};
  }

  QTimer *timer = new QTimer(this);
  QObject::connect(timer, &QTimer::timeout, this, &Sound::update);
  timer->start(1000 / UI_FREQ);
};

void Sound::update() {
  const bool started_prev = sm["deviceState"].getDeviceState().getStarted();
  sm.update(0);

  const bool started = sm["deviceState"].getDeviceState().getStarted();
  if (started && !started_prev) {
    started_frame = sm.frame;
  }

  // no sounds while offroad
  // also no sounds if nothing is alive in case thermald crashes while offroad
  const bool crashed = (sm.frame - std::max(sm.rcv_frame("deviceState"), sm.rcv_frame("controlsState"))) > 10*UI_FREQ;
  if (!started || crashed) {
    setAlert({});
    return;
  }

  // the '소리' menus are read again every 2 s, so a change works while driving
  if (sm.frame % (2 * UI_FREQ) == 0) {
    loadVolumeParams();
    applyVolume();
  }

  // scale volume with speed
  if (sm.updated("carState")) {
    float volume = util::map_val(sm["carState"].getCarState().getVEgo(), 11.f, 20.f, 0.f, 1.0f);
    volume = QAudio::convertVolume(volume, QAudio::LogarithmicVolumeScale, QAudio::LinearVolumeScale);
    speed_volume = util::map_val(volume, 0.f, 1.f, Hardware::MIN_VOLUME, Hardware::MAX_VOLUME);
    applyVolume();
  }

  setAlert(Alert::get(sm, started_frame));
}

// optech '소리' (화면 탭, 2026-12-17; user: '크루즈 알림음' 작게 made no sound, no volume menu - like carrot's
// SoundVolumeAdjust / SoundVolumeAdjustEngage, sunnypilot QuietMode / StarPilot per-alert volumes keep the important
// warnings audible). Every sound is still scaled with the speed as before, then:
// - 전체 음량 (SoundVolumeAdjust 30-100 %, default 100 = as before) multiplies all of them, but the two warnings
//   (WARNING_SOFT, WARNING_IMMEDIATE) never go under half of their normal volume (StarPilot keeps a floor too)
// - 켜짐·꺼짐 알림음 음량 (SoundVolumeAdjustEngage 10-100 %, default 100) on top for the openpilot on / off chimes and
//   the speed control on / off chimes ('크루즈 알림음')
// - '크루즈 알림음' 작게 (OptechCruiseSound 1) plays those speed control chimes at 40 %
void Sound::loadVolumeParams() {
  Params params;
  auto pct = [&](const char *key, int lo, int hi) {
    const std::string v = params.get(key);
    return v.empty() ? 1.0f : std::clamp(std::atoi(v.c_str()), lo, hi) / 100.0f;
  };
  const float all = pct("SoundVolumeAdjust", 30, 100), engage = pct("SoundVolumeAdjustEngage", 10, 100);
  const bool quiet = params.get("OptechCruiseSound") == "1";
  if (all != volume_all || engage != volume_engage || quiet != cruise_quiet || !volume_logged) {
    qInfo() << "optech sound volume: all" << all << "engage" << engage << "cruise quiet" << quiet;
    volume_logged = true;
  }
  volume_all = all;
  volume_engage = engage;
  cruise_quiet = quiet;
}

float Sound::volumeFactor(AudibleAlert alert) const {
  switch (alert) {
    case AudibleAlert::ENGAGE:
    case AudibleAlert::DISENGAGE:
    case AudibleAlert::ENGAGE2:
    case AudibleAlert::DISENGAGE2:
      return volume_all * volume_engage;
    case AudibleAlert::LONG_ENGAGED:
    case AudibleAlert::LONG_DISENGAGED:
      return volume_all * volume_engage * (cruise_quiet ? 0.4f : 1.0f);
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
    if (alert.sound != AudibleAlert::NONE) {
      auto &[s, loops] = sounds[alert.sound];
      s->setLoopCount(loops);
      s->play();
    }
  }
}
