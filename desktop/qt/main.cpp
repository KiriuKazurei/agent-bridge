#include <QtWidgets>
#include <QtConcurrent>
#include <QSvgRenderer>
#include <functional>
#include <memory>
#include "workbench.h"
#include "theme.h"
#include "windowchrome.h"

extern "C" {
void *bridge_open(const char *, const char *, const char *, char **);
char *bridge_request(const void *, const char *, const char *, const char *);
void bridge_free(char *);
void bridge_close(void *);
}

using Runtime = std::shared_ptr<void>;
static QString pretty(const QJsonValue &value) {
    return QString::fromUtf8(value.isArray() ? QJsonDocument(value.toArray()).toJson(QJsonDocument::Indented)
                                           : QJsonDocument(value.toObject()).toJson(QJsonDocument::Indented));
}
static QString statusText(const QString &s) {
    static const QMap<QString, QString> names{{"ready", "就绪"}, {"pending", "等待"}, {"running", "执行中"},
        {"blocked", "阻塞"}, {"completed", "待验收"}, {"accepted", "已验收"}, {"cancelled", "已取消"},
        {"failed", "失败"}, {"in_review", "审查中"}, {"cancelling", "取消中"}, {"dispatched", "已派发"},
        {"decided", "已决定 · 等待原生回执"}, {"resolved", "原生已回执"}, {"expired", "已过期"}};
    return names.value(s, s);
}

class Window : public ChromeWindow {
    Runtime runtime;
    QListWidget *navigation = new QListWidget;
    QWidget *rail = new QWidget;
    QLabel *brand = new QLabel("CONDUCTOR"), *subtitle = new QLabel("Agent Bridge / 0.2"), *railFooter = new QLabel("Codex → DSH\n原生执行 · 独立验收");
    QToolButton *railToggle = new QToolButton;
    bool railCollapsed = false;
    QStackedWidget *pages = new QStackedWidget;
    QLabel *summary = new QLabel("正在连接项目…"), *connection = new QLabel("连接中");
    ElidedLabel *config = new ElidedLabel;
    QTreeWidget *requirements = new QTreeWidget, *edges = new QTreeWidget, *approvals = new QTreeWidget;
    QPlainTextEdit *approvalDetail = new QPlainTextEdit, *settings = new QPlainTextEdit;
    Workbench *workbench = new Workbench;
    QPushButton *allow = new QPushButton("仅允许这一次"), *reject = new QPushButton("拒绝请求");
    QJsonObject currentState;
    QJsonArray approvalItems;
    QString selectedTask, selectedApproval, displayedApproval, smokeOutput;
    bool loading = false, deciding = false, captured = false;

    QIcon railIcon(const QString &name) const {
        QFile file(":/icons/" + name + ".svg"); file.open(QIODevice::ReadOnly);
        auto svgData = file.readAll(); svgData.replace("<svg ", "<svg fill=\"#f0f0f0\" ");
        svgData.replace("currentColor", Theme::text);
        QSvgRenderer renderer(svgData);
        QIcon icon;
        for (const qreal dpi : {1.0, 1.25, 1.5, 2.0, 2.5, 3.0}) {
            const int pixels = qRound(Theme::navigationIconSize * dpi);
            QPixmap pixmap(pixels, pixels); pixmap.setDevicePixelRatio(dpi); pixmap.fill(Qt::transparent);
            QPainter painter(&pixmap);
            // QPixmap dimensions are physical pixels; SVG bounds must be logical.
            renderer.render(&painter, QRectF(0, 0, Theme::navigationIconSize, Theme::navigationIconSize));
            painter.end(); icon.addPixmap(pixmap);
        }
        return icon;
    }
    QJsonObject inspectIcons() const {
        bool complete = true, sized = true;
        QJsonArray samples;
        for (const auto &name : {"appstore", "profile", "apartment", "safety-certificate", "setting", "menu-fold", "menu-unfold"}) {
            const auto icon = railIcon(name);
            for (const qreal dpi : {1.0, 1.25, 1.5, 2.0}) {
                const auto pixmap = icon.pixmap(QSize(Theme::navigationIconSize, Theme::navigationIconSize), dpi);
                const auto bitmap = pixmap.toImage(); QRect ink;
                for (int y = 0; y < bitmap.height(); ++y) for (int x = 0; x < bitmap.width(); ++x)
                    if (bitmap.pixelColor(x, y).alpha() >= 192) ink |= QRect(x, y, 1, 1);
                const bool inside = !ink.isEmpty() && ink.left() > 0 && ink.top() > 0
                    && ink.right() < bitmap.width() - 1 && ink.bottom() < bitmap.height() - 1;
                const QSizeF logical = pixmap.deviceIndependentSize();
                sized &= qAbs(logical.width() - Theme::navigationIconSize) < 0.01 && qAbs(logical.height() - Theme::navigationIconSize) < 0.01;
                complete &= inside;
                samples.append(QJsonObject{{"icon", name}, {"dpr", dpi}, {"pixels", bitmap.width()}, {"unclipped", inside}});
            }
        }
        return {{"logical_size", Theme::navigationIconSize}, {"window_dpr", devicePixelRatioF()},
            {"unclipped", complete}, {"sizes_consistent", sized}, {"samples", samples}};
    }
    void toggleNavigation() {
        railCollapsed = !railCollapsed; rail->setFixedWidth(railCollapsed ? 64 : 176);
        brand->setText(railCollapsed ? "C" : "CONDUCTOR"); subtitle->setVisible(!railCollapsed); railFooter->setVisible(!railCollapsed);
        for (int i = 0; i < navigation->count(); ++i) {
            auto *item = navigation->item(i); item->setText(railCollapsed ? QString() : item->data(Qt::UserRole).toString());
        }
        railToggle->setChecked(!railCollapsed); railToggle->setText(railCollapsed ? QString() : "收起导航");
        railToggle->setIcon(railIcon(railCollapsed ? "menu-unfold" : "menu-fold"));
        railToggle->setToolButtonStyle(railCollapsed ? Qt::ToolButtonIconOnly : Qt::ToolButtonTextBesideIcon);
        railToggle->setAccessibleName(railCollapsed ? "展开导航" : "收起导航");
        railToggle->setToolTip(railToggle->accessibleName() + " · Ctrl+B");
    }

    static QTreeWidget *table(QTreeWidget *widget, const QStringList &headers) {
        widget->setHeaderLabels(headers); widget->setRootIsDecorated(false); widget->setAlternatingRowColors(true);
        widget->setSelectionMode(QAbstractItemView::SingleSelection); widget->setUniformRowHeights(true);
        widget->header()->setStretchLastSection(true); widget->setMinimumHeight(110);
        widget->setWordWrap(false); return widget;
    }
    static QPlainTextEdit *reader(QPlainTextEdit *widget) {
        widget->setReadOnly(true); widget->setLineWrapMode(QPlainTextEdit::WidgetWidth);
        widget->setFont(QFont("Cascadia Mono", 10)); return widget;
    }
    void request(const QByteArray &method, const QByteArray &path, const QJsonObject &body,
                 std::function<void(QJsonObject)> done) {
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [watcher, done]() {
            const auto raw = watcher->result(); watcher->deleteLater();
            QJsonParseError error; const auto doc = QJsonDocument::fromJson(raw, &error);
            done(error.error == QJsonParseError::NoError && doc.isObject() ? doc.object()
                 : QJsonObject{{"error", "invalid_response"}, {"message", QString::fromUtf8(raw.left(300))}});
        });
        const auto handle = runtime;
        watcher->setFuture(QtConcurrent::run([handle, method, path, body]() {
            const auto json = body.isEmpty() ? QByteArray() : QJsonDocument(body).toJson(QJsonDocument::Compact);
            char *value = bridge_request(handle.get(), method.constData(), path.constData(), json.constData());
            const QByteArray result(value); bridge_free(value); return result;
        }));
    }
    void refresh() {
        if (loading) return;
        loading = true;
        request("GET", "/api/state", {}, [this](const QJsonObject &state) {
            loading = false;
            if (state.contains("error")) { connection->setText("连接异常 · " + state.value("message").toString(state.value("error").toString())); return; }
            currentState = state;
            connection->setText("已连接  ·  " + QTime::currentTime().toString("HH:mm:ss"));
            const auto graph = state.value("graph").toObject();
            const auto taskItems = graph.value("tasks").toArray();
            int active = 0, attention = 0, accepted = 0, pending = 0;
            for (const auto &t : taskItems) {
                const auto s = t.toObject().value("status").toString();
                if (QStringList{"running", "dispatched", "cancelling"}.contains(s)) ++active;
                if (QStringList{"blocked", "failed", "completed", "in_review", "rework"}.contains(s)) ++attention;
                if (s == "accepted") ++accepted;
            }
            approvalItems = state.value("approvals").toArray();
            for (const auto &a : approvalItems) if (a.toObject().value("status") == "pending") ++pending;
            summary->setText(QString("%1 个任务     %2 个执行中     %3 个需关注     %4 个已验收     %5 个待审批").arg(taskItems.size()).arg(active).arg(attention).arg(accepted).arg(pending));
            const QString approvalLabel = QString("审批收件箱%1").arg(pending ? QString(" · %1").arg(pending) : "");
            navigation->item(3)->setData(Qt::UserRole, approvalLabel);
            navigation->item(3)->setData(Qt::AccessibleTextRole, approvalLabel); navigation->item(3)->setToolTip(approvalLabel);
            if (!railCollapsed) navigation->item(3)->setText(approvalLabel);
            workbench->setState(state);
            requirements->clear();
            for (const auto &r : graph.value("requirements").toArray()) {
                const auto item = r.toObject();
                new QTreeWidgetItem(requirements, {item.value("title").toString(), item.value("status").toString(), item.value("requirement_id").toString()});
            }
            edges->clear();
            for (const auto &e : graph.value("edges").toArray()) {
                const auto item = e.toObject();
                new QTreeWidgetItem(edges, {item.value("from_task").toString(), item.value("edge_type").toString(), item.value("to_task").toString()});
            }
            { QSignalBlocker blocker(approvals); approvals->clear();
                for (const auto &a : approvalItems) {
                    const auto item = a.toObject(); const auto parent = item.value("parent").toObject();
                    auto *row = new QTreeWidgetItem(approvals, {statusText(item.value("status").toString()), item.value("tool_name").toString(),
                        item.value("task_id").toString(), parent.value("host").toString() + " / " + parent.value("session_id").toString()});
                    row->setData(0, Qt::UserRole, item.value("approval_id").toString());
                    if (item.value("approval_id").toString() == selectedApproval) approvals->setCurrentItem(row);
                }
            }
            showApproval();
            config->setText(state.value("project").toString());
            settings->setPlainText("项目\n" + state.value("project").toString() + "\n\nDSH 绑定\n" + pretty(state.value("dsh"))
                + "\n执行器与主控\n" + pretty(state.value("capabilities"))
                + "\n界面关闭后，原生 DSH 任务继续执行。计划、派发与验收仍由主控聊天完成。\n审批插件从 .conductor/approval-bridge.json 发现当前连接。\n");
            if (!smokeOutput.isEmpty() && !captured) {
                captured = true;
                QTimer::singleShot(300, this, [this]() {
                    QDir().mkpath(smokeOutput); grab().save(smokeOutput + "/tasks.png");
                    auto checks = workbench->inspectInteractions();
                    const auto iconChecks = inspectIcons();
                    checks.insert("navigation_icons_ok", iconChecks.value("unclipped").toBool() && iconChecks.value("sizes_consistent").toBool());
                    QFile iconsResult(smokeOutput + "/icons.json"); iconsResult.open(QIODevice::WriteOnly);
                    iconsResult.write(QJsonDocument(iconChecks).toJson());
                    railToggle->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    const bool collapsed = railCollapsed && rail->width() == 64 && navigation->item(3)->text().isEmpty();
                    navigation->setCurrentRow(1); const bool navigable = pages->currentIndex() == 1; navigation->setCurrentRow(0);
                    grab().save(smokeOutput + "/navigation-collapsed.png");
                    workbench->toggleAgents(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    grab().save(smokeOutput + "/both-collapsed.png");
                    workbench->toggleAgents(); railToggle->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    checks.insert("navigation_collapse_ok", collapsed && navigable && !railCollapsed && rail->width() == 176 && !navigation->item(3)->text().isEmpty());
                    QFile workbenchResult(smokeOutput + "/workbench.json"); workbenchResult.open(QIODevice::WriteOnly);
                    workbenchResult.write(QJsonDocument(checks).toJson());
                    grab().save(smokeOutput + "/workbench.png");
                    navigation->setCurrentRow(3);
                    if (approvals->topLevelItemCount()) approvals->setCurrentItem(approvals->topLevelItem(0));
                    QTimer::singleShot(250, this, [this]() {
                        grab().save(smokeOutput + "/approvals.png");
                        QFile file(smokeOutput + "/result.json"); file.open(QIODevice::WriteOnly);
                        file.write(QJsonDocument(QJsonObject{{"visible", isVisible()}, {"state_loaded", true},
                            {"task_count", workbench->taskCount()}, {"approval_count", approvals->topLevelItemCount()},
                            {"width", width()}, {"height", height()}, {"qt_version", qVersion()},
                            {"font_family", QFontInfo(font()).family()}, {"allow_enabled", allow->isEnabled()}}).toJson());
                        inspectChrome([this](const QJsonObject &checks) {
                            QFile chromeResult(smokeOutput + "/chrome.json"); chromeResult.open(QIODevice::WriteOnly);
                            chromeResult.write(QJsonDocument(checks).toJson());
                            navigation->setCurrentRow(0);
                            QTimer::singleShot(100, this, [this]() { grab().save(smokeOutput + "/chrome-restored.png"); });
                        });
                    });
                });
            }
        });
    }
    void loadTask(const QString &id) {
        request("GET", "/api/task?id=" + QUrl::toPercentEncoding(id), {}, [this, id](const QJsonObject &value) {
            if (selectedTask == id) workbench->setTaskDetail(value);
        });
    }
    QJsonObject selectedRequest() const {
        for (const auto &a : approvalItems) if (a.toObject().value("approval_id").toString() == selectedApproval) return a.toObject();
        return {};
    }
    void showApproval() {
        const auto item = selectedRequest();
        const bool pending = item.value("status") == "pending" && !deciding;
        allow->setEnabled(pending); reject->setEnabled(pending);
        if (item.isEmpty()) {
            approvalDetail->setPlainText("暂无选中的审批请求。\n\n子 Agent 的请求会同时进入主控聊天收件箱和这里。\n允许仅适用于本次动作；实际执行结果以 DSH 原生回执为准。"); return;
        }
        const auto action = item.value("action").toObject(), parent = item.value("parent").toObject();
        const auto expires = QDateTime::fromSecsSinceEpoch(static_cast<qint64>(item.value("expires_at").toDouble()));
        const QString text = "状态：" + statusText(item.value("status").toString())
            + "\n工具：" + item.value("tool_name").toString() + "\n原因：" + item.value("reason").toString()
            + "\n执行目录：" + action.value("cwd").toString() + "\n有效至：" + expires.toLocalTime().toString(Qt::ISODate)
            + "\n\n完整动作\n" + pretty(action)
            + "\n接收方：" + parent.value("host").toString() + " / " + parent.value("session_id").toString()
            + "\n任务：" + item.value("task_id").toString() + "\n执行尝试：" + item.value("attempt_id").toString()
            + "\n原生会话：" + item.value("native_session_id").toString()
            + "\n原生审批：" + item.value("native_approval_id").toString()
            + "\n动作指纹：" + item.value("fingerprint").toString()
            + "\n\n用户决定\n" + (item.value("decision").isNull() ? QString("尚未决定\n") : pretty(item.value("decision")))
            + "\n原生回执\n" + (item.value("native_ack").isNull() ? QString("尚未收到\n") : pretty(item.value("native_ack")));
        if (text != approvalDetail->toPlainText()) {
            const int scroll = approvalDetail->verticalScrollBar()->value();
            approvalDetail->setPlainText(text);
            if (displayedApproval == selectedApproval) approvalDetail->verticalScrollBar()->setValue(scroll);
            displayedApproval = selectedApproval;
        }
    }
    void decide(const QString &outcome) {
        const auto item = selectedRequest(); if (item.value("status") != "pending" || deciding) return;
        QMessageBox confirm(QMessageBox::Question, "确认本次审批", outcome == "allowed-once" ? "仅允许这一次操作？" : "拒绝这一次操作？",
                            QMessageBox::Yes | QMessageBox::No, this);
        confirm.setInformativeText("工具：" + item.value("tool_name").toString() + "\n任务：" + item.value("task_id").toString() + "\n原因：" + item.value("reason").toString());
        confirm.setDetailedText(pretty(item.value("action"))); confirm.setDefaultButton(QMessageBox::No);
        if (confirm.exec() != QMessageBox::Yes) return;
        deciding = true; showApproval();
        request("POST", "/api/approvals/decide", {{"approval_id", item.value("approval_id")}, {"fingerprint", item.value("fingerprint")}, {"outcome", outcome}},
            [this](const QJsonObject &result) {
                deciding = false;
                if (result.contains("error")) QMessageBox::warning(this, "审批未提交", result.value("message").toString(result.value("error").toString()));
                refresh();
            });
    }
public:
    Window(Runtime handle, const QString &smoke) : runtime(std::move(handle)), smokeOutput(smoke) {
        setWindowTitle("Conductor · Agent Bridge"); setMinimumSize(960, 640);
        const auto available = QGuiApplication::primaryScreen()->availableGeometry().size();
        resize(qMin(1500, available.width() - 60), qMin(940, available.height() - 60));
        setFont(QFont("Microsoft YaHei UI", 10));
        auto *root = new QWidget; root->setObjectName("root"); auto *layout = new QHBoxLayout(root); layout->setContentsMargins(12, 12, 12, 12); layout->setSpacing(0);
        rail->setObjectName("rail"); rail->setFixedWidth(176); auto *railLayout = new QVBoxLayout(rail); railLayout->setContentsMargins(10, 12, 10, 10);
        brand->setObjectName("brand"); brand->setAlignment(Qt::AlignCenter); railLayout->addWidget(brand); addTitleDragWidget(brand);
        subtitle->setObjectName("muted"); subtitle->setAlignment(Qt::AlignCenter); railLayout->addWidget(subtitle); addTitleDragWidget(subtitle);
        navigation->addItems({"任务工作台", "需求追踪", "依赖关系", "审批收件箱", "连接与设置"});
        const QString icons[]{"appstore", "profile", "apartment", "safety-certificate", "setting"};
        for (int i = 0; i < navigation->count(); ++i) {
            auto *item = navigation->item(i); item->setSizeHint(QSize(44, 46)); item->setData(Qt::UserRole, item->text());
            item->setData(Qt::AccessibleTextRole, item->text()); item->setToolTip(item->text()); item->setIcon(railIcon(icons[i]));
        }
        navigation->setIconSize(QSize(Theme::navigationIconSize, Theme::navigationIconSize)); navigation->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        navigation->setObjectName("navigation"); railLayout->addWidget(navigation, 1);
        railFooter->setObjectName("muted"); railFooter->setWordWrap(true); railLayout->addWidget(railFooter);
        railToggle->setObjectName("railToggle"); railToggle->setText("收起导航"); railToggle->setIcon(railIcon("menu-fold"));
        railToggle->setIconSize(navigation->iconSize());
        railToggle->setToolButtonStyle(Qt::ToolButtonTextBesideIcon); railToggle->setMinimumHeight(36);
        railToggle->setCheckable(true); railToggle->setChecked(true); railToggle->setAccessibleName("收起导航"); railToggle->setToolTip("收起导航 · Ctrl+B");
        railLayout->addWidget(railToggle); connect(railToggle, &QToolButton::clicked, this, [this]() { toggleNavigation(); });
        auto *toggle = new QShortcut(QKeySequence("Ctrl+B"), this); connect(toggle, &QShortcut::activated, this, [this]() { toggleNavigation(); });
        layout->addWidget(rail);
        auto *content = new QWidget; auto *contentLayout = new QVBoxLayout(content); contentLayout->setContentsMargins(20, 8, 4, 0); contentLayout->setSpacing(8);
        auto *title = new QLabel("任务工作台"); title->setObjectName("title"); contentLayout->addWidget(createCaptionBar(title));
        config->setTextInteractionFlags(Qt::TextSelectableByMouse); config->setObjectName("muted"); contentLayout->addWidget(config);
        summary->setObjectName("summary"); summary->setWordWrap(true); contentLayout->addWidget(summary);
        pages->addWidget(workbench);
        table(requirements, {"需求", "状态", "需求 ID"})->setColumnWidth(0, 400); pages->addWidget(requirements);
        table(edges, {"上游任务", "关系", "下游任务"})->setColumnWidth(0, 350); edges->setColumnWidth(1, 100); pages->addWidget(edges);
        auto *approvalPage = new QWidget; auto *approvalLayout = new QVBoxLayout(approvalPage); approvalLayout->setContentsMargins(0, 0, 0, 0);
        auto *notice = new QLabel("请求发往任务所属的主控聊天；两个入口共享同一次决定。请先检查完整动作与执行目录。"); notice->setWordWrap(true); approvalLayout->addWidget(notice);
        auto *approvalSplit = new QSplitter(Qt::Vertical);
        table(approvals, {"状态", "工具", "任务", "父聊天"}); approvals->setColumnWidth(0, 210); approvals->setColumnWidth(1, 90); approvals->setColumnWidth(2, 200);
        approvalSplit->addWidget(approvals); approvalSplit->addWidget(reader(approvalDetail)); approvalSplit->setSizes({220, 320}); approvalLayout->addWidget(approvalSplit);
        auto *actions = new QHBoxLayout; actions->addStretch(); reject->setMinimumHeight(42); allow->setMinimumHeight(42); allow->setObjectName("primary");
        actions->addWidget(reject); actions->addWidget(allow); approvalLayout->addLayout(actions); pages->addWidget(approvalPage);
        pages->addWidget(reader(settings)); contentLayout->addWidget(pages, 1);
        auto *bottom = new QHBoxLayout; connection->setObjectName("muted"); connection->setWordWrap(true); bottom->addWidget(connection, 1);
        auto *refreshButton = new QPushButton("刷新"); refreshButton->setMinimumHeight(36); bottom->addWidget(refreshButton); contentLayout->addLayout(bottom);
        layout->addWidget(content, 1); setCentralWidget(root);
        connect(navigation, &QListWidget::currentRowChanged, pages, &QStackedWidget::setCurrentIndex);
        connect(navigation, &QListWidget::currentRowChanged, this, [this, title](int row) { if (row >= 0) title->setText(navigation->item(row)->data(Qt::UserRole).toString()); });
        workbench->taskSelected = [this](const QString &id) { selectedTask = id; loadTask(id); };
        connect(approvals, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) { selectedApproval = item ? item->data(0, Qt::UserRole).toString() : ""; showApproval(); });
        connect(allow, &QPushButton::clicked, this, [this]() { decide("allowed-once"); }); connect(reject, &QPushButton::clicked, this, [this]() { decide("rejected"); });
        connect(refreshButton, &QPushButton::clicked, this, [this]() { refresh(); });
        navigation->setCurrentRow(0); auto *timer = new QTimer(this); connect(timer, &QTimer::timeout, this, [this]() { refresh(); }); timer->start(1800);
        showApproval(); refresh();
    }
};

int main(int argc, char **argv) {
    QApplication app(argc, argv); QApplication::setStyle("Fusion");
    app.setFont(QFont("Microsoft YaHei UI", 10));
    QCoreApplication::setApplicationName("ConductorDesktop"); QCoreApplication::setApplicationVersion("0.2.0");
    QCommandLineParser parser; parser.addHelpOption();
    parser.addOption(QCommandLineOption(QStringList{"project"}, "Project directory", "path"));
    parser.addOption(QCommandLineOption(QStringList{"python"}, "Python executable", "path"));
    parser.addOption(QCommandLineOption(QStringList{"source"}, "Conductor source/import directory", "path"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-output"}, "Capture loaded views", "path"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-close-ms"}, "Close only this GUI after milliseconds", "ms"));
    parser.addOption(QCommandLineOption(QStringList{"window-size"}, "Initial logical size, e.g. 1024x760", "size")); parser.process(app);
    const QString project = parser.value("project"), source = parser.value("source"), python = parser.value("python");
    if (project.isEmpty() || source.isEmpty() || python.isEmpty()) { QMessageBox::critical(nullptr, "启动参数", "请使用 scripts/start-desktop.ps1 启动，或提供 --project、--python、--source。"); return 2; }
    QDir().mkpath(project + "/.conductor");
    char *error = nullptr;
    Runtime runtime(bridge_open(project.toUtf8().constData(), python.toUtf8().constData(), source.toUtf8().constData(), &error), bridge_close);
    if (!runtime) { const QString message = QString::fromUtf8(error); bridge_free(error); QMessageBox::critical(nullptr, "连接失败", message + "\n请查看 .conductor/desktop.stderr.log"); return 1; }
    Theme::apply(app);
    Window window(runtime, parser.value("smoke-output"));
    const auto requestedSize = parser.value("window-size").split('x');
    if (requestedSize.size() == 2 && requestedSize[0].toInt() >= 960 && requestedSize[1].toInt() >= 640)
        window.resize(requestedSize[0].toInt(), requestedSize[1].toInt());
    window.show();
    if (parser.isSet("smoke-close-ms")) {
        app.setQuitOnLastWindowClosed(false);
        QTimer::singleShot(parser.value("smoke-close-ms").toInt(), &app, [&window, &app, &parser]() {
            window.closeFromCaption();
            if (!parser.value("smoke-output").isEmpty()) {
                QFile result(parser.value("smoke-output") + "/close.json"); result.open(QIODevice::WriteOnly);
                result.write(QJsonDocument(QJsonObject{{"caption_close_button", !window.isVisible()}}).toJson());
            }
            app.quit();
        });
    }
    const int result = app.exec(); QThreadPool::globalInstance()->waitForDone(); return result;
}
