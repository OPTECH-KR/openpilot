#pragma once

#include <QStackedLayout>
#include <QTimer>
#include <QWidget>

#include "selfdrive/ui/qt/home.h"
#include "selfdrive/ui/qt/offroad/onboarding.h"
#include "selfdrive/ui/qt/offroad/settings.h"

class MainWindow : public QWidget {
  Q_OBJECT

public:
  explicit MainWindow(QWidget *parent = 0);

private:
  bool eventFilter(QObject *obj, QEvent *event) override;
  void openSettings(int index = 0, const QString &param = "");
  void closeSettings();
  // optech side volume key (2026-12-17): '전체 음량' with the phone's volume key(s), shown in a box for a moment
  void initVolumeKeys();
  void initVolumeUpPin();
  void readVolumeKeys(int fd);
  void volumeKeyPressed(int key);
  void volumeKeyReleased(int key);
  void stepVolume(int dir);

  Device device;
  QWidget *volumePopup = nullptr;
  QTimer volumePopupTimer;
  QTimer volumeHoldTimer;
  QTimer volumeUpPoll;             // Le Pro3 volume-up pin (no key device for it), read every 50 ms
  int volumeUpFd = -1;
  int volumeUpLowSamples = 0;      // reads in a row with the pin pressed (0)
  bool volumeUpPinDown = false;
  bool volumeUpAvailable = false;  // a volume up key or pin was found: then volume down is only down
  int volumeHeldKey = 0;           // -1 volume down / +1 volume up while it is held
  int volumeHoldDir = 0;           // the step while it is held
  bool volumeHoldUsed = false;

  QStackedLayout *main_layout;
  HomeWindow *homeWindow;
  SettingsWindow *settingsWindow;
  OnboardingWindow *onboardingWindow;
};
