#include "selfdrive/ui/qt/offroad/optech_panel.h"

#include <algorithm>
#include <cmath>

#include <QHBoxLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QImage>
#include <QNetworkInterface>
#include <QScroller>

#include <QrCode.hpp>

#include "common/util.h"
#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/qt/widgets/input.h"
#include "selfdrive/ui/ui.h"

// ---- small helpers, same look as optech-hkg ----

static QLabel *optech_section(const QString &title) {
  QLabel *label = new QLabel(title);
  label->setStyleSheet("font-size: 42px; font-weight: 600; color: #33ab4c; padding-top: 25px; padding-left: 10px;");
  label->setProperty("optechSection", true);  // optech web: a section title in the settings list
  return label;
}

static QLabel *optech_note(const QString &text) {
  QLabel *label = new QLabel(text);
  label->setWordWrap(true);
  label->setStyleSheet("font-size: 36px; color: #9A9A9A; padding: 10px 10px;");
  label->setProperty("optechNote", true);  // optech web: an explanation box
  return label;
}

// ---- optech web (2026-11-27, optech-hkg selfdrive/optech_web): the menu writes its own item list (tab, section,
// param, title, description, kind, range / choices) to OPTECH_WEB_META, so the web page shows the same items with
// the same Korean text and never drifts from the menu. Items carry what the web needs as Qt properties:
// optechKey / optechType (toggle, number, choice), optechMin / Max / Step / Labels for numbers, optechNames /
// optechValues for choices, optechShowIf for items the menu shows only under a condition ("KEY>0", "KEY=N",
// "KEY==text"), optechSpecial for a choice whose menu callback writes one more param (server.py does the same) ----
static const char *OPTECH_WEB_META = "/data/optech_web/settings_meta.json";

static void optech_web_choice(QWidget *w, const QString &key, const QStringList &names, const QStringList &values,
                              bool reboot = false, const QString &special = "") {
  w->setProperty("optechKey", key);
  w->setProperty("optechType", "choice");
  w->setProperty("optechNames", names);
  w->setProperty("optechValues", values);
  if (reboot) w->setProperty("optechReboot", true);
  if (!special.isEmpty()) w->setProperty("optechSpecial", special);
}

static QStringList optech_index_values(int n) {
  QStringList v;
  for (int i = 0; i < n; i++) v << QString::number(i);
  return v;
}

static QStringList optech_int_values(const QList<int> &l) {
  QStringList v;
  for (int i : l) v << QString::number(i);
  return v;
}

static void optech_web_walk(QLayout *layout, const QString &tab, QString &section, QJsonArray &items) {
  for (int i = 0; i < layout->count(); i++) {
    QLayoutItem *it = layout->itemAt(i);
    if (it->layout()) {
      optech_web_walk(it->layout(), tab, section, items);
      continue;
    }
    QWidget *w = it->widget();
    if (!w) continue;
    const QString show_if = w->property("optechShowIf").toString();
    // hidden without a known condition: not meant for this car (brand items), leave it out
    const bool hidden = w->isHidden() && show_if.isEmpty();
    if (w->property("optechSection").toBool()) {
      if (!hidden) section = qobject_cast<QLabel *>(w)->text();
      continue;
    }
    if (hidden) continue;
    QJsonObject o;
    o["tab"] = tab;
    o["section"] = section;
    if (!show_if.isEmpty()) o["showIf"] = show_if;
    if (w->property("optechNote").toBool()) {
      o["type"] = "note";
      o["key"] = "";
      o["title"] = "";
      o["desc"] = qobject_cast<QLabel *>(w)->text();
      items.append(o);
      continue;
    }
    const QString key = w->property("optechKey").toString();
    AbstractControl *c = qobject_cast<AbstractControl *>(w);
    if (key.isEmpty() || !c) continue;  // buttons that open a page or run something (car select, logs, reset)
    const QString type = w->property("optechType").toString();
    o["key"] = key;
    o["type"] = type;
    o["title"] = type == "choice" ? c->getTitle().section(": ", 0, 0) : c->getTitle();
    o["desc"] = c->getDescription();
    if (type == "number") {
      o["min"] = w->property("optechMin").toInt();
      o["max"] = w->property("optechMax").toInt();
      o["step"] = w->property("optechStep").toInt();
      const QStringList labels = w->property("optechLabels").toStringList();
      if (!labels.isEmpty()) o["labels"] = QJsonArray::fromStringList(labels);
      const int skip_below = w->property("optechSkipBelow").toInt();  // OptechValueControl::skip_below
      if (skip_below > 0) o["skipBelow"] = skip_below;
    } else if (type == "choice") {
      o["names"] = QJsonArray::fromStringList(w->property("optechNames").toStringList());
      o["values"] = QJsonArray::fromStringList(w->property("optechValues").toStringList());
    }
    if (w->property("optechReboot").toBool()) o["reboot"] = true;
    const QString special = w->property("optechSpecial").toString();
    if (!special.isEmpty()) o["special"] = special;
    items.append(o);
  }
}

// '주행 기록 내려받기' (optech-hkg): the device's addresses a phone on the same Wi-Fi / hotspot can open
// (selfdrive/optech/logserver.py, port 8088; the OPTECH web page selfdrive/optech_web, port 7000); the device's own
// hotspot first
static QStringList optech_log_page_urls(int port = 8088) {
  QStringList urls, others;
  for (const QNetworkInterface &nif : QNetworkInterface::allInterfaces()) {
    if (!(nif.flags() & QNetworkInterface::IsUp) || (nif.flags() & QNetworkInterface::IsLoopBack)) continue;
    if (nif.name().startsWith("rmnet")) continue;  // mobile data: a phone can't reach it
    for (const QNetworkAddressEntry &e : nif.addressEntries()) {
      if (e.ip().protocol() != QAbstractSocket::IPv4Protocol) continue;
      const QString url = QString("http://%1:%2").arg(e.ip().toString()).arg(port);
      (e.ip().toString().startsWith("192.168.43.") ? urls : others) << url;
    }
  }
  return urls + others;
}

// QR code + how to use it, for the phone to open the log page (optech-hkg LogQrDialog)
class OptechLogQrDialog : public QDialogBase {
public:
  OptechLogQrDialog(QWidget *parent, const QStringList &urls, const QString &how = "") : QDialogBase(parent) {
    QHBoxLayout *main = new QHBoxLayout(this);
    main->setContentsMargins(60, 50, 60, 50);
    main->setSpacing(60);

    QLabel *qr = new QLabel();
    qrcodegen::QrCode code = qrcodegen::QrCode::encodeText(urls[0].toUtf8().data(), qrcodegen::QrCode::Ecc::MEDIUM);
    const int sz = code.getSize();
    QImage im(sz + 8, sz + 8, QImage::Format_RGB32);  // 4-module white border
    im.fill(qRgb(255, 255, 255));
    for (int y = 0; y < sz; y++) {
      for (int x = 0; x < sz; x++) {
        if (code.getModule(x, y)) im.setPixel(x + 4, y + 4, qRgb(0, 0, 0));
      }
    }
    const int px = (720 / (sz + 8)) * (sz + 8);
    qr->setPixmap(QPixmap::fromImage(im.scaled(px, px, Qt::KeepAspectRatio, Qt::FastTransformation)));
    main->addWidget(qr, 0, Qt::AlignVCenter);

    QVBoxLayout *right = new QVBoxLayout();
    right->setSpacing(30);
    QLabel *title = new QLabel("폰 카메라로 QR 코드를 찍으세요");
    title->setStyleSheet("font-size: 60px; font-weight: 600;");
    title->setWordWrap(true);
    right->addWidget(title);
    QLabel *desc = new QLabel(
      (how.isEmpty() ? QString("열린 화면에서 '전체 기록 한 번에 받기'를 누르고, 받은 파일을 카카오톡으로 보내 주세요.\n\n"
                               "폰이 이 기기와 같은 와이파이나 핫스팟에 연결돼 있어야 열립니다. 15분 뒤 자동으로 닫힙니다.")
                     : how) + "\n\n주소: " + urls.join("  /  "));
    desc->setStyleSheet("font-size: 40px; color: #CCCCCC;");
    desc->setWordWrap(true);
    right->addWidget(desc);
    right->addStretch(1);
    QPushButton *close = new QPushButton("닫기");
    close->setFixedHeight(140);
    close->setStyleSheet("font-size: 50px; border-radius: 20px; background-color: #393939;");
    QObject::connect(close, &QPushButton::clicked, this, &QDialog::accept);
    right->addWidget(close);
    main->addLayout(right, 1);
  }
};

static const char *VALUE_BTN_STYLE = R"(
  padding: 0;
  border-radius: 50px;
  font-size: 35px;
  font-weight: 500;
  color: #E4E4E4;
  background-color: #393939;
)";

OptechValueControl::OptechValueControl(const QString &param, const QString &title, const QString &desc,
                                       int min_value, int max_value, int step, std::function<QString(int)> format)
    : AbstractControl(title, desc, ""), key(param.toStdString()), min_v(min_value), max_v(max_value), step_v(step), fmt(format) {
  label.setAlignment(Qt::AlignVCenter | Qt::AlignRight);
  label.setStyleSheet("color: #e0e879; padding-right: 20px;");
  hlayout->addWidget(&label);

  btnminus.setStyleSheet(VALUE_BTN_STYLE);
  btnplus.setStyleSheet(VALUE_BTN_STYLE);
  btnminus.setFixedSize(110, 100);
  btnplus.setFixedSize(110, 100);
  btnminus.setText("－");
  btnplus.setText("＋");
  hlayout->addWidget(&btnminus);
  hlayout->addWidget(&btnplus);

  QObject::connect(&btnminus, &QPushButton::released, [=]() { change(-step_v); });
  QObject::connect(&btnplus, &QPushButton::released, [=]() { change(step_v); });
  refresh();
}

void OptechValueControl::change(int delta) {
  int v = QString::fromStdString(Params().get(key)).toInt() + delta;
  if (skip_below > 0 && v > 0 && v < skip_below) v = delta > 0 ? skip_below : 0;
  if (v < min_v) v = min_v;
  if (v > max_v) v = max_v;
  Params().put(key, std::to_string(v));
  refresh();
  if (on_change) on_change(v);
}

void OptechValueControl::refresh() {
  label.setText(fmt(QString::fromStdString(Params().get(key)).toInt()));
}

// ---- car selection: brands first (same as optech-hkg SelectCar) ----

// brands shown in this order (same as optech-hkg: Hyundai / Kia / Genesis first)
static const QStringList BRAND_ORDER = {"HYUNDAI", "KIA", "GENESIS",
                                        "CHEVROLET", "GMC", "CADILLAC", "BUICK", "HOLDEN", "TOYOTA", "LEXUS", "HONDA", "ACURA",
                                        "VOLKSWAGEN", "AUDI", "SKODA", "SEAT", "MAZDA", "NISSAN", "SUBARU", "FORD",
                                        "CHRYSLER", "JEEP", "RAM", "TESLA"};
static const char *BOLT_CC_CAR = "CHEVROLET BOLT EV NO ACC";  // selfdrive/car/gm/values.py CAR.BOLT_CC
// selfdrive/car/hyundai/values.py: cars without SCC with a comma pedal page (NON_SCC_CAR, optech-hkg)
static const char *RAY_EV_CAR = "KIA RAY EV 2024";
static const char *PORTER_EV_CAR = "HYUNDAI PORTER II EV 2024";
static const QStringList BRAND_HIDDEN = {"COMMA", "mock"};
// Hyundai / Kia / Genesis come from dp_car_list "hkg_menu" (selfdrive/car/hyundai/car_menu.py): normal CAN cars only,
// already in menu order (model family, then year), with optech-hkg names. The cars are not sorted again here.
static const QStringList HKG_BRANDS = {"HYUNDAI", "KIA", "GENESIS"};
// car name brands of selfdrive/car/gm/values.py, and "GM" = carName gm when auto detected (currentBrand)
static const QStringList GM_BRANDS = {"CHEVROLET", "GMC", "CADILLAC", "BUICK", "HOLDEN", "GM"};
// the menu tabs (the web page uses the same names). 'HKG' (user 2026-12-04: Hyundai, Kia and Genesis all use it, so not
// '현대') holds every setting that only works on those cars; its button shows only for them (and while the car is not known)
static const QStringList OPTECH_TAB_NAMES = {"시작", "주행", "속도", "조향", "화면", "고급", "HKG"};
static const int HKG_TAB = 6;
// 주행 > 과속 단속 알림 (HapticFeedbackWhenSpeedCamera = index in CAM_HAPTIC_NAMES); 차선 경고 1·2 are Hyundai / Kia / Genesis only
static const QStringList CAM_HAPTIC_NAMES = {"사용 안 함", "차선 경고 1", "차선 경고 2", "화면 알림"};
static const QStringList CAM_HAPTIC_NAMES_OTHER = {"사용 안 함", "화면 알림"};

// dp_car_list = {"cars": [...], "hkg_menu": [{"car", "brand", "name"}, ...]} written by the manager at every start
static QJsonObject carList() {
  return QJsonDocument::fromJson(QByteArray::fromStdString(Params().get("dp_car_list"))).object();
}

// the Hyundai / Kia / Genesis menu entry of a car ({"car", "brand", "name"}), empty when the car is not in that menu
static QJsonObject hkgEntry(const QString &car) {
  for (const auto &v : carList().value("hkg_menu").toArray()) {
    const QJsonObject o = v.toObject();
    if (o.value("car").toString() == car) return o;
  }
  return QJsonObject();
}

QString OptechCarSelect::brandOf(const QString &car) {
  return car.section(' ', 0, 0);
}

QString OptechCarSelect::brandKo(const QString &brand) {
  static const QMap<QString, QString> KO = {
    {"CHEVROLET", "쉐보레"}, {"GMC", "GMC"}, {"CADILLAC", "캐딜락"}, {"BUICK", "뷰익"}, {"HOLDEN", "홀덴"},
    {"TOYOTA", "토요타"}, {"LEXUS", "렉서스"}, {"HONDA", "혼다"}, {"ACURA", "어큐라"},
    {"VOLKSWAGEN", "폭스바겐"}, {"AUDI", "아우디"}, {"SKODA", "스코다"}, {"SEAT", "세아트"},
    {"MAZDA", "마쓰다"}, {"NISSAN", "닛산"}, {"SUBARU", "스바루"}, {"FORD", "포드"},
    {"CHRYSLER", "크라이슬러"}, {"JEEP", "지프"}, {"RAM", "램"}, {"TESLA", "테슬라"},
    {"HYUNDAI", "현대"}, {"KIA", "기아"}, {"GENESIS", "제네시스"}};
  return KO.value(brand);
}

QString OptechCarSelect::menuName(const QString &car) {
  const QJsonObject hkg = hkgEntry(car);
  if (!hkg.isEmpty()) return brandKo(hkg.value("brand").toString()) + "  " + hkg.value("name").toString();
  const QString brand = brandOf(car);
  const QString ko = brandKo(brand);
  return (ko.isEmpty() ? brand : ko) + "  " + car.section(' ', 1);
}

OptechCarSelect::OptechCarSelect(QWidget *parent) : QWidget(parent) {
  QVBoxLayout *layout = new QVBoxLayout(this);
  layout->setMargin(20);
  layout->setSpacing(20);

  // back: from a brand's cars back to the brands, from the brands back to the menu
  QPushButton *back = new QPushButton("뒤로");
  back->setFixedSize(500, 100);
  back->setStyleSheet("QPushButton { font-size: 50px; border-radius: 15px; background-color: #393939; } QPushButton:pressed { background-color: #4a4a4a; }");
  layout->addWidget(back, 0, Qt::AlignLeft);

  list = new QListWidget(this);
  list->setStyleSheet("QListView {padding: 40px; background-color: #393939; border-radius: 15px;} QListView::item{height: 100px}");
  list->setFixedHeight(900);
  QScroller::grabGesture(list->viewport(), QScroller::LeftMouseButtonGesture);
  list->setVerticalScrollMode(QAbstractItemView::ScrollPerPixel);
  layout->addWidget(list);

  const QJsonObject car_list = carList();
  const QJsonArray hkg = car_list.value("hkg_menu").toArray();
  for (const auto &v : hkg) {
    const QJsonObject o = v.toObject();
    const QString car = o.value("car").toString(), brand = o.value("brand").toString();
    if (car.isEmpty() || brand.isEmpty()) continue;
    cars[brand].append(car);
    names[car] = o.value("name").toString();
  }
  // all cars this base knows (without "hkg_menu", e.g. an old manager, the Hyundai / Kia / Genesis cars come from here)
  for (const auto &v : car_list.value("cars").toArray()) {
    const QString car = v.toString();
    const QString brand = brandOf(car);
    if (car.isEmpty() || BRAND_HIDDEN.contains(brand) || (!hkg.isEmpty() && HKG_BRANDS.contains(brand))) continue;
    cars[brand].append(car);
  }
  for (const QString &b : BRAND_ORDER) {
    if (cars.contains(b)) brands.append(b);
  }
  for (const QString &b : cars.keys()) {
    if (!brands.contains(b)) brands.append(b);
  }
  for (const QString &b : brands) {
    if (hkg.isEmpty() || !HKG_BRANDS.contains(b)) cars[b].sort();
  }

  QObject::connect(back, &QPushButton::clicked, [=]() {
    if (!cur_brand.isEmpty()) showBrands();
    else emit backPress();
  });

  QObject::connect(list, &QListWidget::itemClicked, [=](QListWidgetItem *item) {
    const QString brand = item->data(Qt::UserRole + 1).toString();
    if (!brand.isEmpty()) {  // a brand: show its cars
      showCars(brand);
      return;
    }
    if (!(item->flags() & Qt::ItemIsSelectable)) return;  // brand header
    const QString car = item->data(Qt::UserRole).toString();
    Params().put("dp_car_assigned", car.toStdString());  // empty = auto detect
    showBrands();  // next time the list starts from the brands again
    emit selectedCar();
  });

  showBrands();
}

void OptechCarSelect::showBrands() {
  cur_brand.clear();
  list->clear();
  const QString selected = QString::fromStdString(Params().get("dp_car_assigned"));
  QListWidgetItem *auto_item = new QListWidgetItem("[ 자동 인식 ]");
  auto_item->setData(Qt::UserRole, QString());
  list->addItem(auto_item);
  list->setCurrentItem(auto_item);
  for (const QString &b : brands) {
    const QString ko = brandKo(b);
    QListWidgetItem *item = new QListWidgetItem("   " + b + (ko.isEmpty() || ko == b ? "" : "  " + ko) +
                                                QString("   (%1)   ▶").arg(cars[b].size()));
    item->setData(Qt::UserRole + 1, b);
    list->addItem(item);
    if (cars[b].contains(selected)) list->setCurrentItem(item);
  }
  list->scrollToTop();
}

void OptechCarSelect::showCars(const QString &brand) {
  cur_brand = brand;
  list->clear();
  const QString selected = QString::fromStdString(Params().get("dp_car_assigned"));
  const QString ko = brandKo(brand);
  QListWidgetItem *header = new QListWidgetItem("■ " + brand + (ko.isEmpty() || ko == brand ? "" : "  " + ko));
  header->setFlags(Qt::NoItemFlags);  // not selectable
  header->setForeground(QColor("#33ab4c"));
  QFont f = header->font();
  f.setBold(true);
  header->setFont(f);
  list->addItem(header);
  for (const QString &car : cars[brand]) {
    QListWidgetItem *item = new QListWidgetItem("      " + names.value(car, car.section(' ', 1)));
    item->setData(Qt::UserRole, car);
    list->addItem(item);
    if (car == selected) list->setCurrentItem(item);
  }
  if (list->currentItem()) list->scrollToItem(list->currentItem(), QAbstractItemView::PositionAtCenter);
  else list->scrollToTop();
}

ParamControl *OptechPanel::toggle(ListWidget *list, const QString &param, const QString &title, const QString &desc) {
  ParamControl *t = new ParamControl(param, title, desc, "", this);
  t->setEnabled(!params.getBool((param + "Lock").toStdString()));
  t->setProperty("optechKey", param);  // optech web
  t->setProperty("optechType", "toggle");
  list->addItem(t);
  return t;
}

OptechValueControl *OptechPanel::value(ListWidget *list, const QString &param, const QString &title, const QString &desc,
                                       int min_value, int max_value, int step, std::function<QString(int)> format) {
  OptechValueControl *v = new OptechValueControl(param, title, desc, min_value, max_value, step, format);
  // optech web: a number with -/+, and the text the menu shows for each value (0 -> '끄기', 25 -> '0.25')
  v->setProperty("optechKey", param);
  v->setProperty("optechType", "number");
  v->setProperty("optechMin", min_value);
  v->setProperty("optechMax", max_value);
  v->setProperty("optechStep", step);
  if (step > 0 && (max_value - min_value) / step <= 400) {
    QStringList labels;
    for (int x = min_value; x <= max_value; x += step) labels << format(x);
    v->setProperty("optechLabels", labels);
  }
  list->addItem(v);
  values.append(v);
  return v;
}

ButtonControl *OptechPanel::choice(ListWidget *list, const QString &param, const QString &title, const QString &desc,
                                   const QStringList &names, std::function<QStringList()> offered) {
  ButtonControl *btn = new ButtonControl("", "선택", desc);
  const std::string key = param.toStdString();
  auto current = [=]() { return names[std::clamp(std::atoi(params.get(key).c_str()), 0, (int)names.size() - 1)]; };
  auto refresh = [=]() { btn->setTitle(title + ": " + current()); };
  QObject::connect(btn, &ButtonControl::clicked, [=]() {
    const QString sel = MultiOptionDialog::getSelection(title, offered ? offered() : names, current(), this);
    if (sel.isEmpty()) return;
    params.put(key, std::to_string(names.indexOf(sel)));
    refresh();
  });
  refresh();
  optech_web_choice(btn, param, names, optech_index_values(names.size()));
  list->addItem(btn);
  choice_refresh.append(refresh);
  return btn;
}

// ---- the menu ----

OptechPanel::OptechPanel(QWidget *parent) : QWidget(parent) {
  stack = new QStackedLayout(this);
  home = new QWidget(this);
  QVBoxLayout *main_layout = new QVBoxLayout(home);
  main_layout->setMargin(0);
  car_select = new OptechCarSelect(this);
  stack->addWidget(home);
  stack->addWidget(car_select);

  // tab buttons (same names and colors as optech-hkg)
  QHBoxLayout *tab_layout = new QHBoxLayout();
  tab_layout->setSpacing(10);
  const QStringList &tab_names = OPTECH_TAB_NAMES;
  for (int i = 0; i < tab_names.size(); i++) {
    QPushButton *btn = new QPushButton(tab_names[i]);
    btn->setObjectName(QString("tab_btn_%1").arg(i));
    QObject::connect(btn, &QPushButton::clicked, [=]() { showTab(i); });
    tab_layout->addWidget(btn);
    tab_btns.append(btn);
  }
  main_layout->addLayout(tab_layout);

  for (int i = 0; i < tab_names.size(); i++) {
    ListWidget *list = new ListWidget(this);
    tab_lists.append(list);
    main_layout->addWidget(list);
  }
  ListWidget *start = tab_lists[0], *drive = tab_lists[1], *speed = tab_lists[2];
  ListWidget *steer = tab_lists[3], *disp = tab_lists[4], *adv = tab_lists[5];
  ListWidget *hkg_tab = tab_lists[HKG_TAB];

  // ======== HKG (Hyundai / Kia / Genesis only; filled by the tabs below in this order, every item in hkg_items) ========
  QLabel *hkg_intro = optech_note("현대·기아·제네시스 차에서만 쓰는 설정입니다.");
  hkg_tab->addItem(hkg_intro);
  hkg_items.append(hkg_intro);
  auto hkg_section = [=](const QString &name) {
    QLabel *s = optech_section(name);
    hkg_tab->addItem(s);
    hkg_items.append(s);
  };

  // ======== 시작 ========
  car_btn = new QPushButton();
  car_btn->setStyleSheet(R"(
    QPushButton {
      margin-top: 20px; margin-bottom: 20px; padding: 10px; height: 120px; border-radius: 15px;
      font-size: 50px; color: #FFFFFF; background-color: #2C2CE2;
    }
    QPushButton:pressed { background-color: #2424FF; }
  )");
  QObject::connect(car_btn, &QPushButton::clicked, [=]() { stack->setCurrentWidget(car_select); });
  QObject::connect(car_select, &OptechCarSelect::backPress, [=]() { stack->setCurrentWidget(home); });
  QObject::connect(car_select, &OptechCarSelect::selectedCar, [=]() {
    updateCarButton();
    updateBrandItems();
    stack->setCurrentWidget(home);
    const QString chosen = QString::fromStdString(params.get("dp_car_assigned"));
    if (chosen == BOLT_CC_CAR) {
      ConfirmationDialog::alert("이 차량은 따로 확인할 설정이 있어요.\n차종 버튼 아래의 '볼트 EV 설정'을 확인해 주세요.", this);
    } else if (chosen == RAY_EV_CAR || chosen == PORTER_EV_CAR) {
      ConfirmationDialog::alert(QString("이 차량은 따로 확인할 설정이 있어요.\n차종 버튼 아래의 '%1 설정'을 확인해 주세요.")
                                .arg(chosen == RAY_EV_CAR ? "레이 EV" : "포터 II EV"), this);
    }
  });
  start->addItem(car_btn);
  start->addItem(optech_note("자동 인식이 잘 되면 '자동 인식'으로 두세요. 인식이 안 될 때만 직접 고르면 다음 시동부터 적용됩니다. "
                             "현대·기아·제네시스는 일반 CAN 차량만 있어요(CAN FD 차량은 optech-hkg-fd를 쓰세요). "
                             "그랜저 IG · K7 · K9 · 모하비 · 캐스퍼 · 넥쏘 · EQ900 같은 국내 차종, 레이 EV · 포터 II EV, "
                             "ACC 없는 GM 차량(… NO ACC)은 자동 인식이 안 되니 직접 고르세요. "
                             "스마트 크루즈가 없는 트림(… NO SCC)은 직접 고르거나, 같은 차를 고르면 시동 때 알아서 바뀝니다."));

  // '볼트 EV 설정': only while the Bolt EV without ACC is the chosen car (same texts as optech-hkg)
  QLabel *bolt_section = optech_section("볼트 EV 설정");
  start->addItem(bolt_section);
  bolt_items.append(bolt_section);
  QLabel *bolt_intro = optech_note(
    "어댑티브 크루즈(ACC)가 없는 볼트 EV(2017~2021)입니다. 카메라 하네스로 연결합니다. 페달 장치가 없으면 openpilot은 조향만 하고, "
    "차의 일반 크루즈를 켜면 함께 켜집니다. 레이더가 없으니 앞차와의 거리는 항상 운전자가 지켜 주세요. "
    "아직 실제 차로 시험하지 않았으니, 처음에는 'openpilot 사용'을 끄고(읽기 전용) 짧게 달려 본 뒤 조향을 켜 주세요.");
  start->addItem(bolt_intro);
  bolt_items.append(bolt_intro);
  bolt_items.append(toggle(start, "BoltYear2017", "2017년식",
    "2017년식 볼트 EV면 켜세요. 2017년식은 핸들 모터(EPS)가 약해서, 스타파일럿의 2017년식 조향 튜닝과 더 큰 조향 힘 한도를 씁니다. "
    "2018~2021년식은 끈 채로 두세요. 재부팅해야 적용됩니다."));
  QLabel *pedal_section = optech_section("페달 (comma 페달 장치)");
  start->addItem(pedal_section);
  bolt_items.append(pedal_section);
  ParamControl *bolt_pedal = toggle(start, "BoltPedal", "페달 사용",
    "comma 페달 장치를 단 경우에만 켜세요(스타파일럿 볼트 EV 방식). 켜면 openpilot이 가속페달로 가감속을 맡습니다. "
    "기어는 L(원페달) 모드여야 합니다(아래 'D 모드에서도 사용'을 켜면 D도 됩니다).\n"
    "● 크루즈 버튼: 계기판의 크루즈 표시가 켜지면 조향만 하고, 다시 눌러 표시가 꺼지면 모두 꺼집니다.\n"
    "● SET / RES: 조향과 가감속(페달)이 지금 속도로 켜집니다. 크루즈 버튼이 켜져 있어도 꺼져 있어도 같습니다"
    "(켜져 있을 때 같이 켜지는 차의 크루즈는 openpilot이 자동으로 끕니다).\n"
    "● 브레이크 · CANCEL 짧게: 가감속만 꺼지고 조향은 남습니다. RES는 전에 맞춘 속도로, SET은 지금 속도로 다시 켭니다. "
    "CANCEL을 0.4초 넘게 누르면 모두 꺼집니다.\n"
    "브레이크 장치가 없어 감속은 회생제동만큼만 됩니다. 페달 장치가 인식되지 않으면 켜 두어도 조향만 합니다. 재부팅해야 적용됩니다.");
  bolt_items.append(bolt_pedal);
  // 2026-12-13: with the pedal the 주행 tab shows '사용 방식', without it the GM button note (updateBrandItems)
  QObject::connect(bolt_pedal, &ToggleControl::toggleFlipped, [=]() { updateBrandItems(); });
  bolt_items.append(value(start, "BoltPedalMax", "페달 최대 밟는 양",
    "openpilot이 가속페달을 최대 몇 %까지 밟을지 정합니다. 처음에는 낮게 시작해 보세요. 20~100%, 기본 100%(스타파일럿 그대로). "
    "저속에서는 스타파일럿이 따로 정한 상한(정지 근처 20%부터)이 먼저 적용됩니다.",
    20, 100, 5, [](int v) { return QString("%1%").arg(v); }));
  // 2026-12-11 (tester 엘살, Bolt EV 2019): D as in the old C2 Bolt branch (ds5ajd 0814), default off (bolt_pedal.py)
  bolt_items.append(toggle(start, "BoltPedalDrive", "D 모드에서도 사용",
    "켜면 기어가 D일 때도 페달로 가감속합니다(예전 콤마2 볼트 브랜치 방식, D 모드에 맞춘 페달 값). "
    "끄면 지금처럼 L(원페달)에서만 켜집니다. "
    "D에서는 페달을 떼도 회생제동이 약해서 L보다 훨씬 덜 줄어들고, 멈춘 뒤에도 차가 조금씩 앞으로 갑니다. "
    "앞차가 서거나 세게 줄여야 할 때는 직접 브레이크를 밟아 주세요. 'L'에서는 켜 두어도 지금과 같습니다. "
    "'페달 사용'을 켠 경우에만 쓰입니다. 재부팅해야 적용됩니다."));
  // Hyundai / Kia without SCC (optech-hkg texts): a note for the trims without smart cruise, and the Ray EV / Porter II EV
  // pages with the comma pedal (selfdrive/car/hyundai/pedal.py), shown under the car button when that car is chosen
  non_scc_note = optech_note(
    "스마트 크루즈(SCC)가 없는 트림입니다. openpilot은 조향만 하고, 속도는 차의 크루즈 컨트롤이 유지합니다. "
    "차의 크루즈를 켜면(SET) 조향도 함께 켜집니다. 앞차를 감지하는 레이더가 없으니 앞차와의 거리는 항상 운전자가 지켜 주세요. "
    "아직 실제 차로 시험하지 않았으니, 처음에는 'openpilot 사용'을 끄고(읽기 전용) 짧게 달려 본 뒤 조향을 켜 주세요.");
  start->addItem(non_scc_note);
  const QString non_scc_intro =
    "스마트 크루즈(SCC)가 없는 차량입니다. 페달 장치가 없으면 openpilot은 조향만 하고, 속도는 차의 크루즈 컨트롤이 유지합니다. "
    "앞차를 감지하는 레이더가 없으니 앞차와의 거리는 항상 운전자가 지켜 주세요. "
    "아직 실제 차로 시험하지 않았으니, 처음에는 'openpilot 사용'을 끄고(읽기 전용) 짧게 달려 본 뒤 조향을 켜 주세요.";
  const QString non_scc_pedal =
    "comma 페달 장치를 단 경우에만 켜세요. 켜면 openpilot이 가속페달로 가감속을 맡고, 차의 크루즈는 자동으로 꺼집니다. "
    "크루즈 메인 버튼을 켜 두고 SET 또는 RES 버튼으로 켭니다. "
    "브레이크 장치가 없어 감속은 회생제동만큼만 되고, 앞차 뒤에서 멈추거나 정차를 유지할 수 없습니다. "
    "페달 장치가 인식되지 않으면 켜 두어도 조향만 합니다. 재부팅해야 적용됩니다.";
  // Kia Ray EV (optech-hkg 2026-11-30 "everything like carrot", here 2026-12-02): selfdrive/car/hyundai/pedal.py
  const QString ray_pedal =
    "comma 페달 장치를 단 경우에만 켜세요. 켜면 순정 크루즈를 켜지 않고 SET(-)/RES(+)로 openpilot이 가속페달로 가감속을 맡습니다(당근파일럿 방식). "
    "순정 크루즈가 준비되거나 켜져 있으면 순정 크루즈가 속도를 맡고 openpilot은 조향만 합니다. "
    "속도 제어(페달)는 아이페달 모드에서만 작동합니다. 회생 3·2·1·0단에서는 조향만 하고 SET/RES를 눌러도 켜지지 않으며, "
    "달리다가 아이페달을 끄면 속도 제어가 꺼집니다(조향은 유지). "
    "시속 30km 아래에서 가속페달을 밟았다 떼면 속도 제어가 꺼지고 조향은 유지됩니다(SET/RES로 다시 켜기, 당근파일럿과 같음). "
    "브레이크를 밟거나 CANCEL을 짧게 누르면 속도 제어만 꺼지고, CANCEL을 길게 누르면 모두 꺼집니다. "
    "브레이크 장치가 없어 감속은 회생제동만큼만 되고, 앞차 뒤에서 멈추거나 정차를 유지할 수 없습니다. "
    "페달 장치가 인식되지 않으면 켜 두어도 조향만 합니다. 재부팅해야 적용됩니다.";
  auto pedal_car_page = [=](QList<QWidget *> &items, const QString &title, const QString &prefix, int cap_default, int cap_max,
                            const QString &note, const QString &pedal_desc) {
    QLabel *sec = optech_section(title + " 설정");
    start->addItem(sec);
    items.append(sec);
    QLabel *intro = optech_note(non_scc_intro);
    start->addItem(intro);
    items.append(intro);
    QLabel *psec = optech_section("페달 (comma 페달 장치)");
    start->addItem(psec);
    items.append(psec);
    items.append(toggle(start, prefix + "Pedal", "페달 사용", pedal_desc));
    items.append(value(start, prefix + "PedalMax", "페달 최대 밟는 양",
      QString("openpilot이 가속페달을 최대 몇 %까지 밟을지 정합니다. 처음에는 낮게 시작해 보세요. 10~%2%, 기본 %1%. ").arg(cap_default).arg(cap_max) + note,
      10, cap_max, 5, [](int v) { return QString("%1%").arg(v); }));
  };
  pedal_car_page(ray_items, "레이 EV", "Ray", 70, 100,
    "오르막이나 고속에서 가속이 약하면 올려 보세요. 70%를 넘기면 속도별 한도도 같은 비율로 넓어져 더 세게 가속하니 5%씩 올리며 확인하세요. "
    "페달은 당근파일럿과 똑같이 동작합니다: 같은 페달 보정값·페달 단위·속도 제어 값(반응 지연 0.2초)을 쓰고, 순정 크루즈를 취소하지 않습니다.",
    ray_pedal);
  // 2026-12-02 (optech-hkg 2026-11-30): carrot's only Ray pedal scaling (the old '페달 세게' switch is gone), its Ki
  // (default 0, new key RayPedalKiV) and its 오토인게이지
  ray_items.append(toggle(start, "RayAutoEngage", "오토인게이지 (당근)",
    "시동 걸고 D에 두면 2초 뒤 조향이 저절로 켜집니다. 속도 제어(페달)는 크루즈 SET(-)이나 RES(+)를 누르면 켜집니다(당근파일럿 오토인게이지 2와 같음). "
    "페달을 쓰는 동안 순정 크루즈는 꺼 두세요. 크루즈 메인 버튼을 누르면 openpilot이 꺼지고 순정 크루즈가 준비되며, 이때 SET을 누르면 순정 크루즈가 속도를, openpilot은 조향만 맡습니다. "
    "기본은 꺼짐. 재부팅해야 적용됩니다."));
  ray_items.append(value(start, "RayPedalKiV", "속도 오차 보정 (Ki)",
    "설정 속도와 실제 속도가 계속 어긋날 때(오르막에서 처지거나 내리막에서 빨라질 때) 조금씩 페달을 더하거나 빼서 맞춥니다. "
    "값 ×0.001이 Ki입니다. 기본 0(당근파일럿 기본값, 끔). 너무 크면 속도가 출렁입니다. 재부팅해야 적용됩니다.",
    0, 200, 10, [](int v) { return QString::number(v); }));
  pedal_car_page(porter_items, "포터 II EV", "Porter", 40, 70,
    "포터는 아직 실제 차로 맞춘 페달 보정값이 없어 레이 EV 값을 임시로 씁니다. 안전한 곳에서 낮은 상한으로 먼저 확인하고, 필요하면 보정값을 맞춰야 합니다.",
    non_scc_pedal);

  // ======== 주행 (same order as optech-hkg: 사용 방식 at the top, then the sections) ========
  // '사용 방식' like optech-hkg (title = current choice, button 선택). Here it is dragonpilot's ALKA (dp_alka):
  // the car's own cruise does the speed once SET is pressed, so "steering only from the cruise button" is not possible
  ButtonControl *engage_mode_btn = new ButtonControl("", "선택",
    "openpilot 조향을 언제 켤지 고릅니다.\n"
    "크루즈와 함께: 크루즈 SET을 눌러 차의 크루즈가 켜지면 조향도 함께 켜집니다. 속도는 차의 크루즈가 맡습니다.\n"
    "메인만 켜도 조향: 크루즈 메인 버튼만 켜 두면 SET을 누르지 않아도 조향을 도와줍니다(ALKA). 속도는 운전자가 페달로 조절하고, "
    "SET을 누르면 차의 크루즈도 함께 켜집니다. 주행 중 브레이크를 밟은 채 메인 버튼을 두 번 누르면 잠시 껐다 켤 수 있습니다.\n"
    "재부팅해야 적용됩니다.");
  const QStringList engage_names = {"크루즈와 함께", "메인만 켜도 조향"};
  auto engage_name = [=]() { return "사용 방식: " + engage_names[params.getBool("dp_alka") ? 1 : 0]; };
  engage_mode_btn->setTitle(engage_name());
  QObject::connect(engage_mode_btn, &ButtonControl::clicked, [=]() {
    const QString cur = engage_name().section(": ", 1);
    const QString sel = MultiOptionDialog::getSelection("사용 방식을 고르세요", engage_names, cur, this);
    if (sel.isEmpty() || sel == cur) return;
    params.putBool("dp_alka", sel == engage_names[1]);
    engage_mode_btn->setTitle(engage_name());
  });
  optech_web_choice(engage_mode_btn, "dp_alka", engage_names, {"0", "1"}, true);
  drive->addItem(engage_mode_btn);
  non_hkg_items.append(engage_mode_btn);
  // 2026-12-13 GM: the same cruise button rule as Hyundai / Kia / Genesis (gm/values.gm_cruise_rule, every GM car; the
  // Bolt EV with the comma pedal since 2026-12-18, the ds5ajd way) instead of '사용 방식' (updateBrandItems hides it there)
  QLabel *gm_button_note = new QLabel(
    "쉐보레·GMC·캐딜락 버튼 사용법 (현대·기아와 같은 규칙)\n"
    "● 크루즈(메인) 버튼: 조향만 켭니다. 켜져 있을 때 누르면 조향과 가감속이 모두 꺼집니다. "
    "스마트 크루즈(ACC) 차, 일반 크루즈만 있는 차, openpilot 가감속을 쓰는 차 모두 같습니다.\n"
    "● SET / RES: 가감속을 켭니다. 조향이 꺼져 있었으면 같이 켜집니다. "
    "차의 크루즈를 쓰는 차는 차의 크루즈가 속도를 맡고, openpilot 가감속을 쓰는 차는 openpilot이 맡습니다.\n"
    "● CANCEL: 짧게 누르면 가감속만 꺼지고 조향은 남습니다. 0.4초 넘게 누르면 모두 꺼집니다.\n"
    "● 브레이크: 가감속만 꺼지고 조향은 남습니다. 다시 켤 때는 SET이나 RES를 누르세요.\n"
    "차의 크루즈가 일반 크루즈 모드여도 조향은 켜집니다. 조향만 켜져 있어도 운전자 감시는 그대로 동작합니다.\n"
    "● comma 페달을 단 볼트 EV도 같은 규칙입니다: 크루즈(조향만) → SET(페달 가감속까지) → 브레이크(조향만) → RES(다시 가감속). "
    "크루즈 버튼을 켜지 않고 SET이나 RES로 바로 켜도 됩니다. 이렇게 켠 뒤 크루즈 버튼을 누르면 조향만 남습니다. "
    "페달이 쉬는 D 기어('D 모드에서도 사용' 꺼짐)에서는 차의 크루즈가 속도를 맡습니다(앞차를 보고 줄이지 않음).");
  gm_button_note->setWordWrap(true);
  gm_button_note->setStyleSheet("font-size: 36px; color: #E0E0E0; background-color: #333333; border-radius: 10px; "
                                "padding: 20px; margin: 10px 0px;");
  gm_button_note->setProperty("optechNote", true);
  drive->addItem(gm_button_note);
  gm_rule_items.append(gm_button_note);
  // Hyundai / Kia / Genesis: optech-hkg's cruise button rule instead of '사용 방식' (selfdrive/car/hyundai/values.py
  // optech_cruise_rule, interface.py cruise_rule_events, controlsd update_long_pause); the note says how the buttons work.
  // 2026-12-13 (the owner's rule for every car, optech_steer_engage.py): the cruise button = steering only, SET / RES =
  // speed control, also on the openpilot long cars
  QLabel *hkg_button_note = new QLabel(
    "현대·기아·제네시스 버튼 사용법 (optech-hkg와 같은 규칙)\n"
    "● 크루즈 버튼: 조향만 켭니다. 켜져 있을 때 누르면 조향과 가감속이 모두 꺼집니다. "
    "openpilot 가감속을 쓰는 차(롱컨, 레이더 트랙 포함)도 크루즈 버튼으로 조향만 켜집니다. "
    "쏘나타 DN8처럼 크루즈 한 번에 차가 SCC까지 켜는 순정 SCC 차는 가감속도 같이 켜집니다 "
    "(조향만 쓰려면 아래 '조향 버튼으로 조향 켜기').\n"
    "● SET(-) / RES(+): 가감속을 켭니다. 조향이 꺼져 있었으면 같이 켜집니다. 순정 SCC 차는 크루즈를 먼저 켜야 합니다. "
    "SET은 지금 속도로, RES는 이전 설정 속도로 켜지고, 켜져 있을 때는 설정 속도를 바꿉니다. "
    "다만 기기를 켠 뒤 처음 켤 때는 이전 설정 속도가 없어서 RES로는 켜지지 않습니다 "
    "('처음에는 SET 버튼으로 시작하세요'). 처음에는 SET을 누르세요. "
    "순정 SCC 차는 차의 크루즈가 켜지고, 아래 '켤 때 지금 속도로 설정'이 켜져 있으면 RES로 켜도 지금 속도로 맞춥니다.\n"
    "● CANCEL: 짧게 누르면 가감속만 꺼지고 조향은 남습니다 (SET / RES로 다시 켜기). 0.4초 넘게 누르면 모두 꺼집니다.\n"
    "● 브레이크: 가감속만 꺼지고 조향은 남습니다. 다시 켤 때는 SET이나 RES를 누르세요 "
    "(아래 '브레이크 후 다시 켜기'·'악셀로 다시 켜기'로 저절로 다시 켜지게 할 수 있습니다).\n"
    "comma 페달을 단 레이 EV도 위 규칙대로입니다. 크루즈를 누르면 차의 순정 크루즈가 대기하고 조향만 켜지며, "
    "그 뒤 SET을 누르면 차의 순정 크루즈가 속도를 맡습니다. 크루즈를 켜지 않고 SET / RES를 누르면 페달로 가감속합니다 "
    "(아이페달 모드 등은 '레이 EV' 설정 설명). "
    "comma 페달을 단 포터 II EV만 예전 그대로 SET / RES로 켜고, CANCEL이나 브레이크로 모두 꺼집니다.");
  hkg_button_note->setWordWrap(true);
  hkg_button_note->setStyleSheet("font-size: 36px; color: #E0E0E0; background-color: #333333; border-radius: 10px; "
                                 "padding: 20px; margin: 10px 0px;");
  hkg_button_note->setProperty("optechNote", true);
  // HKG tab (was on 주행 until 2026-12-04)
  hkg_section("크루즈 버튼");
  hkg_tab->addItem(hkg_button_note);
  hkg_items.append(hkg_button_note);
  // Hyundai / Kia / Genesis with the car's own cruise: selfdrive/car/hyundai/carcontroller.py set_speed_sync
  hkg_items.append(toggle(hkg_tab, "OptechCruiseSetCurrent", "켤 때 지금 속도로 설정",
    "달리는 중에 크루즈를 켜면, 차의 크루즈가 예전 설정 속도(예: 60)로 갑자기 빨라지지 않게 설정 속도를 지금 속도로 맞춥니다. "
    "openpilot이 크루즈 버튼(SET-, RES+)을 대신 눌러 1 km/h씩 맞추고, 다 맞춘 뒤에는 운전자가 버튼으로 바꾸는 대로 따릅니다.\n"
    "차의 크루즈는 30 km/h 아래로는 설정되지 않아서, 그보다 느릴 때는 30 km/h로 맞춥니다. "
    "현대·기아·제네시스에서 차의 순정 크루즈를 쓸 때만 동작합니다. 시동을 다시 걸면 적용됩니다."));
  // 2026-12-13 other ways to turn steering on (optech-hkg's names and texts; optech_steer_engage.py, read at the start
  // of a drive). spst: also on the openpilot long cars with the radar off (their panda steers without SET / RES here)
  hkg_section("조향 켜기");
  hkg_items.append(toggle(hkg_tab, "OptechSteerButton", "조향 버튼으로 조향 켜기",
    "켜 두면(초록색) 핸들의 LFA 버튼(LFA 버튼이 없는 예전 차는 차로 유지 버튼)으로 크루즈와 상관없이 조향만 켭니다. "
    "꺼져 있을 때 누르면 조향만 켜지고, 조향만 켜져 있을 때 누르면 꺼집니다. 가감속이 켜져 있을 때는 아무 일도 하지 않습니다. "
    "조향만 켠 뒤 크루즈 버튼을 누르면 차 크루즈가 켜지고, SET이나 RES로 가감속을 켭니다. "
    "쏘나타 DN8처럼 크루즈 한 번에 차가 SCC까지 켜는 차는 이때 가감속도 같이 켜집니다. "
    "CAN FD 차와 comma 페달을 단 포터 II EV는 해당 없습니다. 시동을 다시 걸면 적용됩니다."));
  hkg_items.append(toggle(hkg_tab, "OptechAutoSteer", "자동 조향",
    "켜 두면(초록색) 시동을 걸고 D에 넣은 뒤 2초가 지나면 조향만 저절로 켜집니다. 시동을 걸 때마다 한 번입니다. "
    "가감속은 SET이나 RES로 켭니다. 레이 '오토인게이지 (당근)'을 같이 켜 두면 이 설정이 먼저입니다 (조향만 켜짐). "
    "CAN FD 차와 comma 페달을 단 포터 II EV는 해당 없습니다. 시동을 다시 걸면 적용됩니다."));
  // OptechBrakeResumeMode / OptechGasResume / OptechGasResumeSpeed / OptechGasResumeTarget (2026-12-04, optech-hkg's
  // names, texts and choices): selfdrive/controls/lib/optech_brake_resume.py, controlsd optech_brake_resume_step,
  // hyundai carcontroller stock_scc_resume, panda HYUNDAI_PARAM_OPTECH_RESUME (set at the start while one is on);
  // manager.py starts 브레이크 후 다시 켜기 at 다시 켜지 않음 (2), a device from optech-hkg at hkg's 현재 속도로 (1)
  hkg_section("브레이크 후 다시 켜기");
  hkg_items.append(choice(hkg_tab, "OptechBrakeResumeMode", "브레이크 후 다시 켜기",
    "조향+가감속을 쓰는 중에 브레이크를 밟았다 뗐을 때 가감속을 어떻게 다시 켤지 고릅니다.\n"
    "다시 켜지 않음: 지금처럼 꺼진 채로 있고, RES(+)나 SET(-)을 눌러야 다시 켜집니다.\n"
    "현재 속도로: 브레이크로 줄인 그 속도로 다시 켜집니다 (시속 30km 미만에서 앞차를 따라갈 때는 원래 설정 속도). "
    "브레이크로 속도를 줄이면 줄인 속도가 유지됩니다.\n"
    "원래 설정 속도로: 브레이크를 밟기 전의 설정 속도로 다시 가속합니다.\n"
    "브레이크를 뗐을 때 시속 10km 이상이거나 10m 안에 앞차가 있으면 켜집니다. CANCEL이나 크루즈 버튼으로 직접 끈 뒤에는 켜지지 않습니다. "
    "차의 순정 크루즈(SCC)로 달리는 차는 오픈파일럿이 RES(+)나 SET(-)을 대신 눌러 켭니다 (시속 30km부터, 앞차가 있으면 5km부터). "
    "'스마트 크루즈 컨트롤 작동조건이 아님' 메시지가 자주 뜨면 '다시 켜지 않음'을 고르세요.\n"
    "CAN FD 차, comma 페달 차, 순정 크루즈(SCC)가 없는 차는 해당 없습니다.\n"
    "처음 값: 다시 켜지 않음 (optech-hkg에서 넘어온 기기는 hkg에서 쓰던 값, 없으면 현재 속도로). "
    "'다시 켜지 않음'에서 바꾸면 시동을 다시 건 뒤부터 동작합니다.",
    {"원래 설정 속도로", "현재 속도로", "다시 켜지 않음"}));
  ParamControl *gas_resume = toggle(hkg_tab, "OptechGasResume", "악셀로 다시 켜기",
    "켜 두면 브레이크로 꺼진 가감속이, 악셀을 밟고 있을 때도 다시 켜집니다. "
    "아래 '악셀로 켜지는 속도'(처음 값 시속 30km) 이상에서 악셀을 0.5초 넘게 밟고 있으면, "
    "아래 '악셀로 켜질 때 속도'(처음 값: 그때 속도)로 켜집니다. "
    "악셀을 더 밟아 빨라지면 설정 속도도 따라 올라갑니다 (아래 '가속페달 속도 맞춤 상한'까지). "
    "핸들을 많이 꺾었거나 빨간 신호 앞('주행' 탭 신호등 사용이 켜져 있을 때)에서는 켜지지 않고, "
    "CANCEL이나 크루즈 버튼으로 직접 끈 뒤에도 켜지지 않습니다.\n"
    "'브레이크 후 다시 켜기'와 같은 차만 해당됩니다. 처음 값: 꺼짐. 켜면 시동을 다시 건 뒤부터 동작합니다.");
  hkg_items.append(gas_resume);
  hkg_gas_items.append(value(hkg_tab, "OptechGasResumeSpeed", "악셀로 켜지는 속도",
    "'악셀로 다시 켜기'가 켜져 있을 때, 이 속도 이상에서 악셀을 밟고 있어야 다시 켜집니다. "
    "이보다 느릴 때는 악셀을 밟아도 꺼진 채로 있습니다. 처음 값 30km/h.",
    30, 100, 10, [](int v) { return QString("%1 km/h").arg(v); }));
  hkg_gas_items.append(choice(hkg_tab, "OptechGasResumeTarget", "악셀로 켜질 때 속도",
    "'악셀로 다시 켜기'로 가감속이 다시 켜질 때의 설정 속도입니다.\n"
    "그때 속도(처음 값): 악셀을 밟고 달리던 그 속도로 켜집니다.\n"
    "브레이크 전 설정 속도: 브레이크를 밟기 전에 쓰던 설정 속도로 켜집니다. "
    "그 속도가 지금보다 빠르면 악셀을 떼도 그 속도까지 다시 가속합니다. "
    "지금보다 느리면, 악셀을 밟고 있는 동안 아래 '가속페달 속도 맞춤 상한'에 따라 설정 속도가 지금 속도로 올라갈 수 있습니다.",
    {"그때 속도", "브레이크 전 설정 속도"}));
  for (auto w : hkg_gas_items) w->setVisible(params.getBool("OptechGasResume"));
  QObject::connect(gas_resume, &ToggleControl::toggleFlipped, [=](bool on) {
    for (auto w : hkg_gas_items) w->setVisible(on);
  });
  // AutoSyncCruiseSpeedMax / AutoSpeedUptoRoadSpeedLimit (2026-12-04, optech-hkg's names, texts and ranges):
  // selfdrive/controls/lib/optech_speed_up.py, controlsd optech_speed_up_step, hyundai carcontroller stock_scc_raise;
  // manager.py starts them at 0 (off), a device from optech-hkg at hkg's values (or keeps its own)
  hkg_section("크루즈 속도 자동 올림");
  hkg_items.append(value(hkg_tab, "AutoSyncCruiseSpeedMax", "가속페달 속도 맞춤 상한",
    "크루즈(가감속)가 켜진 상태에서 악셀로 설정 속도보다 빨리 달리면, 설정 속도도 지금 속도로 따라 올라갑니다 "
    "(예: 설정 50km/h에서 악셀로 80km/h까지 가면 설정 속도 80km/h). 이 값(km/h)까지만 올립니다. 0:사용 안 함\n"
    "30km/h 이하에서는 따라 올리지 않습니다. 차의 순정 크루즈(SCC)로 달리는 차(CAN FD 차는 빼고)는 오픈파일럿이 RES+ 버튼을 대신 눌러 올립니다.\n"
    "처음 값: 사용 안 함 (optech-hkg에서 넘어온 기기는 hkg에서 쓰던 값). 주행 중에도 몇 초 안에 적용됩니다.",
    0, 200, 10, [](int v) { return v == 0 ? QString("사용 안 함") : QString("%1 km/h").arg(v); }));
  hkg_items.append(value(hkg_tab, "AutoSpeedUptoRoadSpeedLimit", "제한속도까지 자동 올림",
    "앞차가 내 설정 속도보다 빨리 갈 때, 앞차를 따라 도로 제한속도의 이 비율(%)까지 설정 속도를 자동으로 올립니다. "
    "앞차가 없으면 올리지 않습니다. 크루즈 −로 설정 속도를 낮추면, +를 누르거나 크루즈가 꺼졌다 켜질 때까지는 자동으로 올리지 않습니다. "
    "0:사용 안 함, 100:제한속도까지\n"
    "도로 제한속도는 '주행' 탭 '내비 연동 방식'으로 연결한 폰 내비 앱에서 받습니다. 내비 연동이 없으면 동작하지 않습니다. "
    "차의 순정 크루즈(SCC)로 달리는 차(CAN FD 차는 빼고)는 오픈파일럿이 RES+ 버튼을 대신 눌러 올립니다.\n"
    "처음 값: 사용 안 함 (optech-hkg에서 넘어온 기기는 hkg에서 쓰던 값). 주행 중에도 몇 초 안에 적용됩니다.",
    0, 200, 10, [](int v) { return v == 0 ? QString("사용 안 함") : QString("%1%").arg(v); }));
  drive->addItem(optech_section("가속 페달"));
  toggle(drive, "DisengageOnAccelerator", "가속 페달을 밟으면 끄기",
         "켜면 가속 페달을 밟는 순간 openpilot이 꺼집니다.\n"
         "끄면 페달을 밟는 동안만 운전자가 가속하고, 페달을 떼면 openpilot이 이어서 운전을 돕습니다.");

  drive->addItem(optech_section("과속카메라"));
  // same as optech-hkg: only '카메라 감속' while it is off; when on, its note, the timing values and the camera DB
  ParamControl *cam_decel = toggle(drive, "OptechSpeedCamDecel", "카메라 감속",
         "과속카메라 앞에서 제한 속도까지 미리 줄입니다. 켜면 아래에 동작 설명과 설정이 나옵니다. "
         "카메라 정보를 받을 곳도 하나 이상 켜야 속도를 줄입니다: 아래 '내비 연동 방식'이나 '내장 카메라 DB' "
         "(현대·기아·제네시스는 HKG 탭 '순정 내비 사용'도 됩니다).");
  QLabel *cam_note = optech_note(
    "● 과속카메라 앞 '감속 시작'에 정한 시간(처음 값 22초) 전부터 설정 속도를 조금씩 내려서, '감속 끝'(6초 전)까지 '목표 속도'(제한 속도의 %)에 맞춥니다. "
    "구간단속은 구간이 끝날 때까지 제한 속도를 지킵니다.\n"
    "● 내비 연동(RusiWay·당근내비): 폰 내비 앱(RusiWay·당근내비)이 보내는 카메라 정보를 먼저 쓰고, 앱 정보가 없을 때는 내장 카메라 DB로 채웁니다.\n"
    "● 내장 카메라 DB: 내비 앱 없이 기기 GPS와 전국 카메라 위치(약 3만 1천 대)로 찾습니다. "
    "이동식·새 카메라는 모르고, 반대 차로의 카메라에도 줄일 수 있습니다.\n"
    "● 오픈파일럿이 가감속을 맡는 차량은 속도를 줄입니다. 차의 순정 크루즈를 쓰는 차량은 화면에 CAM 표시만 됩니다 "
    "(현대·기아·제네시스는 HKG 탭 '순정 SCC 자동 감속'을 켜면 버튼으로 줄입니다). GPS가 안 잡히면 동작하지 않습니다.");
  cam_note->setStyleSheet("font-size: 36px; color: #E0E0E0; background-color: #333333; border-radius: 10px; padding: 20px; margin: 10px 0px;");
  drive->addItem(cam_note);
  cam_group.append(cam_note);
  cam_group.append(value(drive, "OptechCamDecelStart", "감속 시작 (초 전)",
        "카메라에 도착하기 몇 초 전부터 설정 속도를 줄이기 시작할지 정합니다. 클수록 일찍, 부드럽게 줄입니다. "
        "시속 100km에서 22초면 약 600m 앞입니다. 처음 값 22.",
        5, 60, 1, [](int v) { return QString("%1초 전").arg(v); }));
  cam_group.append(value(drive, "OptechCamDecelEnd", "감속 끝 (초 전)",
        "카메라에 도착하기 몇 초 전까지 목표 속도에 맞출지 정합니다. 클수록 카메라보다 일찍 목표 속도가 됩니다. 처음 값 6.",
        0, 20, 1, [](int v) { return QString("%1초 전").arg(v); }));
  cam_group.append(value(drive, "OptechCamSafetyFactor", "목표 속도 (제한 속도의 %)",
        "카메라 앞과 구간단속 안에서 제한 속도의 몇 %로 달릴지 정합니다. "
        "100이면 제한 속도 그대로(단속 100km/h → 100km/h), 105면 5% 더 빠르게 (100km/h → 105km/h). 단속 기준을 넘지 않게 주의하세요.",
        90, 120, 1, [](int v) { return QString("%1%").arg(v); }));
  // OptechCamTargetBlink (2026-12-04, spst, every brand): onroad.cc drawOptechHud set speed box, 1 Hz while slowing
  cam_group.append(toggle(drive, "OptechCamTargetBlink", "감속목표 깜박임",
        "과속카메라 앞에서 속도를 줄이는 동안, 주행 화면 왼쪽 위 설정속도 상자의 아래 칸('감속목표'와 줄이는 속도)을 "
        "1초에 한 번씩 노란색으로 깜박여 알려 줍니다. 모든 차에 해당됩니다.\n"
        "꺼 두면 지금처럼 깜박이지 않고 노란 글자로만 보입니다. 처음 값: 꺼짐."));
  // '과속 단속 알림' text as it really works (like optech-hkg 651c76673): controlsd sets both lane departs for 1 s, pauses
  // 0.5 s, 1 s again (was 3 s, 2 s, 3 s until 2026-12-17, optech-hkg 9e7ad940f); the Hyundai carcontroller sends that as
  // the car's lane departure warning (value 1 or 2). 3: alert.
  // 2026-12-04: '차선 경고 1·2' are offered only for Hyundai / Kia / Genesis (and while the car is not known, as the HKG
  // tab); other cars choose between 사용 안 함 and 화면 알림 (a value saved before still shows and can be changed)
  cam_haptic_btn = choice(drive, "HapticFeedbackWhenSpeedCamera", "과속 단속 알림",
        "과속 단속 카메라 앞에서 감속을 시작할 때 알려 주는 방법입니다.\n"
        "사용 안 함(처음 값): 알리지 않고 속도만 줄입니다.\n"
        "차선 경고 1·2: 현대·기아·제네시스만 - 차의 차선 이탈 경고를 짧게 1초씩 두 번 켭니다. 계기판에 경고가 뜨고 경고음이 나며, 핸들 진동이 있는 차는 핸들도 떨립니다. "
        "1과 2는 차마다 경고 모양이 조금 다릅니다.\n"
        "화면 알림: 모든 차 - 주행 화면에 '앞에 과속 단속 카메라가 있어요' 알림을 띄웁니다.",
        CAM_HAPTIC_NAMES, [=]() {
          const QString b = currentBrand();
          return (b.isEmpty() || HKG_BRANDS.contains(b)) ? CAM_HAPTIC_NAMES : CAM_HAPTIC_NAMES_OTHER;
        });
  cam_group.append(cam_haptic_btn);
  // 내비 연동 방식 (OptechNaviLinkMode, same as optech-hkg since 2026-11-25) names the phone app: 0 사용 안 함, 1 RusiWay
  // (NDA 843 + carrot 7706), 2 당근내비 (its app connects to TCP 7714; carrot 7706). manager.py moves the old values
  // (0 / 1 APM / 2 APM + 순정 / 3 NDA) once.
  cam_group.append(choice(drive, "OptechNaviLinkMode", "내비 연동 방식",
        "폰 내비 앱에서 카메라·과속방지턱·길안내 정보를 받습니다. 쓰는 앱에 맞춰 고르세요.\n"
        "사용 안 함: 내비 앱 정보를 받지 않고 내장 카메라 DB만 씁니다.\n"
        "RusiWay(예전 이름 TmapNda): 앱의 오픈파일럿 연결이 당근 방식이든 NDA 방식이든 모두 받습니다. 주행 화면에는 어느 방식이든 RusiWay로 떠서 당근내비(CARROT)와 구별됩니다.\n"
        "당근내비: 당근내비 앱에서 제한속도·카메라·구간단속·방지턱·회전 안내·도로 이름을 받습니다 (지도 화면은 받지 않음). 이 항목을 골라야 앱이 연결됩니다.\n"
        "RusiWay·당근내비 공통: 폰과 이 기기가 같은 와이파이(핫스팟)에 붙어 있어야 합니다. 앱 정보가 없을 때는 내장 카메라 DB로 채웁니다.\n"
        "바꾼 뒤 재부팅해야 적용됩니다.",
        {"사용 안 함", "RusiWay", "당근내비"}));
  cam_group.append(toggle(drive, "OptechSpeedCam", "내장 카메라 DB",
         "내비 앱 없이 기기 GPS로 앞쪽 고정식 단속카메라(과속·신호과속·구간단속)를 찾습니다.\n"
         "전국 약 3만 1천 대(공공데이터, 2026년 10월)의 위치가 기기에 들어 있습니다. 구간단속은 구간이 끝날 때까지 제한속도를 지킵니다.\n\n"
         "● 함께 켜야 할 것: '카메라 감속' (끄면 화면에 CAM 표시만 나오고 속도는 줄이지 않습니다)\n"
         "● 안 되는 경우: 이동식 카메라, 새로 생긴 카메라 / GPS가 안 잡힐 때\n"
         "● 주의: 반대 차로의 카메라에서도 속도를 줄일 수 있습니다.\n\n"
         "시동을 다시 걸면 적용됩니다."));
  // visibility only after addItem (a widget without a parent would open as its own window and crash the C2 UI)
  for (auto w : cam_group) w->setVisible(params.getBool("OptechSpeedCamDecel"));
  for (auto w : cam_group) w->setProperty("optechShowIf", "OptechSpeedCamDecel=1");  // optech web: as here
  QObject::connect(cam_decel, &ToggleControl::toggleFlipped, [=](bool on) { for (auto w : cam_group) w->setVisible(on); });

  // 신호등 (selfdrive/controls/lib/optech_signal.py, StarPilot's stop light detector): HUD light + green light alert
  drive->addItem(optech_section("신호등"));
  ParamControl *signal_on = toggle(drive, "OptechSignalEnable", "신호등 사용",
    "켜 두면 주행 모델의 예측으로 빨간불·초록불을 판단해 주행 화면 가운데 위에 신호등을 보여 줍니다. "
    "차가 신호에 맞춰 서거나 출발하지는 않고, 화면 표시와 알림에만 씁니다.\n"
    "신호등을 직접 보는 것이 아니라서 노란불은 없고, 서지 않고 지나가는 초록불에서는 아무것도 켜지지 않습니다. "
    "끄면 신호등 표시와 초록불 알림이 모두 꺼집니다.");
  ParamControl *green_alert = toggle(drive, "OptechGreenAlert", "초록불 알림",
    "빨간불에 서 있다가 초록불로 바뀌면 소리와 함께 '초록불로 바뀌었어요'를 띄워 줍니다. 오픈파일럿이 켜져 있을 때만 알려 줍니다.\n"
    "신호등을 직접 보는 것이 아니라, 주행 모델이 멈출지 출발할지 예측한 것으로 판단합니다. "
    "앞차가 출발할 때도 울릴 수 있고, 늦거나 빠를 수 있으니 출발 전에는 꼭 신호를 직접 확인하세요.");
  green_alert->setVisible(params.getBool("OptechSignalEnable"));
  green_alert->setProperty("optechShowIf", "OptechSignalEnable=1");  // optech web: as here
  QObject::connect(signal_on, &ToggleControl::toggleFlipped, [=](bool on) { green_alert->setVisible(on); });

  // ======== 속도 ========
  speed->addItem(optech_note("이 탭의 설정은 openpilot이 가감속을 맡는 차량에서만 동작합니다. 차의 원래 크루즈를 쓰는 차량은 변화가 없습니다."));
  speed->addItem(optech_section("출발·정지 (출발이 굼뜨거나 정지가 거칠 때)"));
  toggle(speed, "dp_long_use_krkeegen_tune", "정체 구간 출발 보조",
         "막히는 길에서 앞차가 출발할 때 조금 더 빨리 가속을 시작합니다. (krkeegan 튠)");
  // optech-hkg '출발·정지' (same names and ranges): controls/lib/longcontrol.py, long_mpc.py, hyundai/carcontroller.py.
  // 재출발 가속 is read by the Hyundai carcontroller only: HKG tab since 2026-12-04 (was here)
  hkg_section("출발");
  hkg_items.append(value(hkg_tab, "JerkStartLimit", "재출발 가속",
        "멈췄다가 다시 출발할 때 얼마나 빨리 속도를 붙일지 정합니다(0.1 단위, 처음 값 1.0). 높이면 빠르게, 낮추면 부드럽게 출발합니다. "
        "출발 뒤 1.5초 동안 적용되고 2.5초까지 평소 값으로 돌아갑니다. openpilot이 가감속을 맡을 때만 동작합니다.",
        1, 50, 1, [](int v) { return QString::number(v / 10.0, 'f', 1); }));
  // OptechAutoHoldKeep (2026-12-04, as optech-hkg): selfdrive/car/hyundai/interface.py auto_hold_keep, controlsd;
  // manager.py starts it on for a device that comes from optech-hkg
  hkg_section("정차");
  hkg_items.append(toggle(hkg_tab, "OptechAutoHoldKeep", "오토홀드 때 오픈파일럿 유지",
        "오픈파일럿이 가감속을 맡는 차에서 정차 중 차의 오토홀드(AUTO HOLD)가 걸리면, 꺼 두면 지금처럼 오픈파일럿이 조향까지 모두 꺼집니다.\n"
        "켜 두면 오토홀드가 차를 잡고 있는 동안 가감속만 쉬고 조향은 켜진 채로 있습니다 (optech-hkg와 같음). "
        "악셀을 밟아 오토홀드가 풀린 뒤 SET이나 RES로 가감속을 다시 켜세요. "
        "오토홀드 중에 SET이나 RES를 눌러 두면 오토홀드가 풀리는 대로 가감속이 이어집니다.\n"
        "차의 순정 크루즈(SCC)로 달리는 차와 comma 페달 차는 해당 없습니다. "
        "처음 값: 꺼짐 (optech-hkg에서 넘어온 기기는 켜짐). 시동을 다시 걸면 적용됩니다."));
  // OptechStockSccSpeed (2026-12-04, as optech-hkg): selfdrive/car/hyundai/carcontroller.py stock_scc_auto_speed,
  // controlsd optech_stock_scc_target; manager.py starts it on for a device that comes from optech-hkg
  hkg_section("순정 SCC");
  hkg_items.append(toggle(hkg_tab, "OptechStockSccSpeed", "순정 SCC 자동 감속 (카메라·커브)",
        "차의 순정 크루즈(SCC)로 달릴 때도 '주행' 탭의 '카메라 감속'과 '조향' 탭의 '커브 자동 감속'을 씁니다. "
        "오픈파일럿이 SET-·RES+ 버튼을 대신 눌러 설정 속도를 내렸다가, 카메라나 커브를 지나면 원래 설정 속도로 다시 올립니다 "
        "(optech-hkg와 같음).\n"
        "줄이는 중에 운전자가 +나 -를 누르면 그 속도를 그대로 두고, 그 카메라·커브를 지날 때까지 더 건드리지 않습니다. "
        "브레이크나 CANCEL로 크루즈가 꺼지면 거기서 그만합니다. 30km/h 밑으로는 내리지 않습니다.\n"
        "'카메라 감속'이나 '커브 자동 감속'이 꺼져 있으면 그 부분은 동작하지 않습니다. 오픈파일럿이 가감속을 맡는 차는 "
        "해당 없습니다 (원래 줄입니다).\n"
        "처음 값: 꺼짐 (optech-hkg에서 넘어온 기기는 켜짐). 시동을 다시 걸면 적용됩니다."));
  // OptechHudBlink (2026-12-04, optech-hkg's name, texts and first three choices; 사용 안 함 = 3 is spst's own):
  // selfdrive/car/hyundai/carcontroller.py optech_hda, hyundaican.optech_hda_values, controlsd optech_hda_level;
  // manager.py starts it at 사용 안 함 (3), a device from optech-hkg at hkg's value (or hkg's 0)
  hkg_section("과속카메라");
  hkg_items.append(choice(hkg_tab, "OptechHudBlink", "카메라 구간 HUD 깜박임",
        "'주행' 탭의 '카메라 감속'으로 오픈파일럿이 속도를 조절하는 동안 차 HUD·계기판에 고속도로 주행 보조(HDA)의 'AUTO' 표시를 켜 두고, "
        "과속카메라 앞에서 속도를 줄이는 동안 깜박여 알려 줍니다 (optech-hkg와 같음).\n"
        "AUTO와 차선 그림: 'AUTO' 글자와 두 줄 차선 그림이 함께 깜박입니다.\n"
        "AUTO만: 'AUTO' 글자만 깜박이고 차선 그림은 켜진 채로 있습니다.\n"
        "깜박이지 않음: 깜박이지 않고 켜진 채로 있습니다 (화면의 카메라 표시와 속도 줄이기는 그대로).\n"
        "사용 안 함: 지금처럼 HDA 표시를 켜지 않습니다.\n"
        "'카메라 감속'이 켜져 있고 오픈파일럿이 가감속을 맡고 있을 때만 켜집니다. 차의 순정 크루즈(SCC)로 달리는 차는 "
        "위 '순정 SCC 자동 감속'도 켜져 있어야 합니다. 차 HUD·계기판에 HDA 표시가 나오는 차만 해당되고 (CAN FD 차는 해당 없음), "
        "멈춰 있을 때는 깜박이지 않습니다.\n"
        "처음 값: 사용 안 함 (optech-hkg에서 넘어온 기기는 hkg에서 쓰던 값). 주행 중에도 몇 초 안에 적용됩니다.",
        {"AUTO와 차선 그림", "AUTO만", "깜박이지 않음", "사용 안 함"}));
  // OptechStockNavi '순정 내비 사용' (optech-hkg 2026-11-28 naviCluster, spst 2026-12-13): hyundai interface STOCK_NAVI ->
  // carstate optechNaviLimit (Navi_HU) -> speedcamd StockNaviCam, the last camera source. Off by default; read at start
  {
    ParamControl *stock_navi = toggle(hkg_tab, "OptechStockNavi", "순정 내비 사용",
        "차에 순정 내비가 있으면, 순정 내비가 알려 주는 단속카메라 제한속도로도 속도를 줄입니다 (optech-hkg와 같음).\n\n"
        "● 폰 내비 앱(RusiWay·당근내비), 내장 카메라 DB와 같이 켜 두고 쓸 수 있습니다. 같이 쓰면 폰 내비 앱 정보를 먼저 받고, "
        "앱이 카메라 정보를 보내지 않을 때는 내장 카메라 DB, 그것도 없을 때 순정 내비 정보를 씁니다.\n"
        "● 순정 내비는 카메라의 제한속도만 알려 주고 거리는 알려 주지 않아서, '속도 × 6m 앞'으로 짐작합니다. "
        "구간단속·과속방지턱 정보는 없습니다. 악셀을 밟으면 그 카메라는 건너뜁니다.\n"
        "● '주행' 탭의 '카메라 감속'이 켜져 있어야 속도를 줄입니다. 차의 순정 크루즈(SCC)로 달리는 차는 위 '순정 SCC 자동 감속'도 켜야 합니다.\n"
        "● 순정 내비가 없는 차와 CAN FD 차는 켜도 아무 변화가 없습니다.\n\n"
        "처음 값: 꺼짐. 바꾼 뒤 재부팅해야 적용됩니다.");
    stock_navi->setProperty("optechReboot", true);
    hkg_items.append(stock_navi);
  }
  value(speed, "StartAccelApply", "출발 가속",
        "정차 후 출발할 때 처음 가속을 몇 % 줄지 정합니다(100% = 2.0m/s²). 출발이 굼뜨면 올려 보세요. 0:차 기본값",
        0, 100, 10, [](int v) { return v == 0 ? QString("차 기본값") : QString("%1%").arg(v); });
  value(speed, "StopAccelApply", "정지 유지 힘",
        "멈춰 있을 때 브레이크를 얼마나 세게 잡을지 정합니다(100% = -2.0m/s²). 정차 중 차가 밀리면 올려 보세요. 0:차 기본값",
        0, 100, 10, [](int v) { return v == 0 ? QString("차 기본값") : QString("%1%").arg(v); });
  value(speed, "StopDistance", "앞차 뒤 정지 거리",
        "앞차 뒤에 멈출 때의 거리(cm)입니다. 600이면 약 6m 뒤에 멈춥니다(openpilot 기본). 주행 중에도 몇 초 안에 적용됩니다.",
        200, 1000, 50, [](int v) { return QString("%1 cm").arg(v); });
  // optech-hkg 2026-12-07 'E2E 정지선 앞 여유' (K5 JF tester), spst 2026-12-21: longitudinal_planner.py + optech_e2e_stop.py
  value(speed, "OptechE2EStopPull", "E2E 정지선 앞 여유",
        "E2E(실험 모드, 또는 E2E 모드가 E2E로 바꿨을 때)로 앞차 없이 빨간불·정지선에 설 때, 주행 모델이 정한 정지 위치보다 "
        "이만큼(cm) 앞에서 서게 합니다 (optech-hkg와 같음). 정지선을 넘어서 서면 100~200부터 조금씩 올려 보세요. "
        "조금 일찍 감속해서 넘어 밀려가던 만큼도 줄어들어, 설정 값보다 더 앞에서 설 수 있습니다.\n"
        "이미 가까이 와서 급하게 서야 하면 덜 당깁니다. 선 뒤에 앞으로 기어가지 않고, 초록불에는 그대로 출발합니다. "
        "앞차가 있을 때, 레이더로 앞차를 따라갈 때, 옛 주행 모델(0.8.13.1)을 쓸 때는 바뀌는 것이 없습니다.\n"
        "0: 사용 안 함 (처음 값). 주행 중에도 몇 초 안에 적용됩니다.",
        0, 500, 50, [](int v) { return v == 0 ? QString("사용 안 함") : QString("%1 cm").arg(v); });
  speed->addItem(optech_section("속도별 가속 세기 (가속이 너무 세거나 약할 때)"));
  // the drive screen's 가속 성향 / 차간거리 buttons change these too (re-read on showEvent)
  choice(speed, "dp_long_accel_profile", "가속 성향",
         "openpilot이 가감속하는 차에서 가속 세기를 고릅니다. 주행 화면의 가속 성향 버튼(OP·ECO·NOR·SPT)과 같은 설정입니다.\n"
         "OP: 기본 값 (그대로)\n"
         "ECO: 부드럽게 - 가속을 0.8배로 줄입니다.\n"
         "NOR: 조금 힘차게 - 앞길이 트였을 때만 가속을 조금 더합니다 (comma 1.0 '표준').\n"
         "SPT: 힘차게 - 앞길이 트였을 때만 가속을 더 많이 더합니다 (comma 1.0 '공격적').\n"
         "커브, 앞에서 속도를 줄일 때, 페달을 밟을 때는 더하지 않습니다. 감속(브레이크)은 바꾸지 않습니다.\n"
         "'옛 주행 모델 사용'을 켜면 예전 방식 그대로입니다.",
         {"OP (기본)", "ECO (부드럽게)", "NOR (조금 힘차게)", "SPT (힘차게)"});
  speed->addItem(optech_section("차간거리"));
  choice(speed, "LongitudinalPersonality", "차간거리",
         "앞차와의 거리를 고릅니다. 보통을 추천합니다. 주행 화면 오른쪽 아래 '차간거리' 버튼과 같은 설정이라, "
         "한쪽을 바꾸면 다른 쪽도 같이 바뀝니다.\n"
         "가깝게: 앞차를 더 가까이 따라가고, 가속·감속이 빠릅니다.\n"
         "멀리: 앞차와 거리를 더 두고 부드럽게 움직입니다.",
         {"가깝게", "보통", "멀리"});
  // 2026-12-22 (tester 엘살, Bolt EV pedal: 15-20 m more to the lead), optech_follow.py
  value(speed, "OptechFollowExtra", "앞차와의 거리 더하기",
        "위 '차간거리'에 이만큼(초)을 더해, 앞차와 더 멀리 떨어져 따라갑니다. 속도가 빠를수록 거리가 더 늘어납니다. "
        "0.5초면 80km/h에서 약 11m, 0.8초면 약 18m, 1초면 약 22m 더 벌어집니다.\n"
        "멈춰 있을 때의 거리는 '앞차 뒤 정지 거리'로 정합니다. 거리를 많이 벌리면 다른 차가 더 자주 끼어들 수 있습니다. "
        "openpilot이 가감속하는 차에서만 쓰이고, 차의 순정 크루즈로 달리는 차는 바뀌는 것이 없습니다.\n"
        "0: 사용 안 함 (처음 값). 주행 중에도 몇 초 안에 천천히 적용됩니다.",
        0, 150, 10, [](int v) { return v == 0 ? QString("사용 안 함") : QString("+%1초").arg(v / 100., 0, 'f', 1); });
  toggle(speed, "dp_long_use_df_tune", "다이내믹 차간거리",
         "위 '차간거리' 설정에 맞춰 앞차와의 거리를 상황에 따라 자동으로 조절합니다.");

  // ======== 조향 ========
  steer->addItem(optech_section("조향"));
  // OptechLatMethod '조향 방식' (selfdrive/car/interfaces.py set_optech_lat_method, applied at the next start):
  // 0 the car's own (torque for most), 1 PID, 2 INDI, 3 LQR with OPKR's start values; only the chosen method's values show
  {
    const QStringList lm_names = {"기본 (차종 기본값)", "PID", "INDI", "LQR"};
    const QString lm_desc =
      "핸들을 얼마나 돌릴지 계산하는 방식을 고릅니다. 바꾼 뒤 기기를 다시 켜야 적용됩니다.\n"
      "\n"
      "[기본] 차종에 맞춘 원래 방식입니다(대부분 토크). 토크는 주행하며 차에 맞게 스스로 학습합니다. 잘 모르면 그대로 두세요.\n"
      "[PID] 오래된 기본 방식입니다. 핸들 각도 차이만큼 바로 돌립니다.\n"
      "[INDI] 핸들 움직임을 예측해서 돌립니다. 반응이 빠른 편입니다.\n"
      "[LQR] 핸들 각도와 움직임을 함께 보고 부드럽게 돌립니다.\n"
      "\n"
      "PID / INDI / LQR은 OPKR의 현대·기아 기본값으로 시작합니다. 차마다 맞는 값이 달라서 "
      "핸들이 흔들리거나 덜 꺾이면 아래 값을 조금씩 바꾸거나 기본으로 돌아가세요.";
    auto lm_mode = [=]() { return std::clamp(QString::fromStdString(params.get("OptechLatMethod")).toInt(), 0, 3); };
    ButtonControl *lm_btn = new ButtonControl("", "선택", lm_desc);
    optech_web_choice(lm_btn, "OptechLatMethod", lm_names, optech_index_values(lm_names.size()), true, "latMethod");
    steer->addItem(lm_btn);
    QList<QPair<int, QWidget *>> *lm_vals = new QList<QPair<int, QWidget *>>{
      {1, value(steer, "OptechPidKp", "PID 비례 (Kp, 0.01 단위)", "핸들 각도 차이에 바로 반응하는 세기입니다. 높이면 빨리 꺾고, 너무 높으면 흔들립니다. 처음 값 25.", 5, 100, 1, [](int v) { return QString::number(v); })},
      {1, value(steer, "OptechPidKi", "PID 적분 (Ki, 0.001 단위)", "오래 남은 차이를 조금씩 메우는 세기입니다. 커브에서 계속 덜 꺾이면 조금 올립니다. 처음 값 40.", 0, 200, 1, [](int v) { return QString::number(v); })},
      {1, value(steer, "OptechPidKf", "PID 앞먹임 (Kf, 0.00001 단위)", "필요한 핸들 각도를 미리 넣어 주는 세기입니다. 처음 값 7.", 0, 50, 1, [](int v) { return QString::number(v); })},
      {2, value(steer, "OptechIndiInner", "INDI 안쪽 게인 (0.1 단위)", "커브에 들어갈 때 꺾는 반응입니다. 처음 값 35.", 10, 100, 1, [](int v) { return QString::number(v); })},
      {2, value(steer, "OptechIndiOuter", "INDI 바깥 게인 (0.1 단위)", "차로 가운데를 지키는 세기입니다. 처음 값 20.", 10, 100, 1, [](int v) { return QString::number(v); })},
      {2, value(steer, "OptechIndiTime", "INDI 시간 상수 (0.1 단위)", "높이면 부드럽고 느리게, 낮추면 빠르게 움직입니다. 처음 값 14.", 5, 50, 1, [](int v) { return QString::number(v); })},
      {2, value(steer, "OptechIndiAct", "INDI 조향 효율 (0.1 단위)", "낮추면 더 많이 꺾습니다. 너무 많이 꺾이면 올립니다. 처음 값 20.", 5, 50, 1, [](int v) { return QString::number(v); })},
      {3, value(steer, "OptechLqrScale", "LQR 크기 (Scale)", "높이면 덜 꺾습니다. 처음 값 1500.", 500, 3000, 50, [](int v) { return QString::number(v); })},
      {3, value(steer, "OptechLqrKi", "LQR 적분 (Ki, 0.001 단위)", "오래 남은 차이를 메우는 세기입니다. 처음 값 16.", 0, 100, 1, [](int v) { return QString::number(v); })},
      {3, value(steer, "OptechLqrDcGain", "LQR DC 게인 (0.00001 단위)", "핸들 각도와 조향 힘의 비율입니다. 처음 값 265.", 100, 500, 5, [](int v) { return QString::number(v); })},
    };
    auto lm_refresh = [=]() {
      const int m = lm_mode();
      lm_btn->setTitle("조향 방식: " + lm_names[m]);
      for (auto &v : *lm_vals) v.second->setVisible(v.first == m);
    };
    QObject::connect(lm_btn, &ButtonControl::clicked, [=]() {
      ConfirmationDialog info("<b>조향 방식</b><br><br>" + lm_desc.toHtmlEscaped().replace("\n", "<br>"), "선택하기", "취소", true, this);
      if (!info.exec()) return;
      const QString cur = lm_names[lm_mode()];
      const QString sel = MultiOptionDialog::getSelection("조향 방식", lm_names, cur, this);
      if (sel.isEmpty() || sel == cur) return;
      params.put("OptechLatMethod", std::to_string(lm_names.indexOf(sel)));
      params.put("dp_lat_controller", "0");  // the dragonpilot switch this replaces
      lm_refresh();
      ConfirmationDialog::alert("기기를 다시 켜야 적용됩니다.", this);
    });
    lm_refresh();
    // optech web: each method's values only while that method is chosen (as lm_refresh does here)
    for (auto &v : *lm_vals) v.second->setProperty("optechShowIf", "OptechLatMethod=" + QString::number(v.first));
  }
  value(steer, "PathOffset", "경로 좌우 보정 (쏠릴 때)",
        "차가 차로 안에서 한쪽으로 치우쳐 달리면 보정합니다. -값:왼쪽으로, +값:오른쪽으로 옮깁니다(cm). 주행 중에도 몇 초 안에 적용됩니다.",
        -50, 50, 1, [](int v) { return v == 0 ? QString("0") : QString("%1%2 cm").arg(v > 0 ? "+" : "").arg(v); });
  toggle(steer, "NNFF", "NNFF 조향 보정",
         "차종별로 미리 학습된 작은 신경망으로 커브에서 필요한 핸들 힘을 더 정확히 계산합니다(twilsonco NNFF, 당근 c3-wip에서 이식). "
         "현대·기아·제네시스 일부 차종에만 모델이 있고, 모델이 없는 차(K7, 그랜저 IG 등)는 켜도 기존 방식 그대로입니다. "
         "조향 방식이 토크인 차량에서만 동작합니다. 재부팅해야 적용됩니다.");
  toggle(steer, "NNFFLite", "NNFF 라이트",
         "NNFF 모델이 없는 차(K7, 그랜저 등)용입니다. 주행 모델이 예상한 앞쪽 커브 변화를 미리 보고, 커브에 들어가거나 나올 때 핸들 마찰 보정을 "
         "미리 넣어 늦게 꺾이거나 늦게 풀리는 느낌을 줄입니다. 보정 크기는 기존 마찰 값 안으로 제한됩니다. "
         "모델이 있는 차에서 NNFF를 켜면 NNFF가 우선합니다. 조향 방식이 토크인 차량에서만 동작합니다. 재부팅해야 적용됩니다.");
  // optech 2026-12-11: 끄기가 아니면 20 mph(32 km/h)부터 (desire_helper.lane_change_speed_mph; optech-hkg 는 30 km/h 부터)
  OptechValueControl *lc_speed = value(steer, "dp_lat_lane_change_assist_speed", "차선변경 최소 속도",
        "방향지시등을 켜면 이 속도 이상에서 차선 변경을 도와줍니다 (어떻게 시작할지는 아래 '차선변경 방식'). "
        "이 속도보다 느리면 방향지시등을 켜도 차선 변경을 하지 않습니다. 교차로에서 도는 것을 차선 변경으로 잘못 알고 "
        "핸들을 같이 돌리지 않게 합니다. 가장 낮은 값은 32 km/h입니다. 끄기: 차선 변경 보조를 쓰지 않습니다.",
        0, 80, 5, [](int v) { return v == 0 ? QString("끄기") : QString("%1 km/h").arg((int)std::round(v * 1.609)); });
  lc_speed->skip_below = 20;                       // 끄기 다음은 바로 20 mph (32 km/h)
  lc_speed->setProperty("optechSkipBelow", 20);    // optech web: the same jump
  // optech 2026-12-17 (optech-hkg b14e58313, carrot-wip keys): '차선변경 방식' LaneChangeNeedTorque -1 끄기 / 0 즉시 /
  // 1 넛지 and '차선변경 지연 시간' LaneChangeDelay x0.1 s (desire_helper.py). spst keeps 넛지 as the first value (as
  // before); optech-hkg starts with 즉시 because that was its old behaviour
  auto lane_choice = [=](const QString &key, const QString &title, const QString &desc, const QStringList &names,
                         const QList<int> &vals, int def) {
    ButtonControl *btn = new ButtonControl("", "선택", desc);
    auto index = [=]() {
      const std::string v = params.get(key.toStdString());
      const int i = v.empty() ? -1 : vals.indexOf(std::atoi(v.c_str()));
      return i < 0 ? std::max(0, vals.indexOf(def)) : i;
    };
    btn->setTitle(title + ": " + names[index()]);
    QObject::connect(btn, &ButtonControl::clicked, [=]() {
      const QString sel = MultiOptionDialog::getSelection(title, names, names[index()], this);
      if (sel.isEmpty()) return;
      params.put(key.toStdString(), std::to_string(vals[names.indexOf(sel)]));
      btn->setTitle(title + ": " + names[index()]);
    });
    optech_web_choice(btn, key, names, optech_int_values(vals));
    steer->addItem(btn);
  };
  lane_choice("LaneChangeNeedTorque", "차선변경 방식",
    "'차선변경 최소 속도'보다 빠를 때 방향지시등을 켜면 차선을 어떻게 바꿀지 고릅니다. 당근과 같은 설정입니다.\n"
    "넛지(처음 값, 예전 그대로): 방향지시등을 켜고, 가고 싶은 쪽으로 핸들을 살짝 밀어야 시작합니다. 기다리는 동안 화면에 안내가 나옵니다.\n"
    "즉시: 방향지시등만 켜면 바로 차선을 바꿉니다. 방향지시등을 켠 채로 한 번 바꾼 뒤 이어서 또 바꾸려면 핸들을 살짝 밀어야 합니다.\n"
    "끄기: 방향지시등을 켜도 차선을 바꾸지 않고 지금 차선을 계속 따라갑니다.\n"
    "옆 차로 뒤에 차가 있으면(후측방 감지가 있는 차) 어느 방식이든 바꾸지 않고 기다립니다.",
    {"넛지 (핸들 밀기)", "즉시", "끄기"}, {1, 0, -1}, 1);
  lane_choice("LaneChangeDelay", "차선변경 지연 시간",
    "방향지시등을 켜고 이 시간이 지난 뒤에 차선 변경을 시작합니다. "
    "넛지라면 이 시간이 지난 뒤에 핸들을 밀어야 시작합니다. 당근과 같은 설정입니다. 처음 값: 없음",
    {"없음", "0.5초", "1초", "1.5초", "2초", "3초", "5초"}, {0, 5, 10, 15, 20, 30, 50}, 0);
  // optech 2026-12-11 (optech-hkg 12-10 cd472cf06): selfdrive/controls/lib/blinker_steer_pause.py, 기본 꺼짐
  toggle(steer, "OptechBlinkerSteerPause", "깜빡이 켜면 조향 잠시 멈춤",
         "켜 두면 '차선변경 최소 속도'보다 느릴 때 방향지시등을 켜는 동안 오픈파일럿 조향을 잠시 멈춥니다. "
         "교차로에서 직접 돌 때 핸들을 같이 돌리거나 반대로 버티지 않습니다. 가속·감속은 그대로 합니다.\n"
         "· 방향지시등이 꺼지거나, 켠 채로 그 속도보다 3 km/h 넘게 빨라지면 0.5초 뒤 다시 조향합니다\n"
         "· 멈춘 동안 화면 오른쪽 위 핸들 그림이 회색이 됩니다\n"
         "· '차선변경 최소 속도'가 끄기이면 32 km/h를 기준으로 씁니다\n"
         "커브길에서 방향지시등을 켜고 들어갈 때도 조향이 멈추니 주의하세요.");
  ParamControl *lane_priority = toggle(steer, "dp_lat_lane_priority_mode", "차선 우선 모드",
         "차선이 잘 보이면 차선을 따라 조향하고, 차선이 흐리면 자동으로 차선 없는 모드로 바뀝니다.");
  QObject::connect(lane_priority, &ToggleControl::toggleFlipped, [=]() { updateToggles(); });
  lane_priority_speed = value(steer, "dp_lat_lane_priority_mode_speed_based", "차선 우선: 이 속도 이상에서만",
        "모든 속도: 차선이 보이면 항상 차선을 따릅니다. 숫자: 그 속도보다 빠를 때만 차선을 따릅니다.",
        0, 120, 5, [](int v) { return v == 0 ? QString("모든 속도") : QString("%1 km/h").arg(v); });
  lane_priority_speed->setProperty("optechShowIf", "dp_lat_lane_priority_mode=1");  // optech web: as updateToggles
  // optech 2026-12-05: StarPilot lane centering (selfdrive/controls/lib/lane_center, plannerd reads both every few s)
  ParamControl *lane_center = toggle(steer, "OptechLaneCentering", "차선 가운데 맞추기",
         "차선 없는 모드로 달릴 때 차가 차로 안에서 한쪽으로 치우치면, 차선을 보고 아주 조금씩 가운데로 옮깁니다(StarPilot 기능). "
         "양쪽 차선이 또렷하면 두 차선의 가운데로, 한쪽 차선만 보이면 그 차선과 일정한 거리를 두고 달립니다. "
         "시속 18km 이상에서만 움직이고, 방향지시등을 켜거나 차선을 바꾸거나 운전자가 핸들을 돌리는 동안에는 쉽니다. "
         "'차선 우선 모드'가 차선을 따라가는 동안에도 쉽니다. '경로 좌우 보정'은 30cm까지 함께 지킵니다. "
         "주행 중에도 몇 초 안에 적용됩니다.");
  QObject::connect(lane_center, &ToggleControl::toggleFlipped, [=]() { updateToggles(); });
  lane_center_strength = value(steer, "OptechLaneCenteringStrength", "차선 가운데 맞추기 세기",
        "가운데로 옮기는 힘입니다. 1.5가 StarPilot 기본값입니다. 차가 좌우로 자주 움직이면 낮추고, 잘 안 옮겨지면 올리세요. "
        "주행 중에도 몇 초 안에 적용됩니다.",
        5, 30, 1, [](int v) { return QString::number(v / 10.0, 'f', 1) + (v == 15 ? " (기본)" : ""); });
  lane_center_strength->setProperty("optechShowIf", "OptechLaneCentering=1");  // optech web: as updateToggles
  steer->addItem(optech_section("커브"));
  toggle(steer, "dp_mapd_vision_turn_control", "커브 자동 감속",
         "카메라로 앞 도로의 굽은 정도를 보고 커브에 맞는 속도로 미리 줄입니다. 오픈파일럿이 가감속을 맡는 차량만 해당됩니다 "
         "(현대·기아·제네시스 순정 SCC 차는 HKG 탭 '순정 SCC 자동 감속'을 켜면 버튼으로 줄입니다).");
  steer->addItem(optech_section("조향 세부 (커브에서 덜 꺾이거나 너무 꺾일 때)"));
  value(steer, "SteerRatioApply", "조향비 고정",
        "핸들을 돌린 만큼 바퀴가 꺾이는 비율(조향비)을 고정합니다(0.1 단위, 150=15.0). 0:자동 학습값 사용. 주행 중에도 몇 초 안에 적용됩니다.",
        0, 300, 2, [](int v) { return v == 0 ? QString("자동") : QString::number(v / 10.0, 'f', 1); });
  value(steer, "LiveSteerRatioApply", "실시간 조향비 적용",
        "자동으로 학습한 조향비를 몇 %로 쓸지 정합니다. 커브에서 너무 많이 꺾이면(오버스티어) 낮추세요. '조향비 고정'을 쓰면 적용되지 않습니다.",
        50, 110, 1, [](int v) { return QString("%1%").arg(v); });
  value(steer, "SteerActuatorDelay", "조향 반응 지연 보정",
        "조향 명령을 보낸 뒤 실제로 핸들이 움직이기까지 걸리는 시간 보정입니다(0.01초 단위). 커브에서 늦게 꺾이면 조금 올려 보세요. "
        "0:차종 기본값. 시동을 다시 걸면 적용됩니다.",
        0, 100, 1, [](int v) { return v == 0 ? QString("차종 기본") : QString::number(v / 100.0, 'f', 2) + "초"; });
  ParamControl *torque_custom = toggle(steer, "LateralTorqueCustom", "토크 사용자 설정",
        "토크 조향 값을 직접 정할지 고릅니다. 끄면(처음 값) 차량 기본값을 쓰고 주행하며 자동으로 학습합니다. "
        "켜면 자동 학습을 끄고 아래 '토크 가속 계수'와 '토크 마찰 계수'를 씁니다(주행 중 바꿔도 몇 초 안에 적용). "
        "조향 방식이 토크인 차량에서만 동작합니다.");
  torque_values.append(value(steer, "LateralTorqueAccelFactor", "토크 가속 계수",
        "토크 조향에서 원하는 회전량을 내는 데 필요한 힘 계수입니다(0.001 단위). 커브에서 덜 꺾이면 낮추고, 너무 꺾이면 높이세요. "
        "'토크 사용자 설정'이 켜져 있을 때만 적용됩니다.",
        1000, 4000, 10, [](int v) { return QString::number(v / 1000.0, 'f', 2); }));
  torque_values.append(value(steer, "LateralTorqueFriction", "토크 마찰 계수",
        "핸들 마찰을 보정하는 값입니다(0.001 단위). 직진에서 핸들이 늦게 반응하면 조금 올려 보세요. "
        "'토크 사용자 설정'이 켜져 있을 때만 적용됩니다.",
        0, 1000, 10, [](int v) { return QString::number(v / 1000.0, 'f', 2); }));
  QObject::connect(torque_custom, &ToggleControl::toggleFlipped, [=]() { updateToggles(); });
  for (auto w : torque_values) w->setProperty("optechShowIf", "LateralTorqueCustom>0");  // optech web: as updateToggles

  // ======== 화면 ========
  // OptechSettingsTimeout '화면 유지 시간' (ui.cc Device::resetInteractiveTimeout)
  {
    ButtonControl *keep_btn = new ButtonControl("", "선택",
      "설정을 천천히 보고 만질 수 있게 시간 여유를 둡니다. "
      "설정한 시간이 지나면 자동으로 메인 화면으로 돌아갑니다. 차량에 연결되어 있으면 주행 화면으로 돌아갑니다. "
      "화면을 만지면 시간을 처음부터 다시 셉니다. 항상: 돌아가지 않습니다. "
      "차량에 연결하지 않고 켜 두었을 때는 메인 화면으로 돌아가면서 화면도 꺼지고, 화면을 누르면 다시 켜집니다. "
      "설정 화면을 보다가 주행이 시작되면 시간과 상관없이 바로 주행 화면으로 바뀝니다.");
    const QStringList keep_names = {"1분", "3분", "5분", "10분", "항상"};
    const QList<int> keep_secs = {60, 180, 300, 600, -1};
    auto keep_name = [=]() {
      const std::string v = params.get("OptechSettingsTimeout");
      const int i = keep_secs.indexOf(v.empty() ? 180 : std::atoi(v.c_str()));
      return "화면 유지 시간: " + keep_names[i < 0 ? 1 : i];
    };
    keep_btn->setTitle(keep_name());
    QObject::connect(keep_btn, &ButtonControl::clicked, [=]() {
      const QString sel = MultiOptionDialog::getSelection("화면 유지 시간", keep_names, keep_name().section(": ", 1), this);
      if (sel.isEmpty()) return;
      params.put("OptechSettingsTimeout", std::to_string(keep_secs[keep_names.indexOf(sel)]));
      keep_btn->setTitle(keep_name());
    });
    optech_web_choice(keep_btn, "OptechSettingsTimeout", keep_names, optech_int_values(keep_secs));
    disp->addItem(keep_btn);
  }
  // OptechDriveDim '주행 중 밝기' (ui.cc Device::updateBrightness)
  {
    ButtonControl *dim_btn = new ButtonControl("", "선택",
      "[주행 중 화면 어둡게] 주행 중에만 동작합니다. 화면을 30초 동안 만지지 않으면 화면을 고른 밝기로 어둡게 합니다. "
      "화면은 꺼지지 않습니다. 밤에 화면이 눈부실 때 쓰세요. "
      "화면을 만지거나 경고가 뜨면 바로 원래 밝기로 돌아옵니다. 끔(처음 값): 밝기를 낮추지 않습니다.");
    const QStringList dim_names = {"끔", "10%", "20%", "30%", "40%", "50%", "70%"};
    const QList<int> dim_pcts = {0, 10, 20, 30, 40, 50, 70};
    auto dim_name = [=]() {
      const int i = dim_pcts.indexOf(std::atoi(params.get("OptechDriveDim").c_str()));
      return "주행 중 밝기: " + dim_names[i < 0 ? 0 : i];
    };
    dim_btn->setTitle(dim_name());
    QObject::connect(dim_btn, &ButtonControl::clicked, [=]() {
      const QString sel = MultiOptionDialog::getSelection("주행 중 밝기", dim_names, dim_name().section(": ", 1), this);
      if (sel.isEmpty()) return;
      params.put("OptechDriveDim", std::to_string(dim_pcts[dim_names.indexOf(sel)]));
      dim_btn->setTitle(dim_name());
    });
    optech_web_choice(dim_btn, "OptechDriveDim", dim_names, optech_int_values(dim_pcts));
    disp->addItem(dim_btn);
  }
  toggle(disp, "OptechShowRecordBtn", "녹화 버튼",
    "켜 두면(초록색) 주행 화면 왼쪽 아래(운전자 아이콘 오른쪽)에 동그란 'REC' 녹화 버튼이 보입니다. 누르면 기기 화면을 동영상으로 녹화하고 "
    "(녹화 중에는 버튼이 빨갛게 깜빡입니다), 다시 누르면 멈춥니다. 영상은 3분마다 나뉘어 기기 저장공간(videos 폴더)에 남습니다. "
    "주행 영상을 남기고 싶을 때만 켜세요. 끄면 버튼이 사라지고 하던 녹화도 멈춥니다.");
  // OptechShowGpsSpeed 'GPS 속도' (onroad.cc drawOptechHud, optech-hkg 2026-11-27: the box under the set speed)
  toggle(disp, "OptechShowGpsSpeed", "GPS 속도",
    "켜 두면(초록색) 주행 화면 설정 속도 칸 아래 작은 칸에 GPS로 잰 속도(km/h)를 초록 숫자로 보여 줍니다. 계기판 속도는 실제보다 몇 % 높게 "
    "나오므로, 실제로 몇 km/h로 달리는지 볼 때 씁니다. GPS가 안 잡히면 숫자 대신 초록 가로 막대가 나옵니다. 끄면 칸이 사라집니다. 처음 값: 꺼짐");
  // OptechShowGapBox '차간 거리 표시' (onroad.cc drawOptechHud, optech-hkg 2026-12-02, K7 HEV tester): off = gear only
  toggle(disp, "OptechShowGapBox", "차간 거리 표시",
    "켜 두면(초록색) 주행 화면 오른쪽 아래 기어 칸 위에 '차간 거리' 단계(막대 3칸)를 보여 줍니다. 오픈파일럿이 속도를 조절할 때 "
    "고른 '차간거리'만큼 막대가 초록색으로 켜집니다. 차의 계기판이나 HUD에 차간 거리가 이미 나오면 꺼도 됩니다. "
    "끄면 기어만 보입니다. 처음 값: 꺼짐");
  // OptechLeadSource '앞차 인식 표시' (onroad.cc drawOptechHud, read while driving; optech-hkg 2026-12-04 17e082041,
  // Niro EV tester: OPKR showed V / R). Every brand (radard's lead), so here and not on the HKG tab
  toggle(disp, "OptechLeadSource", "앞차 인식 표시",
    "켜 두면(초록색) 주행 화면의 앞차 표시(주황 삼각형) 위에('레이더 물체 표시'가 켜져 있거나 아주 먼 앞차는 오른쪽 옆에) 그 앞차를 무엇으로 찾았는지 크게 보여 줍니다.\n"
    "레이더(초록): 레이더가 앞차를 잡고 있습니다. 차의 순정 크루즈를 쓰는 차는 차의 레이더가 앞차를 잡았다는 뜻입니다.\n"
    "카메라(회색): 카메라(주행 모델)로만 보고 있고, 레이더는 아직 잡지 못했습니다.\n"
    "레이더가 없는 차는 늘 카메라로 나옵니다. 처음 값: 꺼짐");
  // only the Hyundai carstate sends the pressures: shown only for Hyundai / Kia / Genesis (2026-12-04), kept on this tab
  hkg_items.append(toggle(disp, "ShowTpms", "타이어 공기압",
         "주행 화면 오른쪽 칸(차간 거리 위)에 네 바퀴의 타이어 공기압(psi)을 보여 줍니다. 위 줄이 앞바퀴(왼쪽·오른쪽), 아래 줄이 뒷바퀴입니다. "
         "현대·기아·제네시스처럼 공기압을 보내는 차에서만 나옵니다."));
  toggle(disp, "ShowGpsInfo", "GPS 상태",
         "주행 화면 왼쪽 위(연결 표시 아래)에 'GPS'와 신호 세기(막대 4칸)를 보여 줍니다. 초록: 잡힘, 빨강: 안 잡힘(막대도 모두 꺼짐). "
         "폰을 기기로 쓰면 그 왼쪽에 같은 크기의 배터리 칸이 함께 나옵니다. GPS는 시동이 켜져 있을 때만 동작합니다.");
  // OpkrBattLess '배터리리스 사용' (optech-hkg 2026-11-28, OPKR's same param: a value left from OPKR carries over):
  // only hides the battery boxes (onroad.cc, sidebar.cc)
  toggle(disp, "OpkrBattLess", "배터리리스 사용",
         "배터리를 뺀 기기(배터리리스)를 쓸 때 켜 주세요 (OPKR의 '배터리리스 장치 설정'과 같습니다). 배터리를 빼도 기기가 배터리가 "
         "있다고 알려 주는 경우가 있어서, 맞지 않는 배터리 표시가 보일 수 있습니다. 켜면 주행 화면 왼쪽 위의 배터리 칸과 홈 화면 왼쪽 칸의 "
         "배터리 표시가 사라지고, GPS 칸이 왼쪽 끝으로 옮겨 갑니다. 홈 화면 왼쪽 칸의 차 배터리 전압은 그대로 나옵니다. "
         "배터리가 들어 있는 기기는 꺼 두세요. 바로 적용됩니다. 처음 값: 꺼짐");
  toggle(disp, "OptechShowDeviceState", "기기 상태",
         "주행 화면 오른쪽 가운데 칸에 기기의 CPU 온도와 CPU 사용률을 보여 줍니다. 80°C를 넘거나 사용률이 90%를 넘으면 빨갛게 깜빡입니다.");
  toggle(disp, "ShowBlindSpot", "후측방(BSD) 경고",
         "옆 차로 뒤쪽에 차가 있으면 도로 양옆(앞차 정보 옆)에 노란 차량 표시가 뜹니다. 그쪽으로 방향지시등을 켜면 그 표시가 깜빡입니다. "
         "시속 30km 이상에서만 보이고, 차에 후측방 감지(BSD)가 있어야 합니다.");
  // ShowRadarInfo '레이더 물체 표시': 0 off, 1 moving objects + speed, 2 also how far to the side, 3 also stopped ones
  {
    ButtonControl *radar_btn = new ButtonControl("", "선택",
      "앞 레이더가 잡은 주변 물체를 주행 화면에 네모로 보여 줍니다. 네모 안 숫자는 그 물체의 속도(km/h)입니다.\n"
      "초록: 같은 방향으로 가는 물체, 빨강: 마주 오는 물체, 주황 '정지': 서 있는 물체.\n"
      "사람·차·오토바이 같은 종류는 구별하지 못합니다. 레이더가 여러 물체를 보내 주는 차에서만 여러 개가 나옵니다.\n"
      "서 있는 물체까지 보이게 하면 가드레일·표지판도 잡혀서 화면이 복잡해질 수 있습니다.");
    const QStringList radar_names = {"안 보임", "움직이는 물체", "움직이는 물체 + 옆 거리", "전부 (서 있는 물체까지)"};
    auto radar_name = [=]() {
      return "레이더 물체 표시: " + radar_names[std::clamp(std::atoi(params.get("ShowRadarInfo").c_str()), 0, 3)];
    };
    radar_btn->setTitle(radar_name());
    QObject::connect(radar_btn, &ButtonControl::clicked, [=]() {
      const QString sel = MultiOptionDialog::getSelection("레이더 물체 표시", radar_names, radar_name().section(": ", 1), this);
      if (sel.isEmpty()) return;
      params.put("ShowRadarInfo", std::to_string(radar_names.indexOf(sel)));
      radar_btn->setTitle(radar_name());
    });
    optech_web_choice(radar_btn, "ShowRadarInfo", radar_names, optech_index_values(radar_names.size()));
    disp->addItem(radar_btn);
  }
  // the first box tells who does the speed (optech-hkg 2026-11-28 SCC / SCC2 / E2E; spst names it after the car,
  // user 2026-11-28: SCC for Hyundai / Kia / Genesis, ACC for the other brands, 일반 / 롱컨 without adaptive cruise)
  toggle(disp, "ShowConnInfo", "연결 상태 표시",
         "주행 화면 왼쪽 위에 연결 상태를 보여 줍니다.\n"
         "맨 앞 칸 = 누가 가감속을 하는지 (오픈파일럿이 꺼져 있을 때도 그 차가 쓰는 방식)\n"
         "  SCC / ACC(남색): 차의 순정 크루즈가 가감속 (현대·기아·제네시스는 SCC, 다른 브랜드는 ACC)\n"
         "  SCC2 / ACC2(빨강): 오픈파일럿이 가감속 (롱컨, comma 페달을 단 차도 ACC2)\n"
         "  일반(남색): 어댑티브 크루즈가 없는 차, 오픈파일럿은 조향만\n"
         "  롱컨(빨강): 어댑티브 크루즈가 없는 차에서 오픈파일럿이 가감속\n"
         "  E2E(청록): 오픈파일럿이 가감속하는 차에서 지금 주행 모델이 판단하며 가감속 (실험 모드, E2E 모드)\n"
         "RusiWay: RusiWay가 보내는 중 (NDA 방식, 당근 방식 모두)\n"
         "CARROT: 당근내비가 보내는 중\n"
         "초록은 정보가 들어오는 중, 회색은 연결됐지만 아직 정보가 없음\n"
         "RADAR(주황): 레이더가 여러 물체를 보내는 차");
  // '운전자 모니터링 아이콘' (ShowDmInfo 0 / 1); the mode itself is chosen on the 토글 page
  dm_icon = new ToggleControl("운전자 모니터링 아이콘",
    "주행 화면 왼쪽 아래(녹화 버튼 왼쪽)에 운전자 모니터링 아이콘(얼굴 모양)을 보여 줍니다. 토글 화면의 운전자 모니터링이 '기본 사용'일 때만 쓸 수 있습니다.",
    "", QString::fromStdString(params.get("ShowDmInfo")).toInt() >= 1, this);
  QObject::connect(dm_icon, &ToggleControl::toggleFlipped, [=](bool on) {
    if (QString::fromStdString(params.get("OptechDmMode")).toInt() == 0) params.put("ShowDmInfo", on ? "1" : "0");
  });
  dm_icon->setProperty("optechKey", "ShowDmInfo");  // optech web: only with 운전자 모니터링 '기본 사용'
  dm_icon->setProperty("optechType", "toggle");
  dm_icon->setProperty("optechShowIf", "OptechDmMode=0");
  disp->addItem(dm_icon);
  disp->addItem(optech_section("화면 버튼"));
  // name them as they look on the drive screen (user 2026-11-26); Korean words on the buttons since 2026-12-22
  toggle(disp, "dp_long_personality_btn", "차간거리 버튼",
         "주행 화면 오른쪽 아래의 동그란 버튼 중 오른쪽, 아래에 '차간거리'라고 적힌 버튼입니다. "
         "가운데에 1 가깝게, 2 보통, 3 멀리가 보입니다. "
         "누를 때마다 바뀌고, 속도 탭의 '차간거리'와 같은 설정입니다. 끄면 이 버튼이 주행 화면에서 사라집니다. "
         "openpilot이 가감속을 맡는 차량에서만 보입니다.");
  toggle(disp, "dp_long_accel_btn", "가속 성향 버튼",
         "주행 화면 오른쪽 아래의 동그란 버튼 중 왼쪽, 아래에 '가속 성향'이라고 적힌 버튼입니다. "
         "가운데에 O·OP(기본), E·ECO(부드럽게), N·NOR(조금 힘차게), S·SPT(힘차게)가 보입니다. "
         "누를 때마다 바뀌고, 속도 탭의 '가속 성향'과 같은 설정입니다. 끄면 이 버튼이 주행 화면에서 사라집니다. "
         "openpilot이 가감속을 맡는 차량에서만 보입니다.");
  // optech '소리' (2026-12-17, optech-hkg eaae9b709 + d1324adb0): selfdrive/ui/soundd/sound.cc loadVolumeParams /
  // volumeFactor (read again every 2 s while driving), side volume keys in window.cc (stepVolume). carrot's keys
  disp->addItem(optech_section("소리"));
  value(disp, "SoundVolumeAdjust", "전체 음량",
        "기기에서 나는 모든 소리의 크기입니다. 100이 지금까지의 크기이고, 30까지 낮출 수 있습니다.\n"
        "소리는 원래대로 차 속도에 따라서도 커집니다 (시속 40km 아래에서 가장 작고, 72km 위에서 가장 큼).\n"
        "'핸들을 잡으세요' 같은 경고음은 아무리 낮춰도 보통 크기의 절반 아래로 내려가지 않습니다.\n"
        "기기 옆 볼륨 버튼으로도 바꿀 수 있습니다: 위 = 10 올림, 아래 = 10 내림, 1초 넘게 누르고 있으면 계속 바뀜 (화면 위에 음량이 잠깐 보임). "
        "볼륨 위 버튼을 못 쓰는 기기는 아래 버튼을 1초 누르고 있으면 올라갑니다.\n"
        "주행 중에 바꿔도 2초 안에 적용됩니다. 처음 값: 100",
        30, 100, 10, [](int v) { return QString("%1%").arg(v); });
  value(disp, "SoundVolumeAdjustEngage", "켜짐·꺼짐 알림음 음량",
        "오픈파일럿이 켜지고 꺼질 때 나는 짧은 알림음의 크기입니다. 위 '전체 음량'에 한 번 더 곱해집니다.\n"
        "너무 낮추면 오픈파일럿이 꺼진 것을 소리로 알아채기 어려우니 화면도 함께 보세요.\n"
        "주행 중에 바꿔도 2초 안에 적용됩니다. 처음 값: 100",
        10, 100, 10, [](int v) { return QString("%1%").arg(v); });

  // ======== 고급 ========
  adv->addItem(optech_section("기기"));
  // OptechOffShutdown '시동 끈 뒤 꺼짐' (selfdrive/thermald/power_monitoring.py, read every few seconds)
  {
    ButtonControl *off_btn = new ButtonControl("", "선택",
      "[기기 전원을 끄는 시간] 상시 전원(시동을 꺼도 전기가 계속 들어오는 곳)에 연결한 차량용입니다. "
      "주행 후 시동을 끄고 고른 시간이 지나면 기기가 꺼져서 차 배터리를 아낍니다. "
      "시동을 끄면 전기도 끊기는 곳에 연결했다면 끔으로 두세요. 끔(처음 값): 꺼지지 않습니다. "
      "기기를 켠 뒤 한 번도 시동을 걸지 않았으면 (집에서 업데이트·설정할 때) 꺼지지 않습니다.");
    // 30분·60분: Bolt EUV tester 2026-12-01 (LTE, wants the device to stay on longer after the car is off)
    const QStringList off_names = {"끔", "30초", "1분", "3분", "5분", "10분", "30분", "60분"};
    const QList<int> off_secs = {0, 30, 60, 180, 300, 600, 1800, 3600};
    auto off_name = [=]() {
      const int i = off_secs.indexOf(std::atoi(params.get("OptechOffShutdown").c_str()));
      return "시동 끈 뒤 꺼짐: " + off_names[i < 0 ? 0 : i];
    };
    off_btn->setTitle(off_name());
    QObject::connect(off_btn, &ButtonControl::clicked, [=]() {
      const QString sel = MultiOptionDialog::getSelection("시동 끈 뒤 꺼짐", off_names, off_name().section(": ", 1), this);
      if (sel.isEmpty()) return;
      params.put("OptechOffShutdown", std::to_string(off_secs[off_names.indexOf(sel)]));
      params.putBool("dp_device_auto_shutdown", false);  // the dragonpilot switch this replaces
      off_btn->setTitle(off_name());
    });
    optech_web_choice(off_btn, "OptechOffShutdown", off_names, optech_int_values(off_secs), false, "offShutdown");
    adv->addItem(off_btn);
  }
  // OptechGpsSource 'GPS 종류' (2026-12-06, read at start by selfdrive/optech/optech_gps.py, which writes the GPS in use
  // to OptechGpsActive; process_config.py runs ubloxd or gpsd): 12-05 made spst use the phone GPS only (the user's C2
  // got nothing from the uno uBlox), then the Bolt EUV tester's device saw 0-2 satellites with it but 11-17 with its
  // panda uBlox. 자동 (user 12-06 "hkg 방식 + 메뉴 유지"): start with the one that last had a fix (first time: the
  // panda's when it has one), switch after 2 minutes on the road without a fix, remember the one that gets a fix.
  {
    const QStringList gps_names = {"자동", "판다 GPS", "폰 내장 GPS"};
    const QString gps_desc =
      "기기에는 GPS가 두 개 있습니다. 판다(차와 연결하는 장치)의 GPS와 폰(기기) 안의 GPS입니다. 기기마다 잘 잡히는 쪽이 다릅니다.\n"
      "[자동] 지난번에 위치를 잡은 GPS부터 씁니다. 처음에는 판다에 GPS가 있으면 판다 GPS, 없으면 폰 내장 GPS로 시작합니다. "
      "주행 중 2분 동안 위치를 한 번도 못 잡으면 다른 쪽으로 바꿔 보고, 위치를 잡은 쪽을 기억해 다음에도 그것부터 씁니다. "
      "한 번 위치를 잡은 GPS는 터널·주차장에서 잠깐 놓쳐도 바꾸지 않습니다. 판다 GPS가 응답하지 않으면 폰 내장 GPS를 씁니다. "
      "잘 모르면 그대로 두세요.\n"
      "[판다 GPS] 판다 GPS만 씁니다.\n"
      "[폰 내장 GPS] 폰 안의 GPS만 씁니다.\n"
      "GPS가 안 잡히거나 GPS 프로그램이 멈춰도 오픈파일럿은 그대로 쓸 수 있습니다 (내장 카메라 DB 감속처럼 위치가 필요한 기능만 쉽니다). 자동인데도 탁 트인 곳을 달릴 때 주행 화면 왼쪽 위 'GPS'가 계속 빨간색(안 잡힘)이면 다른 쪽을 직접 골라 보세요. "
      "제목 옆 '지금'은 지금 쓰고 있는 GPS입니다. 바꾼 뒤 기기를 다시 켜야 적용됩니다. 처음 값: 자동";
    ButtonControl *gps_btn = new ButtonControl("", "선택", gps_desc);
    auto gps_mode = [=]() { return std::clamp(QString::fromStdString(params.get("OptechGpsSource")).toInt(), 0, 2); };
    auto gps_refresh = [=]() {
      const std::string act = params.get("OptechGpsActive");
      const QString now = act == "panda" ? " (지금 판다 GPS)" : act == "phone" ? " (지금 폰 내장 GPS)" : "";
      gps_btn->setTitle("GPS 종류: " + gps_names[gps_mode()] + now);
    };
    QObject::connect(gps_btn, &ButtonControl::clicked, [=]() {
      const QString cur = gps_names[gps_mode()];
      const QString sel = MultiOptionDialog::getSelection("GPS 종류", gps_names, cur, this);
      if (sel.isEmpty() || sel == cur) return;
      params.put("OptechGpsSource", std::to_string(gps_names.indexOf(sel)));
      gps_refresh();
      ConfirmationDialog::alert("기기를 다시 켜야 적용됩니다.", this);
    });
    gps_refresh();
    choice_refresh.append(gps_refresh);
    optech_web_choice(gps_btn, "OptechGpsSource", gps_names, optech_index_values(gps_names.size()), true);
    adv->addItem(gps_btn);
  }
  toggle(adv, "OpkrHotspotOnBoot", "부팅 시 핫스팟 켜기",
         "켜 두면 기기가 켜질 때 핫스팟(테더링)이 자동으로 켜집니다. 재부팅해야 적용됩니다.");
  // OptechWebServer '웹 접속' (selfdrive/optech_web/server.py, port 7000; optech-hkg 2026-11-27, like carrot's page)
  toggle(adv, "OptechWebServer", "웹 접속 (같은 와이파이)",
    "켜 두면(초록색) 같은 와이파이(또는 이 기기의 핫스팟)에 연결된 휴대폰·PC의 인터넷 창(브라우저)에서 "
    "http://[기기 IP]:7000 으로 들어와 기기 상태와 지금 화면을 보고, 주행 기록·녹화 영상을 받고, OPTECH 설정을 바꾸고, "
    "업데이트·다시 켜기를 할 수 있습니다. 주소는 아래 '웹 접속 주소'에서 QR 코드로 볼 수 있습니다. "
    "같은 와이파이의 누구나 들어올 수 있으니 공용 와이파이에서는 끄세요. 바꾼 뒤 기기를 다시 켜야 적용됩니다. 처음 값: 꺼짐");
  ButtonControl *web_qr_btn = new ButtonControl("웹 접속 주소", "QR 보기",
    "휴대폰 카메라로 QR 코드를 찍으면 OPTECH 웹 페이지가 열립니다. 휴대폰이 이 기기와 같은 와이파이나 핫스팟에 연결돼 "
    "있어야 하고, 위 '웹 접속'이 켜져 있어야 합니다.");
  QObject::connect(web_qr_btn, &ButtonControl::clicked, [=]() {
    if (!params.getBool("OptechWebServer")) {
      ConfirmationDialog::alert("위 '웹 접속'을 켜고 기기를 다시 켠 뒤에 쓸 수 있어요.", this);
      return;
    }
    const QStringList urls = optech_log_page_urls(7000);
    if (urls.isEmpty()) {
      ConfirmationDialog::alert("와이파이나 핫스팟에 연결돼 있지 않아요. 이 기기를 와이파이에 연결하거나, '부팅 시 핫스팟 켜기'로 "
                                "이 기기의 핫스팟을 켠 뒤 휴대폰을 연결하고 다시 눌러 주세요.", this);
      return;
    }
    OptechLogQrDialog(this, urls, "열린 페이지에서 기기 상태와 지금 화면을 보고, 주행 기록·녹화 영상을 받고, 설정을 바꿀 수 있어요.\n\n"
                                  "휴대폰이 이 기기와 같은 와이파이나 핫스팟에 연결돼 있어야 열립니다.").exec();
  });
  adv->addItem(web_qr_btn);
  choice(adv, "dp_device_audible_alert_mode", "알림 소리",
         "기본: 원래대로 소리를 냅니다.\n경고만: 경고일 때만 소리를 냅니다.\n끄기: 소리를 내지 않습니다.",
         {"기본", "경고만", "끄기"});

  adv->addItem(optech_section("주행 기록"));
  toggle(adv, "dp_logging", "주행 기록 저장",
         "주행 중 차량 정보와 카메라 영상을 기기에 저장합니다. 문제가 생겼을 때 원인을 찾는 데 꼭 필요합니다.\n"
         "새 주행 모델(아래 '옛 주행 모델 사용' 끔)과 함께 쓰면 기기가 느려질 수 있습니다.\n재부팅해야 적용됩니다.");
  // optech-hkg: selfdrive/optech/drivelog.py writes /data/drivelog/<date>-<time>.txt while driving
  ButtonControl *drivelog_btn = new ButtonControl("주행 기록 보기", "보기",
    "주행할 때마다 자동으로 남는 간단한 기록입니다. 고른 주행에서 켜짐·꺼짐, 경고, 오류, 프로그램 멈춤을 시간순으로 보여 줍니다. (최근 30번 보관)");
  QObject::connect(drivelog_btn, &ButtonControl::clicked, [=]() {
    const QString dir_path = "/data/drivelog";
    QDir dir(dir_path);
    const QStringList files = dir.entryList(QStringList() << "2*.txt" << "1*.txt", QDir::Files, QDir::Name | QDir::Reversed);
    if (files.isEmpty()) {
      ConfirmationDialog::alert("아직 주행 기록이 없어요.", this);
      return;
    }
    QStringList labels;  // file name YYYYmmdd-HHMMSS.txt -> "11/18 08:30 주행"
    for (const QString &f : files) {
      labels << QString("%1/%2 %3:%4 주행").arg(f.mid(4, 2), f.mid(6, 2), f.mid(9, 2), f.mid(11, 2));
    }
    const QString sel = MultiOptionDialog::getSelection("볼 주행을 고르세요", labels, "", this);
    if (sel.isEmpty()) return;
    const QString file = files[labels.indexOf(sel)];
    QString first_time, last_time;
    QStringList events;
    const QStringList lines = QString::fromStdString(util::read_file((dir_path + "/" + file).toStdString())).split('\n');
    for (const QString &line : lines) {
      if (line.isEmpty() || line.startsWith("#")) continue;
      const QString t = line.left(5);  // HH:MM
      if (first_time.isEmpty()) first_time = t;
      last_time = t;
      if (line.contains(" ** ")) events << line.left(8) + "  " + line.mid(line.indexOf(" ** ") + 4);
    }
    QString text = sel + (first_time.isEmpty() ? "" : " (" + first_time + " ~ " + last_time + ")") + "\n\n";
    if (events.isEmpty()) {
      text += "경고나 오류 없이 정상이었어요.";
    } else {
      if (events.size() > 200) {
        text += QString("(앞부분 %1줄 생략)\n").arg(events.size() - 200);
        events = events.mid(events.size() - 200);
      }
      text += events.join("\n");
    }
    ConfirmationDialog d(text, "확인", "", true, this);
    d.exec();
  });
  adv->addItem(drivelog_btn);
  ButtonControl *drivelog_get_btn = new ButtonControl("주행 기록 내려받기", "QR 보기",
    "주행 기록을 폰으로 받아 카카오톡 등으로 보낼 수 있습니다. 누르면 QR 코드가 뜨고, 폰으로 찍으면 기록 목록이 열립니다. "
    "기록에는 켜짐·꺼짐, 경고, 오류와 1초마다의 주행 상태가 들어 있습니다. "
    "함께 받는 상세 기록에는 0.1초마다 핸들·조향 명령·차선 위치·앞차·학습값과 GPS 위치(좌표), 그리고 그때의 OPTECH 설정 값이 들어 있어 "
    "어디서 어떤 설정으로 무슨 일이 있었는지 분석할 수 있습니다. "
    "폰이 이 기기와 같은 와이파이나 핫스팟에 연결돼 있어야 합니다.");
  QObject::connect(drivelog_get_btn, &ButtonControl::clicked, [=]() {
    const QStringList urls = optech_log_page_urls();
    if (urls.isEmpty()) {
      ConfirmationDialog::alert("와이파이나 핫스팟에 연결돼 있지 않아요. 폰 핫스팟에 이 기기를 연결하거나, '부팅 시 핫스팟 켜기'로 "
                                "이 기기의 핫스팟을 켠 뒤 폰을 연결하고 다시 눌러 주세요.", this);
      return;
    }
    params.put("OptechLogServer", "1");  // logserver.py serves the page for 15 minutes
    OptechLogQrDialog(this, urls).exec();
  });
  adv->addItem(drivelog_get_btn);

  // 실험 모드 / openpilot 가감속 / 옛 주행 모델 / 자동 E2E are on the 토글 page (user 2026-11-23)
  adv->addItem(optech_section("개발용"));
  toggle(adv, "dp_car_dashcam_mode_removal", "대시캠 모드 해제 (위험)",
         "주행 중 '대시캠 모드'가 뜨면 이것을 켜서 openpilot 제어를 강제로 켭니다. 대시캠 모드는 보통 완전히 지원되지 않는 차량이라는 뜻입니다.\n본인 책임으로 사용하세요. 재부팅해야 적용됩니다.");

  brand_note = optech_note("차종이 정해지면(직접 고르거나 한 번 시동을 걸어 자동 인식되면) 토요타·폭스바겐 같은 브랜드 전용 설정이 여기에 나옵니다. "
                           "현대·기아·제네시스 설정은 HKG 탭에 있고, 차종을 모르는 동안에도 보입니다.");
  adv->addItem(brand_note);
  // '현대 / 기아 / 제네시스 전용' was a section here until 2026-12-04: now on the HKG tab
  hkg_section("조향 · 크루즈 장치");
  hkg_items.append(toggle(hkg_tab, "dp_hkg_min_steer_speed_bypass", "저속 조향 허용",
         "차가 정한 최저 조향 속도보다 느릴 때도 openpilot이 조향합니다(0 km/h까지).\n"
         "차에 따라 MDPS 개조가 필요할 수 있어요. 재부팅해야 적용됩니다."));
  // OptechSteerMax '최대 조향 힘' (optech-hkg 86f925e35, spst 2026-12-13; hyundai values.optech_steer_max, read when
  // the car starts). The same param and values as optech-hkg (the number, 0 = the car's own), so it stays when switching
  // branches. Only the LIMIT goes up: torque below the car's own STEER_MAX is exactly as before. The spst panda allows
  // 384 (safety_hyundai.h, unchanged), so only the cars whose own value is 255 can gain anything
  {
    auto sm_btn = new ButtonControl("", "선택",
      "급한 커브에서 핸들을 끝까지 못 꺾고 바깥으로 밀릴 때 올립니다. "
      "평소 핸들 힘은 그대로이고, 차 기본값보다 더 큰 힘이 필요할 때만 여기서 고른 값까지 더 씁니다.\n"
      "차 기본값: 대부분의 차는 384(판다가 허락하는 최대)라서 바뀌지 않습니다. "
      "제네시스 G80·G90, 아반떼, 아이오닉, 쏘나타 LF, K3, 니로 PHEV, K5 하이브리드, 쏘렌토 2018 같은 차는 255라서 여기서 올릴 수 있습니다. "
      "차 기본값보다 낮은 값을 고르면 차 기본값을 씁니다.\n"
      "너무 올리면 차의 조향 장치(MDPS)가 오류를 내서 계기판 경고와 함께 조향이 잠시 끊길 수 있습니다. "
      "한 단계씩 올려 보고, 오류가 나면 한 단계 내리세요. "
      "운전자가 핸들을 반대로 잡으면 지금과 똑같이 힘이 줄어듭니다. "
      "CAN FD 차는 바뀌지 않습니다. 바꾼 뒤 재부팅해야 적용됩니다.");
    const QList<int> sm_vals = {0, 300, 330, 360, 384};
    QStringList sm_names;
    for (int v : sm_vals) sm_names << (v == 0 ? QString("차 기본값") : QString::number(v));
    auto sm_index = [=]() {
      // a device from optech-hkg may have 409 / 450 / 509: the car code caps it at the panda's 384, so show 384
      const int i = sm_vals.indexOf(std::min(std::atoi(params.get("OptechSteerMax").c_str()), 384));
      return i < 0 ? 0 : i;
    };
    auto sm_refresh = [=]() { sm_btn->setTitle("최대 조향 힘: " + sm_names[sm_index()]); };
    QObject::connect(sm_btn, &ButtonControl::clicked, [=]() {
      const QString cur = sm_names[sm_index()];
      const QString sel = MultiOptionDialog::getSelection("최대 조향 힘", sm_names, cur, this);
      if (sel.isEmpty() || sel == cur) return;
      params.put("OptechSteerMax", std::to_string(sm_vals[sm_names.indexOf(sel)]));
      sm_refresh();
      ConfirmationDialog::alert("기기를 다시 켜야 적용됩니다.", this);
    });
    sm_refresh();
    choice_refresh.append(sm_refresh);
    optech_web_choice(sm_btn, "OptechSteerMax", sm_names, optech_int_values(sm_vals), true);
    hkg_tab->addItem(sm_btn);
    hkg_items.append(sm_btn);
  }
  hkg_items.append(toggle(hkg_tab, "OptechHkgCameraScc", "크루즈(SCC)가 카메라 쪽에 있음",
         "차의 크루즈(SCC) 신호가 레이더 쪽이 아니라 카메라 쪽 선에서 오는 차입니다 (롱컨 배선 개조를 한 차 등). "
         "주행 중 오픈파일럿이 스스로 알아내서 켜 주니 보통은 그대로 두세요.\n"
         "이것만 켜져 있으면 차의 크루즈가 속도를 맡습니다. 오픈파일럿이 속도를 맡게 하려면 토글 탭의 '롱컨 (SCC 개조 차량)'을 켜세요.\n"
         "차를 바꿨는데 켜져 있으면 끄세요. 시동을 다시 걸어야 적용됩니다."));
  QLabel *toyota_section = optech_section("토요타 / 렉서스 전용");
  adv->addItem(toyota_section);
  toyota_items.append(toyota_section);
  toyota_items.append(toggle(adv, "dp_toyota_sng", "정차 후 재출발 (SnG)",
         "완전히 멈췄을 때 정차 신호를 보내지 않아 다시 출발할 수 있게 합니다.\n일부 차량만 됩니다. 재부팅해야 적용됩니다."));
  toyota_items.append(toggle(adv, "dp_toyota_enhanced_bsm", "후측방 감지 강화 (BSM)",
         "진단용 CAN 메시지로 후측방 신호를 더 많이 받습니다.\n일부 차량만 됩니다. 재부팅해야 적용됩니다."));
  toyota_items.append(toggle(adv, "dp_toyota_auto_lock", "자동 문 잠금",
         "10 km/h 이상으로 달리면 문을 잠급니다.\n재부팅해야 적용됩니다."));
  toyota_items.append(toggle(adv, "dp_toyota_auto_unlock", "자동 문 열림",
         "기어를 P로 놓으면 문 잠금을 풉니다.\n재부팅해야 적용됩니다."));
  toyota_items.append(toggle(adv, "dp_toyota_zss", "ZSS 조향 센서 사용",
         "ZSS(Zorro 조향 센서)를 달았을 때만 켜세요. 더 정확하게 조향합니다.\n재부팅해야 적용됩니다."));

  QLabel *vag_section = optech_section("폭스바겐 / 아우디 / 스코다 / 세아트 전용");
  adv->addItem(vag_section);
  vag_items.append(vag_section);
  vag_items.append(toggle(adv, "dp_vag_timebomb_bypass", "조향 시간 제한 우회",
         "약 6분마다 조향이 끊기는 제한을 잠깐 껐다 켜서 피합니다.\n5분 40초 경고, 5분 45초 조향 꺼짐, 5분 48초 다시 켜짐.\n재부팅해야 적용됩니다."));

  adv->addItem(optech_section("초기화"));
  ButtonControl *reset_btn = new ButtonControl("설정 초기화", "초기화", "OPTECH 설정을 모두 처음 값으로 되돌립니다.");
  QObject::connect(reset_btn, &ButtonControl::clicked, [=]() {
    if (ConfirmationDialog::confirm("OPTECH 설정을 모두 처음 값으로 되돌릴까요?", "초기화", this)) {
      params.putBool("dp_reset_conf", true);
    }
  });
  adv->addItem(reset_btn);

  updateCarButton();
  updateBrandItems();
  showTab(0);
}

// brand of the car this device drives: the chosen car, else the one auto detected at the last start
QString OptechPanel::currentBrand() {
  const QString assigned = QString::fromStdString(params.get("dp_car_assigned")).trimmed();
  if (!assigned.isEmpty()) return OptechCarSelect::brandOf(assigned);
  const std::string cp_bytes = params.get("CarParamsPersistent");
  if (cp_bytes.empty()) return "";
  AlignedBuffer aligned_buf;
  capnp::FlatArrayMessageReader cmsg(aligned_buf.align(cp_bytes.data(), cp_bytes.size()));
  cereal::CarParams::Reader CP = cmsg.getRoot<cereal::CarParams>();
  const QString name = QString::fromStdString(CP.getCarName());  // "toyota", "volkswagen", ...
  if (name == "toyota") return "TOYOTA";
  if (name == "volkswagen") return "VOLKSWAGEN";
  return name.toUpper();
}

void OptechPanel::updateCarButton() {
  const QString assigned = QString::fromStdString(params.get("dp_car_assigned")).trimmed();
  car_btn->setText(assigned.isEmpty() ? QString("차종 선택  (지금: 자동 인식)") : OptechCarSelect::menuName(assigned));
}

void OptechPanel::updateBrandItems() {
  const QString brand = currentBrand();
  const bool toyota = brand == "TOYOTA" || brand == "LEXUS";
  const bool vag = brand == "VOLKSWAGEN" || brand == "AUDI" || brand == "SKODA" || brand == "SEAT";
  for (auto w : toyota_items) w->setVisible(toyota);
  for (auto w : vag_items) w->setVisible(vag);
  // Hyundai / Kia / Genesis items also while the car is not known yet (as the 토글 page's LDWS 차량)
  const bool hkg_car = brand.isEmpty() || HKG_BRANDS.contains(brand);
  for (auto w : hkg_items) w->setVisible(hkg_car);
  // 악셀로 다시 켜기 details: only while it is on (the web shows them under the same condition, on these cars only)
  const bool gas_resume = params.getBool("OptechGasResume");
  for (auto w : hkg_gas_items) {
    w->setVisible(hkg_car && gas_resume);
    w->setProperty("optechShowIf", hkg_car ? "OptechGasResume=1" : "");
  }
  // 2026-12-13 GM under the cruise rule (gm/values.gm_cruise_rule): the button note instead of '사용 방식' (dp_alka);
  // the Bolt EV with the comma pedal too since 2026-12-18 (the ds5ajd way)
  const bool gm_rule = GM_BRANDS.contains(brand);
  for (auto w : gm_rule_items) w->setVisible(gm_rule);
  for (auto w : non_hkg_items) w->setVisible(!HKG_BRANDS.contains(brand) && !gm_rule);
  // the HKG tab only for those cars; other cars leave it if it was open (its items are hidden, so the web has no HKG tab)
  if (tab_btns.size() > HKG_TAB) {
    tab_btns[HKG_TAB]->setVisible(hkg_car);
    if (!hkg_car && current_tab == HKG_TAB) showTab(0);
  }
  // 과속 단속 알림: the web offers the same choices as the menu (choice() offered)
  if (cam_haptic_btn) {
    optech_web_choice(cam_haptic_btn, "HapticFeedbackWhenSpeedCamera", hkg_car ? CAM_HAPTIC_NAMES : CAM_HAPTIC_NAMES_OTHER,
                      hkg_car ? optech_index_values(CAM_HAPTIC_NAMES.size()) : QStringList{"0", "3"});
  }
  const bool bolt_cc = QString::fromStdString(params.get("dp_car_assigned")).trimmed() == BOLT_CC_CAR;
  for (auto w : bolt_items) w->setVisible(bolt_cc);
  // cars without SCC: the chosen car, else the one detected at the last start (a trim without SCC is also switched to
  // from its SCC model when no SCC shows, selfdrive/car/hyundai/interface.py)
  QString car = QString::fromStdString(params.get("dp_car_assigned")).trimmed();
  if (car.isEmpty()) {
    const std::string cp_bytes = params.get("CarParamsPersistent");
    if (!cp_bytes.empty()) {
      AlignedBuffer aligned_buf;
      capnp::FlatArrayMessageReader cmsg(aligned_buf.align(cp_bytes.data(), cp_bytes.size()));
      car = QString::fromStdString(cmsg.getRoot<cereal::CarParams>().getCarFingerprint());
    }
  }
  for (auto w : ray_items) w->setVisible(car == RAY_EV_CAR);
  for (auto w : porter_items) w->setVisible(car == PORTER_EV_CAR);
  if (non_scc_note) non_scc_note->setVisible(car.endsWith("NON-SCC"));
  brand_note->setVisible(brand.isEmpty());  // brand known but nothing special: no note
  exportWebMeta();  // optech web: the list follows the brand items shown now
}

// optech web: write the menu's items for the web page (see optech_web_walk); a temp file then a rename, so the
// server never reads a half-written list
void OptechPanel::exportWebMeta() {
  const QStringList &tab_names = OPTECH_TAB_NAMES;
  QJsonArray items;
  for (int i = 0; i < tab_lists.size() && i < tab_names.size(); i++) {
    QString section;
    optech_web_walk(tab_lists[i]->itemLayout(), tab_names[i], section, items);
  }
  QDir().mkpath(QFileInfo(OPTECH_WEB_META).absolutePath());
  QFile f(QString(OPTECH_WEB_META) + ".tmp");
  if (f.open(QIODevice::WriteOnly)) {
    f.write(QJsonDocument(items).toJson(QJsonDocument::Compact));
    f.close();
    QFile::remove(OPTECH_WEB_META);
    f.rename(OPTECH_WEB_META);
  }
}

void OptechPanel::showTab(int index) {
  current_tab = index;
  for (int i = 0; i < tab_lists.size(); i++) {
    tab_lists[i]->setVisible(i == index);
  }
  updateTabStyles();
}

void OptechPanel::updateTabStyles() {
  // style each tab button on its own so the buttons inside the lists keep their own look
  for (int i = 0; i < tab_btns.size(); i++) {
    const QString bg = i == current_tab ? "#33ab4c" : "#393939";
    tab_btns[i]->setStyleSheet(QString(R"(
      QPushButton {
        font-size: 50px; font-weight: 500; color: #FFFFFF;
        height: 120px; border-radius: 15px; background-color: %1;
      }
      QPushButton:pressed { background-color: #4a4a4a; }
    )").arg(bg));
  }
}

void OptechPanel::updateToggles() {
  if (lane_priority_speed) lane_priority_speed->setVisible(params.getBool("dp_lat_lane_priority_mode"));
  if (lane_center_strength) lane_center_strength->setVisible(params.getBool("OptechLaneCentering"));
  const bool torque_custom = QString::fromStdString(params.get("LateralTorqueCustom")).toInt() > 0;
  for (auto w : torque_values) w->setVisible(torque_custom);

  // 운전자 모니터링 아이콘: only with 토글 > 운전자 모니터링 '기본 사용'
  if (dm_icon) dm_icon->setEnabled(QString::fromStdString(params.get("OptechDmMode")).toInt() == 0);
}

void OptechPanel::showEvent(QShowEvent *event) {
  for (auto v : values) v->refresh();
  for (auto &r : choice_refresh) r();
  updateToggles();
  updateCarButton();
  updateBrandItems();
}
