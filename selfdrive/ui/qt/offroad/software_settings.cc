#include "selfdrive/ui/qt/offroad/settings.h"

#include <cassert>
#include <cmath>
#include <string>

#include <QDebug>
#include <QFile>
#include <QLabel>
#include <QRegularExpression>
#include <QTimer>

#include "selfdrive/common/params.h"
#include "selfdrive/common/util.h"
#include "selfdrive/ui/ui.h"
#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/qt/widgets/controls.h"
#include "selfdrive/ui/qt/widgets/input.h"
#include "selfdrive/hardware/hw.h"


// optech (2026-11-24, like the Power Off button in settings.cc): the update may also run with the car on while it is
// parked - gear P and openpilot off. gitpull.sh reboots the device and it then builds for a few minutes, fine in P.
static bool optech_update_parked = false;

static bool optech_parked(const UIState &s) {
  return !s.engaged() && s.sm->rcv_frame("carState") > s.scene.started_frame &&
         (*s.sm)["carState"].getCarState().getGearShifter() == cereal::CarState::GearShifter::PARK;
}

// '저장소 · 브랜치' (optech_git.sh). A job that ends in a reboot runs in the background; when it fails it leaves its
// exit code in OPTECH_GIT_FAIL, which the menu watches for.
static const char *OPTECH_GIT_SH = "/usr/bin/bash /data/openpilot/selfdrive/assets/addon/sh/optech_git.sh ";
static const char *OPTECH_GIT_FAIL = "/tmp/optech_git_fail";

static int optech_git_run(const QString &args) {
  return std::system((OPTECH_GIT_SH + args).toStdString().c_str());
}

static void optech_git_background(const QString &args) {
  QFile::remove(OPTECH_GIT_FAIL);
  // 'a || b &' puts the whole list in the background
  optech_git_run(args + " > /tmp/optech_git.log 2>&1 || echo $? > " + OPTECH_GIT_FAIL + " &");
}

void SoftwarePanel::checkForUpdates() {
  std::system("pkill -SIGUSR1 -f selfdrive.updated");
}

SoftwarePanel::SoftwarePanel(QWidget* parent) : ListWidget(parent) {
  onroadLbl = new QLabel("시동이 켜져 있을 때는 기어를 P에 놓고 오픈파일럿을 끄면 업데이트할 수 있어요.");
  onroadLbl->setWordWrap(true);
  onroadLbl->setStyleSheet("font-size: 50px; font-weight: 400; text-align: left; padding-top: 30px; padding-bottom: 30px;");
  addItem(onroadLbl);

  // version info rows (version / last update / check / branch / commit / OS / uninstall)
  versionLbl = new LabelControl("버전", "");
  addItem(versionLbl);

  lastUpdateLbl = new LabelControl("마지막 업데이트", "");
  addItem(lastUpdateLbl);

  // download update btn: C2 has no updated process, so check/pull with git directly
  downloadBtn = new ButtonControl("최신 업데이트", "확인");
  connect(downloadBtn, &ButtonControl::clicked, [=]() {
    if (is_onroad && !optech_update_parked) {
      ConfirmationDialog::alert("시동이 켜져 있을 때는 기어를 P에 놓아야 업데이트할 수 있어요.", this);
      return;
    }
    downloadBtn->setEnabled(false);
    downloadBtn->setValue("확인 중...");
    std::system("/data/openpilot/selfdrive/assets/addon/sh/gitcommit.sh");
    std::system("date -u '+%Y-%m-%dT%H:%M:%S' > /data/params/d/LastUpdateTime");
    QString local = QString::fromStdString(params.get("GitCommit")).left(7);
    QString remote = QString::fromStdString(params.get("GitCommitRemote")).left(7);
    if (remote.isEmpty()) {
      ConfirmationDialog::alert("업데이트 서버에 연결하지 못했어요.\n와이파이 연결을 확인해 주세요.", this);
    } else if (local == remote) {
      ConfirmationDialog::alert("이미 최신 버전이에요.\n(" + local + ")", this);
    } else {
      QString changes = QString::fromStdString(util::read_file("/tmp/update_changelog.txt")).trimmed();
      if (changes.isEmpty()) changes = "(바뀐 내용 목록을 불러오지 못했어요)";
      if (ConfirmationDialog::richConfirm("새 업데이트가 있어요. (" + local + " → " + remote + ")\n\n바뀐 내용:\n" + changes +
                                      "\n\n받은 뒤 자동으로 재부팅해요. 업데이트할까요?", "업데이트", this)) {
        if (is_onroad && !optech_update_parked) {
          // the gear left P while the dialog was open
          ConfirmationDialog::alert("기어가 P가 아니어서 업데이트하지 않았어요.", this);
        } else {
          downloadBtn->setValue("업데이트 받는 중...");
          std::system("/data/openpilot/selfdrive/assets/addon/sh/gitpull.sh");
        }
      }
    }
    updateLabels();
  });
  addItem(downloadBtn);

  branchLbl = new LabelControl("브랜치 이름", "");
  addItem(branchLbl);
  commitLbl = new LabelControl("브랜치 커밋", "");
  addItem(commitLbl);
  osLbl = new LabelControl("운영체제 버전", QString::fromStdString(Hardware::get_os_version()).trimmed());
  addItem(osLbl);

  // ---- 저장소 · 브랜치 (2026-11-27: a tester sent OPKR's 'Git 리포지토리/브랜치' menu. The user's rule for the
  //      branch choice: two choices, the other OPTECH branch (hkg <-> spst) installs by itself, '기타' asks for the
  //      address the OPKR way: id, repository, branch) ----
  QLabel *gitTitle = new QLabel("저장소 · 브랜치");
  gitTitle->setStyleSheet("font-size: 42px; font-weight: 600; color: #33ab4c; padding-top: 25px; padding-left: 10px;");
  addItem(gitTitle);

  addItem(new ParamControl("OptechGitPullOnBoot", "켤 때마다 자동 업데이트",
    "켜 두면(초록색) 기기를 켤 때 와이파이가 연결돼 있으면 새 버전을 확인하고, 있으면 받아서 바로 씁니다 "
    "(받은 뒤 처음 켤 때 몇 분 빌드). 와이파이가 없으면 15초쯤 기다렸다가 그냥 켜집니다. 처음 값: 꺼짐", "", this));

  // '이 메뉴가 쓰는 동안 자동차 상태' check, the same as '최신 업데이트'
  auto parked_or_off = [=]() {
    if (is_onroad && !optech_update_parked) {
      ConfirmationDialog::rich("시동이 켜져 있을 때는 기어를 P에 놓고 오픈파일럿을 꺼야 할 수 있어요.", this);
      return false;
    }
    return true;
  };

  // a background job that failed: tell the user and give the button back (a job that worked reboots the device)
  const QString wifi_hint = "와이파이 연결을 확인한 뒤 다시 해 주세요.";
  auto watch_job = [=](ButtonControl *btn, const QString &idle, const QString &what, const QString &hint) {
    QTimer *t = new QTimer(this);
    QObject::connect(t, &QTimer::timeout, [=]() {
      if (!QFile::exists(OPTECH_GIT_FAIL)) return;
      t->stop();
      t->deleteLater();
      btn->setValue(idle);
      btn->setEnabled(true);
      ConfirmationDialog::rich(what + " 하지 못했어요.\n" + hint, this);
    });
    t->start(1000);
  };

  auto branchBtn = new ButtonControl("브랜치 바꾸기", "선택",
    "OPTECH 브랜치끼리 바꾸거나 (캔FD: CAN FD 현대·기아, hkg: 일반 CAN 현대·기아 전용, spst: 다른 차종 + 일반 CAN 현대·기아, 각각 정식판과 개발판), "
    "다른 저장소의 브랜치를 받아 씁니다. 개발판은 정식판에 나가기 전에 시험하는 버전입니다. "
    "바꾸면 받은 뒤 자동으로 다시 켜지고, 처음 켤 때 몇 분 빌드합니다. 설정값은 그대로 남습니다. "
    "원래대로 돌아가려면 아래 '이전 버전으로 되돌리기'를 누르세요.");
  connect(branchBtn, &ButtonControl::clicked, [=]() {
    if (!parked_or_off()) return;
    const QString cur = QString::fromStdString(params.get("GitBranch"));
    // OPTECH's own branches (user 2026-12-04: the dev branches too; 2026-12-15 here the CAN FD ones first), each shown
    // with its Korean name; the one in use is left out. Same list as the web page (optech_web/server.py OPTECH_BRANCHES).
    const QStringList optech_names = {"optech-hkg-fd", "optech-hkg-fd-dev", "optech-hkg", "optech-hkg-dev",
                                      "optech-spst", "optech-spst-dev"};
    const QStringList optech_labels = {"캔FD 정식판", "캔FD 개발판", "hkg 정식판", "hkg 개발판", "spst 정식판", "spst 개발판"};
    QStringList items, item_branch;
    for (int i = 0; i < optech_names.size(); i++) {
      if (optech_names[i] == cur) continue;
      items << optech_names[i] + " (" + optech_labels[i] + ")";
      item_branch << optech_names[i];
    }
    // 2026-12-18 C2 최신 오픈파일럿 (NEOS 안 우분투에서 도는 써니·스타·당근, 일은 /data/c2op/bin/c2op.sh): 시험 기간에는 허락
    // 표시가 있는 C2(/data/c2op/allow)에만 보임. 고르면 받아서 깔고 그쪽으로 다시 켬. 돌아올 때는 그쪽 화면의 '브랜치 바꾸기'
    const QStringList c2_forks = {"sunny"};
    const QStringList c2_labels = {"써니파일럿"};
    QStringList c2_items;
    if (QFile::exists("/data/c2op/allow")) {
      for (const QString &l : c2_labels) c2_items << "최신 오픈파일럿 · " + l + " (시험판)";
      items << c2_items;
    }
    const QString etc = "기타 (주소 직접 입력)";
    items << etc;
    const QString sel = MultiOptionDialog::getSelection("브랜치 바꾸기", items, "", this);
    if (sel.isEmpty()) return;
    const int pick = items.indexOf(sel);
    if (c2_items.contains(sel)) {
      const int ci = c2_items.indexOf(sel);
      const QString name = c2_labels[ci];
      if (!ConfirmationDialog::richConfirm(name + "(최신 오픈파일럿 시험판)을 깔까요?\n\n"
                                           "약 500 MB 를 받아 깔고(10분쯤, 와이파이 필요) 다시 켜면 " + name + "로 켜져요.\n"
                                           "지금 브랜치와 설정값은 그대로 남아요. 돌아올 때는 " + name +
                                           " 화면의 '브랜치 바꾸기'에서 고르세요.", "깔기", this)) return;
      branchBtn->setEnabled(false);
      branchBtn->setValue("준비 중...");
      QFile::remove("/data/c2op/op_state");
      optech_git_background("c2op install " + c2_forks[ci]);
      // 진행 글(/data/c2op/op_state 한 줄 '상태<탭>글')을 버튼에 보여 줌. 실패하면 까닭을 알려 주고 버튼을 돌려줌 (되면 다시 켜짐)
      QTimer *c2t = new QTimer(this);
      QObject::connect(c2t, &QTimer::timeout, [=]() {
        QString st, text;
        QFile f("/data/c2op/op_state");
        if (f.open(QIODevice::ReadOnly)) {
          const QString line = QString::fromUtf8(f.readAll()).trimmed();
          st = line.section('\t', 0, 0);
          text = line.section('\t', 1);
        }
        if (!QFile::exists(OPTECH_GIT_FAIL)) {
          if (!text.isEmpty()) branchBtn->setValue(text);
          return;
        }
        c2t->stop();
        c2t->deleteLater();
        branchBtn->setValue("선택");
        branchBtn->setEnabled(true);
        ConfirmationDialog::rich("최신 오픈파일럿을 깔지 못했어요.\n" + (st == "fail" ? text + "\n" : QString()) +
                                 "와이파이 연결을 확인한 뒤 다시 해 주세요.", this);
      });
      c2t->start(1000);
      return;
    }
    QString url = "https://github.com/OPTECH-KR/openpilot.git", br = (pick >= 0 && pick < item_branch.size()) ? item_branch[pick] : QString();
    if (sel == etc) {
      const QString id = InputDialog::getText("1/3 GitHub 아이디를 입력하세요", this,
                                              "github.com/[아이디]/[저장소].git -b [브랜치]", false, 1, "OPTECH-KR");
      if (id.isEmpty()) return;
      QString repo = InputDialog::getText("2/3 저장소 이름을 입력하세요", this,
                                          "github.com/" + id + "/[저장소].git -b [브랜치]", false, 1, "openpilot");
      if (repo.isEmpty()) return;
      if (repo.endsWith(".git")) repo.chop(4);
      br = InputDialog::getText("3/3 브랜치 이름을 입력하세요", this,
                                "github.com/" + id + "/" + repo + ".git -b [브랜치]", false, 1, cur);
      if (br.isEmpty()) return;
      // only plain names: they go into a shell command
      const QRegularExpression ok_name("^[A-Za-z0-9._-]+$"), ok_branch("^[A-Za-z0-9._/-]+$");
      if (!ok_name.match(id).hasMatch() || !ok_name.match(repo).hasMatch() || !ok_branch.match(br).hasMatch()) {
        ConfirmationDialog::rich("영문, 숫자와 . _ - 만 쓸 수 있어요 (브랜치는 / 도). 다시 입력해 주세요.", this);
        return;
      }
      url = "https://github.com/" + id + "/" + repo + ".git";
    }
    branchBtn->setEnabled(false);
    branchBtn->setValue("확인 중...");
    const int found = optech_git_run("check '" + url + "' '" + br + "'");
    branchBtn->setValue("선택");
    branchBtn->setEnabled(true);
    if (found != 0) {
      ConfirmationDialog::rich("브랜치를 찾지 못했어요.\n" + url + " -b " + br + "\n주소와 와이파이 연결을 확인해 주세요.", this);
      return;
    }
    if (ConfirmationDialog::richConfirm(br + " 브랜치로 바꿀까요?\n\n받은 뒤 자동으로 다시 켜지고, 처음 켤 때 몇 분 빌드해요.\n"
                                    "설정값은 그대로 남아요.", "바꾸기", this)) {
      branchBtn->setEnabled(false);
      branchBtn->setValue("받는 중...");
      optech_git_background("switch '" + url + "' '" + br + "'");
      watch_job(branchBtn, "선택", "브랜치를 바꾸지", wifi_hint);
    }
  });
  addItem(branchBtn);

  // user 2026-11-27: '파일 원래대로' did not say what it is -> clearer name and text
  auto gitResetBtn = new ButtonControl("바뀐 파일 되돌리기 (Git 리셋)", "실행",
    "기기 안의 프로그램 파일이 바뀌었을 때 씁니다. 예를 들어 누가 파일을 직접 고쳤거나 업데이트가 중간에 끊겨서 "
    "'최신 업데이트'가 안 되거나 동작이 이상할 때입니다. 프로그램 파일만 지금 버전의 원래 내용으로 되돌리고 다시 켭니다. "
    "버전은 그대로이고, 설정값과 주행 기록도 지워지지 않습니다.");
  connect(gitResetBtn, &ButtonControl::clicked, [=]() {
    if (!parked_or_off()) return;
    if (ConfirmationDialog::richConfirm("바뀐 프로그램 파일을 지금 버전의 원래 내용으로 되돌리고 다시 켤까요?\n\n"
                                        "버전은 그대로이고, 설정값과 주행 기록도 그대로예요.", "되돌리기", this)) {
      gitResetBtn->setEnabled(false);
      optech_git_background("reset");
      watch_job(gitResetBtn, "실행", "파일을 되돌리지", wifi_hint);
    }
  });
  addItem(gitResetBtn);

  auto restoreBtn = new ButtonControl("이전 버전으로 되돌리기", "실행",
    "마지막 업데이트나 브랜치 바꾸기를 하기 전 버전으로 돌아가고 다시 켭니다. 새 버전이 이상할 때 쓰세요. "
    "한 번 더 누르면 다시 지금 버전으로 돌아옵니다.");
  connect(restoreBtn, &ButtonControl::clicked, [=]() {
    if (!parked_or_off()) return;
    // '브랜치 커밋 주소' (optech_git.sh save_prev, gitpull.sh)
    const QStringList prev = QString::fromStdString(util::read_file("/data/optech_prev_commit")).trimmed().split(' ');
    if (prev.size() < 2 || prev[0].isEmpty()) {
      ConfirmationDialog::rich("되돌릴 이전 버전이 없어요.\n업데이트나 브랜치 바꾸기를 한 뒤에 쓸 수 있어요.", this);
      return;
    }
    if (ConfirmationDialog::richConfirm(prev[0] + " (" + prev[1].left(7) + ") 버전으로 되돌릴까요?\n\n되돌린 뒤 자동으로 다시 켜지고, "
                                    "처음 켤 때 몇 분 빌드해요.", "되돌리기", this)) {
      restoreBtn->setEnabled(false);
      optech_git_background("restore");
      watch_job(restoreBtn, "실행", "이전 버전으로 되돌리지", wifi_hint);
    }
  });
  addItem(restoreBtn);

  // '날짜를 골라 되돌리기' (2026-12-07: a Soul EV tester asked how to go back to an older version by its date). The list
  // is this branch's own history (optech_git.sh list): one version per 배포 on a release branch, one per change on dev.
  auto historyBtn = new ButtonControl("날짜를 골라 되돌리기", "선택",
    "이 브랜치의 지난 버전을 날짜와 시간으로 골라 그 버전으로 돌아가고 다시 켭니다 (처음 켤 때 몇 분 빌드). "
    "정식판은 배포한 날마다, 개발판은 바꾼 것마다 하나씩 있습니다. 설정값은 그대로 남습니다. "
    "되돌리면 '켤 때마다 자동 업데이트'는 꺼집니다 (켜 두면 다음에 켤 때 다시 최신 버전으로 바뀌기 때문). "
    "다시 최신으로 가려면 '최신 업데이트'를, 되돌리기 전 버전으로 오려면 '이전 버전으로 되돌리기'를 누르세요.");
  connect(historyBtn, &ButtonControl::clicked, [=]() {
    if (!parked_or_off()) return;
    historyBtn->setEnabled(false);
    historyBtn->setValue("불러오는 중...");
    // lines: commit<tab>date time<tab>1 for the version in use<tab>subject
    const QString out = QString::fromStdString(util::check_output(std::string(OPTECH_GIT_SH) + "list"));
    historyBtn->setValue("선택");
    historyBtn->setEnabled(true);
    QStringList items, hashes, dates;
    QString cur_item;
    for (const QString &line : out.split('\n')) {
      const QStringList f = line.split('\t');
      if (f.size() < 4 || f[0].length() != 40) continue;
      // one line in the dialog's big font: '[지금]' first, month-day time, the start of the subject (the commit
      // number is in the confirm box)
      QString subject = f.mid(3).join(" ").trimmed();
      if (subject.length() > 18) subject = subject.left(17) + "…";
      QString item = f[1].mid(5) + "  " + subject;
      if (items.contains(item)) item += " (" + f[0].left(7) + ")";  // the dialog returns the text: keep each one apart
      if (f[2] == "1") {
        item = "[지금] " + item;
        cur_item = item;
      }
      items << item;
      hashes << f[0];
      dates << f[1];
    }
    if (items.size() < 2) {
      ConfirmationDialog::rich("되돌릴 지난 버전이 없어요.\n와이파이 연결을 확인한 뒤 다시 해 주세요.", this);
      return;
    }
    const QString sel = MultiOptionDialog::getSelection("날짜를 골라 되돌리기", items, cur_item, this);
    const int pick = items.indexOf(sel);
    if (sel.isEmpty() || pick < 0 || sel == cur_item) return;
    if (ConfirmationDialog::richConfirm(dates[pick] + " 버전으로 되돌릴까요? (" + hashes[pick].left(7) + ")\n\n"
                                        "되돌린 뒤 다시 켜지고, 처음 켤 때 몇 분 빌드해요. 설정값은 그대로예요.\n"
                                        "'켤 때마다 자동 업데이트'는 꺼져요.\n"
                                        "최신으로는 '최신 업데이트', 지금 버전으로는 '이전 버전으로 되돌리기'로 와요.",
                                        "되돌리기", this)) {
      historyBtn->setEnabled(false);
      historyBtn->setValue("되돌리는 중...");
      optech_git_background("goto " + hashes[pick]);
      watch_job(historyBtn, "선택", "지난 버전으로 되돌리지", "목록을 다시 열어 골라 주세요.");
    }
  });
  addItem(historyBtn);

  // install update btn
  installBtn = new ButtonControl(tr("Install Update"), tr("INSTALL"));
  connect(installBtn, &ButtonControl::clicked, [=]() {
    installBtn->setEnabled(false);
    params.putBool("DoReboot", true);
  });
  addItem(installBtn);

  // branch selecting
  targetBranchBtn = new ButtonControl(tr("Target Branch"), tr("SELECT"));
  connect(targetBranchBtn, &ButtonControl::clicked, [=]() {
    auto current = params.get("GitBranch");
    QStringList branches = QString::fromStdString(params.get("UpdaterAvailableBranches")).split(",");
    for (QString b : {current.c_str(), "devel-staging", "devel", "master-ci", "master"}) {
      auto i = branches.indexOf(b);
      if (i >= 0) {
        branches.removeAt(i);
        branches.insert(0, b);
      }
    }

    QString cur = QString::fromStdString(params.get("UpdaterTargetBranch"));
    QString selection = MultiOptionDialog::getSelection(tr("Select a branch"), branches, cur, this);
    if (!selection.isEmpty()) {
      params.put("UpdaterTargetBranch", selection.toStdString());
      targetBranchBtn->setValue(QString::fromStdString(params.get("UpdaterTargetBranch")));
      checkForUpdates();
    }
  });
  // targetBranchBtn needs selfdrive.updated, which is off on C2: not shown

  // uninstall button
  auto uninstallBtn = new ButtonControl(getBrand() + " 삭제", tr("UNINSTALL"));
  connect(uninstallBtn, &ButtonControl::clicked, [&]() {
    if (ConfirmationDialog::confirm(tr("Are you sure you want to uninstall?"), tr("Uninstall"), this)) {
      params.putBool("DoUninstall", true);
    }
  });
  addItem(uninstallBtn);

  fs_watch = new QFileSystemWatcher(this);
  QObject::connect(fs_watch, &QFileSystemWatcher::fileChanged, [=](const QString path) {
    updateLabels();
  });

  connect(uiState(), &UIState::offroadTransition, [=](bool offroad) {
    is_onroad = !offroad;
    updateLabels();
  });
  connect(uiState(), &UIState::uiUpdate, this, [=](const UIState &s) {
    const bool parked = s.scene.started && optech_parked(s);
    if (parked != optech_update_parked) {
      optech_update_parked = parked;
      updateLabels();
    }
  });

  updateLabels();
}

void SoftwarePanel::showEvent(QShowEvent *event) {
  // nice for testing on PC
  installBtn->setEnabled(true);

  updateLabels();
}

void SoftwarePanel::updateLabels() {
  // add these back in case the files got removed
  fs_watch->addPath(QString::fromStdString(params.getParamPath("LastUpdateTime")));
  fs_watch->addPath(QString::fromStdString(params.getParamPath("UpdateFailedCount")));
  fs_watch->addPath(QString::fromStdString(params.getParamPath("UpdaterState")));
  fs_watch->addPath(QString::fromStdString(params.getParamPath("UpdateAvailable")));

  if (!isVisible()) {
    return;
  }

  // updater only runs offroad; optech: also with the car on while parked (gear P, openpilot off)
  const bool can_update = !is_onroad || optech_update_parked;
  onroadLbl->setVisible(!can_update);
  downloadBtn->setVisible(can_update);

  // download update
  {
    QString local = QString::fromStdString(params.get("GitCommit")).left(7);
    QString remote = QString::fromStdString(params.get("GitCommitRemote")).left(7);
    if (remote.isEmpty()) downloadBtn->setValue("눌러서 확인");
    else if (local == remote) downloadBtn->setValue("최신 버전");
    else downloadBtn->setValue("업데이트 있음");
    downloadBtn->setEnabled(true);
  }
  targetBranchBtn->setValue(QString::fromStdString(params.get("UpdaterTargetBranch")));

  // current version and git info (C2 updater often cannot reach the server, so show what is on the device)
  versionLbl->setText("openpilot-c2");
  versionLbl->setDescription(QString::fromStdString(params.get("UpdaterCurrentReleaseNotes")));
  auto last_tm = params.get("LastUpdateTime");
  lastUpdateLbl->setText(last_tm.empty() ? "없음" : timeAgo(QDateTime::fromString(QString::fromStdString(last_tm + "Z"), Qt::ISODate)));
  branchLbl->setText(QString::fromStdString(params.get("GitBranch")));
  // when this code was released (date and time to the second); the hash when the date is not known yet
  const QString commit_date = QString::fromStdString(params.get("GitCommitDate"));
  commitLbl->setText(commit_date.isEmpty() ? QString::fromStdString(params.get("GitCommit")).left(10) : commit_date);

  installBtn->setVisible(false);  // needs selfdrive.updated (off on C2)
  installBtn->setValue(QString::fromStdString(params.get("UpdaterNewDescription")));
  installBtn->setDescription(QString::fromStdString(params.get("UpdaterNewReleaseNotes")));

  update();
}
