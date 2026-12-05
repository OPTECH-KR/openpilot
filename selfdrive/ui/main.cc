#include <sys/resource.h>

#include <QApplication>
#include <QSslConfiguration>
#include <QTranslator>

#include "common/util.h"
#include "system/hardware/hw.h"
#include "selfdrive/ui/qt/qt_window.h"
#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/qt/window.h"

int main(int argc, char *argv[]) {
  setpriority(PRIO_PROCESS, 0, -20);

  // optech 2026-12-05 (road video ~10 frames a second in the user's K5, other spst users too): on EON/C2 cores 2-3 belong
  // to realtime camerad / modeld / plannerd / radard (2) and controlsd (3). When cores 0-1 were busy (loggerd, android,
  // ...), the scheduler moved the screen program onto core 2, where it can only run when those realtime programs rest:
  // test phone with 2 busy loops on 0-1: 13.7 frames a second, kept on 0-1 (nice -20 wins there): 17.7. Set before any
  // thread starts, so every UI thread keeps it.
  if (Hardware::EON()) {
    util::set_core_affinity({0, 1});
  }

  qInstallMessageHandler(swagLogMessageHandler);
  initApp(argc, argv);

  if (Hardware::EON()) {
    QSslConfiguration ssl = QSslConfiguration::defaultConfiguration();
    ssl.setCaCertificates(QSslCertificate::fromPath("/usr/etc/tls/cert.pem"));
    QSslConfiguration::setDefaultConfiguration(ssl);
  }

  QTranslator translator;
  QString translation_file = QString::fromStdString(Params().get("LanguageSetting"));
  if (!translator.load(translation_file, "translations") && translation_file.length()) {
    qCritical() << "Failed to load translation file:" << translation_file;
  }

  QApplication a(argc, argv);
  a.installTranslator(&translator);

  MainWindow w;
  setMainWindow(&w);
  a.installEventFilter(&w);
  return a.exec();
}
