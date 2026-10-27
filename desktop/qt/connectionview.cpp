#include "connectionview.h"
#include "theme.h"

namespace {
QString stateName(const QString &value) {
    static const QMap<QString, QString> names{{"connected", "已连接"}, {"stale", "状态过期"}, {"offline", "未连接"},
        {"invalid", "心跳异常"}, {"stopping", "已停止"}, {"clock_skew", "时钟异常"}, {"unverified", "未验证"}, {"observed", "会话已识别"},
        {"ready", "路由就绪"}, {"unconfigured", "待配置"}, {"session_missing", "会话未连接"}, {"cooldown", "模型退避"},
        {"idle", "空闲"}, {"working", "执行中"}, {"running", "执行中"}, {"blocked", "阻塞"}, {"awaiting_approval", "等待审批"},
        {"accepted", "已验收"}, {"completed", "待验收"}, {"failed", "失败"}, {"cancelled", "已取消"},
        {"aborted", "已中止"}, {"archived", "已归档"}, {"unknown", "状态待确认"}};
    return names.value(value, value);
}
QString timestamp(const QJsonValue &value) {
    return value.isDouble() && value.toDouble() > 0
        ? QDateTime::fromMSecsSinceEpoch(qRound64(value.toDouble() * 1000)).toString("MM-dd HH:mm:ss") : "未记录";
}
QIcon harnessIcon(const QString &harness) {
    const auto name = QMap<QString, QString>{{"codex", "openai"}, {"claude", "claude-color"}, {"claudecode", "claude-color"},
        {"claude-code", "claude-color"}, {"cursor", "cursor"}, {"dsh", "dsh"}}.value(harness);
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

ConnectionView::ConnectionView(QWidget *parent) : QWidget(parent) {
    auto *layout = new QVBoxLayout(this); layout->setContentsMargins(0, 10, 0, 0); layout->setSpacing(10);
    auto *heading = new QLabel("Agent 连接状态"); heading->setObjectName("taskHeading"); layout->addWidget(heading);
    auto *toolbar = new QHBoxLayout; observation->setObjectName("muted"); observation->setWordWrap(true); toolbar->addWidget(observation, 1);
    toolbar->addWidget(refresh); toolbar->addWidget(probe); toolbar->addWidget(bridge); layout->addLayout(toolbar);
    connect(bridge, &QPushButton::clicked, this, [this]() { selectBridge(); });
    auto *help = new QLabel("自动观察连接心跳；Codex 同时读取原生轮次状态。点击 Harness 后可验证对应连接，不调用模型或派发任务。");
    help->setWordWrap(true); help->setObjectName("muted"); layout->addWidget(help);
    harnessGrid->setContentsMargins(0, 4, 0, 4); harnessGrid->setHorizontalSpacing(18); harnessGrid->setVerticalSpacing(6);
    harnessGrid->setColumnStretch(0, 1); harnessGrid->setColumnStretch(1, 1); layout->addWidget(harnesses);
    progress->setRange(0, 0); progress->setTextVisible(false); progress->setFixedHeight(3); progress->hide(); layout->addWidget(progress);
    sessionHeading->setObjectName("paneTitle"); layout->addWidget(sessionHeading);
    agents->setHeaderLabels({"会话 / 标识", "连接状态", "执行状态", "关联任务"}); agents->setRootIsDecorated(false);
    agents->setUniformRowHeights(true); agents->setWordWrap(false); agents->setTextElideMode(Qt::ElideRight);
    agents->setSelectionMode(QAbstractItemView::SingleSelection); agents->setAccessibleName("Harness 会话列表");
    agents->header()->setStretchLastSection(false); agents->header()->setSectionResizeMode(0, QHeaderView::Stretch);
    agents->setColumnWidth(1, 100); agents->setColumnWidth(2, 100); agents->setColumnWidth(3, 80);
    detail->setReadOnly(true); detail->setLineWrapMode(QPlainTextEdit::WidgetWidth); detail->setAccessibleName("连接状态与证据详情");
    auto *split = new QSplitter(Qt::Vertical); split->setChildrenCollapsible(false); split->addWidget(agents); split->addWidget(detail); split->setSizes({240, 280}); layout->addWidget(split, 1);
    verification->setWordWrap(true); verification->setTextFormat(Qt::PlainText); verification->setObjectName("muted");
    verification->setText("尚未主动验证。心跳只确认插件与项目通道；模型可用性需要独立验收。"); layout->addWidget(verification);
    connect(agents, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) { if (item) selected = item->data(0, Qt::UserRole).toString(); showDetail(); });
    connect(agents, &QTreeWidget::itemDoubleClicked, this, [this]() {
        auto *dialog = new QDialog(this); dialog->setAttribute(Qt::WA_DeleteOnClose); dialog->setWindowTitle("会话详情"); dialog->resize(700, 480);
        auto *body = new QVBoxLayout(dialog); auto *record = new QPlainTextEdit(detail->toPlainText()); record->setReadOnly(true); body->addWidget(record);
        auto *close = new QDialogButtonBox(QDialogButtonBox::Close); connect(close, &QDialogButtonBox::rejected, dialog, &QDialog::close); body->addWidget(close); dialog->show();
    });
    connect(refresh, &QPushButton::clicked, this, [this]() {
        if (!request || busy) return;
        request("GET", "/api/connections", {}, [this](const QJsonObject &value) {
            if (value.contains("error")) unavailable(value.value("message").toString(value.value("error").toString()));
            else updateState(value);
        });
    });
    connect(probe, &QPushButton::clicked, this, [this]() { verify(); });
    auto *timer = new QTimer(this); connect(timer, &QTimer::timeout, this, [this]() { if (!snapshot.isEmpty() && isVisible()) render(); }); timer->start(1000);
}

void ConnectionView::updateState(const QJsonObject &value) {
    if (value.isEmpty() || value.value("checked_at").toDouble() < snapshot.value("checked_at").toDouble()) return;
    snapshot = value; render();
}
void ConnectionView::unavailable(const QString &reason) {
    snapshot = {}; agents->clear(); detail->setPlainText("连接状态暂不可用\n" + reason);
    observation->setText("服务状态无法读取；不沿用上次的已连接状态。");
    for (auto *tile : tiles) { tile->findChild<QLabel *>("dot")->setStyleSheet("background:#595959; border-radius:4px;"); tile->setToolTip("服务不可达，在线情况未确认"); }
}
void ConnectionView::render() {
    const auto now = QDateTime::currentMSecsSinceEpoch() / 1000.0;
    const auto checked = snapshot.value("checked_at").toDouble();
    observation->setText("自动观察 · 最近读取 " + timestamp(snapshot.value("checked_at")) + (now - checked >= 10 ? " · 读取已过期" : ""));
    groups.clear();
    for (const auto &value : snapshot.value("agents").toArray()) {
        auto item = value.toObject(); auto state = item.value("status").toString();
        const auto ttl = item.value("evidence_ttl_seconds").toDouble(10);
        if (state == "connected" && (now - checked >= 10 || now - item.value("last_seen").toDouble() >= ttl)) {
            state = "stale"; item.insert("detail", "观察证据已过期，请刷新或主动验证后判断。");
        }
        item.insert("status", state);
        const auto key = item.value("kind") == "controller" ? item.value("harness").toString() : item.value("id") == "dsh:desktop" ? QString("dsh") : QString("conductor");
        auto group = groups.value(key, item); auto sessions = group.value("sessions").toArray();
        if (groups.contains(key)) {
            for (const auto &session : item.value("sessions").toArray()) sessions.append(session);
            const QMap<QString, int> priority{{"connected", 5}, {"observed", 4}, {"stale", 3}, {"offline", 2}, {"unverified", 1}};
            if (priority.value(state) > priority.value(group.value("status").toString())) group = item;
        }
        group.insert("sessions", sessions); groups.insert(key, group);
    }
    const QMap<QString, QString> names{{"conductor", "Conductor"}, {"dsh", "DSH"}, {"codex", "Codex"}, {"cursor", "Cursor"}, {"claude", "Claude Code"}, {"claudecode", "Claude Code"}, {"claude-code", "Claude Code"}};
    int position = 0;
    for (auto iterator = groups.cbegin(); iterator != groups.cend(); ++iterator, ++position) {
        const auto key = iterator.key(); const auto group = iterator.value();
        auto *tile = tiles.value(key);
        if (!tile) {
            tile = new QToolButton; tile->setObjectName("harnessTile"); tile->setCheckable(true); tile->setMinimumHeight(54); tile->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
            auto *row = new QHBoxLayout(tile); row->setContentsMargins(10, 8, 10, 8); row->setSpacing(10);
            auto *logo = new QLabel; logo->setPixmap(harnessIcon(key).pixmap(QSize(28, 28), devicePixelRatioF())); logo->setFixedSize(28, 28);
            auto *name = new QLabel(names.value(key, key)); name->setStyleSheet("font-size:16px;");
            auto *dot = new QLabel; dot->setObjectName("dot"); dot->setFixedSize(8, 8);
            auto *count = new QLabel; count->setObjectName("count"); count->setStyleSheet("color:#a6a6a6;");
            for (auto *label : {logo, name, dot, count}) { label->setAttribute(Qt::WA_TransparentForMouseEvents); row->addWidget(label); }
            row->addStretch(); tiles.insert(key, tile);
            connect(tile, &QToolButton::clicked, this, [this, key]() { selectedHarness = key; selected.clear(); render(); });
        }
        tile->show(); harnessGrid->addWidget(tile, position / 2, position % 2);
        const auto status = group.value("status").toString();
        tile->findChild<QLabel *>("dot")->setStyleSheet(QString("background:%1; border-radius:4px;").arg(status == "connected" ? Theme::success : status == "unverified" || status == "observed" ? Theme::connector : Theme::warning));
        tile->findChild<QLabel *>("count")->setText(key == "conductor" ? QString() : QString::number(group.value("sessions").toArray().size()));
        tile->setChecked(selectedHarness == key); tile->setToolTip(names.value(key, key) + " · " + stateName(status) + "\n" + group.value("detail").toString() + "\n点击查看会话");
        tile->setAccessibleName(names.value(key, key) + " · " + stateName(status) + " · 点击查看会话");
    }
    for (auto iterator = tiles.cbegin(); iterator != tiles.cend(); ++iterator) if (!groups.contains(iterator.key())) iterator.value()->hide();
    QSignalBlocker block(agents); agents->clear();
    const auto group = groups.value(selectedHarness); const auto sessions = group.value("sessions").toArray();
    if (!busy) {
        const bool supported = QStringList{"dsh", "codex", "cursor", "pi", "workbuddy"}.contains(selectedHarness);
        probe->setEnabled(supported);
        probe->setText(supported ? "验证 " + names.value(selectedHarness, selectedHarness) + " 状态" : "本地服务已响应");
    }
    sessionHeading->setText(names.value(selectedHarness, selectedHarness) + " · " + stateName(group.value("status").toString())
        + QString(" · %1 个会话记录 · 单击查看，双击展开详情").arg(sessions.size()));
    QTreeWidgetItem *preferred = nullptr; int preferredScore = -1;
    for (const auto &value : sessions) {
        const auto session = value.toObject(); auto status = session.value("connection_status").toString();
        if (session.value("source") == "plugin_heartbeat") status = group.value("status").toString();
        else if (status == "connected" && (now - checked >= 10 || now - session.value("last_seen").toDouble() >= session.value("evidence_ttl_seconds").toDouble(10))) status = "stale";
        const auto sessionId = session.value("session_id").toString();
        const auto title = session.value("title").toString().isEmpty() ? sessionId : session.value("title").toString()
            + (session.value("title").toString() != sessionId ? " · " + sessionId.left(8) + "…" + sessionId.right(6) : QString());
        auto *row = new QTreeWidgetItem(agents, {title + (session.value("bound").toBool() ? " · 当前绑定" : ""), stateName(status),
            session.value("state").toString().isEmpty() ? QString("未上报") : stateName(session.value("state").toString()), QString::number(session.value("tasks").toArray().size())});
        row->setData(0, Qt::UserRole, session.value("session_id").toString());
        row->setForeground(1, QColor(status == "connected" ? Theme::success : status == "unverified" || status == "observed" ? Theme::secondary : Theme::warning));
        for (int column = 0; column < 4; ++column) row->setToolTip(column, session.value("session_id").toString() + "\n" + row->text(column));
        if (session.value("session_id").toString() == selected) agents->setCurrentItem(row);
        const int score = session.value("bound").toBool() ? 5 : status == "connected" && session.value("state") == "working" ? 4 : status == "connected" ? 3 : session.value("native_verified").toBool() ? 2 : 0;
        if (score > preferredScore) { preferred = row; preferredScore = score; }
    }
    if (!agents->currentItem() && preferred) { agents->setCurrentItem(preferred); selected = preferred->data(0, Qt::UserRole).toString(); }
    showDetail();
}
void ConnectionView::showDetail() {
    const auto group = groups.value(selectedHarness); const auto route = group.value("route").toObject();
    if (!agents->currentItem()) { detail->setPlainText(group.value("label").toString() + "\n" + group.value("detail").toString() + "\n尚未上报会话。\n" + route.value("detail").toString()); return; }
    const auto id = agents->currentItem()->data(0, Qt::UserRole).toString();
    for (const auto &value : group.value("sessions").toArray()) {
        const auto item = value.toObject(); if (item.value("session_id").toString() != id) continue;
        QStringList lines{"会话：" + id, "所属 Harness：" + stateName(group.value("status").toString()) + " · " + group.value("detail").toString(),
            "当前状态：" + agents->currentItem()->text(1), "执行状态：" + agents->currentItem()->text(2),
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
            lines << "" << "当前项目执行路由：" + (group.value("status") == "connected" ? stateName(route.value("status").toString()) : QString("未就绪")) << route.value("detail").toString()
                  << "父会话：" + route.value("parent_session_id").toString() << "Provider / Model：" + route.value("provider").toString() + " / " + route.value("model").toString()
                  << "插件版本：" + group.value("plugin_revision").toString() << "插件实例：" + group.value("plugin_instance_id").toString();
        }
        if (!item.value("native_parent_session_id").toString().isEmpty()) lines << "原生父会话：" + item.value("native_parent_session_id").toString();
        lines << "" << "关联任务：";
        for (const auto &task : item.value("tasks").toArray()) {
            const auto record = task.toObject(); lines << "  " + record.value("title").toString() + " · " + stateName(record.value("status").toString()) + "\n  " + record.value("task_id").toString() + " / " + record.value("attempt_id").toString();
        }
        if (agents->currentItem()->text(1) == "状态过期") lines << "" << "上述证据已过期；请刷新或主动验证后再判断。";
        const auto scroll = detail->verticalScrollBar()->value(); detail->setPlainText(lines.join("\n")); detail->verticalScrollBar()->setValue(scroll); break;
    }
}
void ConnectionView::selectBridge() {
    if (!request) return;
    auto *dialog = new QDialog(this); dialog->setObjectName("nativeBridgeDialog"); dialog->setAttribute(Qt::WA_DeleteOnClose); dialog->setWindowTitle("选择原生会话桥接"); dialog->resize(720, 380);
    auto *body = new QVBoxLayout(dialog); auto *form = new QFormLayout;
    auto *codex = new QComboBox, *dsh = new QComboBox; auto *provider = new QLineEdit, *model = new QLineEdit;
    for (auto *combo : {codex, dsh}) { combo->setMinimumWidth(0); combo->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon); }
    codex->setAccessibleName("Codex 原生会话"); dsh->setAccessibleName("DSH 原生会话"); provider->setAccessibleName("DSH Provider"); model->setAccessibleName("DSH Model");
    codex->setObjectName("bridgeCodexSession"); dsh->setObjectName("bridgeDshSession");
    form->addRow("Codex 会话", codex); form->addRow("DSH 会话", dsh); form->addRow("Provider", provider); form->addRow("Model", model); body->addLayout(form);
    auto *message = new QLabel("正在读取当前项目的原生会话…"); message->setWordWrap(true); message->setTextFormat(Qt::PlainText); body->addWidget(message); body->addStretch();
    auto *actions = new QDialogButtonBox(QDialogButtonBox::Close); auto *save = actions->addButton("桥接所选会话", QDialogButtonBox::ActionRole); save->setObjectName("primary"); save->setEnabled(false);
    body->addWidget(actions); connect(actions, &QDialogButtonBox::rejected, dialog, &QDialog::close);
    QPointer<QDialog> guard(dialog);
    request("GET", "/api/sessions", {}, [this, guard, codex, dsh, provider, model, message, save](const QJsonObject &catalog) {
        if (!guard) return;
        if (catalog.contains("error")) { message->setText("会话读取失败 · " + catalog.value("message").toString()); return; }
        for (const auto &value : catalog.value("sessions").toArray()) {
            const auto item = value.toObject(); if (!item.value("bindable").toBool()) continue;
            auto *combo = item.value("harness") == "codex" ? codex : dsh;
            const auto id = item.value("session_id").toString();
            const auto label = item.value("title").toString() + " · " + id; combo->addItem(label, id);
            combo->setItemData(combo->count() - 1, label, Qt::ToolTipRole);
        }
        const auto route = catalog.value("route").toObject(); provider->setText(route.value("provider").toString()); model->setText(route.value("model").toString());
        const int bound = dsh->findData(route.value("dsh_session_id").toString()); if (bound >= 0) dsh->setCurrentIndex(bound);
        const int controller = codex->findData(route.value("codex_session_id").toString()); if (controller >= 0) codex->setCurrentIndex(controller);
        const auto revision = catalog.value("config_revision").toString();
        save->setEnabled(codex->count() > 0 && dsh->count() > 0);
        message->setText("仅列出当前项目的根会话。桥接会恢复所选 DSH 会话并保存未来任务路由；已有任务与审批继续保持原归属。不会自动发送模型请求。");
        connect(save, &QPushButton::clicked, guard, [this, guard, codex, dsh, provider, model, message, save, revision]() {
            if (!guard || provider->text().trimmed().isEmpty() || model->text().trimmed().isEmpty()) { message->setText("请选择会话并填写 Provider 和 Model。"); return; }
            const auto id = QUuid::createUuid().toString(QUuid::WithoutBraces);
            save->setEnabled(false); codex->setEnabled(false); dsh->setEnabled(false); provider->setEnabled(false); model->setEnabled(false);
            message->setText("正在恢复所选 DSH 原生会话…");
            QJsonObject args{{"request_id", id}, {"codex_session_id", codex->currentData().toString()}, {"dsh_session_id", dsh->currentData().toString()},
                {"provider", provider->text().trimmed()}, {"model", model->text().trimmed()}, {"expected_revision", revision}};
            request("POST", "/api/sessions/bridge", args, [this, guard, message, id](const QJsonObject &result) {
                if (!guard) return;
                if (result.contains("error")) { message->setText("桥接未保存 · " + result.value("message").toString()); return; }
                auto *timer = new QTimer(guard); timer->setInterval(1500);
                connect(timer, &QTimer::timeout, guard, [this, guard, message, id, timer]() {
                    timer->stop();
                    request("POST", "/api/sessions/operation", {{"request_id", id}}, [guard, message, id, timer](const QJsonObject &receipt) {
                        if (!guard) return;
                        if (receipt.contains("error")) {
                            const auto error = receipt.value("error");
                            message->setText("桥接未保存 · " + (error.isObject() ? error.toObject().value("message").toString() : receipt.value("message").toString())); return;
                        }
                        if (receipt.value("bridge_saved").toBool()) { message->setText("桥接已保存 · " + receipt.value("native_session_id").toString() + "\nDSH 原生回读通过；未来任务使用所选会话和模型。"); return; }
                        if (receipt.value("status") == "failed" || receipt.value("status") == "unknown") { message->setText("结果待检查 · " + id); return; }
                        message->setText("等待 DSH 插件处理 · " + id + "\n操作已保存；请保持 DSH 及新版 Conductor 插件运行。"); timer->start();
                    });
                });
                timer->start();
            });
        });
    });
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
            bool dialogOpened = true;
            if (agents->currentItem()) {
                const auto id = agents->currentItem()->data(0, Qt::UserRole).toString();
                agents->scrollToItem(agents->currentItem());
                const QPointF point = agents->visualItemRect(agents->currentItem()).center();
                QMouseEvent press(QEvent::MouseButtonPress, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
                QMouseEvent release(QEvent::MouseButtonRelease, point, point, Qt::LeftButton, Qt::NoButton, Qt::NoModifier);
                QApplication::sendEvent(agents->viewport(), &press); QApplication::sendEvent(agents->viewport(), &release);
                QMouseEvent doubleClick(QEvent::MouseButtonDblClick, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
                QApplication::sendEvent(agents->viewport(), &doubleClick); QApplication::sendEvent(agents->viewport(), &release);
                auto dialogs = findChildren<QDialog *>(); dialogOpened = false;
                for (auto *dialog : dialogs) if (dialog->isVisible()) {
                    auto *record = dialog->findChild<QPlainTextEdit *>(); dialogOpened |= record && record->toPlainText().contains(id); dialog->close();
                }
            }
            bool iconsReady = true;
            for (const auto &name : {"codex", "cursor", "claude", "dsh"}) iconsReady &= !harnessIcon(name).pixmap(QSize(28, 28), devicePixelRatioF()).isNull();
            const QPoint region = harnesses->mapTo(window(), QPoint());
            QJsonObject checks{{"passive_state_loaded", !snapshot.isEmpty()}, {"harness_tiles_visible", tiles.size() >= 2},
                  {"click_harness_shows_sessions", tileSelection}, {"session_detail_matches_selection", sessionDetail},
                  {"double_click_opens_session_detail", dialogOpened}, {"harness_icons_rendered", iconsReady},
                  {"active_check_completed", value.contains("probe")}, {"controls_reenabled", probe->isEnabled() && refresh->isEnabled()},
                  {"controller_online_status_has_evidence", honestRegistration}, {"no_model_request", value.value("probe").toObject().value("model_request_sent") == false},
                  {"primary_action_within_window", window()->rect().contains(QRect(probe->mapTo(window(), QPoint()), probe->size()))},
                  {"harness_region", QJsonArray{region.x(), region.y(), harnesses->width(), harnesses->height()}}, {"probe", value.value("probe")}};
            bridge->click();
            QTimer::singleShot(1200, this, [this, checks, done]() mutable {
                auto *dialog = findChild<QDialog *>("nativeBridgeDialog");
                auto *codex = dialog ? dialog->findChild<QComboBox *>("bridgeCodexSession") : nullptr;
                auto *dsh = dialog ? dialog->findChild<QComboBox *>("bridgeDshSession") : nullptr;
                checks.insert("native_bridge_picker_opens", dialog && dialog->isVisible());
                checks.insert("native_picker_has_both_harnesses", codex && dsh);
                checks.insert("native_picker_codex_count", codex ? codex->count() : 0);
                checks.insert("native_picker_dsh_count", dsh ? dsh->count() : 0);
                if (dialog) {
                    const auto folder = qApp->property("smokeOutput").toString();
                    if (!folder.isEmpty()) dialog->grab().save(folder + "/native-bridge-picker.png");
                    dialog->close();
                }
                done(checks);
            });
        }
    });
}
void ConnectionView::runSmoke(std::function<void(QJsonObject)> done) {
    if (tiles.contains("codex")) tiles.value("codex")->click();
    smokeDone = std::move(done); probe->click();
}
