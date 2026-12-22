#pragma once

#include <memory>

#include <QPushButton>
#include <QStackedLayout>
#include <QWidget>

#include "common/util.h"
#include "selfdrive/ui/qt/screenrecorder/screenrecorder.h"
#include "selfdrive/ui/ui.h"
#ifdef QCOM
#include "selfdrive/ui/qt/widgets/cameraview_qcom.h"
#else
#include "selfdrive/ui/qt/widgets/cameraview.h"
#endif

const int btn_size = 192;
const int img_size = (btn_size / 4) * 3;


// ***** onroad widgets *****
class OnroadAlerts : public QWidget {
  Q_OBJECT

public:
  OnroadAlerts(QWidget *parent = 0) : QWidget(parent) {}
  void updateAlert(const Alert &a);
  void updateHold(bool h);  // optech: the car's auto hold box ('오토 홀드 작동 중') while no alert is up

protected:
  void paintEvent(QPaintEvent*) override;

private:
  QColor bg;
  Alert alert = {};
  bool hold = false;
  int blink = 0;
};

class ExperimentalButton : public QPushButton {
  Q_OBJECT

public:
  explicit ExperimentalButton(QWidget *parent = 0);
  void updateState(const UIState &s);

private:
  void paintEvent(QPaintEvent *event) override;
  void changeMode();

  Params params;
  QPixmap engage_img;
  QPixmap experimental_img;
  bool experimental_mode;
  bool engageable;
};

class PersonalityButton : public QPushButton {
  Q_OBJECT
  const int VAL_MIN = 0;
  const int VAL_MAX = 2;

public:
  explicit PersonalityButton(QWidget *parent = 0);
  void updateState(const UIState &s);
  void updateText();

private:
  void paintEvent(QPaintEvent *event) override;
  void changeMode();
  void refresh();

  Params params;
  QString main;
  QString top;
  int val = 1;  // 보통, the planner's own fallback
};

class AccelButton : public QPushButton {
  Q_OBJECT
  const int VAL_MIN = 0;
  const int VAL_MAX = 3;

public:
  explicit AccelButton(QWidget *parent = 0);
  void updateState(const UIState &s);

private:
  void paintEvent(QPaintEvent *event) override;
  void changeMode();
  void updateText();
  void refresh();

  Params params;
  QString main;
  QString top;
  int val = 0;
};

class MapSettingsButton : public QPushButton {
  Q_OBJECT

public:
  explicit MapSettingsButton(QWidget *parent = 0);

private:
  void paintEvent(QPaintEvent *event) override;

  QPixmap settings_img;
};

// container window for the NVG UI
class AnnotatedCameraWidget : public CameraWidget {
  Q_OBJECT
  Q_PROPERTY(float speed MEMBER speed);
  Q_PROPERTY(QString speedUnit MEMBER speedUnit);
  Q_PROPERTY(float setSpeed MEMBER setSpeed);
  Q_PROPERTY(float speedLimit MEMBER speedLimit);
  Q_PROPERTY(bool is_cruise_set MEMBER is_cruise_set);
  Q_PROPERTY(bool has_eu_speed_limit MEMBER has_eu_speed_limit);
  Q_PROPERTY(bool has_us_speed_limit MEMBER has_us_speed_limit);
  Q_PROPERTY(bool is_metric MEMBER is_metric);

  Q_PROPERTY(bool dmActive MEMBER dmActive);
  Q_PROPERTY(bool hideBottomIcons MEMBER hideBottomIcons);
  Q_PROPERTY(bool rightHandDM MEMBER rightHandDM);
  Q_PROPERTY(int status MEMBER status);

  Q_PROPERTY(QString roadName MEMBER roadName);
  Q_PROPERTY(bool use_lanelines MEMBER use_lanelines);
  Q_PROPERTY(bool speed_limit_valid MEMBER speed_limit_valid);

public:
  explicit AnnotatedCameraWidget(VisionStreamType type, QWidget* parent = 0);
  void updateState(const UIState &s);

  MapSettingsButton *map_settings_btn;

private:
  void drawText(QPainter &p, int x, int y, const QString &text, int alpha = 255);

  QVBoxLayout *main_layout;
  ExperimentalButton *experimental_btn;
  QPixmap dm_img;
  float speed;
  QString speedUnit;
  float setSpeed;
  float speedLimit;
  bool is_cruise_set = false;
  bool is_metric = false;
  bool dmActive = false;
  bool hideBottomIcons = false;
  bool rightHandDM = false;
  float dm_fade_state = 1.0;
  bool has_us_speed_limit = false;
  bool has_eu_speed_limit = false;
  bool v_ego_cluster_seen = false;
  int status = STATUS_DISENGAGED;
  std::unique_ptr<PubMaster> pm;

  int skip_frame_count = 0;
  bool wide_cam_requested = false;

  QString roadName;
  bool dp_device_no_ir_ctrl = false;
  bool dp_device_no_ir_ctrl_checked = false;
  bool use_lanelines = false;
  bool speed_limit_valid = false;
  AccelButton *accel_btn;
  PersonalityButton *personality_btn;

  bool dp_no_gps_ctrl = false;

protected:
  void paintGL() override;
  void initializeGL() override;
  void showEvent(QShowEvent *event) override;
  void updateFrameMat() override;
  void drawLaneLines(QPainter &painter, const UIState *s);
  void drawLead(QPainter &painter, const cereal::RadarState::LeadData::Reader &lead_data, const QPointF &vd, float v_ego);
  void drawHud(QPainter &p);
  #ifndef QCOM
  void drawDriverState(QPainter &painter, const UIState *s);
  #endif
  void drawRoadName(QPainter &p);
  inline QColor redColor(int alpha = 255) { return QColor(201, 34, 49, alpha); }
  inline QColor whiteColor(int alpha = 255) { return QColor(255, 255, 255, alpha); }
  inline QColor blackColor(int alpha = 255) { return QColor(0, 0, 0, alpha); }

  double prev_draw_t = 0;
  FirstOrderFilter fps_filter;
  const int radius = 192;

  // OPTECH speed box (same layout as optech-hkg's lower-left box)
  void drawOptechHud(QPainter &p);
  bool optech_hud = true;          // param OptechHud
  bool optech_show_dev = false;    // param OptechShowDeviceState
  bool optech_blinker_pause = false;  // param OptechBlinkerSteerPause (조향 > 깜빡이 켜면 조향 잠시 멈춤): grey wheel
  bool optech_show_dm = false;     // param ShowDmInfo == 1 (driver monitoring icon)
  bool optech_long = false;        // openpilot longitudinal (gap / accel profile only mean something then)
  bool optech_long_on = false;     // ... and its speed control on now (off while paused: optech-hkg cruise button rule)
  int optech_personality = 1;      // LongitudinalPersonality 0 aggressive .. 2 relaxed
  int optech_accel_profile = 0;    // dp_long_accel_profile 0 OP, 1 ECO, 2 NOR, 3 SPT
  QString optech_gear = "P";
  bool optech_gps_fix = false;
  bool optech_gps_alive = false;
  float optech_gps_speed = 0;
  float optech_cpu_temp = 0;
  int optech_cpu_use = 0;
  float optech_fps = 0;
  int optech_blink = 0;
  int optech_cam_limit = 0;      // km/h, speed camera ahead (optechSpeedCam)
  float optech_cam_dist = 0;
  bool optech_cam_section = false;
  float optech_cam_target = 0;   // km/h while slowing down for it
  // the last camera sign kept on the screen while (nearly) stopped (optech-hkg 2026-12-02, K7 HEV tester)
  int optech_cam_held_limit = 0;
  float optech_cam_held_dist0 = 0, optech_cam_held_dist = 0;
  bool optech_cam_held_section = false;
  double optech_cam_held_t = 0;
  QPixmap speed_bg_img;
  // optech-hkg 주행 화면 (2026-11-23 design): what the new layout shows
  QPixmap wheel_img;
  bool optech_enabled = false;
  int optech_status = 0;
  bool optech_show_tpms = true, optech_show_gps = true, optech_show_bsd = true, optech_show_conn = true;
  bool optech_show_gps_speed = false;  // param OptechShowGpsSpeed: the GPS speed box under the set speed
  bool optech_show_gap_box = true;     // param OptechShowGapBox '차간 거리 표시': the steps above the gear tile
  int optech_show_radar = 1;
  float optech_a_ego = 0, optech_steer_deg = 0, optech_v_ego = 0;
  bool optech_brake = false, optech_left_blinker = false, optech_right_blinker = false;
  bool optech_left_bsd = false, optech_right_bsd = false;
  bool optech_lead = false;
  float optech_lead_d = 0, optech_lead_v = 0;
  int optech_navi_active = 0, optech_navi_source = 0, optech_road_limit = 0, optech_turn = 0, optech_turn_dist = 0;
  bool optech_radar_tracks = false;
  bool optech_scc2 = false;
  // the top-left first box (who does the speed, optech-hkg 2026-11-28 + spst names per car): read from carParams
  bool optech_car_known = false, optech_car_hkg = false, optech_car_acc = true, optech_car_pedal = false;
  bool optech_e2e = false;  // longitudinalPlanExt.dpE2EIsBlended: the driving model decides the speed right now
  void drawOptechRight(QPainter &p);
  void drawOptechBsd(QPainter &p, bool right, bool danger);
  void drawOptechRadar(QPainter &p);
  // GPS box at (x, y), at least min_w wide (optech-hkg 2026-11-27: as wide as the battery box beside it); returns its width
  float drawOptechGps(QPainter &p, float x, float y, float min_w);
  // device battery (optech-hkg 2026-11-27 battery box): only on a device that has one (a phone used as the device;
  // the comma two has none). Read from the kernel once a second; -1: no battery
  int optech_batt = -1;
  bool optech_batt_charging = false;
  // optech-hkg 2026-11-25/26 layout: speed bump sign (roadLimitSpeed), and whether an alert / the auto hold box is up
  // (the lead info box steps aside meanwhile)
  QPixmap bump_img;
  bool optech_bump = false;
  int optech_bump_dist = 0;
  bool optech_msg_box = false;
  bool optech_hold_low = false;  // the auto hold box / '오토 홀드' alert at the bottom centre: no road name (2026-12-04)
  bool optech_show_lead_source = false;  // 화면 > 앞차 인식 표시 (OptechLeadSource): '레이더' / '카메라' by the lead
  bool optech_lead_radar = false;        // the lead was matched to a radar point (radarState leadOne.radar)
  bool optech_cam_target_blink = false;  // 주행 > 과속카메라 > 감속목표 깜박임 (OptechCamTargetBlink, 2026-12-04)

  //dp
  void drawKnightScanner(QPainter &p);
};

// container for all onroad widgets
class OnroadWindow : public QWidget {
  Q_OBJECT

public:
  OnroadWindow(QWidget* parent = 0);
  bool isMapVisible() const { return map && map->isVisible(); }
  void showMapPanel(bool show) { if (map) map->setVisible(show); }

signals:
  void mapPanelRequested();

private:
  void paintEvent(QPaintEvent *event);
  void mousePressEvent(QMouseEvent* e) override;
  OnroadAlerts *alerts;
  AnnotatedCameraWidget *nvg;
  ScreenRecorder *recorder = nullptr;  // optech 화면 > 녹화 버튼
  QTimer *record_timer = nullptr;
  bool show_record_btn = false;
  QColor bg = bg_colors[STATUS_DISENGAGED];
  QWidget *map = nullptr;
  QHBoxLayout* split;
  bool dp_alka = false;
  // dp indicators
  bool dp_brake_pressed = false;
  bool dp_blinker_left = false;
  bool dp_blinker_right = false;
  bool dp_bsm_left = false;
  bool dp_bsm_right = false;
  bool dp_indicator_left_show = false;
  bool dp_indicator_right_show = false;
  int dp_indicator_left_count = 0;
  int dp_indicator_right_count = 0;
  bool dp_repaint_prev = false;
  void updateIndicatorState(bool blinkerState, bool bsmState, bool& indicatorShow, int& indicatorCount, QColor& indicatorColor);
  QColor dp_indicator_left_color;
  QColor dp_indicator_right_color;
  QColor dp_yellow_color = QColor(0xff, 0xff, 0, 255);
  QColor dp_green_color = QColor(0, 0xff, 0, 255);

private slots:
  void offroadTransition(bool offroad);
  void updateState(const UIState &s);
};
