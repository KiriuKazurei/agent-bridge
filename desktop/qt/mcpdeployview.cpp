#include "mcpdeployview.h"
#include "bridgehelpers.h"
#include "theme.h"

ToggleSwitch::ToggleSwitch(QWidget *parent) : QAbstractButton(parent) {
    setCheckable(true);
    setCursor(Qt::PointingHandCursor);
    setFixedSize(46, 26);

    anim = new QVariantAnimation(this);
    anim->setDuration(140);
    anim->setEasingCurve(QEasingCurve::OutCubic);
    connect(anim, &QVariantAnimation::valueChanged, this, [this](const QVariant &v) {
        thumbPos = v.toReal();
        update();
    });
    connect(this, &QAbstractButton::toggled, this, [this](bool checked) {
        const qreal target = checked ? 1.0 : 0.0;
        anim->stop();
        anim->setStartValue(thumbPos);
        anim->setEndValue(target);
        anim->start();
    });
}

void ToggleSwitch::setCheckedAnimated(bool checked, bool animate) {
    const QSignalBlocker block(this);
    QAbstractButton::setChecked(checked);
    const qreal target = checked ? 1.0 : 0.0;
    if (!animate) {
        anim->stop();
        thumbPos = target;
        update();
        return;
    }
    if (!qFuzzyCompare(thumbPos, target)) {
        anim->stop();
        anim->setStartValue(thumbPos);
        anim->setEndValue(target);
        anim->start();
    }
}

void ToggleSwitch::enterEvent(QEnterEvent *event) {
    hovered = true;
    update();
    QAbstractButton::enterEvent(event);
}

void ToggleSwitch::leaveEvent(QEvent *event) {
    hovered = false;
    update();
    QAbstractButton::leaveEvent(event);
}

void ToggleSwitch::paintEvent(QPaintEvent *) {
    QPainter p(this);
    p.setRenderHint(QPainter::Antialiasing, true);
    if (!isEnabled()) p.setOpacity(0.5);

    const QRectF trackRect(1.0, 1.0, width() - 2.0, height() - 2.0);
    const qreal radius = trackRect.height() / 2.0;

    // Interpolate track color from dark gray to Ant Design primary blue
    const QColor offColor = hovered ? QColor("#4d4d4d") : QColor("#3c3c3c");
    const QColor onColor = hovered ? QColor("#3c9ae8") : QColor("#1677ff");
    QColor trackColor(
        qRound(offColor.red() + (onColor.red() - offColor.red()) * thumbPos),
        qRound(offColor.green() + (onColor.green() - offColor.green()) * thumbPos),
        qRound(offColor.blue() + (onColor.blue() - offColor.blue()) * thumbPos));

    p.setPen(QPen(thumbPos > 0.5 ? QColor("#3c9ae8") : QColor("#595959"), 1.0));
    p.setBrush(trackColor);
    p.drawRoundedRect(trackRect, radius, radius);

    // Thumb circle
    const qreal margin = 3.0;
    const qreal diameter = height() - margin * 2.0;
    const qreal x = margin + (width() - margin * 2.0 - diameter) * thumbPos;
    p.setPen(Qt::NoPen);
    p.setBrush(QColor("#ffffff"));
    p.drawEllipse(QRectF(x, margin, diameter, diameter));
}

McpDeployView::McpDeployView(QWidget *parent) : QWidget(parent) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(0, 8, 0, 0);
    root->setSpacing(12);

    // Header
    auto *header = new QHBoxLayout;
    auto *heading = new QLabel("一键部署 MCP");
    heading->setObjectName("taskHeading");
    auto *refreshBtn = new QPushButton("刷新状态");
    header->addWidget(heading, 1);
    header->addWidget(refreshBtn);
    root->addLayout(header);

    // Top server & handshake banner (no global deploy-all button)
    auto *banner = new QFrame;
    banner->setObjectName("onboardingCard");
    auto *bannerLayout = new QHBoxLayout(banner);
    bannerLayout->setContentsMargins(16, 14, 16, 14);
    bannerLayout->setSpacing(12);

    auto *infoCol = new QVBoxLayout;
    infoCol->setSpacing(4);
    auto *srvTitle = new QLabel("Agent Bridge MCP 服务（Stdio JSON-RPC）");
    srvTitle->setObjectName("timelineHeading");
    serverMeta->setObjectName("muted");
    serverMeta->setText("正在读取 MCP 服务信息…");
    infoCol->addWidget(srvTitle);
    infoCol->addWidget(serverMeta);

    probeResultBadge->setObjectName("statusBadge");
    probeResultBadge->hide();

    bannerLayout->addLayout(infoCol, 1);
    bannerLayout->addWidget(probeResultBadge);
    bannerLayout->addWidget(probeBtn);
    root->addWidget(banner);

    // 2x2 Grid of 4 independent toggle cards
    auto *grid = new QGridLayout;
    grid->setSpacing(12);
    grid->addWidget(buildCard("antigravity", "Antigravity"), 0, 0);
    grid->addWidget(buildCard("cursor", "Cursor"), 0, 1);
    grid->addWidget(buildCard("codex", "Codex"), 1, 0);
    grid->addWidget(buildCard("claude", "Claude Code"), 1, 1);
    root->addLayout(grid);

    // Operation receipt console
    auto *receiptTitle = new QLabel("部署回执与自检日志");
    receiptTitle->setObjectName("paneTitle");
    receiptView->setReadOnly(true);
    receiptView->setObjectName("consoleLog");
    receiptView->setPlaceholderText("拨动上方各端独立开关或点击「连通性自检」后，这里会显示详细配置结果与备份路径。");
    root->addWidget(receiptTitle);
    root->addWidget(receiptView, 1);

    connect(refreshBtn, &QPushButton::clicked, this, [this] { if (refreshRequested) refreshRequested(); });
    connect(probeBtn, &QPushButton::clicked, this, [this] { if (probeRequested) probeRequested(); });
}

QFrame *McpDeployView::buildCard(const QString &host, const QString &title) {
    auto *card = new QFrame;
    card->setObjectName("surfaceCard");
    auto *lay = new QVBoxLayout(card);
    lay->setContentsMargins(16, 14, 16, 14);
    lay->setSpacing(8);

    HostCard item;
    item.host = host;

    auto *top = new QHBoxLayout;
    top->setSpacing(8);
    auto *icon = new QLabel;
    icon->setPixmap(BridgeUi::brandPixmap(host, 26));
    auto *name = new QLabel(title);
    name->setObjectName("timelineHeading");
    item.cliBadge = BridgeUi::makeBadge("CLI 检测中", "");
    item.statusBadge = BridgeUi::makeBadge("检测中", "");
    item.toggle = new ToggleSwitch;
    item.toggle->setToolTip("开启：一键部署 " + title + " MCP；关闭：卸载 " + title + " MCP");

    top->addWidget(icon);
    top->addWidget(name);
    top->addSpacing(4);
    top->addWidget(item.cliBadge);
    top->addStretch(1);
    top->addWidget(item.statusBadge);
    top->addSpacing(4);
    top->addWidget(item.toggle);
    lay->addLayout(top);

    item.pathLabel = new ElidedLabel;
    item.pathLabel->setObjectName("muted");
    lay->addWidget(item.pathLabel);

    item.detailLabel = new QLabel("正在读取配置…");
    item.detailLabel->setObjectName("muted");
    item.detailLabel->setWordWrap(true);
    lay->addWidget(item.detailLabel);

    connect(item.toggle, &QAbstractButton::clicked, this, [this, host](bool targetOn) {
        if (busyHosts.contains(host)) return;
        if (targetOn) {
            if (installRequested) installRequested(host);
        } else {
            if (uninstallRequested) uninstallRequested(host);
        }
    });

    cards.insert(host, item);
    return card;
}

void McpDeployView::setHostBusy(const QString &host, bool busy, const QString &hint) {
    if (!cards.contains(host)) return;
    if (busy) busyHosts.insert(host);
    else busyHosts.remove(host);

    auto &card = cards[host];
    card.toggle->setEnabled(!busy);
    if (busy && !hint.isEmpty()) {
        BridgeUi::updateBadge(card.statusBadge, hint, "info");
        card.detailLabel->setText(hint + "…");
    }
}

void McpDeployView::setProbeBusy(bool busy) {
    probeBusy = busy;
    probeBtn->setEnabled(!busy);
    probeBtn->setText(busy ? "正在自检…" : "连通性自检 (Handshake)");
}

void McpDeployView::setState(const QJsonObject &mcp) {
    if (mcp.isEmpty()) return;
    const auto srv = mcp.value("server").toObject();
    serverMeta->setText(QString("版本 v%1  ·  协议 %2  ·  共 %3 个精简工具  ·  各端开关独立生效")
        .arg(srv.value("version").toString("2.0.0"),
             srv.value("protocol").toString("2024-11-05"))
        .arg(srv.value("tool_count").toInt(9)));

    for (const auto &val : mcp.value("hosts").toArray()) {
        const auto obj = val.toObject();
        const QString host = obj.value("host").toString();
        if (!cards.contains(host)) continue;
        auto &card = cards[host];

        const bool cliOk = obj.value("cli_available").toBool();
        BridgeUi::updateBadge(card.cliBadge, cliOk ? "CLI 就绪" : "MCP 模式", cliOk ? "info" : "");
        card.cliBadge->setToolTip(obj.value("cli_binary").toString());

        const QString cfgPath = obj.value("config_path").toString();
        card.pathLabel->setText("配置路径：" + cfgPath);
        card.pathLabel->setToolTip(cfgPath);

        // Do not overwrite an actively toggling host's switch while its request is in flight
        if (busyHosts.contains(host)) continue;

        const bool reg = obj.value("registered").toBool();
        const QString st = obj.value("status").toString();
        if (st == "invalid") {
            BridgeUi::updateBadge(card.statusBadge, "配置异常", "danger");
        } else if (reg) {
            BridgeUi::updateBadge(card.statusBadge, "已部署", "success");
        } else {
            BridgeUi::updateBadge(card.statusBadge, "未部署", "");
        }

        card.toggle->setEnabled(true);
        card.toggle->setCheckedAnimated(reg, card.toggle->isVisible());
        card.detailLabel->setText(obj.value("detail").toString());
    }
}

void McpDeployView::setReceipt(const QString &summary, const QJsonObject &payload, bool ok) {
    if (!summary.isEmpty()) {
        probeResultBadge->show();
        BridgeUi::updateBadge(probeResultBadge, summary, ok ? "success" : "danger");
    }
    const QString pretty = QString::fromUtf8(QJsonDocument(payload).toJson(QJsonDocument::Indented));
    receiptView->setPlainText(summary + "\n\n" + pretty);
}
