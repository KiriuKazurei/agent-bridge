#include "versionsview.h"
#include "bridgehelpers.h"
#include "theme.h"
#include <QJsonArray>
#include <QJsonDocument>

VersionsView::VersionsView(QWidget *parent) : QWidget(parent) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(0, 8, 0, 0);
    root->setSpacing(12);

    // Header
    auto *header = new QHBoxLayout;
    header->setSpacing(8);
    auto *heading = new QLabel("版本管理");
    heading->setObjectName("taskHeading");
    checkBtn->setObjectName("primary");
    header->addWidget(heading, 1);
    header->addWidget(cleanupBtn);
    header->addWidget(checkBtn);
    root->addLayout(header);

    // Overview banner
    auto *banner = new QFrame;
    banner->setObjectName("onboardingCard");
    auto *bannerLayout = new QHBoxLayout(banner);
    bannerLayout->setContentsMargins(16, 12, 16, 12);
    bannerLayout->setSpacing(12);

    auto *infoCol = new QVBoxLayout;
    infoCol->setSpacing(4);
    auto *bannerTitle = new QLabel("本机 Agent 与 CLI 版本中心");
    bannerTitle->setObjectName("timelineHeading");
    summaryMeta->setObjectName("muted");
    summaryMeta->setText("点击「检测全部版本」扫描本机 Agent/CLI 并比对远程最新版本；更新后 3 天内支持回退，超期自动清理旧版本。");
    infoCol->addWidget(bannerTitle);
    infoCol->addWidget(summaryMeta);

    checkingBadge = BridgeUi::makeBadge("就绪", "");
    bannerLayout->addLayout(infoCol, 1);
    bannerLayout->addWidget(checkingBadge);
    root->addWidget(banner);

    // Scrollable card area
    auto *scroll = new QScrollArea;
    scroll->setWidgetResizable(true);
    scroll->setFrameShape(QFrame::NoFrame);
    auto *scrollBody = new QWidget;
    auto *scrollLayout = new QVBoxLayout(scrollBody);
    scrollLayout->setContentsMargins(0, 0, 4, 0);
    scrollLayout->setSpacing(12);

    auto *cliTitle = new QLabel("CLI 命令行工具（支持更新与 3 天内回退）");
    cliTitle->setObjectName("paneTitle");
    scrollLayout->addWidget(cliTitle);

    auto *cliGrid = new QGridLayout;
    cliGrid->setSpacing(12);
    cliGrid->addWidget(buildCard("codex-cli", "Codex CLI", "codex", "cli"), 0, 0);
    cliGrid->addWidget(buildCard("claude-cli", "Claude Code CLI", "claude", "cli"), 0, 1);
    cliGrid->addWidget(buildCard("cursor-cli", "Cursor Agent CLI", "cursor", "cli"), 1, 0);
    cliGrid->addWidget(buildCard("antigravity-cli", "Antigravity CLI", "antigravity", "cli"), 1, 1);
    scrollLayout->addLayout(cliGrid);

    auto *appTitle = new QLabel("Agent 桌面客户端");
    appTitle->setObjectName("paneTitle");
    scrollLayout->addWidget(appTitle);

    auto *appGrid = new QGridLayout;
    appGrid->setSpacing(12);
    appGrid->addWidget(buildCard("codex-app", "Codex Desktop", "codex", "agent"), 0, 0);
    appGrid->addWidget(buildCard("cursor-app", "Cursor IDE", "cursor", "agent"), 0, 1);
    appGrid->addWidget(buildCard("antigravity-app", "Antigravity IDE", "antigravity", "agent"), 1, 0);
    appGrid->addWidget(buildCard("claude-app", "Claude Desktop", "claude", "agent"), 1, 1);
    scrollLayout->addLayout(appGrid);
    scrollLayout->addStretch(1);

    scroll->setWidget(scrollBody);
    root->addWidget(scroll, 1);

    // Bottom operation & cleanup log
    auto *logTitle = new QLabel("更新 / 回退与自动清理日志");
    logTitle->setObjectName("paneTitle");
    logView->setReadOnly(true);
    logView->setObjectName("consoleLog");
    logView->setFixedHeight(135);
    logView->setPlaceholderText("执行版本检测、更新、回退或过期旧版本清理后，这里会实时输出操作日志。");
    root->addWidget(logTitle);
    root->addWidget(logView);

    connect(checkBtn, &QPushButton::clicked, this, [this] {
        if (checkRequested) checkRequested();
    });
    connect(cleanupBtn, &QPushButton::clicked, this, [this] {
        if (cleanupRequested) cleanupRequested();
    });
}

QFrame *VersionsView::buildCard(const QString &id, const QString &name, const QString &host, const QString &category) {
    auto *card = new QFrame;
    card->setObjectName("surfaceCard");
    auto *lay = new QVBoxLayout(card);
    lay->setContentsMargins(16, 12, 16, 12);
    lay->setSpacing(6);

    VersionCard item;
    item.id = id;
    item.name = name;
    item.category = category;

    auto *top = new QHBoxLayout;
    top->setSpacing(8);
    auto *icon = new QLabel;
    icon->setPixmap(BridgeUi::brandPixmap(host, 24));
    auto *title = new QLabel(name);
    title->setObjectName("cardTitle");
    auto *kindBadge = new QLabel(category == "cli" ? "CLI" : "Agent");
    kindBadge->setObjectName("typeBadge");
    if (category == "agent") kindBadge->setProperty("kind", "hybrid");
    item.statusBadge = BridgeUi::makeBadge("待检测", "");

    top->addWidget(icon);
    top->addWidget(title);
    top->addWidget(kindBadge);
    top->addStretch(1);
    top->addWidget(item.statusBadge);
    lay->addLayout(top);

    item.versionLabel = new QLabel("本地：检测中…   ·   远程：未检测");
    item.versionLabel->setWordWrap(true);
    lay->addWidget(item.versionLabel);

    item.pathLabel = new ElidedLabel;
    item.pathLabel->setObjectName("muted");
    item.pathLabel->setText("路径：—");
    lay->addWidget(item.pathLabel);

    item.rollbackHint = new QLabel;
    item.rollbackHint->setObjectName("attentionText");
    item.rollbackHint->setWordWrap(true);
    item.rollbackHint->hide();
    lay->addWidget(item.rollbackHint);

    auto *actions = new QHBoxLayout;
    actions->setSpacing(8);
    actions->addStretch(1);

    item.rollbackBtn = new QPushButton("回退");
    item.rollbackBtn->setObjectName("compactBtn");
    item.rollbackBtn->setMinimumWidth(72);
    item.rollbackBtn->setEnabled(false);
    item.rollbackBtn->setToolTip("仅在通过本页面更新后的 3 天内有效");

    item.updateBtn = new QPushButton(category == "cli" ? "更新" : "应用内更新");
    item.updateBtn->setObjectName("compactBtn");
    item.updateBtn->setMinimumWidth(84);
    item.updateBtn->setEnabled(false);

    actions->addWidget(item.rollbackBtn);
    actions->addWidget(item.updateBtn);
    lay->addLayout(actions);

    connect(item.updateBtn, &QPushButton::clicked, this, [this, id] {
        if (updateRequested) updateRequested(id);
    });
    connect(item.rollbackBtn, &QPushButton::clicked, this, [this, id, name] {
        const auto &c = cards[id];
        if (c.rollbackVersion.isEmpty()) return;
        const auto ret = QMessageBox::question(
            this,
            "确认回退版本",
            QString("确定要将 %1 回退至旧版本 v%2 吗？\n\n回退完成后将清除该次更新的回退备份。")
                .arg(name, c.rollbackVersion),
            QMessageBox::Yes | QMessageBox::No,
            QMessageBox::No);
        if (ret == QMessageBox::Yes && rollbackRequested) {
            rollbackRequested(id);
        }
    });

    cards.insert(id, item);
    return card;
}

void VersionsView::setState(const QJsonObject &payload) {
    if (payload.isEmpty()) return;
    loadedOnce = true;

    const bool checking = payload.value("checking").toBool();
    const auto summary = payload.value("summary").toObject();
    const int installed = summary.value("installed").toInt();
    const int total = summary.value("total").toInt();
    const int outdated = summary.value("outdated").toInt();
    const int rollbackCount = summary.value("rollback_available").toInt();
    const int activeJobs = summary.value("active_jobs").toInt();
    const double lastChecked = payload.value("last_checked_at").toDouble();

    activeWork = checking || activeJobs > 0;

    checkBtn->setEnabled(!checking);
    checkBtn->setText(checking ? "正在检测…" : "检测全部版本");

    if (checking) {
        BridgeUi::updateBadge(checkingBadge, "检测中", "info");
    } else if (activeJobs > 0) {
        BridgeUi::updateBadge(checkingBadge, QString("执行中 (%1)").arg(activeJobs), "warning");
    } else if (outdated > 0) {
        BridgeUi::updateBadge(checkingBadge, QString("%1 项可更新").arg(outdated), "warning");
    } else {
        BridgeUi::updateBadge(checkingBadge, "状态正常", "success");
    }

    const QString checkedStr = lastChecked > 0.0 ? ("  ·  上次检测 " + BridgeUi::formatTime(lastChecked)) : QString();
    summaryMeta->setText(
        QString("已安装 %1/%2  ·  可更新 %3  ·  可回退 %4（3 天内有效，超期自动清理）%5")
            .arg(installed).arg(total).arg(outdated).arg(rollbackCount).arg(checkedStr));

    for (const auto &val : payload.value("items").toArray()) {
        const auto obj = val.toObject();
        const QString id = obj.value("id").toString();
        if (!cards.contains(id)) continue;
        auto &card = cards[id];

        const bool isInstalled = obj.value("installed").toBool();
        const QString localVer = obj.value("local_version").toString();
        const QString remoteVer = obj.value("remote_version").toString();
        const QString remoteErr = obj.value("remote_error").toString();
        const QString path = obj.value("install_path").toString();
        const QString status = obj.value("status").toString();
        const bool pending = status == "pending";
        const bool localError = status == "error";
        const bool canUpdate = obj.value("can_update").toBool();
        const bool busy = obj.value("busy").toBool();
        const auto job = obj.value("job").toObject();
        const QString jobAction = job.value("action").toString();

        card.busy = busy;

        // Status badge
        if (busy) {
            BridgeUi::updateBadge(card.statusBadge, jobAction == "rollback" ? "回退中…" : "更新中…", "info");
        } else if (pending || localError) {
            BridgeUi::updateBadge(card.statusBadge, pending ? "待检测" : "检测失败", pending ? "" : "warning");
        } else if (!isInstalled) {
            BridgeUi::updateBadge(card.statusBadge, "未安装", "");
        } else if (status == "latest") {
            BridgeUi::updateBadge(card.statusBadge, "最新版", "success");
        } else if (status == "outdated") {
            BridgeUi::updateBadge(card.statusBadge, "可更新", "warning");
        } else if (status == "ahead") {
            BridgeUi::updateBadge(card.statusBadge, "高于远程", "info");
        } else {
            BridgeUi::updateBadge(card.statusBadge, "已安装", "info");
        }

        // Version comparison text
        QString localText = "未安装";
        if (pending) localText = "检测中…";
        else if (localError) localText = obj.value("local_error").toString();
        else if (isInstalled) localText = localVer.isEmpty() ? QString("已安装（版本未知）") : ("v" + localVer);
        QString remoteText;
        if (!remoteVer.isEmpty()) {
            remoteText = "v" + remoteVer;
        } else if (!remoteErr.isEmpty()) {
            remoteText = remoteErr;
        } else {
            remoteText = "未检测";
        }
        card.versionLabel->setText(QString("本地：%1   ·   远程：%2").arg(localText, remoteText));

        // Path text
        if (!path.isEmpty()) {
            card.pathLabel->setText("路径：" + path);
            card.pathLabel->setToolTip(path);
        } else {
            card.pathLabel->setText(pending || localError ? "路径：—" : "路径：未在本机检测到");
            card.pathLabel->setToolTip(obj.value("notes").toString());
        }

        // Rollback window
        const bool rbAvail = obj.value("rollback_available").toBool();
        const QString rbVer = obj.value("rollback_version").toString();
        const QString rbRemain = obj.value("rollback_remaining_text").toString();
        card.rollbackVersion = rbAvail ? rbVer : QString();
        if (rbAvail && !rbVer.isEmpty()) {
            card.rollbackHint->setText(QString("可回退至 v%1 · 剩余 %2 后自动清理旧版本").arg(rbVer, rbRemain));
            card.rollbackHint->show();
        } else {
            card.rollbackHint->hide();
        }

        // Buttons
        card.rollbackBtn->setEnabled(rbAvail && !busy);
        card.rollbackBtn->setText(rbAvail && !rbVer.isEmpty() ? QString("回退 v%1").arg(rbVer) : QString("回退"));
        card.rollbackBtn->setToolTip(
            rbAvail
                ? QString("回退至旧版本 v%1（剩余 %2 有效）").arg(rbVer, rbRemain)
                : QString("暂无可回退的旧版本（仅更新后 3 天内有效）"));

        if (canUpdate) {
            card.updateBtn->setEnabled(!busy);
            if (!isInstalled) {
                card.updateBtn->setText(busy ? "安装中…" : "安装");
                card.updateBtn->setObjectName("compactBtn");
            } else if (status == "outdated") {
                card.updateBtn->setText(busy ? "更新中…" : "立即更新");
                card.updateBtn->setObjectName("primary");
            } else {
                card.updateBtn->setText(busy ? "更新中…" : "重新更新");
                card.updateBtn->setObjectName("compactBtn");
            }
            card.updateBtn->style()->unpolish(card.updateBtn);
            card.updateBtn->style()->polish(card.updateBtn);
            card.updateBtn->setToolTip(
                status == "outdated"
                    ? QString("升级至最新版本 v%1（旧版本将保留 3 天供回退）").arg(remoteVer)
                    : QString("拉取最新版本（若版本变化将保留旧版本 3 天供回退）"));
        } else {
            card.updateBtn->setEnabled(false);
            card.updateBtn->setText("应用内更新");
            card.updateBtn->setObjectName("compactBtn");
            card.updateBtn->style()->unpolish(card.updateBtn);
            card.updateBtn->style()->polish(card.updateBtn);
            card.updateBtn->setToolTip("桌面客户端由其内置更新器管理");
        }
    }

    // Update log view when jobs or cleanup entries change
    const auto jobs = payload.value("jobs").toArray();
    const auto cleanedLog = payload.value("cleaned_log").toArray();
    QStringList lines;
    for (const auto &jv : jobs) {
        const auto j = jv.toObject();
        const QString ts = BridgeUi::formatTime(j.value("updated_at").toDouble());
        const QString line = QString("[%1] [%2] %3 — %4")
            .arg(ts, j.value("status").toString(), j.value("name").toString(), j.value("message").toString());
        lines.append(line);
        const QString detail = j.value("log").toString().trimmed();
        if (!detail.isEmpty() && j.value("status").toString() != "running") {
            lines.append("    " + detail.left(400).replace('\n', "\n    "));
        }
    }
    for (const auto &cv : cleanedLog) {
        const auto c = cv.toObject();
        const QString ts = BridgeUi::formatTime(c.value("cleaned_at").toDouble());
        lines.append(QString("[%1] [自动清理] %2 旧版本 v%3 已超过 3 天回退期，自动清理完成")
            .arg(ts, c.value("id").toString(), c.value("previous_version").toString()));
    }
    const QString sig = lines.join("\n");
    if (!sig.isEmpty() && sig != lastJobSignature) {
        lastJobSignature = sig;
        logView->setPlainText(sig);
    }
}

void VersionsView::appendLog(const QString &line) {
    const QString stamped = QString("[%1] %2")
        .arg(QDateTime::currentDateTime().toString("HH:mm:ss"), line);
    logView->appendPlainText(stamped);
}
