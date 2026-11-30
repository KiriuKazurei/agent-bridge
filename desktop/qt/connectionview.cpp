#include "connectionview.h"
#include "mcpview.h"
#include "elidedlabel.h"
#include "sessioncombobox.h"
#include "theme.h"

namespace {
class AccessSwitch : public QAbstractButton {
protected:
    void paintEvent(QPaintEvent *) override {
        QPainter painter(this);
        painter.setRenderHint(QPainter::Antialiasing);
        const QRectF track((width() - 50) / 2.0, (height() - 24) / 2.0, 50, 24);
        if (hasFocus()) {
            painter.setPen(QPen(QColor(Theme::primary), 2));
            painter.setBrush(Qt::NoBrush);
            painter.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 15, 15);
        }
        painter.setPen(QColor(Theme::connector));
        painter.setBrush(QColor(isChecked() ? (isEnabled() ? "#1668dc" : "#294665") : Theme::selected));
        painter.drawRoundedRect(track, 12, 12);
        if (!property("accessKnown").toBool()) {
            painter.setPen(QColor(Theme::secondary));
            painter.drawText(track, Qt::AlignCenter, "—");
            return;
        }
        painter.setPen(Qt::NoPen);
        painter.setBrush(QColor(isEnabled() ? Theme::text : Theme::secondary));
        painter.drawEllipse(QRectF(isChecked() ? track.right() - 21 : track.left() + 3, track.top() + 3, 18, 18));
        painter.setPen(QColor(isEnabled() ? Theme::text : Theme::secondary));
        const QRectF label(isChecked() ? track.left() + 4 : track.left() + 20, track.top(), 26, 24);
        painter.drawText(label, Qt::AlignCenter, isChecked() ? "开" : "关");
    }
public:
    AccessSwitch() {
        setObjectName("agentAccessSwitch");
        setCheckable(true);
        setFocusPolicy(Qt::StrongFocus);
        setMinimumSize(58, 36);
        setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Fixed);
        setCursor(Qt::PointingHandCursor);
    }
    QSize sizeHint() const override { return {58, 36}; }
};

QString replyMessage(const QJsonObject &value, const QString &fallback) {
    const auto error = value.value("error");
    if (error.isObject()) return error.toObject().value("message").toString(fallback);
    return value.value("message").toString(error.toString(fallback));
}
QString stateName(const QString &value) {
    static const QMap<QString, QString> names{{"connected", "已连接"}, {"stale", "状态过期"}, {"offline", "未连接"},
        {"invalid", "心跳异常"}, {"stopping", "已停止"}, {"clock_skew", "时钟异常"}, {"unverified", "未验证"}, {"observed", "会话已识别"},
        {"ready", "路由就绪"}, {"unconfigured", "待配置"}, {"session_missing", "会话未连接"}, {"cooldown", "模型退避"},
        {"idle", "空闲"}, {"working", "执行中"}, {"running", "执行中"}, {"blocked", "阻塞"}, {"awaiting_approval", "等待审批"},
        {"accepted", "已验收"}, {"completed", "待验收"}, {"failed", "失败"}, {"cancelled", "已取消"},
        {"aborted", "已中止"}, {"archived", "已归档"}, {"unknown", "状态待确认"}};
    return names.value(value, value);
}
QString harnessStatus(const QJsonObject &group) {
    if (group.value("plugin_status").isString()) return "插件" + stateName(group.value("plugin_status").toString());
    const auto status = group.value("status").toString();
    return status == "connected" && group.value("source") == "adapter_probe" ? QString("执行器可用") : stateName(status);
}
QString timestamp(const QJsonValue &value) {
    return value.isDouble() && value.toDouble() > 0
        ? QDateTime::fromMSecsSinceEpoch(qRound64(value.toDouble() * 1000)).toString("MM-dd HH:mm:ss") : "未记录";
}
QString sessionStatus(const QJsonObject &session, const QJsonObject &group, double checked, double now) {
    const auto status = session.value("connection_status").toString();
    if (session.value("source") == "plugin_heartbeat") return group.value("plugin_status").toString(group.value("status").toString());
    if (status == "connected" && (now - checked >= 10 ||
        now - session.value("last_seen").toDouble() >= session.value("evidence_ttl_seconds").toDouble(10))) return "stale";
    return status;
}
QIcon harnessIcon(const QString &harness) {
    const auto name = QMap<QString, QString>{{"codex", "openai"}, {"claude", "claude-color"}, {"claudecode", "claude-color"},
        {"claude-code", "claude-color"}, {"cursor", "cursor"}, {"dsh", "dsh"}, {"antigravity", "antigravity"}}.value(harness);
    if (name.isEmpty()) return Theme::icon("apartment");
    QFile file(":/icons/brands/" + name + ".svg"); file.open(QIODevice::ReadOnly); auto data = file.readAll(); data.replace("currentColor", Theme::text);
    QSvgRenderer renderer(data); QIcon icon;
    for (qreal dpi : {1.0, 1.25, 1.5, 2.0, 2.5, 3.0}) {
        QPixmap pixels(qRound(28 * dpi), qRound(28 * dpi)); pixels.setDevicePixelRatio(dpi); pixels.fill(Qt::transparent);
        QPainter painter(&pixels); renderer.render(&painter, QRectF(0, 0, 28, 28)); painter.end(); icon.addPixmap(pixels);
    }
    return icon;
}
}

ConnectionView::ConnectionView(QWidget *parent) : QWidget(parent), mcpDialog(new McpView(this)) {
    mcpDialog->updateRequested = [this](const QString &host) { toggleAccess(host, true); };
    mcpDialog->toolRequested = [this](const QByteArray &route) { runMcpTool(route); };
    auto *layout = new QVBoxLayout(this); layout->setContentsMargins(0, 10, 0, 0); layout->setSpacing(10);
    auto *heading = new QLabel("Agent 接入"); heading->setObjectName("taskHeading"); layout->addWidget(heading);
    auto *toolbar = new QHBoxLayout; observation->setObjectName("muted"); observation->setWordWrap(true); toolbar->addWidget(observation, 1);
    bridge->setObjectName("primary");
    bridge->setText("绑定会话");
    bridge->setToolTip("连接 Codex 与 DSH，选择两个项目会话与执行模型");
    codexConfig->setText("模型配置");
    codexConfig->setToolTip("配置当前项目的 Codex 执行模型");
    bridge->setParent(this); bridge->hide();
    codexConfig->setParent(this); codexConfig->hide();
    auto *mcpTools = new QPushButton("MCP 工具");
    toolbar->addWidget(mcpTools);
    toolbar->addWidget(refresh); toolbar->addWidget(probe); layout->addLayout(toolbar);
    connect(mcpTools, &QPushButton::clicked, this, [this]() { openMcp(); });
    connect(codexConfig, &QPushButton::clicked, this, [this]() { selectCodexModel(); });
    connect(bridge, &QPushButton::clicked, this, [this]() { selectBridge(); });
    auto *help = new QLabel("使用滑块注册或移除 Conductor MCP，选择 Agent 查看项目会话。");
    help->setWordWrap(true); help->setObjectName("muted"); layout->addWidget(help);
    harnessGrid->setContentsMargins(6, 4, 6, 4); harnessGrid->setVerticalSpacing(3);
    harnessGrid->setColumnStretch(0, 1);
    auto *list = new QScrollArea;
    list->setObjectName("agentAccessList");
    list->setWidgetResizable(true);
    list->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    list->setMinimumHeight(172);
    list->setMaximumHeight(305);
    list->setWidget(harnesses);
    layout->addWidget(list, 3);
    accessFeedback->setObjectName("muted");
    accessFeedback->setTextFormat(Qt::PlainText);
    accessFeedback->setWordWrap(true);
    accessFeedback->hide();
    layout->addWidget(accessFeedback);
    progress->setRange(0, 0); progress->setTextVisible(false); progress->setFixedHeight(3); progress->hide(); layout->addWidget(progress);
    auto *sessionBar = new QHBoxLayout; sessionHeading->setObjectName("paneTitle"); sessionBar->addWidget(sessionHeading, 1);
    search->setPlaceholderText("搜索会话标题或 ID"); search->setAccessibleName("搜索当前应用的会话"); search->setClearButtonEnabled(true); search->setMaximumWidth(300); sessionBar->addWidget(search); layout->addLayout(sessionBar);
    connect(search, &QLineEdit::textChanged, this, [this]() { render(); });
    empty->setObjectName("emptyState"); empty->setWordWrap(true); empty->hide(); layout->addWidget(empty);
    agents->setHeaderLabels({"会话 / 标识", "连接状态", "执行状态", "关联任务"}); agents->setRootIsDecorated(false);
    agents->setMinimumHeight(124);
    agents->setUniformRowHeights(true); agents->setWordWrap(false); agents->setTextElideMode(Qt::ElideRight);
    agents->setSelectionMode(QAbstractItemView::SingleSelection); agents->setAccessibleName("Harness 会话列表");
    agents->header()->setStretchLastSection(false); agents->header()->setSectionResizeMode(0, QHeaderView::Stretch);
    agents->setColumnWidth(1, 100); agents->setColumnWidth(2, 100); agents->setColumnWidth(3, 80);
    detail->setReadOnly(true); detail->setLineWrapMode(QPlainTextEdit::WidgetWidth); detail->setAccessibleName("连接状态与证据详情");
    auto *split = new QSplitter(Qt::Vertical); split->setChildrenCollapsible(false); split->addWidget(agents); split->addWidget(detail); split->setSizes({240, 280}); layout->addWidget(split, 3);
    verification->setWordWrap(true); verification->setTextFormat(Qt::PlainText); verification->setObjectName("muted");
    verification->setText("尚未主动验证。心跳只确认插件与项目通道；模型可用性需要独立验收。"); layout->addWidget(verification);
    connect(agents, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) { if (item) selected = item->data(0, Qt::UserRole).toString(); showDetail(); });
    connect(agents, &QTreeWidget::itemDoubleClicked, this, [this](QTreeWidgetItem *item) {
        auto *dialog = new QDialog(this); dialog->setAttribute(Qt::WA_DeleteOnClose); dialog->setWindowTitle("会话详情"); dialog->resize(700, 480);
        dialog->setObjectName("liveSessionDetail");
        dialog->setProperty("harness", selectedHarness);
        dialog->setProperty("sessionId", item->data(0, Qt::UserRole).toString());
        auto *body = new QVBoxLayout(dialog); auto *record = new QPlainTextEdit; record->setReadOnly(true); body->addWidget(record);
        updateSessionDialogs();
        auto *close = new QDialogButtonBox(QDialogButtonBox::Close); connect(close, &QDialogButtonBox::rejected, dialog, &QDialog::close); body->addWidget(close); dialog->show();
    });
    connect(refresh, &QPushButton::clicked, this, [this]() {
        if (!request || busy) return;
        reloadAccess(false);
        reloadAccess(true);
        request("GET", "/api/connections", {}, [this](const QJsonObject &value) {
            if (value.contains("error")) unavailable(value.value("message").toString(value.value("error").toString()));
            else updateState(value);
        });
    });
    connect(probe, &QPushButton::clicked, this, [this]() { verify(); });
    auto *timer = new QTimer(this); connect(timer, &QTimer::timeout, this, [this]() { if (!snapshot.isEmpty() && (isVisible() || !findChildren<QDialog *>("liveSessionDetail").isEmpty())) render(); }); timer->start(1000);
}

void ConnectionView::showEvent(QShowEvent *event) {
    QWidget::showEvent(event);
    reloadAccess(false);
    reloadAccess(true);
}

QJsonObject ConnectionView::accessEntry(const QString &host) const {
    const bool dsh = host == "dsh";
    for (const auto &value : (dsh ? dshProfiles : mcpHosts)) {
        const auto entry = value.toObject();
        if (dsh ? entry.value("profile").toString() == dshProfile : entry.value("host").toString() == host) return entry;
    }
    return {};
}

void ConnectionView::updateAccessSwitches() {
    if (chooseProfile) {
        const bool multiple = dshProfiles.size() > 1;
        chooseProfile->setVisible(multiple);
        chooseProfile->setEnabled(!accessPending.contains("dsh") && !accessErrors.contains("dsh"));
        chooseProfile->setToolTip(dshProfile.isEmpty() ? QString("选择要管理的 DSH Profile") : dshProfile);
    }
    for (auto i = accessSwitches.cbegin(); i != accessSwitches.cend(); ++i) {
        const bool dsh = i.key() == "dsh";
        const QString kind = dsh ? "dsh" : "mcp";
        const auto entry = accessEntry(i.key());
        const bool checked = entry.value("registered").toBool() && (!dsh || entry.value("installed").toBool());
        const bool blocked = entry.isEmpty() || entry.value("status") == "invalid" || entry.contains("error")
            || (dsh && (entry.value("recovery_pending").toBool() || (entry.value("registered").toBool() && !checked)));
        const bool pending = accessPending.contains(kind);
        auto *control = i.value();
        if (!dsh) {
            control->setVisible(!entry.isEmpty());
            mcpDetails.value(i.key())->setVisible(!entry.isEmpty());
        }
        const bool known = !blocked && !accessErrors.contains(kind);
        control->setChecked(known && checked);
        control->setEnabled(known && !pending);
        control->setProperty("accessKnown", known);
        control->update();
        QString hint;
        if (pending) hint = "正在读取或保存接入配置";
        else if (accessErrors.contains(kind)) hint = accessErrors.value(kind);
        else if (dsh && entry.isEmpty()) hint = dshProfiles.isEmpty() ? "尚未发现 DSH Profile" : "请先选择 DSH Profile";
        else if (blocked) hint = dsh ? "请在插件管理中检查 Profile 和恢复状态" : entry.value("detail").toString("接入状态待读取");
        else if (dsh) hint = (checked ? "移除 Profile 的 Conductor 插件" : "为 Profile 安装 Conductor 插件") + QString("\n") + dshProfile;
        else hint = (checked ? "从宿主移除 Conductor MCP 注册" : "在宿主注册 Conductor MCP") + QString("\n") + entry.value("config_path").toString();
        control->setToolTip(hint);
        control->setAccessibleDescription(hint);
    }
    if (mcpDialog->isVisible()) {
        const auto host = mcpDialog->selectedHost();
        mcpDialog->setContext(mcpServer, host.isEmpty() ? QJsonObject{} : accessEntry(host),
                              accessPending.contains("mcp"), accessErrors.value("mcp"));
    }
}

void ConnectionView::openMcp(const QString &host) {
    mcpDialog->openHost(host);
    mcpDialog->show();
    updateAccessSwitches();
    reloadAccess(false);
}

void ConnectionView::runMcpTool(const QByteArray &route) {
    const QString kind = "mcp";
    if (!request || accessPending.contains(kind)) return;
    const bool probeOnly = route == "/api/mcp/probe";
    const QJsonObject body = probeOnly ? QJsonObject{} : QJsonObject{{"request_id", QUuid::createUuid().toString(QUuid::WithoutBraces)}};
    accessPending.insert(kind);
    updateAccessSwitches();
    mcpDialog->setReceipt(probeOnly ? "正在检查本地 MCP 握手…" : "正在更新已注册宿主的 MCP 代次…");
    request("POST", route, body, [this, kind, probeOnly](const QJsonObject &result) {
        accessPending.remove(kind);
        const auto message = result.contains("error") || (probeOnly && !result.value("ok").toBool())
            ? replyMessage(result, "MCP 操作失败")
            : probeOnly ? QString("MCP 握手自检通过 · %1 ms · %2 个工具")
                .arg(result.value("latency_ms").toDouble(), 0, 'f', 1).arg(result.value("tool_count").toInt())
            : QString("MCP 重载请求已写入，宿主重新读取配置后生效。");
        mcpDialog->setReceipt(message, result);
        if (probeOnly) updateAccessSwitches();
        else reloadAccess(false);
    });
}

void ConnectionView::reloadAccess(bool dsh) {
    const QString kind = dsh ? "dsh" : "mcp";
    if (!request || accessPending.contains(kind)) return;
    accessPending.insert(kind);
    request("GET", dsh ? "/api/plugins" : "/api/mcp/status", {}, [this, dsh, kind](const QJsonObject &result) {
        accessPending.remove(kind);
        const auto entries = result.value(dsh ? "plugins" : "hosts");
        if (!entries.isArray()) accessErrors.insert(kind, replyMessage(result, "接入状态读取失败，请刷新状态"));
        else {
            accessErrors.remove(kind);
            if (dsh) {
                dshProfiles = entries.toArray();
                if (dshProfiles.size() == 1) dshProfile = dshProfiles.first().toObject().value("profile").toString();
                else if (accessEntry("dsh").isEmpty()) dshProfile.clear();
            } else {
                mcpServer = result.value("server").toObject();
                mcpHosts = entries.toArray();
            }
        }
        if (dsh) updateAccessSwitches();
        else render();
    });
    updateAccessSwitches();
}

void ConnectionView::selectAccessProfile() {
    QStringList choices;
    int current = 0;
    for (const auto &item : dshProfiles) {
        const auto entry = item.toObject();
        const auto path = entry.value("profile").toString();
        if (path == dshProfile) current = choices.size();
        choices << entry.value("name").toString() + " · " + path;
    }
    if (choices.isEmpty()) return;
    bool accepted = false;
    const auto picked = QInputDialog::getItem(this, "选择 DSH Profile", "将接入配置写入所选 Profile",
                                              choices, current, false, &accepted);
    if (!accepted) return;
    const auto index = choices.indexOf(picked);
    if (index < 0 || index >= dshProfiles.size()) return;
    dshProfile = dshProfiles.at(index).toObject().value("profile").toString();
    updateAccessSwitches();
}

void ConnectionView::toggleAccess(const QString &host, bool enabled) {
    const bool dsh = host == "dsh";
    const QString kind = dsh ? "dsh" : "mcp";
    const auto entry = accessEntry(host);
    if (!request || entry.isEmpty() || accessPending.contains(kind)) { updateAccessSwitches(); return; }
    const QByteArray route = dsh ? "/api/plugins/manage" : enabled ? "/api/mcp/install" : "/api/mcp/uninstall";
    const QJsonObject body = dsh ? QJsonObject{{"profile", dshProfile}, {"action", enabled ? "install" : "remove"}}
                                 : QJsonObject{{"host", host}};
    accessPending.insert(kind);
    updateAccessSwitches();
    const auto progressText = host + QString(enabled ? " · 正在写入接入配置…" : " · 正在移除接入配置…");
    accessFeedback->setText(progressText);
    accessFeedback->show();
    if (!dsh && mcpDialog->isVisible()) mcpDialog->setReceipt(progressText);
    request("POST", route, body, [this, dsh, kind, host, enabled](const QJsonObject &result) {
        accessPending.remove(kind);
        const auto status = result.value("status").toString();
        const bool successful = !result.contains("error") && (dsh ? result.value("ok").toBool()
            : enabled ? status == "registered" : status == "removed" || status == "not_registered");
        const auto message = successful && !dsh
            ? QString("接入配置已保存，宿主重新读取 MCP 配置后生效。")
            : replyMessage(result, successful ? QString("接入配置已保存。") : QString("接入配置写入失败"));
        accessFeedback->setText(host + " · " + message);
        if (!dsh && mcpDialog->isVisible()) mcpDialog->setReceipt(message, result);
        reloadAccess(dsh);
    });
}

void ConnectionView::updateState(const QJsonObject &value) {
    if (value.isEmpty() || value.value("checked_at").toDouble() < snapshot.value("checked_at").toDouble()) return;
    snapshot = value; render();
}
void ConnectionView::setProjectRoutes(const QJsonObject &value) {
    if (codexRoute == value) return;
    codexRoute = value;
    if (!snapshot.isEmpty()) render();
}
void ConnectionView::unavailable(const QString &reason) {
    snapshot = {}; groups.clear(); sessionRowsSignature.clear(); QSignalBlocker block(agents); agents->clear(); updateSessionDialogs(); detail->setPlainText("连接状态暂不可用\n" + reason);
    empty->hide();
    observation->setText("服务状态无法读取；不沿用上次的已连接状态。");
    for (auto *tile : tiles) { tile->findChild<QLabel *>("dot")->setStyleSheet("background:#595959; border-radius:4px;");
        static_cast<ElidedLabel *>(tile->findChild<QLabel *>("count"))->setText("状态不可用"); tile->setAccessibleDescription("服务不可达，在线情况未确认"); tile->setToolTip("服务不可达，在线情况未确认"); }
}
void ConnectionView::render() {
    const auto now = QDateTime::currentMSecsSinceEpoch() / 1000.0;
    const auto checked = snapshot.value("checked_at").toDouble();
    if (!snapshot.isEmpty())
        observation->setText("自动观察 · 最近读取 " + timestamp(snapshot.value("checked_at")) + (now - checked >= 10 ? " · 读取已过期" : ""));
    else if (observation->text().isEmpty()) observation->setText("等待项目会话状态…");
    groups.clear();
    for (const auto &value : snapshot.value("agents").toArray()) {
        auto item = value.toObject(); auto state = item.value("status").toString();
        const auto ttl = item.value("evidence_ttl_seconds").toDouble(10);
        if (state == "connected" && (now - checked >= 10 || now - item.value("last_seen").toDouble() >= ttl)) {
            state = "stale"; item.insert("detail", "观察证据已过期，请刷新或主动验证后判断。");
        }
        item.insert("status", state);
        const auto kind = item.value("kind").toString();
        const auto key = (kind == "controller" || kind == "executor")
            ? (item.value("id") == "dsh:desktop" ? QString("dsh") : item.value("harness").toString())
            : QString("conductor");
        auto group = groups.value(key, item); auto sessions = group.value("sessions").toArray();
        if (groups.contains(key)) {
            for (const auto &session : item.value("sessions").toArray()) sessions.append(session);
            const QMap<QString, int> priority{{"connected", 5}, {"observed", 4}, {"stale", 3}, {"offline", 2}, {"unverified", 1}};
            if (priority.value(state) > priority.value(group.value("status").toString())) group = item;
        }
        auto plugin = groups.value(key).value("plugin_status");
        auto route = groups.value(key).value("route");
        if (item.value("id") == "dsh:desktop") {
            plugin = state;
            route = item.value("route");
        }
        if (plugin.isString()) group.insert("plugin_status", plugin);
        if (route.isObject()) group.insert("route", route);
        group.insert("sessions", sessions); groups.insert(key, group);
    }
    for (const auto &value : mcpHosts) {
        const auto entry = value.toObject();
        const auto host = entry.value("host").toString();
        if (!host.isEmpty() && !groups.contains(host))
            groups.insert(host, QJsonObject{{"label", entry.value("label")}, {"status", "unverified"},
                                           {"detail", "尚未发现该宿主的项目会话。"}});
    }
    const QMap<QString, QString> names{{"conductor", "Conductor"}, {"dsh", "DSH"}, {"codex", "Codex"}, {"cursor", "Cursor"}, {"antigravity", "Antigravity"}, {"claude", "Claude Code"}, {"claudecode", "Claude Code"}, {"claude-code", "Claude Code"}};
    QStringList order{"codex", "dsh", "cursor", "antigravity", "conductor"};
    for (const auto &key : groups.keys()) if (!order.contains(key)) order.append(key);
    int position = 0;
    for (const auto &key : order) {
        if (!groups.contains(key)) continue;
        const auto group = groups.value(key);
        const auto registration = key == "dsh" ? QJsonObject{} : accessEntry(key);
        const auto label = names.value(key, registration.value("label").toString(group.value("label").toString(key)));
        auto *tile = tiles.value(key);
        if (!tile) {
            tile = new QToolButton; tile->setObjectName("harnessTile"); tile->setCheckable(true); tile->setMinimumHeight(54); tile->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
            auto *row = new QHBoxLayout(tile); row->setContentsMargins(10, 8, 10, 8); row->setSpacing(10);
            auto *logo = new QLabel; logo->setPixmap(harnessIcon(key).pixmap(QSize(28, 28), devicePixelRatioF())); logo->setFixedSize(28, 28);
            auto *name = new QLabel(label); name->setStyleSheet("font-size:15px; font-weight:600;");
            name->setTextFormat(Qt::PlainText);
            auto *dot = new QLabel; dot->setObjectName("dot"); dot->setFixedSize(8, 8);
            auto *count = new ElidedLabel; count->setObjectName("count"); count->setStyleSheet("color:#a6a6a6;");
            auto *statusRow = new QHBoxLayout; statusRow->addWidget(dot); statusRow->addWidget(count, 1);
            auto *identity = new QVBoxLayout; identity->setSpacing(2); identity->addWidget(name); identity->addLayout(statusRow);
            for (auto *label : {logo, name, dot, static_cast<QLabel *>(count)}) label->setAttribute(Qt::WA_TransparentForMouseEvents);
            row->addWidget(logo);
            row->addLayout(identity, 2);
            auto *model = new ElidedLabel; model->setObjectName("routeModel"); model->setAttribute(Qt::WA_TransparentForMouseEvents);
            model->setStyleSheet("color:#a6a6a6;");
            row->addWidget(model, 1);
            auto *actions = new QWidget;
            actions->setObjectName("accessActions");
            actions->setFixedWidth(244);
            auto *actionRow = new QHBoxLayout(actions);
            actionRow->setContentsMargins(0, 0, 0, 0);
            actionRow->addStretch();
            if (key == "codex") { actionRow->addWidget(codexConfig); codexConfig->show(); }
            else if (key == "dsh") {
                actionRow->addWidget(bridge);
                bridge->show();
                chooseProfile = new QPushButton("Profile");
                chooseProfile->setAccessibleName("选择 DSH Profile");
                chooseProfile->hide();
                actionRow->addWidget(chooseProfile);
                connect(chooseProfile, &QPushButton::clicked, this, [this]() { selectAccessProfile(); });
            }
            row->addWidget(actions);
            tiles.insert(key, tile);
            connect(tile, &QToolButton::clicked, this, [this, key]() { selectedHarness = key; selected.clear(); QSignalBlocker block(search); search->clear(); render(); });
        }
        if (!accessSwitches.contains(key) && (key == "dsh" || !registration.isEmpty())) {
            auto *actions = tile->findChild<QWidget *>("accessActions")->layout();
            if (key != "dsh") {
                auto *details = new QPushButton("MCP 详情");
                details->setObjectName("agentMcpHostDetails");
                details->setProperty("host", key);
                details->setAccessibleName(label + " MCP 详情");
                connect(details, &QPushButton::clicked, this, [this, key]() { openMcp(key); });
                actions->addWidget(details);
                mcpDetails.insert(key, details);
            }
            auto *control = new AccessSwitch;
            control->setAccessibleName(label + (key == "dsh" ? " 插件接入开关" : " MCP 注册开关"));
            connect(control, &QAbstractButton::clicked, this, [this, key](bool enabled) { toggleAccess(key, enabled); });
            actions->addWidget(control);
            accessSwitches.insert(key, control);
        }
        tile->show();
        if (harnessGrid->itemAtPosition(position, 0) == nullptr || harnessGrid->itemAtPosition(position, 0)->widget() != tile)
            harnessGrid->addWidget(tile, position, 0);
        ++position;
        const auto status = group.value("status").toString();
        tile->findChild<QLabel *>("dot")->setStyleSheet(QString("background:%1; border-radius:4px;").arg(status == "connected" ? Theme::success : status == "unverified" || status == "observed" ? Theme::connector : Theme::warning));
        const auto connection = harnessStatus(group);
        const auto mcpLabel = registration.isEmpty() ? QString() : accessErrors.contains("mcp") ? QString(" · MCP 状态不可用")
            : registration.value("status") == "invalid" ? QString(" · MCP 配置异常")
            : registration.value("registered").toBool() ? QString(" · MCP 已注册") : QString(" · MCP 未注册");
        const auto sessionCount = key == "conductor" ? QString() : QString(" · %1 个会话").arg(group.value("sessions").toArray().size());
        static_cast<ElidedLabel *>(tile->findChild<QLabel *>("count"))->setText(connection + sessionCount + mcpLabel);
        const auto route = group.value("route").toObject();
        const auto model = key == "codex" ? codexRoute.value("default_model").toString() : route.value("model").toString();
        const auto provider = key == "codex" ? codexRoute.value("default_provider").toString() : route.value("provider").toString();
        const auto modelText = model.isEmpty() ? (key == "codex" ? QString("使用 Codex 默认模型") : key == "dsh" ? QString("待配置执行路由") : QString())
            : (provider.isEmpty() ? model : provider + " / " + model);
        auto *modelLabel = static_cast<ElidedLabel *>(tile->findChild<QLabel *>("routeModel"));
        modelLabel->setText(modelText);
        if (key == "dsh" && group.value("plugin_status").isString()) {
            const auto plugin = group.value("plugin_status").toString();
            tile->findChild<QLabel *>("dot")->setStyleSheet(QString("background:%1; border-radius:4px;").arg(
                plugin == "connected" ? Theme::success : Theme::warning));
        }
        tile->setAccessibleDescription({});
        tile->setChecked(selectedHarness == key); tile->setToolTip(label + " · " + connection + mcpLabel + "\n" + group.value("detail").toString() + "\n点击查看会话");
        tile->setAccessibleName(label + " · " + connection + mcpLabel + " · 点击查看会话");
    }
    for (auto iterator = tiles.cbegin(); iterator != tiles.cend(); ++iterator) if (!groups.contains(iterator.key())) iterator.value()->hide();
    updateAccessSwitches();
    const auto group = groups.value(selectedHarness); const auto sessions = group.value("sessions").toArray();
    if (!busy) {
        const bool supported = QStringList{"dsh", "codex", "cursor", "pi", "workbuddy"}.contains(selectedHarness);
        probe->setEnabled(supported);
        probe->setText(supported ? "验证 " + names.value(selectedHarness, selectedHarness) + " 状态" : "本地服务已响应");
    }
    sessionHeading->setText(names.value(selectedHarness, group.value("label").toString(selectedHarness)) + " · " + harnessStatus(group)
        + QString(" · %1 个会话").arg(sessions.size()));
    const auto query = search->text().trimmed();
    QJsonArray statuses;
    for (const auto &item : sessions) statuses.append(sessionStatus(item.toObject(), group, checked, now));
    const auto signature = QJsonDocument(QJsonArray{selectedHarness, query, sessions, statuses}).toJson(QJsonDocument::Compact);
    if (sessionRowsSignature == signature) { showDetail(); updateSessionDialogs(); return; }
    sessionRowsSignature = signature;
    const int scroll = agents->verticalScrollBar()->value();
    QSignalBlocker block(agents); agents->clear();
    QTreeWidgetItem *preferred = nullptr; int preferredScore = -1;
    for (const auto &value : sessions) {
        const auto session = value.toObject(); const auto status = sessionStatus(session, group, checked, now);
        if (!query.isEmpty() && !session.value("title").toString().contains(query, Qt::CaseInsensitive)
                && !session.value("session_id").toString().contains(query, Qt::CaseInsensitive)) continue;
        const auto sessionId = session.value("session_id").toString();
        const auto title = session.value("title").toString().isEmpty() ? sessionId : session.value("title").toString()
            + (session.value("title").toString() != sessionId ? " · " + sessionId.left(8) + "…" + sessionId.right(6) : QString());
        const auto origin = session.value("dispatch_source").toObject();
        const auto sourceLabel = origin.value("host").toString().isEmpty() ? QString() : " · " + origin.value("host").toString().toUpper() + " 派发 · " + origin.value("task_id").toString();
        auto *row = new QTreeWidgetItem(agents, {title + (session.value("bound").toBool() ? " · 当前绑定" : "") + sourceLabel, stateName(status),
            session.value("state").toString().isEmpty() ? QString("未上报") : stateName(session.value("state").toString()), QString::number(session.value("tasks").toArray().size())});
        row->setData(0, Qt::UserRole, session.value("session_id").toString());
        row->setForeground(1, QColor(status == "connected" ? Theme::success : status == "unverified" || status == "observed" ? Theme::secondary : Theme::warning));
        for (int column = 0; column < 4; ++column) row->setToolTip(column, session.value("session_id").toString() + "\n" + row->text(column));
        if (session.value("session_id").toString() == selected) agents->setCurrentItem(row);
        const int score = session.value("bound").toBool() ? 5 : status == "connected" && session.value("state") == "working" ? 4 : status == "connected" ? 3 : session.value("native_verified").toBool() ? 2 : 0;
        if (score > preferredScore) { preferred = row; preferredScore = score; }
    }
    if (!agents->currentItem() && preferred) { agents->setCurrentItem(preferred); selected = preferred->data(0, Qt::UserRole).toString(); }
    agents->verticalScrollBar()->setValue(scroll);
    empty->setVisible(agents->topLevelItemCount() == 0);
    empty->setText(!search->text().trimmed().isEmpty() ? "没有匹配的会话。请尝试其他标题或 ID，或清除搜索。"
        : selectedHarness == "conductor" ? "本地服务已响应。选择 Codex 或 DSH 可查看各自的会话。" : "尚未发现该应用的会话。请在对应应用中打开当前项目，然后刷新状态。");
    showDetail();
    updateSessionDialogs();
}

void ConnectionView::showDetail() {
    const auto group = groups.value(selectedHarness);
    const auto text = agents->currentItem()
        ? sessionDetail(selectedHarness, agents->currentItem()->data(0, Qt::UserRole).toString())
        : group.value("label").toString() + "\n" + group.value("detail").toString()
            + (search->text().trimmed().isEmpty() ? "\n尚未上报会话。\n" : "\n没有匹配的会话，请清除搜索或更换关键词。\n")
            + group.value("route").toObject().value("detail").toString();
    updateDetail(detail, text);
}

void ConnectionView::updateDetail(QPlainTextEdit *view, const QString &text) {
    if (view->toPlainText() == text) return;
    const auto scroll = view->verticalScrollBar()->value();
    view->setPlainText(text);
    view->verticalScrollBar()->setValue(scroll);
}

void ConnectionView::updateSessionDialogs() {
    for (auto *dialog : findChildren<QDialog *>("liveSessionDetail")) {
        updateDetail(dialog->findChild<QPlainTextEdit *>(),
                     sessionDetail(dialog->property("harness").toString(), dialog->property("sessionId").toString()));
    }
}

QString ConnectionView::sessionDetail(const QString &harness, const QString &id) const {
    const auto group = groups.value(harness);
    const auto route = group.value("route").toObject();
    for (const auto &value : group.value("sessions").toArray()) {
        const auto item = value.toObject(); if (item.value("session_id").toString() != id) continue;
        const auto status = sessionStatus(item, group, snapshot.value("checked_at").toDouble(), QDateTime::currentMSecsSinceEpoch() / 1000.0);
        const auto state = item.value("state").toString();
        QStringList lines{"会话：" + id, "所属 Harness：" + harnessStatus(group) + " · " + group.value("detail").toString(),
            "当前状态：" + stateName(status), "执行状态：" + (state.isEmpty() ? QString("未上报") : stateName(state)),
            "证据来源：" + (item.value("source") == "plugin_heartbeat" ? QString("当前项目插件心跳") : item.value("source") == "mcp_heartbeat" ? QString("已绑定的 MCP 连接心跳")
                : item.value("source") == "codex_native_events" ? QString("Codex 原生轮次事件") : item.value("source").toString().endsWith("_native_store") ? QString("本地原生会话存储") : item.value("source") == "ledger_history" ? QString("历史执行记录（不能证明当前在线）") : QString("主控身份登记（不能证明当前在线）")),
            "目录：" + (item.value("cwd").toString().isEmpty() ? QString("未提供") : item.value("cwd").toString()),
            "最近上报：" + timestamp(item.value("last_seen"))};
        if (item.contains("runtime_source")) {
            lines << "" << "原生执行状态：" + stateName(item.value("state").toString()) << item.value("runtime_detail").toString()
                  << "最近原生事件：" + timestamp(item.value("last_native_event_at"))
                  << "桥接活动：" + (item.value("bridge_activity") == "calling" ? QString("MCP 调用中 · ") + item.value("active_tool").toString() : item.value("bridge_activity") == "idle" ? QString("MCP 连接空闲") : QString("未观测"))
                  << "最近桥接活动：" + timestamp(item.value("last_activity_at"));
        }
        if (!route.isEmpty()) {
            lines << "" << "当前项目执行路由：" + (group.value("plugin_status") == "connected" ? stateName(route.value("status").toString()) : QString("未就绪")) << route.value("detail").toString()
                  << "父会话：" + route.value("parent_session_id").toString() << "Provider / Model：" + route.value("provider").toString() + " / " + route.value("model").toString()
                  << "插件版本：" + group.value("plugin_revision").toString() << "插件实例：" + group.value("plugin_instance_id").toString();
        }
        if (!item.value("native_parent_session_id").toString().isEmpty()) lines << "原生父会话：" + item.value("native_parent_session_id").toString();
        lines << "" << "关联任务：";
        for (const auto &task : item.value("tasks").toArray()) {
            const auto record = task.toObject(); lines << "  " + record.value("title").toString() + " · " + stateName(record.value("status").toString()) + "\n  " + record.value("task_id").toString() + " / " + record.value("attempt_id").toString();
        }
        if (status == "stale") lines << "" << "上述证据已过期；请刷新或主动验证后再判断。";
        const auto source = item.value("dispatch_source").toObject();
        if (!source.isEmpty()) lines << "派发来源：" + source.value("host").toString().toUpper()
            << "主控聊天：" + source.value("session_id").toString() << "任务：" + source.value("task_id").toString();
        return lines.join("\n");
    }
    return "会话：" + id + (snapshot.isEmpty() ? "\n连接状态暂不可用。" : "\n最近快照中未发现该会话。");
}
void ConnectionView::selectBridge() {
    if (!request) return;
    if (auto *existing = findChild<QDialog *>("nativeBridgeDialog")) { existing->show(); existing->raise(); existing->activateWindow(); return; }
    auto *dialog = new QDialog(this); dialog->setObjectName("nativeBridgeDialog"); dialog->setAttribute(Qt::WA_DeleteOnClose);
    dialog->setWindowTitle("连接 Codex 与 DSH"); dialog->resize(760, 650); dialog->setMinimumWidth(580);
    auto *body = new QVBoxLayout(dialog); body->setContentsMargins(24, 20, 24, 20); body->setSpacing(14);
    auto *heading = new QLabel("连接两个会话"); heading->setObjectName("taskHeading"); body->addWidget(heading);
    auto *intro = new QLabel("选择发起任务的 Codex 主控，以及 DSH 接收任务的父会话。");
    intro->setObjectName("muted"); intro->setWordWrap(true); body->addWidget(intro);
    auto *codex = new SessionComboBox, *dsh = new SessionComboBox; auto *provider = new QLineEdit, *model = new QLineEdit;
    for (auto *combo : {codex, dsh}) {
        combo->setEditable(true); combo->setInsertPolicy(QComboBox::NoInsert);
        combo->completer()->setCompletionMode(QCompleter::PopupCompletion);
        combo->completer()->setCaseSensitivity(Qt::CaseInsensitive); combo->completer()->setFilterMode(Qt::MatchContains);
        combo->lineEdit()->setClearButtonEnabled(true); combo->lineEdit()->setPlaceholderText("搜索标题或会话 ID，再选择一项");
    }
    codex->setAccessibleName("Codex 原生会话"); dsh->setAccessibleName("DSH 原生会话"); provider->setAccessibleName("DSH Provider"); model->setAccessibleName("DSH Model");
    codex->setObjectName("bridgeCodexSession"); dsh->setObjectName("bridgeDshSession");
    provider->setObjectName("bridgeProvider"); model->setObjectName("bridgeModel");
    provider->setPlaceholderText("填写 DSH 中的 Provider ID"); model->setPlaceholderText("填写精确的 Model ID");
    auto *panel = new QFrame; panel->setObjectName("transferPanel"); auto *form = new QFormLayout(panel);
    form->setContentsMargins(16, 16, 16, 16); form->setVerticalSpacing(12); form->setFieldGrowthPolicy(QFormLayout::AllNonFixedFieldsGrow);
    auto *source = new QLabel("01  Codex · 任务主控"); source->setObjectName("paneTitle"); form->addRow(source); form->addRow("会话", codex);
    auto *target = new QLabel("02  DSH · 执行父会话"); target->setObjectName("paneTitle"); form->addRow(target); form->addRow("会话", dsh);
    form->addRow("Provider", provider); form->addRow("Model", model);
    auto *routeHelp = new QLabel("使用 DSH 模型配置中的原始 ID。保存后，新任务在所选父会话下创建执行子会话。");
    routeHelp->setObjectName("muted"); routeHelp->setWordWrap(true); form->addRow(routeHelp); body->addWidget(panel);
    auto *preview = new QLabel; preview->setObjectName("bridgePreview"); preview->setWordWrap(true); preview->setTextFormat(Qt::PlainText); preview->setTextInteractionFlags(Qt::TextSelectableByMouse); body->addWidget(preview);
    auto *message = new QLabel("正在读取当前项目的可用会话…"); message->setObjectName("bridgeFeedback"); message->setWordWrap(true); message->setTextFormat(Qt::PlainText); body->addWidget(message);
    auto *activity = new QProgressBar; activity->setRange(0, 0); activity->setFixedHeight(3); activity->setTextVisible(false); body->addWidget(activity);
    auto *help = new QLabel("保存仅更新未来任务的连接配置。聊天历史导入请使用「会话迁移」。"); help->setObjectName("muted"); help->setWordWrap(true); body->addWidget(help); body->addStretch();
    auto *actions = new QDialogButtonBox; auto *reload = actions->addButton("重新读取会话", QDialogButtonBox::ActionRole);
    auto *check = actions->addButton("检查操作状态", QDialogButtonBox::ActionRole); check->hide();
    reload->setObjectName("bridgeReload"); check->setObjectName("bridgeCheck");
    auto *close = actions->addButton("关闭", QDialogButtonBox::RejectRole);
    auto *save = actions->addButton("保存会话桥接", QDialogButtonBox::ActionRole); save->setObjectName("primary"); save->setEnabled(false); save->setDefault(true);
    QWidget::setTabOrder(codex, dsh); QWidget::setTabOrder(dsh, provider); QWidget::setTabOrder(provider, model);
    QWidget::setTabOrder(model, reload); QWidget::setTabOrder(reload, save); QWidget::setTabOrder(save, close);
    body->addWidget(actions); connect(actions, &QDialogButtonBox::rejected, dialog, &QDialog::close);
    QPointer<QDialog> guard(dialog);
    const auto chosen = [](QComboBox *combo) { return combo->currentIndex() >= 0 && combo->currentText() == combo->itemText(combo->currentIndex()); };
    const auto validate = [guard, codex, dsh, provider, model, preview, save, chosen]() {
        if (!guard || guard->property("submitted").toBool()) return;
        const bool ready = guard->property("loaded").toBool() && chosen(codex) && chosen(dsh)
            && !provider->text().trimmed().isEmpty() && !model->text().trimmed().isEmpty();
        save->setEnabled(ready);
        preview->setText(QString("Codex  %1\nDSH      %2").arg(chosen(codex) ? codex->currentData().toString() : "请选择主控会话",
            chosen(dsh) ? dsh->currentData().toString() : "请选择执行父会话"));
    };
    for (auto *combo : {codex, dsh}) { connect(combo, &QComboBox::currentIndexChanged, dialog, validate); connect(combo, &QComboBox::editTextChanged, dialog, validate); }
    for (auto *field : {provider, model}) connect(field, &QLineEdit::textChanged, dialog, validate);
    const auto enableFields = [codex, dsh, provider, model](bool enabled) {
        codex->setEnabled(enabled); dsh->setEnabled(enabled); provider->setEnabled(enabled); model->setEnabled(enabled);
    };
    const auto showMessage = [message](const QString &text, const char *color = Theme::secondary) {
        message->setStyleSheet(QString("color:%1;").arg(color)); message->setText(text);
    };
    connect(reload, &QPushButton::clicked, dialog, [this, guard, codex, dsh, provider, model, reload, save, activity, validate, enableFields, showMessage]() {
        if (!guard || guard->property("submitted").toBool()) return;
        guard->setProperty("loaded", false); enableFields(false); save->setEnabled(false); reload->setEnabled(false); activity->show();
        showMessage("正在读取当前项目的可用会话…");
        request("GET", "/api/sessions", {}, [guard, codex, dsh, provider, model, reload, activity, validate, enableFields, showMessage](const QJsonObject &catalog) {
            if (!guard) return;
            activity->hide(); reload->setEnabled(true);
            if (catalog.contains("error")) { showMessage("会话读取失败。请检查本地服务后点击「重新读取会话」。\n" + catalog.value("message").toString(), Theme::danger); return; }
            codex->clear(); dsh->clear();
            for (const auto &value : catalog.value("sessions").toArray()) {
                const auto item = value.toObject(); const auto harness = item.value("harness").toString();
                if (!item.value("bindable").toBool() || (harness != "codex" && harness != "dsh")) continue;
                auto *combo = harness == "codex" ? codex : dsh;
                const auto id = item.value("session_id").toString(); const auto title = item.value("title").toString();
                const auto label = title.isEmpty() || title == id ? id : title + " · " + id;
                combo->addItem(label, id); combo->setItemData(combo->count() - 1, label, Qt::ToolTipRole);
            }
            const auto route = catalog.value("route").toObject();
            codex->setCurrentIndex(codex->findData(route.value("codex_session_id").toString()));
            dsh->setCurrentIndex(dsh->findData(route.value("dsh_session_id").toString()));
            provider->setText(route.value("provider").toString()); model->setText(route.value("model").toString());
            guard->setProperty("revision", catalog.value("config_revision").toString()); guard->setProperty("loaded", true);
            enableFields(true); validate();
            if (guard->isActiveWindow()) codex->setFocus(Qt::OtherFocusReason);
            if (!codex->count() || !dsh->count()) {
                QStringList missing; if (!codex->count()) missing << "Codex"; if (!dsh->count()) missing << "DSH";
                showMessage("当前项目没有可绑定的 " + missing.join(" / ") + " 根会话。请先在对应应用中打开该项目的会话，再重新读取。", Theme::warning);
            } else showMessage(QString("已找到 %1 个 Codex、%2 个 DSH 会话。完成会话与模型选择后即可保存。").arg(codex->count()).arg(dsh->count()));
        });
    });
    auto *timer = new QTimer(dialog); timer->setInterval(1500);
    connect(check, &QPushButton::clicked, dialog, [this, guard, timer, check, reload, save, close, activity, enableFields, showMessage]() {
        if (!guard || guard->property("requestId").toString().isEmpty()) return;
        timer->stop(); check->setEnabled(false); activity->show();
        request("POST", "/api/sessions/operation", {{"request_id", guard->property("requestId").toString()}},
                [guard, timer, check, reload, save, close, activity, enableFields, showMessage](const QJsonObject &receipt) {
            if (!guard) return;
            check->setEnabled(true); activity->hide();
            const auto id = guard->property("requestId").toString();
            if (receipt.contains("error") && !receipt.contains("status")) { save->setText("等待确认"); showMessage("暂时无法确认操作结果。恢复服务后点击「检查操作状态」。\n操作编号：" + id, Theme::warning); return; }
            if (receipt.value("bridge_saved").toBool()) {
                showMessage("桥接已保存，DSH 原生回读通过。未来任务将使用上方选择的会话与模型。", Theme::success);
                save->setText("已保存"); check->hide(); close->setText("完成"); return;
            }
            const auto status = receipt.value("status").toString();
            if (status == "failed") {
                const auto error = receipt.value("error");
                showMessage("DSH 未完成会话恢复。请检查插件后重新读取会话。\n" + (error.isObject() ? error.toObject().value("message").toString() : error.toString()), Theme::danger);
                guard->setProperty("submitted", false); guard->setProperty("loaded", false); reload->setEnabled(true); check->hide(); enableFields(false); save->setText("保存会话桥接"); return;
            }
            if (status == "unknown") { save->setText("等待确认"); showMessage("执行结果待确认。请检查 DSH 插件，然后查询同一操作的状态。\n操作编号：" + id, Theme::warning); return; }
            if (QDateTime::currentMSecsSinceEpoch() - guard->property("submittedAt").toLongLong() >= 60000) {
                save->setText("等待确认");
                showMessage("DSH 尚未返回确认。请检查插件连接后点击「检查操作状态」。\n操作编号：" + id, Theme::warning); return;
            }
            save->setText("等待 DSH 确认"); showMessage("等待 DSH 插件恢复会话并回读。保持 DSH 与插件运行；关闭此窗口后操作仍由后台跟进。\n操作编号：" + id);
            activity->show(); timer->start();
        });
    });
    connect(timer, &QTimer::timeout, check, &QPushButton::click);
    connect(save, &QPushButton::clicked, dialog, [this, guard, codex, dsh, provider, model, reload, check, save, activity, enableFields, showMessage]() {
        if (!guard || !save->isEnabled()) return;
        const auto id = QUuid::createUuid().toString(QUuid::WithoutBraces);
        guard->setProperty("requestId", id); guard->setProperty("submitted", true);
        guard->setProperty("submittedAt", QDateTime::currentMSecsSinceEpoch());
        enableFields(false); reload->setEnabled(false); save->setEnabled(false); save->setText("正在保存…"); activity->show();
        showMessage("正在提交所选会话，随后由 DSH 恢复并验证…");
        QJsonObject args{{"request_id", id}, {"codex_session_id", codex->currentData().toString()}, {"dsh_session_id", dsh->currentData().toString()},
            {"provider", provider->text().trimmed()}, {"model", model->text().trimmed()}, {"expected_revision", guard->property("revision").toString()}};
        request("POST", "/api/sessions/bridge", args, [guard, reload, check, save, activity, showMessage](const QJsonObject &result) {
            if (!guard) return;
            activity->hide();
            if (result.contains("error")) {
                const auto error = result.value("error"); const auto code = error.isObject() ? error.toObject().value("code").toString() : error.toString();
                const auto detail = error.isObject() ? error.toObject().value("message").toString() : result.value("message").toString();
                const QStringList rejections{"session_not_bindable", "config_stale", "project_busy", "native_session_plugin_upgrade_required", "invalid_args", "read_only", "not_owner"};
                if (rejections.contains(code)) {
                    guard->setProperty("submitted", false); guard->setProperty("loaded", false); reload->setEnabled(true); save->setText("保存会话桥接");
                    showMessage("桥接未保存 · " + detail + "\n处理后点击「重新读取会话」继续。", Theme::danger);
                } else { save->setText("等待确认"); check->show(); showMessage("提交结果待确认，请检查同一操作的状态。\n" + detail, Theme::warning); }
                return;
            }
            check->show(); check->click();
        });
    });
    enableFields(false); validate(); reload->click();
    dialog->show();
}
void ConnectionView::selectCodexModel() {
    if (!request) return;
    if (auto *existing = findChild<QDialog *>("codexModelDialog")) { existing->show(); existing->raise(); existing->activateWindow(); return; }
    auto *dialog = new QDialog(this); dialog->setObjectName("codexModelDialog"); dialog->setAttribute(Qt::WA_DeleteOnClose);
    dialog->setWindowTitle("配置 Codex 执行器模型"); dialog->resize(760, 620); dialog->setMinimumWidth(580);
    auto *body = new QVBoxLayout(dialog); body->setContentsMargins(24, 20, 24, 20); body->setSpacing(14);
    auto *heading = new QLabel("Codex 执行器模型与路由"); heading->setObjectName("taskHeading"); body->addWidget(heading);
    auto *intro = new QLabel("从本机 Codex 配置、第三方注入目录（如 model_catalog_json）及缓存读取可用模型；保存后仅写入当前项目的 .conductor/config.toml。");
    intro->setObjectName("muted"); intro->setWordWrap(true); body->addWidget(intro);

    auto *modelCombo = new QComboBox, *providerCombo = new QComboBox, *effortCombo = new QComboBox;
    auto *modeCombo = new QComboBox, *sandboxCombo = new QComboBox;
    for (auto *combo : {modelCombo, providerCombo}) {
        combo->setEditable(true); combo->setInsertPolicy(QComboBox::NoInsert);
        combo->completer()->setCompletionMode(QCompleter::PopupCompletion);
        combo->completer()->setCaseSensitivity(Qt::CaseInsensitive);
        combo->completer()->setFilterMode(Qt::MatchContains);
        combo->lineEdit()->setClearButtonEnabled(true);
    }
    modelCombo->lineEdit()->setPlaceholderText("选择或输入 Codex 模型 ID（留空则跟随 Codex 默认）");
    providerCombo->lineEdit()->setPlaceholderText("留空则跟随 Codex 默认 Provider");
    modelCombo->setObjectName("codexModelCombo"); providerCombo->setObjectName("codexProviderCombo");
    effortCombo->setObjectName("codexEffortCombo"); modeCombo->setObjectName("codexModeCombo"); sandboxCombo->setObjectName("codexSandboxCombo");
    modeCombo->addItem("auto（优先 CLI，离线回退邮箱）", "auto");
    modeCombo->addItem("cli（强制使用 codex exec）", "cli");
    modeCombo->addItem("mailbox（桌面邮箱接单）", "mailbox");
    sandboxCombo->addItem("workspace-write（默认，允许写工作区）", "workspace-write");
    sandboxCombo->addItem("read-only（只读沙箱）", "read-only");
    sandboxCombo->addItem("danger-full-access（无沙箱限制）", "danger-full-access");
    sandboxCombo->addItem("（跟随 Codex 默认）", "");

    auto *showHidden = new QCheckBox("显示隐藏模型（visibility = hide）");
    auto *panel = new QFrame; panel->setObjectName("transferPanel"); auto *form = new QFormLayout(panel);
    form->setContentsMargins(16, 16, 16, 16); form->setVerticalSpacing(12); form->setFieldGrowthPolicy(QFormLayout::AllNonFixedFieldsGrow);
    form->addRow("模型", modelCombo);
    form->addRow("Provider", providerCombo);
    form->addRow("推理强度", effortCombo);
    form->addRow("执行模式", modeCombo);
    form->addRow("沙箱策略", sandboxCombo);
    form->addRow("", showHidden);
    body->addWidget(panel);

    auto *preview = new QLabel; preview->setObjectName("codexPreview"); preview->setWordWrap(true);
    preview->setTextFormat(Qt::PlainText); preview->setTextInteractionFlags(Qt::TextSelectableByMouse);
    body->addWidget(preview);
    auto *message = new QLabel("正在读取本机 Codex 模型列表…"); message->setObjectName("codexFeedback");
    message->setWordWrap(true); message->setTextFormat(Qt::PlainText); body->addWidget(message);
    auto *activity = new QProgressBar; activity->setRange(0, 0); activity->setFixedHeight(3); activity->setTextVisible(false); body->addWidget(activity);
    body->addStretch();

    auto *actions = new QDialogButtonBox;
    auto *reload = actions->addButton("重新读取本地", QDialogButtonBox::ActionRole);
    auto *fetchRemote = actions->addButton("拉取远端 /models", QDialogButtonBox::ActionRole);
    auto *close = actions->addButton("关闭", QDialogButtonBox::RejectRole);
    auto *save = actions->addButton("保存 Codex 配置", QDialogButtonBox::ActionRole);
    save->setObjectName("primary"); save->setDefault(true); save->setEnabled(false);
    body->addWidget(actions);
    connect(actions, &QDialogButtonBox::rejected, dialog, &QDialog::close);

    QPointer<QDialog> guard(dialog);
    auto modelMap = std::make_shared<QMap<QString, QJsonObject>>();
    auto catalogMeta = std::make_shared<QJsonObject>();

    const auto selectedSlug = [modelCombo]() -> QString {
        const int idx = modelCombo->currentIndex();
        if (idx >= 0 && modelCombo->currentText() == modelCombo->itemText(idx)) return modelCombo->itemData(idx).toString().trimmed();
        return modelCombo->currentText().trimmed();
    };
    const auto selectedProvider = [providerCombo]() -> QString {
        const int idx = providerCombo->currentIndex();
        if (idx >= 0 && providerCombo->currentText() == providerCombo->itemText(idx)) return providerCombo->itemData(idx).toString().trimmed();
        return providerCombo->currentText().trimmed();
    };
    const auto showMessage = [message](const QString &text, const char *color = Theme::secondary) {
        message->setStyleSheet(QString("color:%1;").arg(color)); message->setText(text);
    };
    const auto updatePreview = [preview, selectedSlug, selectedProvider, effortCombo, modeCombo, sandboxCombo, catalogMeta]() {
        const auto slug = selectedSlug();
        const auto prov = selectedProvider();
        const auto effort = effortCombo->currentData().toString();
        const auto mode = modeCombo->currentData().toString();
        const auto sandbox = sandboxCombo->currentData().toString();
        QStringList cmd{"codex", "exec", "--skip-git-repo-check"};
        if (!slug.isEmpty()) cmd << "--model" << slug;
        if (!prov.isEmpty()) cmd << "-c" << QString("model_provider=\"%1\"").arg(prov);
        if (!effort.isEmpty()) cmd << "-c" << QString("model_reasoning_effort=\"%1\"").arg(effort);
        if (!sandbox.isEmpty()) cmd << "--sandbox" << sandbox;
        QStringList lines{"预览命令：" + cmd.join(" "), "执行模式：" + mode};
        const auto catPath = catalogMeta->value("model_catalog_json").toString();
        if (!catPath.isEmpty()) lines << "第三方模型目录：" + catPath;
        const auto active = catalogMeta->value("active_model").toString();
        if (!active.isEmpty()) lines << "Codex 全局默认模型：" + active;
        preview->setText(lines.join("\n"));
    };
    const auto syncEffortOptions = [effortCombo, selectedSlug, modelMap](const QString &preferEffort) {
        const auto current = preferEffort.isNull() ? effortCombo->currentData().toString() : preferEffort;
        QSignalBlocker block(effortCombo);
        effortCombo->clear();
        effortCombo->addItem("（跟随 Codex 默认）", "");
        QStringList levels;
        const auto info = modelMap->value(selectedSlug());
        for (const auto &v : info.value("supported_reasoning_levels").toArray()) {
            const auto lvl = v.toString().trimmed();
            if (!lvl.isEmpty() && !levels.contains(lvl)) levels << lvl;
        }
        if (levels.isEmpty()) levels = {"low", "medium", "high", "xhigh", "max", "ultra"};
        for (const auto &lvl : levels) effortCombo->addItem(lvl, lvl);
        const int idx = effortCombo->findData(current);
        effortCombo->setCurrentIndex(idx >= 0 ? idx : 0);
    };

    connect(modelCombo, &QComboBox::currentIndexChanged, dialog, [syncEffortOptions, updatePreview]() { syncEffortOptions(QString()); updatePreview(); });
    connect(modelCombo, &QComboBox::editTextChanged, dialog, updatePreview);
    connect(providerCombo, &QComboBox::currentIndexChanged, dialog, updatePreview);
    connect(providerCombo, &QComboBox::editTextChanged, dialog, updatePreview);
    connect(effortCombo, &QComboBox::currentIndexChanged, dialog, updatePreview);
    connect(modeCombo, &QComboBox::currentIndexChanged, dialog, updatePreview);
    connect(sandboxCombo, &QComboBox::currentIndexChanged, dialog, updatePreview);

    const auto loadModels = [this, guard, modelCombo, providerCombo, effortCombo, modeCombo, sandboxCombo, showHidden, reload, fetchRemote, save, activity, modelMap, catalogMeta, syncEffortOptions, updatePreview, showMessage](bool remote) {
        if (!guard) return;
        reload->setEnabled(false); fetchRemote->setEnabled(false); save->setEnabled(false); activity->show();
        showMessage(remote ? "正在从本地配置与 Provider /models 接口拉取模型列表…" : "正在读取本机 Codex 模型列表…");
        QByteArray route = "/api/codex/models";
        QStringList qs;
        if (showHidden->isChecked()) qs << "include_hidden=1";
        if (remote) qs << "fetch_remote=1";
        if (!qs.isEmpty()) route += "?" + qs.join("&").toUtf8();
        request("GET", route, {}, [guard, modelCombo, providerCombo, effortCombo, modeCombo, sandboxCombo, reload, fetchRemote, save, activity, modelMap, catalogMeta, syncEffortOptions, updatePreview, showMessage](const QJsonObject &catalog) {
            if (!guard) return;
            activity->hide(); reload->setEnabled(true); fetchRemote->setEnabled(true);
            if (catalog.contains("error")) {
                showMessage("读取 Codex 模型失败：" + catalog.value("message").toString(catalog.value("error").toString()), Theme::danger);
                return;
            }
            *catalogMeta = catalog;
            modelMap->clear();
            const auto proj = catalog.value("project_codex_route").toObject();
            const auto activeModel = catalog.value("active_model").toString();
            const auto savedModel = proj.value("default_model").toString();
            const auto savedProvider = proj.value("default_provider").toString();
            const auto savedEffort = proj.value("reasoning_effort").toString();
            const auto savedMode = proj.value("exec_mode").toString("auto");
            const auto savedSandbox = proj.value("sandbox").toString("workspace-write");

            {
                QSignalBlocker block(modelCombo);
                modelCombo->clear();
                modelCombo->addItem("（跟随 Codex 默认" + (activeModel.isEmpty() ? QString() : "：" + activeModel) + "）", "");
                for (const auto &val : catalog.value("models").toArray()) {
                    const auto item = val.toObject();
                    const auto slug = item.value("slug").toString();
                    if (slug.isEmpty()) continue;
                    modelMap->insert(slug, item);
                    const auto name = item.value("display_name").toString(slug);
                    const auto src = item.value("source").toString();
                    const auto label = (name == slug ? slug : name + " · " + slug) + (src.isEmpty() ? QString() : "  [" + src + "]");
                    modelCombo->addItem(label, slug);
                    modelCombo->setItemData(modelCombo->count() - 1, label, Qt::ToolTipRole);
                }
                const int mIdx = modelCombo->findData(savedModel);
                if (mIdx >= 0) modelCombo->setCurrentIndex(mIdx);
                else if (!savedModel.isEmpty()) modelCombo->setEditText(savedModel);
                else modelCombo->setCurrentIndex(0);
            }
            {
                QSignalBlocker block(providerCombo);
                providerCombo->clear();
                providerCombo->addItem("（跟随 Codex 默认）", "");
                for (const auto &val : catalog.value("providers").toArray()) {
                    const auto item = val.toObject();
                    const auto id = item.value("id").toString();
                    if (id.isEmpty()) continue;
                    const auto baseUrl = item.value("base_url").toString();
                    const auto label = baseUrl.isEmpty() ? id : id + " · " + baseUrl;
                    providerCombo->addItem(label, id);
                    providerCombo->setItemData(providerCombo->count() - 1, label, Qt::ToolTipRole);
                }
                const int pIdx = providerCombo->findData(savedProvider);
                if (pIdx >= 0) providerCombo->setCurrentIndex(pIdx);
                else if (!savedProvider.isEmpty()) providerCombo->setEditText(savedProvider);
                else providerCombo->setCurrentIndex(0);
            }
            {
                QSignalBlocker b1(modeCombo), b2(sandboxCombo);
                const int modeIdx = modeCombo->findData(savedMode);
                if (modeIdx >= 0) modeCombo->setCurrentIndex(modeIdx);
                const int sbIdx = sandboxCombo->findData(savedSandbox);
                if (sbIdx >= 0) sandboxCombo->setCurrentIndex(sbIdx);
            }
            syncEffortOptions(savedEffort);
            updatePreview();
            save->setEnabled(true);

            QStringList warnings;
            for (const auto &w : catalog.value("warnings").toArray()) warnings << w.toString();
            const int count = catalog.value("models").toArray().size();
            const int pCount = catalog.value("providers").toArray().size();
            if (!warnings.isEmpty()) showMessage(QString("已发现 %1 个模型、%2 个 Provider。\n提示：%3").arg(count).arg(pCount).arg(warnings.join("；")), Theme::warning);
            else showMessage(QString("已发现 %1 个可用模型、%2 个 Provider。选择后点击「保存 Codex 配置」生效。").arg(count).arg(pCount));
        });
    };

    connect(reload, &QPushButton::clicked, dialog, [loadModels]() { loadModels(false); });
    connect(fetchRemote, &QPushButton::clicked, dialog, [loadModels]() { loadModels(true); });
    connect(showHidden, &QCheckBox::toggled, dialog, [loadModels]() { loadModels(false); });
    connect(save, &QPushButton::clicked, dialog, [this, guard, selectedSlug, selectedProvider, effortCombo, modeCombo, sandboxCombo, reload, fetchRemote, save, close, activity, showMessage]() {
        if (!guard) return;
        reload->setEnabled(false); fetchRemote->setEnabled(false); save->setEnabled(false); save->setText("正在保存…"); activity->show();
        QJsonObject args{
            {"model", selectedSlug()},
            {"provider", selectedProvider()},
            {"reasoning_effort", effortCombo->currentData().toString()},
            {"exec_mode", modeCombo->currentData().toString()},
            {"sandbox", sandboxCombo->currentData().toString()},
        };
        request("POST", "/api/codex/configure", args, [this, guard, reload, fetchRemote, save, close, activity, showMessage](const QJsonObject &result) {
            if (!guard) return;
            activity->hide(); reload->setEnabled(true); fetchRemote->setEnabled(true); save->setEnabled(true);
            if (result.contains("error")) {
                save->setText("保存 Codex 配置");
                const auto err = result.value("error");
                const auto msg = err.isObject() ? err.toObject().value("message").toString() : result.value("message").toString(err.toString());
                showMessage("保存失败：" + msg, Theme::danger);
                return;
            }
            save->setText("已保存");
            close->setText("完成");
            const auto codex = result.value("codex").toObject();
            showMessage(QString("已保存到当前项目配置：model=%1，provider=%2，effort=%3，mode=%4。")
                .arg(codex.value("default_model").toString().isEmpty() ? "(默认)" : codex.value("default_model").toString())
                .arg(codex.value("default_provider").toString().isEmpty() ? "(默认)" : codex.value("default_provider").toString())
                .arg(codex.value("reasoning_effort").toString().isEmpty() ? "(默认)" : codex.value("reasoning_effort").toString())
                .arg(codex.value("exec_mode").toString()), Theme::success);
            refresh->click();
        });
    });

    loadModels(false);
    dialog->show();
}
void ConnectionView::verify() {
    if (busy || !request) return;
    busy = true; probe->setEnabled(false); refresh->setEnabled(false); probe->setText("正在验证…");
    progress->show();
    const auto target = selectedHarness == "dsh" ? QString("dsh:desktop") : selectedHarness;
    verification->setText("正在验证 " + selectedHarness + " 的连接与运行状态…");
    QJsonObject body{{"target", target}}; if (agents->currentItem() && target != "dsh:desktop") body.insert("session_id", agents->currentItem()->data(0, Qt::UserRole).toString());
    request("POST", "/api/connections/probe", body, [this, target](const QJsonObject &value) {
        busy = false; probe->setEnabled(true); refresh->setEnabled(true); probe->setText("验证 DSH 连接");
        progress->hide();
        if (value.contains("error")) {
            unavailable(value.value("message").toString(value.value("error").toString())); verification->setText("主动验证未完成，请检查本地服务。");
        } else {
            updateState(value); const auto result = value.value("probe").toObject();
            const auto outcome = result.value("outcome").toString();
            const auto message = target != "dsh:desktop" ? (result.value("confirmed").toBool()
                ? result.value("method") == "codex_native_events" ? QString("已读取 Codex 原生轮次状态；运行结果见会话列表。") : QString("已观察到新的 MCP 心跳；原生模型状态单独显示。")
                : QString("未确认到对应 Harness 的实时连接或原生执行证据，请查看会话详情。")) : result.value("confirmed").toBool()
                ? QString("已观察到新心跳 · ") + (result.value("route_ready").toBool() ? "执行路由就绪；模型未实测。" : "插件在线，执行路由尚未就绪，请查看详情。")
                : outcome == "timeout" ? QString("限时内未观察到新心跳；请结合当前心跳时间判断，不能当作验证成功。") : QString("没有可用心跳证据，请检查插件、项目绑定或时钟。");
            verification->setText("上次主动验证 " + timestamp(result.value("finished_at")) + " · " + message);
        }
        if (smokeDone) {
            bool honestRegistration = true;
            for (const auto &agent : snapshot.value("agents").toArray()) if (agent.toObject().value("kind") == "controller" && agent.toObject().value("status") == "connected")
                honestRegistration &= QStringList{"mcp_heartbeat", "codex_native_events"}.contains(agent.toObject().value("source").toString());
            auto done = std::move(smokeDone);
            const auto previous = selectedHarness; bool tileSelection = true;
            for (auto iterator = tiles.cbegin(); iterator != tiles.cend(); ++iterator) if (iterator.value()->isVisible()) {
                iterator.value()->click(); tileSelection &= selectedHarness == iterator.key();
            }
            if (tiles.contains(previous)) tiles.value(previous)->click();
            const bool sessionDetail = !agents->currentItem() || detail->toPlainText().contains(agents->currentItem()->data(0, Qt::UserRole).toString());
            bool dialogOpened = true, dialogRefreshed = false;
            if (agents->currentItem()) {
                const auto id = agents->currentItem()->data(0, Qt::UserRole).toString();
                agents->doItemsLayout();
                agents->scrollToItem(agents->currentItem(), QAbstractItemView::PositionAtTop);
                const auto visibleRow = agents->visualItemRect(agents->currentItem()).intersected(agents->viewport()->rect());
                const QPoint point(visibleRow.left() + 12, visibleRow.center().y());
                const QPoint global = agents->viewport()->mapToGlobal(point);
                QMouseEvent press(QEvent::MouseButtonPress, point, global, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
                QMouseEvent release(QEvent::MouseButtonRelease, point, global, Qt::LeftButton, Qt::NoButton, Qt::NoModifier);
                QApplication::sendEvent(agents->viewport(), &press); QApplication::sendEvent(agents->viewport(), &release);
                QMouseEvent doubleClick(QEvent::MouseButtonDblClick, point, global, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
                QApplication::sendEvent(agents->viewport(), &doubleClick); QApplication::sendEvent(agents->viewport(), &release);
                auto dialogs = findChildren<QDialog *>(); dialogOpened = false;
                for (auto *dialog : dialogs) if (dialog->isVisible()) {
                    auto *record = dialog->findChild<QPlainTextEdit *>();
                    dialogOpened |= record && record->toPlainText().contains(id);
                    if (record && dialog->objectName() == "liveSessionDetail") {
                        const auto saved = snapshot;
                        auto changed = snapshot;
                        auto rows = changed.value("agents").toArray();
                        const auto before = record->toPlainText();
                        const auto next = before.contains("执行状态：阻塞") ? QString("working") : QString("blocked");
                        for (int i = 0; i < rows.size(); ++i) {
                            auto row = rows.at(i).toObject();
                            auto sessions = row.value("sessions").toArray();
                            for (int j = 0; j < sessions.size(); ++j) {
                                auto session = sessions.at(j).toObject();
                                if (session.value("session_id") != id) continue;
                                session.insert("state", next);
                                sessions[j] = session;
                            }
                            row.insert("sessions", sessions);
                            rows[i] = row;
                        }
                        changed.insert("agents", rows);
                        updateState(changed);
                        dialogRefreshed = record->toPlainText().contains("会话：" + id)
                            && record->toPlainText().contains("执行状态：" + stateName(next));
                        updateState(saved);
                    }
                    dialog->close();
                }
            }
            bool iconsReady = true;
            for (const auto &name : {"codex", "cursor", "claude", "dsh"}) iconsReady &= !harnessIcon(name).pixmap(QSize(28, 28), devicePixelRatioF()).isNull();
            const QPoint region = harnesses->mapTo(window(), QPoint());
            QJsonObject checks{{"passive_state_loaded", !snapshot.isEmpty()}, {"harness_tiles_visible", tiles.size() >= 2},
                  {"click_harness_shows_sessions", tileSelection}, {"session_detail_matches_selection", sessionDetail},
                  {"double_click_opens_session_detail", dialogOpened}, {"open_session_detail_updates", dialogRefreshed}, {"harness_icons_rendered", iconsReady},
                  {"active_check_completed", value.contains("probe")}, {"controls_reenabled", probe->isEnabled() && refresh->isEnabled()},
                  {"controller_online_status_has_evidence", honestRegistration}, {"no_model_request", value.value("probe").toObject().value("model_request_sent") == false},
                  {"primary_action_within_window", window()->rect().contains(QRect(probe->mapTo(window(), QPoint()), probe->size()))},
                  {"harness_region", QJsonArray{region.x(), region.y(), harnesses->width(), harnesses->height()}}, {"probe", value.value("probe")}};
            const auto accessChecks = inspectAccessSwitches();
            for (auto i = accessChecks.constBegin(); i != accessChecks.constEnd(); ++i) checks.insert(i.key(), i.value());
            bridge->click();
            QTimer::singleShot(1200, this, [this, checks, done]() mutable {
                auto *dialog = findChild<QDialog *>("nativeBridgeDialog");
                auto *codex = dialog ? dialog->findChild<QComboBox *>("bridgeCodexSession") : nullptr;
                auto *dsh = dialog ? dialog->findChild<QComboBox *>("bridgeDshSession") : nullptr;
                checks.insert("native_bridge_picker_opens", dialog && dialog->isVisible());
                checks.insert("native_picker_has_both_harnesses", codex && dsh);
                checks.insert("native_picker_codex_count", codex ? codex->count() : 0);
                checks.insert("native_picker_dsh_count", dsh ? dsh->count() : 0);
                auto *save = dialog ? dialog->findChild<QPushButton *>("primary") : nullptr;
                auto *provider = dialog ? dialog->findChild<QLineEdit *>("bridgeProvider") : nullptr;
                auto *model = dialog ? dialog->findChild<QLineEdit *>("bridgeModel") : nullptr;
                checks.insert("bridge_does_not_assume_first_session", codex && dsh && codex->currentIndex() < 0 && dsh->currentIndex() < 0);
                checks.insert("bridge_sessions_are_searchable", codex && dsh && codex->isEditable() && dsh->isEditable());
                // Only manipulate form inputs: this smoke never submits a bridge operation.
                if (codex && dsh && save && provider && model && codex->count() && dsh->count()) {
                    codex->setFocus();
                    QKeyEvent tab(QEvent::KeyPress, Qt::Key_Tab, Qt::NoModifier);
                    QApplication::sendEvent(QApplication::focusWidget(), &tab);
                    const bool targetFocus = dsh->hasFocus() || dsh->isAncestorOf(QApplication::focusWidget());
                    QApplication::sendEvent(QApplication::focusWidget(), &tab);
                    checks.insert("bridge_keyboard_order_follows_form", targetFocus && provider->hasFocus());
                    codex->setCurrentIndex(0); dsh->setCurrentIndex(0);
                    provider->clear(); model->clear();
                    checks.insert("bridge_missing_route_disables_save", !save->isEnabled());
                    provider->setText("fixture-provider"); model->setText("fixture-model");
                    checks.insert("bridge_complete_selection_enables_save", save->isEnabled());
                    codex->setEditText("unmatched-session");
                    checks.insert("bridge_unmatched_search_disables_save", !save->isEnabled());
                    codex->setCurrentIndex(-1); dsh->setCurrentIndex(-1); provider->clear(); model->clear();
                } else {
                    checks.insert("bridge_missing_route_disables_save", false);
                    checks.insert("bridge_complete_selection_enables_save", false);
                    checks.insert("bridge_unmatched_search_disables_save", false);
                }
                if (dialog) {
                    const auto folder = qApp->property("smokeOutput").toString();
                    if (!folder.isEmpty()) dialog->grab().save(folder + "/native-bridge-picker.png");
                    auto *reload = dialog->findChild<QPushButton *>("bridgeReload");
                    auto *check = dialog->findChild<QPushButton *>("bridgeCheck");
                    // Exercise real widget state transitions with fixture HTTP receipts.
                    // Never send a bridge mutation to the real backend in GUI smoke.
                    if (codex && dsh && provider && model && save && reload && check && codex->count() && dsh->count()) {
                        const auto nativeRequest = request;
                        const auto codexId = codex->itemData(0).toString(), dshId = dsh->itemData(0).toString();
                        int phase = 0, submissions = 0, observations = 0; QString submittedId; bool stableId = true;
                        request = [&, codexId, dshId](QByteArray method, QByteArray route, QJsonObject args, std::function<void(QJsonObject)> reply) {
                            if (route == "/api/sessions") {
                                reply({{"sessions", QJsonArray{QJsonObject{{"harness", "codex"}, {"session_id", codexId}, {"bindable", true}},
                                    QJsonObject{{"harness", "dsh"}, {"session_id", dshId}, {"bindable", true}}}},
                                    {"route", QJsonObject{}}, {"config_revision", "fixture-revision"}}); return;
                            }
                            if (route == "/api/sessions/bridge") {
                                ++submissions; submittedId = args.value("request_id").toString();
                                if (phase == 0) reply({{"error", "project_busy"}, {"message", "夹具：已有执行尚未排空"}});
                                else reply({{"status", "queued"}, {"request_id", submittedId}});
                                return;
                            }
                            if (route == "/api/sessions/operation") {
                                ++observations; stableId &= args.value("request_id").toString() == submittedId;
                                if (phase == 1) reply({{"status", "unknown"}});
                                else if (phase == 2) reply({{"status", "failed"}, {"error", QJsonObject{{"message", "夹具：原生恢复失败"}}}});
                                else reply({{"status", "completed"}, {"bridge_saved", true}, {"native_session_id", dshId}});
                                return;
                            }
                            nativeRequest(method, route, args, reply);
                        };
                        const auto fill = [=]() { codex->setCurrentIndex(0); dsh->setCurrentIndex(0); provider->setText("fixture-provider"); model->setText("fixture-model"); };
                        fill(); save->click();
                        checks.insert("bridge_rejection_offers_reload", reload->isEnabled() && !save->isEnabled());
                        phase = 1; reload->click(); fill(); save->click(); check->click();
                        checks.insert("bridge_unknown_keeps_selection_locked", !codex->isEnabled() && !dsh->isEnabled() && !save->isEnabled() && check->isVisible());
                        checks.insert("bridge_recheck_preserves_operation", stableId && submissions == 2 && observations == 2);
                        if (!folder.isEmpty()) dialog->grab().save(folder + "/bridge-unknown.png");
                        phase = 2; check->click();
                        checks.insert("bridge_failed_receipt_offers_reload", reload->isEnabled() && !save->isEnabled() && !check->isVisible());
                        phase = 3; reload->click(); fill(); save->click();
                        checks.insert("bridge_success_requires_saved_receipt", !save->isEnabled() && !check->isVisible() && !reload->isEnabled());
                        if (!folder.isEmpty()) dialog->grab().save(folder + "/bridge-saved.png");
                        request = nativeRequest;
                    }
                    dialog->close();
                }
                done(checks);
            });
        }
    });
}
QJsonObject ConnectionView::inspectAccessSwitches() {
    const bool present = findChildren<QAbstractButton *>("agentAccessSwitch").size() == 4;
    if (!present) return {{"agent_access_switches_present", false}};
    const auto savedRequest = request;
    const auto savedHosts = mcpHosts, savedProfiles = dshProfiles;
    const auto savedMcpServer = mcpServer;
    const auto savedProfile = dshProfile;
    const auto savedErrors = accessErrors;
    const auto savedPending = accessPending;
    const auto savedFeedback = accessFeedback->text();
    const bool feedbackHidden = accessFeedback->isHidden();
    const QString fixtureProfile = "C:/fixture/dsh-profile";
    QMap<QString, bool> registrations{{"codex", false}, {"cursor", false}, {"antigravity", false}, {"fixture-harness", false}};
    bool pluginRegistered = false, reject = false;
    QStringList writes;
    accessPending.clear();
    request = [&](QByteArray method, QByteArray route, QJsonObject body, std::function<void(QJsonObject)> reply) {
        if (method == "GET" && route == "/api/mcp/status") {
            QJsonArray entries;
            for (auto it = registrations.cbegin(); it != registrations.cend(); ++it)
                entries.append(QJsonObject{{"host", it.key()}, {"label", it.key()}, {"registered", it.value()}});
            reply({{"hosts", entries}, {"server", QJsonObject{{"version", "fixture"}}}});
        } else if (method == "GET" && route == "/api/plugins") {
            reply({{"plugins", QJsonArray{QJsonObject{{"profile", fixtureProfile},
                {"name", "fixture"}, {"installed", pluginRegistered}, {"registered", pluginRegistered}}}}});
        } else if (method == "POST" && registrations.contains(body.value("host").toString()) &&
                   (route == "/api/mcp/install" || route == "/api/mcp/uninstall")) {
            const auto host = body.value("host").toString();
            writes << host + QString::fromUtf8(route);
            if (reject) { reply({{"error", "fixture_error"}, {"message", "fixture failure"}}); return; }
            const bool registered = route == "/api/mcp/install";
            registrations[host] = registered;
            reply({{"status", registered ? "registered" : "removed"}, {"backup", "fixture-backup"}});
        } else if (method == "POST" && route == "/api/plugins/manage" && body.value("profile") == fixtureProfile) {
            const auto action = body.value("action").toString();
            writes << action;
            pluginRegistered = action == "install";
            reply({{"ok", true}});
        } else {
            reply({{"error", "unexpected_fixture_request"}});
        }
    };
    reloadAccess(false);
    reloadAccess(true);
    const bool catalogOnlyHost = tiles.contains("fixture-harness") && accessSwitches.contains("fixture-harness")
        && accessSwitches.value("fixture-harness")->isEnabled();
    auto *codex = accessSwitches.value("codex");
    auto *dsh = accessSwitches.value("dsh");
    codex->click();
    const bool mcpOn = codex->isChecked();
    mcpDetails.value("codex")->click();
    auto *update = mcpDialog->findChild<QPushButton *>("agentMcpUpdate");
    const bool detailsOpened = mcpDialog->isVisible() && mcpDialog->selectedHost() == "codex" && update->isEnabled();
    const int beforeUpdate = writes.size();
    update->click();
    bool hasReceipt = false;
    for (auto *record : mcpDialog->findChildren<QPlainTextEdit *>())
        hasReceipt |= record->isVisible() && record->toPlainText().contains("fixture-backup");
    const bool detailsUpdated = writes.size() == beforeUpdate + 1 && codex->isChecked() && hasReceipt;
    mcpDialog->hide();
    reject = true;
    codex->click();
    const bool failureRetained = codex->isChecked() && accessFeedback->text().contains("fixture failure");
    reject = false;
    codex->click();
    const bool mcpOff = !codex->isChecked();
    bool otherHostsToggled = true;
    for (const auto &host : {"antigravity", "cursor", "fixture-harness"}) {
        auto *control = accessSwitches.value(host);
        if (!control) { otherHostsToggled = false; continue; }
        control->click();
        otherHostsToggled &= control->isChecked() && registrations.value(host);
        control->click();
        otherHostsToggled &= !control->isChecked() && !registrations.value(host);
    }
    dsh->click();
    const bool dshOn = dsh->isChecked();
    dsh->click();
    const bool dshOff = !dsh->isChecked();
    request = savedRequest;
    mcpHosts = savedHosts;
    mcpServer = savedMcpServer;
    dshProfiles = savedProfiles;
    dshProfile = savedProfile;
    accessErrors = savedErrors;
    accessPending = savedPending;
    accessFeedback->setText(savedFeedback);
    accessFeedback->setVisible(!feedbackHidden);
    render();
    mcpDialog->setReceipt({});
    mcpDialog->openHost("codex");
    mcpDialog->show();
    updateAccessSwitches();
    const auto folder = qApp->property("smokeOutput").toString();
    if (!folder.isEmpty()) mcpDialog->grab().save(folder + "/mcp.png");
    mcpDialog->hide();
    return {{"agent_access_switches_present", present},
            {"agent_access_catalog_only_host_is_manageable", catalogOnlyHost},
            {"agent_access_mcp_toggles", mcpOn && mcpOff && otherHostsToggled},
            {"agent_access_mcp_details_update_in_place", detailsOpened && detailsUpdated},
            {"agent_access_keeps_state_on_write_failure", failureRetained},
            {"agent_access_dsh_toggles_selected_profile", dshOn && dshOff},
            {"agent_access_uses_explicit_write_routes", writes == QStringList{
                "codex/api/mcp/install", "codex/api/mcp/install", "codex/api/mcp/uninstall", "codex/api/mcp/uninstall",
                "antigravity/api/mcp/install", "antigravity/api/mcp/uninstall", "cursor/api/mcp/install", "cursor/api/mcp/uninstall",
                "fixture-harness/api/mcp/install", "fixture-harness/api/mcp/uninstall", "install", "remove"}}};
}

void ConnectionView::runSmoke(std::function<void(QJsonObject)> done) {
    if (tiles.contains("codex")) tiles.value("codex")->click();
    smokeDone = std::move(done); probe->click();
}
