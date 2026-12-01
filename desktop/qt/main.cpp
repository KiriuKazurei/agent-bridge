#include <QtWidgets>
#include <QtConcurrent>
#include <QDesktopServices>
#include <QSvgRenderer>
#include <functional>
#include <memory>
#include "workbench.h"
#include "theme.h"
#include "windowchrome.h"
#include "migrationview.h"
#include "connectionview.h"
#include "routingview.h"
#include "pluginview.h"
#include "launcher.h"
#include "toast.h"
#include "overviewviews.h"
#include "diagnosticsview.h"
#include "approvalview.h"

extern "C" {
void *bridge_open(const char *, const char *, const char *, char **);
char *bridge_request(const void *, const char *, const char *, const char *);
char *bridge_restart(const void *);
char *bridge_switch_project(const void *, const char *);
char *bridge_health(const void *);
void bridge_free(char *);
void bridge_close(void *);
}

using Runtime = std::shared_ptr<void>;

class Window : public ChromeWindow {
    static constexpr int PageWorkbench = 0, PageMigration = 1, PageRequirements = 2, PageDependencies = 3,
                         PageApprovals = 4, PageSettings = 5, PageConnections = 6, PagePlugins = 7, PageRouting = 8;
    Runtime runtime;
    QString currentProject;
    QListWidget *navigation = new QListWidget;
    QWidget *rail = new QWidget;
    QLabel *brand = new QLabel("CONDUCTOR");
    QLabel *subtitle = new QLabel("Agent Bridge / " + QCoreApplication::applicationVersion());
    QLabel *railFooter = new QLabel("Multi-Agent Bridge\n多端协同 · 独立验收");
    QToolButton *railToggle = new QToolButton;
    bool railCollapsed = false;
    QStackedWidget *pages = new QStackedWidget;
    QPushButton *newTask = new QPushButton("发起新任务");
    ElidedLabel *projectPathHint = new ElidedLabel;
    quint64 projectGeneration = 0;
    QJsonObject switchSmoke;
    QToolButton *projectSwitcher = new QToolButton;
    QMenu *projectMenu = new QMenu;
    QFrame *crashBanner = new QFrame;
    QLabel *crashMessage = new QLabel;
    QPushButton *crashRecoverBtn = new QPushButton("立即重新连接");
    QLabel *summary = new QLabel("正在连接项目…");
    QLabel *connection = new QLabel("连接中");
    QLabel *statusDot = new QLabel;
    ToastOverlay *toast = nullptr;
    Workbench *workbench = new Workbench;
    MigrationView *migration = new MigrationView;
    RequirementsView *requirementsView = new RequirementsView;
    DependenciesView *dependenciesView = new DependenciesView;
    ApprovalView *approvalView = new ApprovalView;
    ConnectionView *connections = new ConnectionView;
    RoutingView *routing = new RoutingView;
    DiagnosticsView *diagnosticsView = new DiagnosticsView;
    PluginView *plugins = new PluginView;
    QString smokeTransferSource;
    QStringList smokeTranscript;
    QPushButton *reloadButton = new QPushButton("一键重启");
    bool reloadMcp = false;
    QString reloadNote;
    QJsonObject currentState;
    qint64 lastStateVersion = 0;
    QString selectedTask, loadingTask, smokeOutput;
    quint64 detailRequestId = 0;
    bool loadingTranscript = false;
    bool loading = false, deciding = false, captured = false;
    bool inspectingSmoke = false;
    bool restarting = false, switchingProject = false;
    bool smokeRestart = false, restartTestStarted = false, restartSmokeRecorded = false;
    bool smokeReload = false, reloadTestStarted = false, reloadSmokeRecorded = false;
    int outstanding = 0;
    QJsonObject restartReceipt, restartBefore;
    QString restartSelection;

    void notify(const QString &msg, const QString &tone = "info") {
        if (toast) toast->showMessage(msg, tone);
    }

    QJsonObject restartSnapshot() const {
        QJsonObject result;
        for (const auto &value : currentState.value("graph").toObject().value("tasks").toArray()) {
            const auto task = value.toObject();
            result.insert(task.value("task_id").toString(), QJsonObject{
                {"status", task.value("status")},
                {"rework_count", task.value("rework_count")},
                {"infra_retry_count", task.value("infra_retry_count")},
            });
        }
        return result;
    }

    static QString mcpReloadNote(const QJsonObject &signal) {
        const auto mcp = signal.value("mcp").toObject();
        if (signal.contains("error"))
            return "桌面服务已重启，MCP 重载失败 · " + signal.value("message").toString(signal.value("error").toString());
        const bool agyUpdated = mcp.value("antigravity").toObject().value("updated").toBool();
        const bool cursorUpdated = mcp.value("cursor").toObject().value("updated").toBool();
        const bool codexUpdated = mcp.value("codex").toObject().value("updated").toBool();
        if (!agyUpdated && !cursorUpdated && !codexUpdated)
            return "Conductor 已重启；未找到已注册的 Antigravity、Cursor 或 Codex MCP";
        QStringList parts;
        if (agyUpdated) parts << "已更新 Antigravity 的 MCP 配置";
        if (cursorUpdated) parts << "已请求 Cursor 重新加载 MCP";
        if (codexUpdated) parts << "已更新 Codex 的 MCP 配置";
        return "Conductor 已重启，" + parts.join("，");
    }

    void updateProjectMenu() {
        projectMenu->clear();
        const QString name = QFileInfo(currentProject).fileName();
        projectPathHint->setText(currentProject);
        projectSwitcher->setText(name.isEmpty() ? currentProject : name);
        projectSwitcher->setToolTip("当前项目：" + currentProject + "\n点击切换最近项目或打开新工作区 (Ctrl+Shift+O)");
        const auto recent = Launcher::recentProjects();
        if (!recent.isEmpty()) {
            for (const auto &path : recent) {
                const QString label = QFileInfo(path).fileName() + "  —  " + path;
                auto *act = projectMenu->addAction(label);
                act->setCheckable(true);
                act->setChecked(QDir::cleanPath(path).compare(QDir::cleanPath(currentProject), Qt::CaseInsensitive) == 0);
                connect(act, &QAction::triggered, this, [this, path]() { switchProject(path); });
            }
            projectMenu->addSeparator();
        }
        auto *browseAct = projectMenu->addAction("打开其他项目目录…  (Ctrl+Shift+O)");
        connect(browseAct, &QAction::triggered, this, [this]() { chooseAndSwitchProject(); });
        auto *openFolderAct = projectMenu->addAction("在资源管理器中打开当前目录");
        connect(openFolderAct, &QAction::triggered, this, [this]() {
            QDesktopServices::openUrl(QUrl::fromLocalFile(currentProject));
        });
    }

    void chooseAndSwitchProject() {
        if (restarting || switchingProject || deciding) return;
        const QString target = QFileDialog::getExistingDirectory(this, "选择要切换的项目工作区", currentProject);
        if (!target.isEmpty()) switchProject(target);
    }

    void switchProject(const QString &targetPath) {
        const QString normalized = QDir::cleanPath(QDir(targetPath).absolutePath());
        if (normalized.isEmpty() || normalized.compare(QDir::cleanPath(currentProject), Qt::CaseInsensitive) == 0) return;
        if (restarting || switchingProject || deciding) return;
        switchingProject = true;
        projectSwitcher->setEnabled(false);
        newTask->setEnabled(false);
        ++projectGeneration;
        ++detailRequestId;
        loading = false;
        loadingTranscript = false;
        loadingTask.clear();
        selectedTask.clear();
        currentState = {};
        lastStateVersion = 0;
        workbench->setBridgeState({}, {});
        workbench->setState({});
        routing->setState({});
        approvalView->updateItems({}, deciding, restarting);
        approvalView->focusTask({});
        requirementsView->setRequirements({});
        dependenciesView->setGraph({}, {});
        summary->clear();
        connection->setText("正在切换项目…");
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher, normalized]() {
            const auto result = QJsonDocument::fromJson(watcher->result()).object();
            watcher->deleteLater();
            switchingProject = false;
            projectSwitcher->setEnabled(true);
            newTask->setEnabled(true);
            if (!result.value("switched").toBool()) {
                const QString err = result.value("message").toString(result.value("error").toString("切换失败"));
                notify("切换项目失败：" + err, "danger");
                refresh(true);
                return;
            }
            currentProject = normalized;
            if (smokeOutput.isEmpty()) Launcher::recordRecentProject(currentProject);
            crashBanner->hide();
            updateProjectMenu();
            notify("已切换到项目：" + QFileInfo(currentProject).fileName(), "success");
            refresh(true);
        });
        const auto handle = runtime;
        const QByteArray targetUtf8 = normalized.toUtf8();
        watcher->setFuture(QtConcurrent::run([handle, targetUtf8]() {
            char *value = bridge_switch_project(handle.get(), targetUtf8.constData());
            const QByteArray result(value);
            bridge_free(value);
            return result;
        }));
    }

    void restartWhenIdle() {
        if (outstanding || deciding) {
            QTimer::singleShot(50, this, [this]() { restartWhenIdle(); });
            return;
        }
        const auto requestId = QUuid::createUuid().toString(QUuid::WithoutBraces);
        const bool reloadHosts = reloadMcp;
        const QByteArray route = reloadHosts ? "/api/runtime/reload" : "/api/runtime/restart";
        request("POST", route, {{"request_id", requestId}}, [this, requestId, reloadHosts, route](const QJsonObject &signal) {
            auto *watcher = new QFutureWatcher<QByteArray>(this);
            connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher, signal, requestId, reloadHosts, route]() {
                const auto result = QJsonDocument::fromJson(watcher->result()).object();
                watcher->deleteLater();
                restarting = false;
                reloadMcp = false;
                diagnosticsView->restartButton()->setEnabled(true);
                diagnosticsView->restartButton()->setText("重启 Conductor 服务");
                reloadButton->setEnabled(true);
                reloadButton->setText("一键重启");
                if (!result.value("restarted").toBool()) {
                    const QString prefix = reloadHosts ? "一键重启失败，可重试 · " : "重启失败，可重试 · ";
                    const QString msg = prefix + result.value("message").toString(result.value("error").toString());
                    diagnosticsView->restartStatusLabel()->setText(msg);
                    connection->setText(msg);
                    notify(msg, "danger");
                    approvalView->renderDetail(deciding, restarting);
                    return;
                }
                crashBanner->hide();
                lastStateVersion = 0;
                restartReceipt = result;
                auto applyReload = [this](const QJsonObject &payload) {
                    reloadNote = mcpReloadNote(payload);
                    diagnosticsView->restartStatusLabel()->setText(reloadNote);
                    notify(reloadNote, payload.contains("error") ? "warning" : "success");
                };
                if (reloadHosts && !signal.contains("error")) {
                    applyReload(signal);
                } else if (!reloadHosts) {
                    diagnosticsView->restartStatusLabel()->setText("服务已重启，正在恢复连接…");
                    notify("Conductor 桌面服务已重启", "success");
                }
                if (signal.contains("error")) {
                    request("POST", route, {{"request_id", requestId}}, [this, reloadHosts, applyReload](const QJsonObject &retry) {
                        if (reloadHosts) applyReload(retry);
                        else if (retry.contains("error"))
                            diagnosticsView->restartStatusLabel()->setText("桌面服务已重启，MCP 更新请求失败 · " + retry.value("error").toString());
                        refresh(true);
                    });
                } else {
                    refresh(true);
                }
            });
            const auto handle = runtime;
            watcher->setFuture(QtConcurrent::run([handle]() {
                char *value = bridge_restart(handle.get());
                const QByteArray result(value);
                bridge_free(value);
                return result;
            }));
        });
    }

    void restartService() {
        if (restarting || deciding) return;
        reloadMcp = false;
        reloadNote.clear();
        restarting = true;
        diagnosticsView->restartButton()->setEnabled(false);
        diagnosticsView->restartButton()->setText("正在重启…");
        reloadButton->setEnabled(false);
        diagnosticsView->restartStatusLabel()->setText("等待当前界面请求完成，然后重新连接服务…");
        connection->setText("服务重启中…");
        approvalView->renderDetail(deciding, restarting);
        restartWhenIdle();
    }

    void reloadService() {
        if (restarting || deciding) return;
        reloadMcp = true;
        restarting = true;
        diagnosticsView->restartButton()->setEnabled(false);
        reloadButton->setEnabled(false);
        reloadButton->setText("正在重启…");
        diagnosticsView->restartStatusLabel()->setText("正在重启 Conductor，并请求重新加载 MCP…");
        connection->setText("正在重启并重载 MCP…");
        approvalView->renderDetail(deciding, restarting);
        restartWhenIdle();
    }

    QIcon railIcon(const QString &name) const { return Theme::icon(name); }

    QJsonObject inspectIcons() const {
        bool complete = true, sized = true;
        QJsonArray samples;
        for (const auto &name : {"appstore", "api", "cluster", "profile", "apartment", "safety-certificate", "setting", "menu-fold", "menu-unfold", "swap", "clock-circle", "check-circle"}) {
            const auto icon = railIcon(name);
            for (const qreal dpi : {1.0, 1.25, 1.5, 2.0}) {
                const auto pixmap = icon.pixmap(QSize(Theme::navigationIconSize, Theme::navigationIconSize), dpi);
                const auto bitmap = pixmap.toImage();
                QRect ink;
                for (int y = 0; y < bitmap.height(); ++y)
                    for (int x = 0; x < bitmap.width(); ++x)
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

    void toggleNavigation(bool persist = true) {
        railCollapsed = !railCollapsed;
        rail->setFixedWidth(railCollapsed ? 64 : 176);
        brand->setText(railCollapsed ? "C" : "CONDUCTOR");
        subtitle->setVisible(!railCollapsed);
        railFooter->setVisible(!railCollapsed);
        for (int i = 0; i < navigation->count(); ++i) {
            auto *item = navigation->item(i);
            item->setText(railCollapsed ? QString() : item->data(Qt::UserRole).toString());
        }
        railToggle->setChecked(!railCollapsed);
        railToggle->setText(railCollapsed ? QString() : "收起导航");
        railToggle->setIcon(railIcon(railCollapsed ? "menu-unfold" : "menu-fold"));
        railToggle->setToolButtonStyle(railCollapsed ? Qt::ToolButtonIconOnly : Qt::ToolButtonTextBesideIcon);
        railToggle->setAccessibleName(railCollapsed ? "展开导航" : "收起导航");
        railToggle->setToolTip(railToggle->accessibleName() + " · Ctrl+B");
        if (persist) Launcher::preferences().setValue("ui/railCollapsed", railCollapsed);
    }

    void request(const QByteArray &method, const QByteArray &path, const QJsonObject &body,
                 std::function<void(QJsonObject)> done) {
        ++outstanding;
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher, done]() {
            --outstanding;
            const auto raw = watcher->result();
            watcher->deleteLater();
            QJsonParseError error;
            const auto doc = QJsonDocument::fromJson(raw, &error);
            done(error.error == QJsonParseError::NoError && doc.isObject()
                 ? doc.object()
                 : QJsonObject{{"error", "invalid_response"}, {"message", QString::fromUtf8(raw.left(300))}});
        });
        const auto handle = runtime;
        watcher->setFuture(QtConcurrent::run([handle, method, path, body]() {
            const auto json = body.isEmpty() && method == "GET" ? QByteArray() : QJsonDocument(body).toJson(QJsonDocument::Compact);
            char *value = bridge_request(handle.get(), method.constData(), path.constData(), json.constData());
            const QByteArray result(value);
            bridge_free(value);
            return result;
        }));
    }

    void refresh(bool force = false) {
        if (loading || restarting || switchingProject || inspectingSmoke) return;
        loading = true;
        const bool canShortCircuit = !force && lastStateVersion > 0 && smokeOutput.isEmpty();
        const QByteArray route = canShortCircuit
            ? QByteArray("/api/state?since_version=") + QByteArray::number(lastStateVersion)
            : QByteArray("/api/state");
        const auto generation = projectGeneration;
        request("GET", route, {}, [this, generation](const QJsonObject &state) {
            if (generation != projectGeneration) return;
            loading = false;
            if (inspectingSmoke) return;
            if (state.contains("error")) {
                const auto errCode = state.value("error").toString();
                const auto reason = state.value("message").toString(errCode);
                statusDot->setStyleSheet("background:#ff7875; border-radius:4px;");
                connection->setText("连接异常 · " + reason);
                connections->unavailable(reason);
                workbench->setBridgeState({}, {});
                routing->unavailable();
                if (errCode == "backend_exited") {
                    crashMessage->setText(reason + "（日志：" + state.value("log_path").toString() + "）");
                    crashBanner->show();
                }
                return;
            }
            crashBanner->hide();
            statusDot->setStyleSheet("background:#95de64; border-radius:4px;");
            const auto clock = QTime::currentTime().toString("HH:mm:ss");
            connections->updateState(state.value("connections").toObject());
            workbench->setBridgeState(
                (state.value("unchanged").toBool() ? currentState : state).value("bridge").toObject(),
                state.value("connections").toObject());
            if (state.value("unchanged").toBool()) {
                routing->setState(currentState.value("workbench").toObject().value("routing").toObject());
                connection->setText(reloadNote.isEmpty() ? "已连接  ·  " + clock : reloadNote + "  ·  " + clock);
                return;
            }
            lastStateVersion = static_cast<qint64>(state.value("state_version").toDouble(0));
            currentState = state;
            connections->setProjectRoutes(state.value("codex").toObject());
            routing->setState(state.value("workbench").toObject().value("routing").toObject());
            connection->setText(reloadNote.isEmpty() ? "已连接  ·  " + clock : reloadNote + "  ·  " + clock);
            if (reloadNote.isEmpty() && !restartReceipt.isEmpty())
                diagnosticsView->restartStatusLabel()->setText("重启完成 · 已恢复连接与任务记录");
            const auto graph = state.value("graph").toObject();
            const auto taskItems = graph.value("tasks").toArray();
            int active = 0, attention = 0, accepted = 0, pending = 0, cancelled = 0;
            for (const auto &t : taskItems) {
                const auto s = t.toObject().value("status").toString();
                if (QStringList{"running", "dispatched", "cancelling"}.contains(s)) ++active;
                if (QStringList{"blocked", "failed", "completed", "in_review", "rework"}.contains(s)) ++attention;
                if (s == "accepted") ++accepted;
                if (s == "cancelled") ++cancelled;
            }
            const auto approvalItems = state.value("approvals").toArray();
            for (const auto &a : approvalItems) if (a.toObject().value("status") == "pending") ++pending;
            summary->setText(QString("%1 任务 · %2 执行中 · %3 需关注 · %4 验收 · %5 取消 · %6 审批")
                .arg(taskItems.size()).arg(active).arg(attention).arg(accepted).arg(cancelled).arg(pending));
            const QString approvalLabel = QString("审批收件箱%1").arg(pending ? QString(" · %1").arg(pending) : "");
            navigation->item(PageApprovals)->setData(Qt::UserRole, approvalLabel);
            navigation->item(PageApprovals)->setData(Qt::AccessibleTextRole, approvalLabel);
            navigation->item(PageApprovals)->setToolTip(approvalLabel);
            if (!railCollapsed) navigation->item(PageApprovals)->setText(approvalLabel);
            workbench->setState(state);
            requirementsView->setRequirements(graph.value("requirements").toArray());
            dependenciesView->setGraph(taskItems, graph.value("edges").toArray());
            approvalView->updateItems(approvalItems, deciding, restarting);
            diagnosticsView->updateState(state);
            diagnosticsView->restartButton()->setEnabled(!deciding && !restarting);
            reloadButton->setEnabled(!deciding && !restarting);

            if (smokeRestart && !restartTestStarted) {
                restartTestStarted = true;
                restartBefore = restartSnapshot();
                restartSelection = workbench->selectedTaskId();
                QTimer::singleShot(100, this, [this]() { diagnosticsView->restartButton()->click(); });
                return;
            }
            if (smokeRestart && restartReceipt.isEmpty()) return;
            if (smokeRestart && !restartReceipt.isEmpty() && !restartSmokeRecorded) {
                restartSmokeRecorded = true;
                auto receipt = restartReceipt;
                receipt.insert("tasks_preserved", restartBefore == restartSnapshot());
                receipt.insert("selection_preserved", restartSelection == workbench->selectedTaskId());
                receipt.insert("new_backend", receipt.value("pid") != receipt.value("previous_pid"));
                receipt.insert("backend_pid_matches_service", receipt.value("pid") == state.value("service").toObject().value("pid"));
                QDir().mkpath(smokeOutput);
                QFile result(smokeOutput + "/restart.json");
                result.open(QIODevice::WriteOnly);
                result.write(QJsonDocument(receipt).toJson());
                const int previousPage = navigation->currentRow();
                navigation->setCurrentRow(PageSettings);
                QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                grab().save(smokeOutput + "/restart-settings.png");
                navigation->setCurrentRow(previousPage);
            }
            if (smokeReload && !reloadTestStarted) {
                reloadTestStarted = true;
                QTimer::singleShot(100, this, [this]() { reloadButton->click(); });
                return;
            }
            if (smokeReload && reloadNote.isEmpty()) return;
            if (smokeReload && !reloadSmokeRecorded) {
                reloadSmokeRecorded = true;
                QDir().mkpath(smokeOutput);
                QFile result(smokeOutput + "/reload.json");
                result.open(QIODevice::WriteOnly);
                result.write(QJsonDocument(QJsonObject{
                    {"note", reloadNote}, {"restarted", restartReceipt.value("restarted")},
                    {"pid", restartReceipt.value("pid")}, {"previous_pid", restartReceipt.value("previous_pid")},
                }).toJson());
                grab().save(smokeOutput + "/reload.png");
            }
            if (smokeTranscript.size() == 2 && !captured && workbench->taskCount() > 0) {
                captured = true;
                workbench->openTask(smokeTranscript[0]);
                workbench->inspectTranscript(smokeTranscript[1]);
            } else if (smokeTranscript.isEmpty() && !smokeOutput.isEmpty() && !captured) {
                captured = true;
                QTimer::singleShot(300, this, [this]() {
                    QScopedValueRollback<bool> inspection(inspectingSmoke, true);
                    QDir().mkpath(smokeOutput);
                    if (qEnvironmentVariableIsSet("CONDUCTOR_SMOKE_SWITCH_TO")) return;
                    if (qEnvironmentVariableIsSet("CONDUCTOR_SMOKE_WORKFLOW")) {
                        QFile result(smokeOutput + "/workflow.json");
                        result.open(QIODevice::WriteOnly);
                        result.write(QJsonDocument(inspectWorkflow()).toJson());
                        return;
                    }
                    grab().save(smokeOutput + "/tasks.png");
                    auto checks = workbench->inspectInteractions();
                    const auto hierarchy = workbench->inspectHierarchy(smokeOutput);
                    QFile hierarchyResult(smokeOutput + "/hierarchy.json");
                    hierarchyResult.open(QIODevice::WriteOnly);
                    hierarchyResult.write(QJsonDocument(hierarchy).toJson());
                    const auto iconChecks = inspectIcons();
                    checks.insert("navigation_icons_ok", iconChecks.value("unclipped").toBool() && iconChecks.value("sizes_consistent").toBool());
                    QFile iconsResult(smokeOutput + "/icons.json");
                    iconsResult.open(QIODevice::WriteOnly);
                    iconsResult.write(QJsonDocument(iconChecks).toJson());
                    railToggle->click();
                    QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    const bool collapsed = railCollapsed && rail->width() == 64 && navigation->item(PageApprovals)->text().isEmpty();
                    navigation->setCurrentRow(1);
                    const bool navigable = pages->currentIndex() == 1;
                    navigation->setCurrentRow(0);
                    grab().save(smokeOutput + "/navigation-collapsed.png");
                    workbench->toggleAgents();
                    QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    grab().save(smokeOutput + "/both-collapsed.png");
                    workbench->toggleAgents();
                    railToggle->click();
                    QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
                    checks.insert("navigation_collapse_ok", collapsed && navigable && !railCollapsed && rail->width() == 176 && !navigation->item(PageApprovals)->text().isEmpty());
                    QFile workbenchResult(smokeOutput + "/workbench.json");
                    workbenchResult.open(QIODevice::WriteOnly);
                    workbenchResult.write(QJsonDocument(checks).toJson());
                    grab().save(smokeOutput + "/workbench.png");
                    navigation->setCurrentRow(PageApprovals);
                    if (approvalView->tableWidget()->topLevelItemCount())
                        approvalView->tableWidget()->setCurrentItem(approvalView->tableWidget()->topLevelItem(0));
                    QTimer::singleShot(250, this, [this]() {
                        grab().save(smokeOutput + "/approvals.png");
                        QFile file(smokeOutput + "/result.json");
                        file.open(QIODevice::WriteOnly);
                        file.write(QJsonDocument(QJsonObject{
                            {"visible", isVisible()}, {"state_loaded", true},
                            {"task_count", workbench->taskCount()},
                            {"approval_count", approvalView->tableWidget()->topLevelItemCount()},
                            {"width", width()}, {"height", height()}, {"qt_version", qVersion()},
                            {"font_family", QFontInfo(font()).family()},
                            {"allow_enabled", approvalView->allowButton()->isEnabled()},
                        }).toJson());
                        inspectChrome([this](const QJsonObject &checks) {
                            QFile chromeResult(smokeOutput + "/chrome.json");
                            chromeResult.open(QIODevice::WriteOnly);
                            chromeResult.write(QJsonDocument(checks).toJson());
                            navigation->setCurrentRow(0);
                            QTimer::singleShot(100, this, [this]() {
                                grab().save(smokeOutput + "/chrome-restored.png");
                                navigation->setCurrentRow(PageRouting);
                                grab().save(smokeOutput + "/routing.png");
                                navigation->setCurrentRow(PageConnections);
                                connections->runSmoke([this](const QJsonObject &result) {
                                    QFile file(smokeOutput + "/connections.json");
                                    file.open(QIODevice::WriteOnly);
                                    auto checks = result;
                                    checks.insert("mcp_management_in_agent_page", pages->currentWidget() == connections
                                        && navigation->findItems("MCP 管理", Qt::MatchExactly).isEmpty());
                                    file.write(QJsonDocument(checks).toJson());
                                    QTimer::singleShot(100, this, [this]() {
                                        const int previous = navigation->currentRow();
                                        navigation->setCurrentRow(PageConnections);
                                        grab().save(smokeOutput + "/connections.png");
                                        navigation->setCurrentRow(previous);
                                        if (smokeTransferSource.isEmpty()) {
                                            navigation->setCurrentRow(PagePlugins);
                                            QTimer::singleShot(400, this, [this]() { grab().save(smokeOutput + "/plugins.png"); });
                                        }
                                        if (!smokeTransferSource.isEmpty()) {
                                            navigation->setCurrentRow(PageMigration);
                                            migration->runSmoke(smokeTransferSource, [this](const QJsonObject &result) {
                                                QFile file(smokeOutput + "/migration.json");
                                                file.open(QIODevice::WriteOnly);
                                                file.write(QJsonDocument(result).toJson());
                                                QTimer::singleShot(100, this, [this]() { grab().save(smokeOutput + "/migration.png"); });
                                            });
                                        }
                                    });
                                });
                            });
                        });
                    });
                });
            }
        });
    }

    QJsonObject inspectWorkflow() {
        const QJsonObject source{{"host", "antigravity"}, {"session_id", "fixture-chat"}};
        const QJsonObject controller{{"kind", "controller"}, {"id", "controller:test"},
            {"host", "antigravity"}, {"session_id", "fixture-chat"}, {"task_ids", QJsonArray{"fixture-task"}}};
        const QJsonObject task{{"task_id", "fixture-task"}, {"controller_id", "controller:test"},
            {"status", "running"}, {"title", "Workflow fixture"}, {"executor", "cursor:cli"}, {"next_action", "human_approval"}};
        QJsonObject first{{"task_id", "fixture-task"}, {"source", source}, {"executor", "cursor:cli"},
            {"title", "Workflow fixture"}, {"seq", 1}, {"attempt_id", "fixture-a1"}};
        auto second = first;
        second["seq"] = 2;
        second["attempt_id"] = "fixture-a2";
        const QJsonObject routes{{"attempts", QJsonArray{second, first}}};
        workbench->setBridgeState({}, {});
        workbench->setState({{"workbench", QJsonObject{{"agents", QJsonArray{controller}}, {"tasks", QJsonArray{task}},
            {"latest_dispatch", second}, {"routing", routes}}}});
        auto button = [](QWidget *page, const QString &name) -> QPushButton * {
            for (auto *b : page->findChildren<QPushButton *>()) if (b->text() == name) return b;
            return nullptr;
        };
        bool guide = false, chat = false;
        for (auto *l : workbench->findChildren<QLabel *>()) {
            if (l->toolTip().contains("antigravity") && l->toolTip().contains("fixture-chat")) chat = true;
            if (l->toolTip().contains("执行端") && l->toolTip().contains("cursor:cli", Qt::CaseInsensitive)) guide = true;
        }
        const bool templateAvailable = button(workbench, "复制任务模板")->isVisible();
        bool templateContent = true;
        const bool isolatedClipboard = QGuiApplication::platformName() == "offscreen";
        if (isolatedClipboard) {
            button(workbench, "复制任务模板")->click();
            const auto prompt = QApplication::clipboard()->text();
            templateContent = prompt.contains("antigravity") && prompt.contains("fixture-chat")
                && prompt.contains("cursor:cli") && prompt.contains("\n任务目标：\n验收标准：");
        }
        routing->setState(routes);
        navigation->setCurrentRow(PageRouting);
        routing->findChild<QComboBox *>()->setCurrentIndex(1);
        button(routing, "查看任务详情")->click();
        workbench->setTaskDetail({{"task", task}, {"attempts", QJsonArray{first, second}}});
        const bool attempt = workbench->visibleTranscriptAttempt() == "fixture-a1";
        QJsonObject a{{"status", "pending"}, {"task_id", "another"}, {"approval_id", "other"}};
        auto b = a; b["task_id"] = "fixture-task"; b["approval_id"] = "one";
        auto c = b; c["approval_id"] = "two";
        approvalView->updateItems({a,b,c}, false, false);
        approvalView->tableWidget()->setCurrentItem(approvalView->tableWidget()->topLevelItem(0));
        button(workbench, "查看审批")->click();
        const bool scoped = pages->currentIndex() == PageApprovals
            && approvalView->tableWidget()->topLevelItemCount() == 2 && approvalView->selectedRequest().isEmpty();
        approvalView->updateItems({a,b}, false, false);
        const bool refreshScoped = approvalView->tableWidget()->topLevelItemCount() == 1 && !approvalView->allowButton()->isEnabled();
        button(approvalView, "返回任务")->click();
        const bool returned = pages->currentIndex() == PageWorkbench && workbench->selectedTaskId() == "fixture-task";
        button(workbench, "查看审批")->click();
        const bool single = approvalView->selectedRequest().value("approval_id") == "one";
        approvalView->updateItems({a}, false, false);
        const bool empty = approvalView->tableWidget()->topLevelItemCount() == 0 && !approvalView->allowButton()->isEnabled();
        button(approvalView, "全部请求")->click();
        const bool all = approvalView->tableWidget()->topLevelItemCount() == 1;
        navigation->setCurrentRow(PageWorkbench);
        auto *start = button(this, "发起新任务");
        bool copiedNew = false;
        if (start && start->isVisible() && isolatedClipboard) {
            QTimer::singleShot(0, this, []() {
                auto *dialog = qobject_cast<QDialog *>(QApplication::activeModalWidget());
                if (!dialog) return;
                auto *executor = dialog->findChild<QComboBox *>("newTaskExecutor");
                auto *buttons = dialog->findChild<QDialogButtonBox *>();
                if (!executor || !buttons) { dialog->reject(); return; }
                executor->setCurrentText("codex:cli");
                buttons->button(QDialogButtonBox::Ok)->click();
            });
            start->click();
            const auto prompt = QApplication::clipboard()->text();
            copiedNew = prompt.contains("codex:cli") && prompt.contains("fixture-chat")
                && !prompt.contains("cursor:cli") && workbench->selectedTaskId() == "fixture-task";
        }
        workbench->setState({});
        workbench->setState({{"project", "project-B"}, {"workbench", QJsonObject{
            {"tasks", QJsonArray{task}}, {"agents", QJsonArray{controller}}}}});
        bool clean = true;
        for (auto *editor : workbench->findChildren<QPlainTextEdit *>())
            clean &= !editor->toPlainText().contains("fixture-a1");
        return {{"new_task_changes_executor", isolatedClipboard ? copiedNew : start != nullptr},
                {"same_task_new_project_clears_detail", clean}, {"approval_scope_after_refresh", refreshScoped}, {"return_to_task", returned},
                {"only_matching_request", single}, {"resolved_task_empty", empty}, {"all_requests", all},
                {"dispatch_context", guide && chat && templateAvailable && templateContent}, {"historical_attempt", attempt}, {"scoped_approvals", scoped}};
    }

    void inspectProjectSwitch(const QJsonObject &detail) {
        const auto target = QDir::fromNativeSeparators(qEnvironmentVariable("CONDUCTOR_SMOKE_SWITCH_TO"));
        if (target.isEmpty()) return;
        const auto task = detail.value("task").toObject();
        if (task.value("task_id") != "t1") return;
        auto *routeList = routing->findChild<QComboBox *>();
        if (switchSmoke.isEmpty() && task.value("title") == "from-project-a") {
            workbench->inspectTranscript("t1-a1");
            workbench->setTranscript({{"task_id", "t1"}, {"attempt_id", "t1-a1"}, {"messages", QJsonArray{
                QJsonObject{{"kind","final"}, {"text","from-project-a"}}}}});
            switchSmoke["source_loaded"] = routeList->count() > 0 && workbench->visibleTranscriptAttempt() == "t1-a1";
            switchProject(target);
            bool clean = true;
            for (auto *editor : workbench->findChildren<QPlainTextEdit *>())
                clean &= !editor->toPlainText().contains("from-project-a");
            switchSmoke["cleared_at_start"] = clean && routeList->count() == 0 && workbench->selectedTaskId().isEmpty();
        } else if (!switchSmoke.isEmpty() && task.value("title") == "from-project-b") {
            switchSmoke["destination_loaded"] = currentProject == target && projectPathHint->fullValue() == target
                && workbench->selectedTaskId() == "t1" && routeList->count() == 1;
            QDir().mkpath(smokeOutput);
            QFile result(smokeOutput + "/project-switch.json");
            if (result.open(QIODevice::WriteOnly)) result.write(QJsonDocument(switchSmoke).toJson());
        }
    }

    void loadTask(const QString &id) {
        if (id.isEmpty() || id == loadingTask || restarting || switchingProject) return;
        const auto requestId = ++detailRequestId;
        loadingTask = id;
        request("GET", "/api/task?id=" + QUrl::toPercentEncoding(id), {}, [this, id, requestId](const QJsonObject &value) {
            if (requestId != detailRequestId) return;
            loadingTask.clear();
            if (selectedTask == id && !switchingProject && !restarting) {
                workbench->setTaskDetail(value);
                if (!smokeOutput.isEmpty()) inspectProjectSwitch(value);
                if (smokeTranscript.size() == 2 && smokeTranscript[0] == id)
                    workbench->inspectTranscript(smokeTranscript[1]);
            }
        });
    }

    void loadTranscript() {
        const auto task = workbench->selectedTaskId();
        const auto attempt = workbench->visibleTranscriptAttempt();
        if (task.isEmpty() || attempt.isEmpty() || loadingTranscript || switchingProject || restarting) return;
        loadingTranscript = true;
        const auto generation = projectGeneration;
        request("GET", "/api/task/transcript?id=" + QUrl::toPercentEncoding(task)
            + "&attempt=" + QUrl::toPercentEncoding(attempt), {}, [this, generation](const QJsonObject &value) {
            if (generation != projectGeneration) return;
            loadingTranscript = false;
            if (switchingProject || restarting) return;
            workbench->setTranscript(value);
            if (smokeTranscript.size() != 2 || value.value("attempt_id").toString() != smokeTranscript[1]
                    || workbench->visibleTranscriptAttempt() != smokeTranscript[1]) return;
            QSet<QString> kinds;
            for (const auto &message : value.value("messages").toArray()) kinds.insert(message.toObject().value("kind").toString());
            const auto phase = kinds.contains("final") ? "final" : kinds.contains("intermediate") ? "intermediate" :
                kinds.contains("dispatch") ? "dispatch" : QString();
            if (phase.isEmpty()) return;
            QDir().mkpath(smokeOutput);
            const auto path = smokeOutput + "/" + phase;
            QFile evidence(path + ".json");
            if (evidence.open(QIODevice::WriteOnly | QIODevice::NewOnly)) {
                evidence.write(QJsonDocument(value).toJson());
                grab().save(path + ".png");
            }
        });
    }

    void decide(const QString &outcome) {
        if (restarting || switchingProject) return;
        const auto item = approvalView->selectedRequest();
        if (item.value("status") != "pending" || deciding) return;
        QMessageBox confirm(QMessageBox::Question, "确认本次审批",
                            outcome == "allowed-once" ? "仅允许这一次操作？" : "拒绝这一次操作？",
                            QMessageBox::Yes | QMessageBox::No, this);
        confirm.setInformativeText("工具：" + item.value("tool_name").toString()
            + "\n任务：" + item.value("task_id").toString()
            + "\n原因：" + item.value("reason").toString());
        confirm.setDetailedText(QString::fromUtf8(QJsonDocument(item.value("action").toObject()).toJson(QJsonDocument::Indented)));
        confirm.setDefaultButton(QMessageBox::No);
        if (confirm.exec() != QMessageBox::Yes) return;
        deciding = true;
        approvalView->renderDetail(deciding, restarting);
        request("POST", "/api/approvals/decide",
            {{"approval_id", item.value("approval_id")}, {"fingerprint", item.value("fingerprint")}, {"outcome", outcome}},
            [this, outcome](const QJsonObject &result) {
                deciding = false;
                if (result.contains("error")) {
                    const QString err = result.value("message").toString(result.value("error").toString());
                    QMessageBox::warning(this, "审批未提交", err);
                } else {
                    notify(outcome == "allowed-once" ? "已提交允许决定，等待原生回执" : "已拒绝本次权限请求", "success");
                }
                refresh(true);
            });
    }

protected:
    void resizeEvent(QResizeEvent *event) override {
        ChromeWindow::resizeEvent(event);
        if (toast) toast->reposition();
    }

    void closeEvent(QCloseEvent *event) override {
        if (smokeOutput.isEmpty()) {
            auto settings = Launcher::preferences();
            settings.setValue("ui/geometry", saveGeometry());
        }
        ChromeWindow::closeEvent(event);
    }

public:
    Window(Runtime handle, const QString &projectPath, const QString &smoke,
           bool restartSmoke = false, bool reloadSmoke = false, const QString &transferSource = {})
        : runtime(std::move(handle)), currentProject(projectPath), smokeOutput(smoke),
          smokeRestart(restartSmoke), smokeReload(reloadSmoke) {
        smokeTransferSource = transferSource;
        if (!smokeOutput.isEmpty())
            smokeTranscript = qEnvironmentVariable("CONDUCTOR_SMOKE_TRANSCRIPT").split('/', Qt::SkipEmptyParts);
        setWindowTitle("Conductor · Agent Bridge");
        setMinimumSize(960, 640);
        const auto available = QGuiApplication::primaryScreen()->availableGeometry().size();
        resize(qMin(1500, available.width() - 60), qMin(940, available.height() - 60));
        if (smokeOutput.isEmpty()) {
            const QByteArray savedGeo = Launcher::preferences().value("ui/geometry").toByteArray();
            if (!savedGeo.isEmpty()) restoreGeometry(savedGeo);
        }
        setFont(QFont("Microsoft YaHei UI", 10));

        auto *root = new QWidget;
        root->setObjectName("root");
        auto *layout = new QHBoxLayout(root);
        layout->setContentsMargins(12, 12, 12, 12);
        layout->setSpacing(0);

        rail->setObjectName("rail");
        rail->setFixedWidth(176);
        auto *railLayout = new QVBoxLayout(rail);
        railLayout->setContentsMargins(10, 12, 10, 10);
        brand->setObjectName("brand");
        brand->setAlignment(Qt::AlignCenter);
        railLayout->addWidget(brand);
        addTitleDragWidget(brand);
        subtitle->setObjectName("muted");
        subtitle->setAlignment(Qt::AlignCenter);
        railLayout->addWidget(subtitle);
        addTitleDragWidget(subtitle);

        navigation->addItems({"工作台", "会话迁移", "需求追踪", "依赖关系", "审批收件箱", "运行与设置", "Agent 接入", "插件管理", "转发路由"});
        const QString icons[]{"appstore", "swap", "profile", "apartment", "safety-certificate", "setting", "api", "cluster", "swap"};
        for (int i = 0; i < navigation->count(); ++i) {
            auto *item = navigation->item(i);
            item->setSizeHint(QSize(44, 46));
            item->setData(Qt::UserRole, item->text());
            item->setData(Qt::AccessibleTextRole, item->text());
            item->setToolTip(item->text() + QString(" · Ctrl+%1").arg(i == PageRouting ? 0 : i + 1));
            item->setIcon(railIcon(icons[i]));
        }
        navigation->setIconSize(QSize(Theme::navigationIconSize, Theme::navigationIconSize));
        navigation->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        navigation->setObjectName("navigation");
        railLayout->addWidget(navigation, 1);

        railFooter->setObjectName("muted");
        railFooter->setWordWrap(true);
        railLayout->addWidget(railFooter);

        railToggle->setObjectName("railToggle");
        railToggle->setText("收起导航");
        railToggle->setIcon(railIcon("menu-fold"));
        railToggle->setIconSize(navigation->iconSize());
        railToggle->setToolButtonStyle(Qt::ToolButtonTextBesideIcon);
        railToggle->setMinimumHeight(36);
        railToggle->setCheckable(true);
        railToggle->setChecked(true);
        railToggle->setAccessibleName("收起导航");
        railToggle->setToolTip("收起导航 · Ctrl+B");
        railLayout->addWidget(railToggle);
        connect(railToggle, &QToolButton::clicked, this, [this]() { toggleNavigation(smokeOutput.isEmpty()); });
        layout->addWidget(rail);

        auto *content = new QWidget;
        auto *contentLayout = new QVBoxLayout(content);
        contentLayout->setContentsMargins(20, 8, 4, 0);
        contentLayout->setSpacing(6);

        auto *title = new QLabel("任务工作台");
        title->setObjectName("pageTitle");
        contentLayout->addWidget(createCaptionBar(title));

        // Top project switcher bar
        auto *projectRow = new QHBoxLayout;
        projectRow->setContentsMargins(0, 0, 0, 2);
        projectRow->setSpacing(8);
        projectSwitcher->setObjectName("projectSwitcher");
        projectSwitcher->setPopupMode(QToolButton::InstantPopup);
        projectSwitcher->setMenu(projectMenu);
        projectSwitcher->setMinimumHeight(30);
        projectSwitcher->setAccessibleName("切换项目工作区");
        projectPathHint->setObjectName("muted");
        projectPathHint->setTextInteractionFlags(Qt::TextSelectableByMouse);
        projectPathHint->setText(currentProject);
        projectRow->addWidget(projectSwitcher, 0);
        projectRow->addWidget(projectPathHint, 1);
        projectRow->addWidget(newTask);
        connect(newTask, &QPushButton::clicked, this, [this]() {
            const auto prompt = workbench->newTaskTemplate(currentProject);
            if (prompt.isEmpty()) return;
            QApplication::clipboard()->setText(prompt);
            notify("任务模板已复制，请粘贴到所选主控聊天发送。", "success");
        });
        contentLayout->addLayout(projectRow);
        updateProjectMenu();

        // Crash / disconnect recovery banner
        crashBanner->setObjectName("bannerWarning");
        auto *crashLayout = new QHBoxLayout(crashBanner);
        crashLayout->setContentsMargins(12, 8, 12, 8);
        crashLayout->setSpacing(10);
        crashMessage->setWordWrap(true);
        crashRecoverBtn->setObjectName("primary");
        crashRecoverBtn->setMinimumHeight(30);
        crashLayout->addWidget(crashMessage, 1);
        crashLayout->addWidget(crashRecoverBtn, 0);
        crashBanner->hide();
        contentLayout->addWidget(crashBanner);
        connect(crashRecoverBtn, &QPushButton::clicked, this, [this]() { restartService(); });

        auto reqFn = [this](QByteArray method, QByteArray route, QJsonObject body, std::function<void(QJsonObject)> done) {
            request(method, route, body, done);
        };
        auto notifyFn = [this](QString msg, QString tone) { notify(msg, tone); };

        migration->request = reqFn;
        connections->request = reqFn;
        routing->refreshRequested = [this]() { refresh(true); };
        diagnosticsView->request = reqFn;
        diagnosticsView->notify = notifyFn;
        diagnosticsView->restartRequested = [this]() { restartService(); };
        plugins->request = reqFn;
        plugins->notify = notifyFn;
        approvalView->decisionRequested = [this](QString outcome) { decide(outcome); };
        workbench->navigateRequested = [this](int pageIndex) { navigation->setCurrentRow(pageIndex); };
        dependenciesView->openTaskRequested = [this](QString taskId) {
            navigation->setCurrentRow(PageWorkbench);
            workbench->openTask(taskId);
            notify("已定位到任务：" + taskId, "info");
        };

        approvalView->taskRequested = dependenciesView->openTaskRequested;
        workbench->approvalsRequested = [this](QString task) {
            navigation->setCurrentRow(PageApprovals);
            approvalView->focusTask(task);
        };
        routing->taskRequested = [this](QString task, QString attempt) {
            navigation->setCurrentRow(PageWorkbench);
            workbench->openAttempt(task, attempt);
        };
        auto *settingsTabs = new QTabWidget;
        settingsTabs->addTab(diagnosticsView, "运行与诊断");

        pages->addWidget(workbench);
        pages->addWidget(migration);
        pages->addWidget(requirementsView);
        pages->addWidget(dependenciesView);
        pages->addWidget(approvalView);
        pages->addWidget(settingsTabs);
        pages->addWidget(connections);
        pages->addWidget(plugins);
        pages->addWidget(routing);
        contentLayout->addWidget(pages, 1);

        // Compact single-line bottom telemetry bar
        auto *bottom = new QHBoxLayout;
        bottom->setContentsMargins(0, 4, 0, 2);
        bottom->setSpacing(10);
        statusDot->setFixedSize(8, 8);
        statusDot->setStyleSheet("background:#ffd666; border-radius:4px;");
        summary->setObjectName("summary");
        summary->setWordWrap(false);
        connection->setObjectName("muted");
        connection->setWordWrap(false);
        bottom->addWidget(statusDot, 0, Qt::AlignVCenter);
        bottom->addWidget(summary, 1);
        bottom->addWidget(connection, 0);
        reloadButton->setObjectName("reloadMcp");
        reloadButton->setMinimumHeight(34);
        reloadButton->setAccessibleName("一键重启 Conductor 并重载 MCP");
        reloadButton->setToolTip("重启桌面服务，并让 Antigravity / Cursor / Codex 重新拉起 Conductor MCP");
        auto *refreshButton = new QPushButton("刷新");
        refreshButton->setMinimumHeight(34);
        refreshButton->setToolTip("强制刷新当前状态 · Ctrl+R / F5");
        bottom->addWidget(reloadButton);
        bottom->addWidget(refreshButton);
        contentLayout->addLayout(bottom);

        layout->addWidget(content, 1);
        setCentralWidget(root);

        toast = new ToastOverlay(this);

        // Navigation & shortcuts
        connect(navigation, &QListWidget::currentRowChanged, pages, &QStackedWidget::setCurrentIndex);
        connect(navigation, &QListWidget::currentRowChanged, this, [this, title](int row) {
            if (row != PageApprovals && approvalView->scoped()) approvalView->focusTask({});
            if (row >= 0) title->setText(navigation->item(row)->data(Qt::UserRole).toString());
        });
        workbench->taskSelected = [this](const QString &id) { selectedTask = id; loadTask(id); };
        workbench->stopRequested = [this](const QString &task, const QString &attempt) {
            const auto project = currentProject;
            request("POST", "/api/tasks/stop", {{"project", project}, {"task_id", task}, {"attempt_id", attempt}},
                [this, project](const QJsonObject &result) {
                    if (project != currentProject) return;
                    if (result.contains("error"))
                        notify("停止失败 · " + result.value("message").toString(result.value("error").toString()), "error");
                    else
                        notify(result.value("status") == "cancelled" ? "任务已停止" : "已请求停止，等待执行器退出");
                    refresh(true);
                });
        };
        workbench->transcriptRequested = [this]() { loadTranscript(); };
        connect(refreshButton, &QPushButton::clicked, this, [this]() { reloadNote.clear(); refresh(true); });
        connect(reloadButton, &QPushButton::clicked, this, [this]() { reloadService(); });

        connect(new QShortcut(QKeySequence("Ctrl+B"), this), &QShortcut::activated, this, [this]() { toggleNavigation(smokeOutput.isEmpty()); });
        connect(new QShortcut(QKeySequence("Ctrl+R"), this), &QShortcut::activated, this, [this]() { reloadNote.clear(); refresh(true); });
        connect(new QShortcut(QKeySequence(Qt::Key_F5), this), &QShortcut::activated, this, [this]() { reloadNote.clear(); refresh(true); });
        connect(new QShortcut(QKeySequence("Ctrl+Shift+O"), this), &QShortcut::activated, this, [this]() { chooseAndSwitchProject(); });
        connect(new QShortcut(QKeySequence("Ctrl+K"), this), &QShortcut::activated, this, [this]() {
            const int idx = pages->currentIndex();
            if (idx == PageWorkbench) workbench->focusSearch();
            else if (idx == PageRequirements) requirementsView->focusSearch();
            else if (idx == PageDependencies) dependenciesView->focusSearch();
        });
        for (int i = 0; i < navigation->count(); ++i) {
            connect(new QShortcut(QKeySequence(QString("Ctrl+%1").arg(i == PageRouting ? 0 : i + 1)), this), &QShortcut::activated, this, [this, i]() {
                navigation->setCurrentRow(i);
            });
        }

        connect(new QShortcut(QKeySequence("Ctrl+9"), this), &QShortcut::activated, this, [this]() {
            navigation->setCurrentRow(PageConnections);
        });
        navigation->setCurrentRow(0);
        if (smokeOutput.isEmpty() && Launcher::preferences().value("ui/railCollapsed", false).toBool()) {
            toggleNavigation(false);
        }
        auto *timer = new QTimer(this);
        connect(timer, &QTimer::timeout, this, [this]() {
            refresh(false);
            if (!inspectingSmoke) loadTranscript();
        });
        timer->start(1800);
        auto *detailTimer = new QTimer(this);
        connect(detailTimer, &QTimer::timeout, this, [this]() {
            if (workbench->isVisible() && !inspectingSmoke) loadTask(workbench->selectedTaskId());
        });
        detailTimer->start(3000);
        approvalView->renderDetail(deciding, restarting);
        refresh(true);
    }
};

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QApplication::setStyle("Fusion");
    app.setFont(QFont("Microsoft YaHei UI", 10));
    QCoreApplication::setApplicationName("ConductorDesktop");
    QCoreApplication::setApplicationVersion(CONDUCTOR_VERSION);
    Theme::apply(app);

    QCommandLineParser parser;
    parser.addHelpOption();
    parser.addOption(QCommandLineOption(QStringList{"project"}, "Project directory", "path"));
    parser.addOption(QCommandLineOption(QStringList{"python"}, "Python executable", "path"));
    parser.addOption(QCommandLineOption(QStringList{"source"}, "Conductor source/import directory", "path"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-output"}, "Capture loaded views", "path"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-transfer"}, "Exercise explicit synthetic transfer source in GUI smoke", "path"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-restart"}, "Exercise service restart in the existing smoke run"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-reload"}, "Exercise one-click Conductor and MCP reload"));
    parser.addOption(QCommandLineOption(QStringList{"smoke-close-ms"}, "Close only this GUI after milliseconds", "ms"));
    parser.addOption(QCommandLineOption(QStringList{"window-size"}, "Initial logical size, e.g. 1024x760", "size"));
    parser.process(app);

    const QString source = Launcher::resolveSource(parser.value("source"));
    const QString python = Launcher::resolvePython(parser.value("python"), source);
    if (source.isEmpty() || python.isEmpty()) {
        QMessageBox::critical(nullptr, "环境未就绪",
            "未能自动定位 Python 运行时或 conductor 源码目录。\n请通过 --python / --source 指定，或使用 scripts/start-desktop.ps1 启动。");
        return 2;
    }

    QString project = parser.value("project");
    if (project.isEmpty()) {
        project = Launcher::lastProject();
        if (project.isEmpty()) {
            project = Launcher::chooseProjectDialog();
        }
        if (project.isEmpty()) return 0;
    }
    project = QDir(project).absolutePath();
    QDir().mkpath(project + "/.conductor");
    if (parser.value("smoke-output").isEmpty()) {
        Launcher::recordRecentProject(project);
    }

    char *error = nullptr;
    Runtime runtime(bridge_open(project.toUtf8().constData(), python.toUtf8().constData(), source.toUtf8().constData(), &error), bridge_close);
    if (!runtime) {
        const QString message = QString::fromUtf8(error);
        bridge_free(error);
        QMessageBox::critical(nullptr, "连接失败", message + "\n请查看 .conductor/desktop.stderr.log");
        return 1;
    }

    qApp->setProperty("smokeOutput", parser.value("smoke-output"));
    Window window(runtime, project, parser.value("smoke-output"),
                  parser.isSet("smoke-restart"), parser.isSet("smoke-reload"), parser.value("smoke-transfer"));
    const auto requestedSize = parser.value("window-size").split('x');
    if (requestedSize.size() == 2 && requestedSize[0].toInt() >= 960 && requestedSize[1].toInt() >= 640)
        window.resize(requestedSize[0].toInt(), requestedSize[1].toInt());
    window.show();

    if (parser.isSet("smoke-close-ms")) {
        app.setQuitOnLastWindowClosed(false);
        QTimer::singleShot(parser.value("smoke-close-ms").toInt(), &app, [&window, &app, &parser]() {
            window.closeFromCaption();
            if (!parser.value("smoke-output").isEmpty()) {
                QFile result(parser.value("smoke-output") + "/close.json");
                result.open(QIODevice::WriteOnly);
                result.write(QJsonDocument(QJsonObject{{"caption_close_button", !window.isVisible()}}).toJson());
            }
            app.quit();
        });
    }
    const int result = app.exec();
    QThreadPool::globalInstance()->waitForDone();
    return result;
}
