#include "selfdrive/ui/qt/window.h"

#include <dirent.h>
#include <fcntl.h>
#include <sys/time.h>
#include <unistd.h>

#include <algorithm>
#include <cstdlib>
#include <string>
#include <vector>

#include <QFontDatabase>
#include <QPainter>
#include <QSocketNotifier>

#include "common/params.h"
#include "common/util.h"
#include "selfdrive/ui/qt/offroad/optech_panel.h"
#include "system/hardware/hw.h"

namespace {

// optech side volume keys (2026-12-17, optech-hkg d1324adb0; user: the Mi 8 / 8 Pro ports change the volume with the side
// keys and show it, why not the C2 - same idea as the phones' phone_volume.py): '전체 음량' up / down by 10, shown in a box. On the C2
// (Le Pro3, NEOS) the kernel only has qpnp_pon = power + volume DOWN as keys; volume up has no key device (no
// gpio-keys in its device tree), it is read from its PMIC pin instead (initVolumeUpPin). Keys are read straight from
// /dev/input (no grab, Android still gets them - it changes nothing with them on NEOS).
struct OptechKeyEvent {  // struct input_event (linux/input.h) on the 64-bit phones
  struct timeval time;
  uint16_t type;
  uint16_t code;
  int32_t value;
};
constexpr int OPTECH_EV_KEY = 1, OPTECH_KEY_VOLUMEDOWN = 114, OPTECH_KEY_VOLUMEUP = 115;
constexpr int VOLUME_MIN = 30, VOLUME_MAX = 100, VOLUME_STEP = 10;  // '전체 음량' SoundVolumeAdjust (optech_panel.cc)

std::string trim_line(std::string s) {
  while (!s.empty() && (s.back() == '\n' || s.back() == ' ' || s.back() == '\0')) s.pop_back();
  return s;
}

// /sys/class/input/eventN/device/capabilities/key: hex words of 64 bits, the highest first
bool has_key(const std::string &caps, int code) {
  std::vector<std::string> words;
  std::string w;
  for (char c : caps) {
    if (c == ' ' || c == '\n') {
      if (!w.empty()) words.push_back(w);
      w.clear();
    } else {
      w += c;
    }
  }
  if (!w.empty()) words.push_back(w);
  const size_t idx = code / 64;
  if (idx >= words.size()) return false;
  return (std::strtoull(words[words.size() - 1 - idx].c_str(), nullptr, 16) >> (code % 64)) & 1;
}

// the pm8994-gpio pin chip's first number (its GPIO 1), -1 if there is none
int pm8994_gpio_base() {
  DIR *d = opendir("/sys/class/gpio");
  if (d == nullptr) return -1;
  int base = -1;
  while (struct dirent *ent = readdir(d)) {
    const std::string name = ent->d_name;
    if (name.rfind("gpiochip", 0) != 0) continue;
    const std::string chip = "/sys/class/gpio/" + name;
    if (trim_line(util::read_file(chip + "/label")) == "pm8994-gpio") {
      base = std::atoi(util::read_file(chip + "/base").c_str());
      break;
    }
  }
  closedir(d);
  return base;
}

// the box at the top of the screen for 1.6 s after a volume key: '음량' + level + 10 bars (like the phones)
class VolumePopup : public QWidget {
public:
  explicit VolumePopup(QWidget *parent) : QWidget(parent) {
    setAttribute(Qt::WA_TransparentForMouseEvents);
    hide();
  }
  void setLevel(int lv) {
    level = lv;
    update();
  }

protected:
  void paintEvent(QPaintEvent *) override {
    QPainter p(this);
    p.setRenderHint(QPainter::Antialiasing);
    p.setPen(Qt::NoPen);
    p.setBrush(QColor(34, 34, 34, 240));
    p.drawRoundedRect(rect(), 30, 30);

    const int pad = 40;
    QFont f = font();
    f.setPixelSize(52);
    f.setWeight(QFont::DemiBold);
    p.setFont(f);
    p.setPen(Qt::white);
    const QRect text_rect(pad, 20, width() - 2 * pad, 76);
    p.drawText(text_rect, Qt::AlignLeft | Qt::AlignVCenter, "음량");
    QString right = QString("%1%").arg(level);
    if (level <= VOLUME_MIN) right = "가장 작게 " + right;
    if (level >= VOLUME_MAX) right = "가장 크게 " + right;
    p.drawText(text_rect, Qt::AlignRight | Qt::AlignVCenter, right);

    const int gap = 10, bar_h = 28;
    const float bar_w = (width() - 2 * pad - 9 * gap) / 10.0f;
    p.setPen(Qt::NoPen);
    for (int i = 0; i < 10; i++) {
      p.setBrush(i < level / 10 ? QColor(255, 255, 255) : QColor(255, 255, 255, 50));
      p.drawRoundedRect(QRectF(pad + i * (bar_w + gap), height() - pad - bar_h, bar_w, bar_h), 10, 10);
    }
  }

private:
  int level = VOLUME_MAX;
};

}  // namespace

MainWindow::MainWindow(QWidget *parent) : QWidget(parent) {
  main_layout = new QStackedLayout(this);
  main_layout->setMargin(0);

  homeWindow = new HomeWindow(this);
  main_layout->addWidget(homeWindow);
  QObject::connect(homeWindow, &HomeWindow::openSettings, this, &MainWindow::openSettings);
  QObject::connect(homeWindow, &HomeWindow::closeSettings, this, &MainWindow::closeSettings);

  settingsWindow = new SettingsWindow(this);
  main_layout->addWidget(settingsWindow);
  QObject::connect(settingsWindow, &SettingsWindow::closeSettings, this, &MainWindow::closeSettings);
  QObject::connect(settingsWindow, &SettingsWindow::reviewTrainingGuide, [=]() {
    onboardingWindow->showTrainingGuide();
    main_layout->setCurrentWidget(onboardingWindow);
  });
  QObject::connect(settingsWindow, &SettingsWindow::showDriverView, [=] {
    homeWindow->showDriverView(true);
  });

  onboardingWindow = new OnboardingWindow(this);
  main_layout->addWidget(onboardingWindow);
  QObject::connect(onboardingWindow, &OnboardingWindow::onboardingDone, [=]() {
    main_layout->setCurrentWidget(homeWindow);
  });
  if (!onboardingWindow->completed()) {
    main_layout->setCurrentWidget(onboardingWindow);
  }

  QObject::connect(uiState(), &UIState::offroadTransition, [=](bool offroad) {
    if (!offroad) {
      closeSettings();
    }
  });
  // optech '화면 유지 시간': the settings window keeps its own timeout while it is shown (Device::keepApplies)
  QObject::connect(main_layout, &QStackedLayout::currentChanged, [=]() {
    device()->settings_open = main_layout->currentWidget() == settingsWindow;
    device()->resetInteractiveTimeout();
  });
  QObject::connect(device(), &Device::interactiveTimeout, [=]() {
    if (main_layout->currentWidget() == settingsWindow) {
      closeSettings();
    }
  });

  // load fonts
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-Black.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-Bold.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-ExtraBold.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-ExtraLight.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-Medium.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-Regular.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-SemiBold.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/Inter-Thin.ttf");
  QFontDatabase::addApplicationFont("../assets/fonts/JetBrainsMono-Medium.ttf");

  // no outline to prevent the focus rectangle
  setStyleSheet(R"(
    * {
      font-family: Inter;
      outline: none;
    }
  )");
  setAttribute(Qt::WA_NoSystemBackground);

  // optech side volume key ('전체 음량', see VolumePopup above)
  volumePopup = new VolumePopup(this);
  volumePopupTimer.setSingleShot(true);
  QObject::connect(&volumePopupTimer, &QTimer::timeout, volumePopup, &QWidget::hide);
  volumeHoldTimer.setSingleShot(true);
  QObject::connect(&volumeHoldTimer, &QTimer::timeout, [=]() {
    if (volumeHeldKey == 0) return;
    volumeHoldUsed = true;
    stepVolume(volumeHoldDir);
    volumeHoldTimer.start(700);
  });
  initVolumeKeys();
  initVolumeUpPin();
}

void MainWindow::initVolumeKeys() {
  for (int i = 0; i < 32; i++) {
    const std::string dev = "event" + std::to_string(i);
    const std::string name = trim_line(util::read_file("/sys/class/input/" + dev + "/device/name"));
    if (name != "qpnp_pon" && name != "gpio-keys") continue;
    const int fd = ::open(("/dev/input/" + dev).c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) continue;
    if (has_key(util::read_file("/sys/class/input/" + dev + "/device/capabilities/key"), OPTECH_KEY_VOLUMEUP)) {
      volumeUpAvailable = true;
    }
    QSocketNotifier *notifier = new QSocketNotifier(fd, QSocketNotifier::Read, this);
    QObject::connect(notifier, &QSocketNotifier::activated, [=]() { readVolumeKeys(fd); });
  }
}

// Le Pro3 (C2 and the bare phone) only: its volume up button is PMIC pin pm8994 GPIO 1 (0 = pressed, found on .238
// 2026-12-17: 1 -> 0 -> 1 on every press, nothing else changed), but the NEOS device tree has no gpio-keys, so no key
// event exists for it. Export that pin read-only (an input pin, left as it is) and read it every 50 ms; two reads in
// a row (100 ms) make a press, so one odd read does nothing. Other phones (EON) are left alone.
void MainWindow::initVolumeUpPin() {
  if (volumeUpAvailable || util::read_file("/proc/device-tree/model").find("LE_ZL1") == std::string::npos) return;
  const int gpio = pm8994_gpio_base();  // + 0: GPIO 1
  if (gpio <= 0) return;
  const std::string dir = "/sys/class/gpio/gpio" + std::to_string(gpio);
  if (util::read_file(dir + "/direction").empty()) {
    const int efd = ::open("/sys/class/gpio/export", O_WRONLY | O_CLOEXEC);
    if (efd >= 0) {
      const std::string s = std::to_string(gpio);
      if (::write(efd, s.c_str(), s.size()) < 0) {}  // already exported or busy: checked below
      ::close(efd);
    }
  }
  if (trim_line(util::read_file(dir + "/direction")) != "in") return;
  volumeUpFd = ::open((dir + "/value").c_str(), O_RDONLY | O_CLOEXEC);
  if (volumeUpFd < 0) return;
  volumeUpAvailable = true;
  QObject::connect(&volumeUpPoll, &QTimer::timeout, [=]() {
    char c = '1';
    if (::lseek(volumeUpFd, 0, SEEK_SET) != 0 || ::read(volumeUpFd, &c, 1) != 1) return;
    volumeUpLowSamples = (c == '0') ? volumeUpLowSamples + 1 : 0;
    const bool down = volumeUpLowSamples >= 2;
    if (down != volumeUpPinDown) {
      volumeUpPinDown = down;
      if (down) volumeKeyPressed(1);
      else volumeKeyReleased(1);
    }
  });
  volumeUpPoll.start(50);
}

void MainWindow::readVolumeKeys(int fd) {
  OptechKeyEvent evs[16];
  ssize_t got;
  while ((got = ::read(fd, evs, sizeof(evs))) > 0) {
    for (int k = 0; k < got / (ssize_t)sizeof(OptechKeyEvent); k++) {
      const OptechKeyEvent &e = evs[k];
      if (e.type != OPTECH_EV_KEY || (e.code != OPTECH_KEY_VOLUMEDOWN && e.code != OPTECH_KEY_VOLUMEUP)) continue;
      const int key = e.code == OPTECH_KEY_VOLUMEUP ? 1 : -1;
      if (e.value == 1) volumeKeyPressed(key);
      else if (e.value == 0) volumeKeyReleased(key);  // 2 = auto-repeat: the hold timer does that
    }
  }
}

// up = +10, down = -10 at once; held 1 s: the same step again every 0.7 s. A phone without any volume up (no key, no
// pin): volume down short = -10 when it is let go, held = up instead.
void MainWindow::volumeKeyPressed(int key) {
  volumeHeldKey = key;
  volumeHoldUsed = false;
  if (key > 0 || volumeUpAvailable) {
    volumeHoldDir = key;
    stepVolume(key);
  } else {
    volumeHoldDir = 1;
    stepVolume(0);  // the box with the level now, the step comes when the key is let go
  }
  volumeHoldTimer.start(1000);
}

void MainWindow::volumeKeyReleased(int key) {
  if (volumeHeldKey != key) return;
  volumeHeldKey = 0;
  volumeHoldTimer.stop();
  if (key < 0 && !volumeUpAvailable && !volumeHoldUsed) stepVolume(-1);
}

void MainWindow::stepVolume(int dir) {
  Params params;
  const std::string v = params.get("SoundVolumeAdjust");
  const int cur = v.empty() ? VOLUME_MAX : std::clamp(std::atoi(v.c_str()), VOLUME_MIN, VOLUME_MAX);
  int level = cur;
  if (dir != 0) {
    level = std::clamp((cur + VOLUME_STEP / 2) / VOLUME_STEP * VOLUME_STEP + dir * VOLUME_STEP, VOLUME_MIN, VOLUME_MAX);
    if (level != cur) params.put("SoundVolumeAdjust", std::to_string(level));  // soundd reads it within 2 s
  }
  device()->resetInteractiveTimeout();  // like a touch: wakes the screen, brings back '주행 중 밝기'

  static_cast<VolumePopup *>(volumePopup)->setLevel(level);
  const int w = 760, h = 190;
  volumePopup->setGeometry((width() - w) / 2, 40, w, h);
  volumePopup->raise();
  volumePopup->show();
  volumePopupTimer.start(1600);

  // the numbers on the settings screen (화면 > 소리 > 전체 음량) show the new value (spst: OptechValueControl only
  // reads its param in refresh(), so all of them, also the ones not on screen now)
  for (OptechValueControl *c : settingsWindow->findChildren<OptechValueControl *>()) {
    c->refresh();
  }
}

void MainWindow::openSettings(int index, const QString &param) {
  main_layout->setCurrentWidget(settingsWindow);
  settingsWindow->setCurrentPanel(index, param);
}

void MainWindow::closeSettings() {
  main_layout->setCurrentWidget(homeWindow);

  if (uiState()->scene.started) {
    homeWindow->showSidebar(false);
    // Map is always shown when using navigate on openpilot
    if (uiState()->scene.navigate_on_openpilot) {
      homeWindow->showMapPanel(true);
    }
  }
}

bool MainWindow::eventFilter(QObject *obj, QEvent *event) {
  bool ignore = false;
  switch (event->type()) {
    case QEvent::TouchBegin:
    case QEvent::TouchUpdate:
    case QEvent::TouchEnd:
    case QEvent::MouseButtonPress:
    case QEvent::MouseMove: {
      // ignore events when device is awakened by resetInteractiveTimeout
      ignore = !device()->isAwake();
      device()->resetInteractiveTimeout();
      #ifdef QCOM
      // filter out touches while in android activity
      if (HardwareEon::launched_activity) {
        HardwareEon::check_activity();
        if (HardwareEon::launched_activity) {
          return true;
        }
      }
      #endif
      break;
    }
    default:
      break;
  }
  return ignore;
}
