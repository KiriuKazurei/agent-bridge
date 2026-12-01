#include <QtWidgets>
#include <QtConcurrent>
#include <QDesktopServices>
#include <functional>
#include <memory>

#include "theme.h"
#include "windowchrome.h"
#include "elidedlabel.h"
#include "launcher.h"
#include "toast.h"
#include "tasksview.h"
#include "progressview.h"
#include "routingview.h"
#include "mcpdeployview.h"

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
    static constexpr int PageTasks = 0;
    static constexpr int PageProgress = 1;
    static constexpr int PageRouting = 2;
    static constexpr int PageMcp = 3;

    Runtime runtime;
    QString currentProject;
    QString smokeOutput;
    bool smokeCaptured = false;

    QWidget *rail = new QWidget;
    QListWidget *navigation = new QListWidget;
    QLabel *brand = new QLabel("AGENT BRIDGE");
    QLabel *subtitle = new QLabel("v" + QCoreApplication::applicationVersion());
    QToolButton *railToggle = new QToolButton;
    bool railCollapsed = false;

    QStackedWidget *pages = new QStackedWidget;
    TasksView *tasksView = new TasksView;
    ProgressView *progressView = new ProgressView;
    RoutingView *routingView = new RoutingView;
    McpDeployView *mcpView = new McpDeployView;

    QToolButton *projectSwitcher = new QToolButton;
    QMenu *projectMenu = new QMenu;
    ElidedLabel *projectPathHint = new ElidedLabel;
    QLabel *statusDot = new QLabel;
    QLabel *connectionLabel = new QLabel("连接中…");
    QPushButton *restartBtn = new QPushButton("重启服务");
    QFrame *crashBanner = new QFrame;
    QLabel *crashMessage = new QLabel;
    ToastOverlay *toast = nullptr;

    QJsonObject currentState;
    bool loadingState = false;
    bool loadingLogs = false;
    bool restarting = false;
    bool switchingProject = false;
    quint64 generation = 0;

    void notify(const QString &msg, const QString &tone = "info") {
        if (toast) toast->showMessage(msg, tone);
    }

    void request(const QByteArray &method, const QByteArray &path, const QJsonObject &body,
                 std::function<void(const QJsonObject &)> done) {
        const auto handle = runtime;
        const quint64 gen = generation;
        const QByteArray payload = body.isEmpty() ? QByteArray("{}") : QJsonDocument(body).toJson(QJsonDocument::Compact);
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher, done, gen] {
            const auto raw = watcher->result();
            watcher->deleteLater();
            if (gen != generation) return;
            const auto obj = QJsonDocument::fromJson(raw).object();
            if (obj.value("error").toString() == "backend_exited") {
                crashMessage->setText(obj.value("message").toString("后端服务已退出"));
                crashBanner->show();
                setStatusIndicator(false, "后端已退出");
            }
            if (done) done(obj);
        });
        watcher->setFuture(QtConcurrent::run([handle, method, path, payload]() {
            char *res = bridge_request(handle.get(), method.constData(), path.constData(), payload.constData());
            const QByteArray out(res);
            bridge_free(res);
            return out;
        }));
    }

    void setStatusIndicator(bool ok, const QString &text) {
        statusDot->setStyleSheet(QString("background:%1; border-radius:4px;").arg(ok ? Theme::success : Theme::danger));
        connectionLabel->setText(text);
    }

    void updateProjectMenu() {
        projectMenu->clear();
        const QString name = QFileInfo(currentProject).fileName();
        projectSwitcher->setText(name.isEmpty() ? currentProject : name);
        projectPathHint->setText(currentProject);
        projectPathHint->setToolTip(currentProject);
        const auto recent = Launcher::recentProjects();
        for (const auto &path : recent) {
            auto *act = projectMenu->addAction(QFileInfo(path).fileName() + "  —  " + path);
            act->setCheckable(true);
            act->setChecked(QDir::cleanPath(path).compare(QDir::cleanPath(currentProject), Qt::CaseInsensitive) == 0);
            connect(act, &QAction::triggered, this, [this, path] { switchProject(path); });
        }
        if (!recent.isEmpty()) projectMenu->addSeparator();
        auto *browse = projectMenu->addAction("打开其他项目目录… (Ctrl+Shift+O)");
        connect(browse, &QAction::triggered, this, [this] { chooseProject(); });
        auto *openDir = projectMenu->addAction("在资源管理器中打开当前目录");
        connect(openDir, &QAction::triggered, this, [this] {
            QDesktopServices::openUrl(QUrl::fromLocalFile(currentProject));
        });
    }

    void chooseProject() {
        if (restarting || switchingProject) return;
        const QString dir = QFileDialog::getExistingDirectory(this, "选择项目工作区", currentProject);
        if (!dir.isEmpty()) switchProject(dir);
    }

    void switchProject(const QString &target) {
        const QString normalized = QDir::cleanPath(QDir(target).absolutePath());
        if (normalized.isEmpty() || normalized.compare(QDir::cleanPath(currentProject), Qt::CaseInsensitive) == 0) return;
        if (restarting || switchingProject) return;
        switchingProject = true;
        ++generation;
        projectSwitcher->setEnabled(false);
        setStatusIndicator(false, "正在切换项目…");

        const auto handle = runtime;
        const QByteArray utf8 = normalized.toUtf8();
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher, normalized] {
            const auto res = QJsonDocument::fromJson(watcher->result()).object();
            watcher->deleteLater();
            switchingProject = false;
            projectSwitcher->setEnabled(true);
            if (!res.value("switched").toBool()) {
                notify("切换项目失败：" + res.value("message").toString("未知错误"), "danger");
                refreshState(true);
                return;
            }
            currentProject = normalized;
            if (smokeOutput.isEmpty()) Launcher::recordRecentProject(currentProject);
            crashBanner->hide();
            updateProjectMenu();
            notify("已切换到项目：" + QFileInfo(currentProject).fileName(), "success");
            refreshState(true);
        });
        watcher->setFuture(QtConcurrent::run([handle, utf8]() {
            char *res = bridge_switch_project(handle.get(), utf8.constData());
            const QByteArray out(res);
            bridge_free(res);
            return out;
        }));
    }

    void restartBackend() {
        if (restarting || switchingProject) return;
        restarting = true;
        restartBtn->setEnabled(false);
        restartBtn->setText("重启中…");
        const auto handle = runtime;
        auto *watcher = new QFutureWatcher<QByteArray>(this);
        connect(watcher, &QFutureWatcher<QByteArray>::finished, this, [this, watcher] {
            const auto res = QJsonDocument::fromJson(watcher->result()).object();
            watcher->deleteLater();
            restarting = false;
            restartBtn->setEnabled(true);
            restartBtn->setText("重启服务");
            if (!res.value("restarted").toBool()) {
                notify("重启失败：" + res.value("message").toString(), "danger");
                return;
            }
            crashBanner->hide();
            notify("后端服务已重启", "success");
            refreshState(true);
        });
        watcher->setFuture(QtConcurrent::run([handle]() {
            char *res = bridge_restart(handle.get());
            const QByteArray out(res);
            bridge_free(res);
            return out;
        }));
    }

    void refreshState(bool force = false) {
        if ((loadingState && !force) || restarting || switchingProject) return;
        loadingState = true;
        request("GET", "/api/state", {}, [this](const QJsonObject &state) {
            loadingState = false;
            if (state.contains("error")) {
                setStatusIndicator(false, "连接异常");
                return;
            }
            crashBanner->hide();
            currentState = state;
            const auto tasks = state.value("tasks").toArray();
            const auto probe = state.value("probe").toObject();
            const auto routes = state.value("routes").toObject();
            const auto defaults = state.value("defaults").toObject();
            const auto mcp = state.value("mcp").toObject();

            const int active = probe.value("summary").toObject().value("active_tasks").toInt();
            const int pid = state.value("service").toObject().value("pid").toInt();
            setStatusIndicator(true, QString("在线 · PID %1 · 活跃任务 %2").arg(pid).arg(active));

            tasksView->setState(tasks, probe);
            progressView->setTasks(tasks, probe);
            routingView->setState(routes, probe, defaults);
            mcpView->setState(mcp);

            if (pages->currentIndex() == PageProgress && !progressView->activeTaskId().isEmpty()) {
                refreshLogs(progressView->activeTaskId());
            }
            if (!smokeOutput.isEmpty() && !smokeCaptured) {
                smokeCaptured = true;
                QTimer::singleShot(400, this, [this] { captureSmokeScreens(); });
            }
        });
    }

    void refreshLogs(const QString &taskId) {
        if (taskId.isEmpty() || loadingLogs || restarting || switchingProject) return;
        loadingLogs = true;
        const QByteArray route = "/api/task/logs?id=" + QUrl::toPercentEncoding(taskId) + "&tail=400";
        request("GET", route, {}, [this](const QJsonObject &payload) {
            loadingLogs = false;
            if (!payload.contains("error")) {
                progressView->setLogs(payload);
            }
        });
    }

    void openTaskProgress(const QString &taskId) {
        progressView->selectTask(taskId);
        navigation->setCurrentRow(PageProgress);
        refreshLogs(taskId);
    }

    void cancelTask(const QString &taskId) {
        request("POST", "/api/tasks/cancel", {{"task_id", taskId}}, [this, taskId](const QJsonObject &res) {
            if (res.contains("error")) {
                notify("中止失败：" + res.value("message").toString(), "danger");
                return;
            }
            notify("已中止任务 " + taskId, "warning");
            refreshState(true);
            if (pages->currentIndex() == PageProgress) refreshLogs(taskId);
        });
    }

    void rerunTask(const QString &taskId) {
        request("POST", "/api/tasks/rerun", {{"task_id", taskId}}, [this](const QJsonObject &res) {
            if (res.contains("error")) {
                notify("重跑失败：" + res.value("message").toString(), "danger");
                return;
            }
            const QString newId = res.value("task").toObject().value("task_id").toString();
            notify("已重新拉起任务 " + newId, "success");
            refreshState(true);
            if (!newId.isEmpty()) openTaskProgress(newId);
        });
    }

    void deleteTask(const QString &taskId) {
        request("POST", "/api/tasks/delete", {{"task_id", taskId}}, [this](const QJsonObject &res) {
            if (res.contains("error")) {
                notify("删除失败：" + res.value("message").toString(), "danger");
                return;
            }
            notify("已移除任务记录", "info");
            refreshState(true);
        });
    }

    void toggleRail() {
        railCollapsed = !railCollapsed;
        rail->setFixedWidth(railCollapsed ? 62 : 200);
        brand->setVisible(!railCollapsed);
        subtitle->setVisible(!railCollapsed);
        railToggle->setIcon(Theme::icon(railCollapsed ? "menu-unfold" : "menu-fold"));
        const QStringList names{"任务列表", "执行进度", "转发路由", "一键部署 MCP"};
        for (int i = 0; i < navigation->count(); ++i) {
            navigation->item(i)->setText(railCollapsed ? QString() : names.at(i));
            navigation->item(i)->setToolTip(names.at(i));
        }
    }

    void captureSmokeScreens() {
        QDir().mkpath(smokeOutput);
        const QList<QPair<int, QString>> shots{
            {PageTasks, "tasks.png"},
            {PageProgress, "progress.png"},
            {PageRouting, "routing.png"},
            {PageMcp, "mcp.png"},
        };
        for (const auto &entry : shots) {
            navigation->setCurrentRow(entry.first);
            QApplication::processEvents();
            grab().save(smokeOutput + "/" + entry.second);
        }
        navigation->setCurrentRow(PageTasks);
    }

protected:
    void resizeEvent(QResizeEvent *event) override {
        ChromeWindow::resizeEvent(event);
        if (toast && toast->isVisible()) toast->reposition();
    }

public:
    Window(Runtime rt, const QString &project, const QString &smokeDir)
        : runtime(std::move(rt)), currentProject(project), smokeOutput(smokeDir) {
        setWindowTitle("Agent Bridge");
        resize(1240, 800);
        setMinimumSize(860, 580);

        auto *root = new QWidget;
        root->setObjectName("root");
        setCentralWidget(root);

        auto *outer = new QVBoxLayout(root);
        outer->setContentsMargins(10, 0, 10, 10);
        outer->setSpacing(8);

        // Custom frameless title bar
        auto *captionTitle = new QLabel("Agent Bridge");
        captionTitle->setObjectName("pageTitle");
        outer->addWidget(createCaptionBar(captionTitle));

        // Crash recovery banner (hidden by default)
        crashBanner->setObjectName("bannerWarning");
        auto *crashLay = new QHBoxLayout(crashBanner);
        crashLay->setContentsMargins(12, 8, 12, 8);
        auto *recoverBtn = new QPushButton("重新连接");
        recoverBtn->setObjectName("primary");
        crashLay->addWidget(crashMessage, 1);
        crashLay->addWidget(recoverBtn);
        crashBanner->hide();
        outer->addWidget(crashBanner);
        connect(recoverBtn, &QPushButton::clicked, this, [this] { restartBackend(); });

        // Main body: Left Rail + Content Stack
        auto *body = new QHBoxLayout;
        body->setSpacing(12);

        // Left navigation rail
        rail->setObjectName("rail");
        rail->setFixedWidth(200);
        auto *railLayout = new QVBoxLayout(rail);
        railLayout->setContentsMargins(10, 12, 10, 12);
        railLayout->setSpacing(6);

        auto *brandRow = new QHBoxLayout;
        auto *brandCol = new QVBoxLayout;
        brandCol->setSpacing(1);
        brand->setObjectName("brand");
        subtitle->setObjectName("muted");
        brandCol->addWidget(brand);
        brandCol->addWidget(subtitle);
        railToggle->setObjectName("railToggle");
        railToggle->setIcon(Theme::icon("menu-fold"));
        railToggle->setToolTip("折叠 / 展开导航栏");
        brandRow->addLayout(brandCol, 1);
        brandRow->addWidget(railToggle);
        railLayout->addLayout(brandRow);

        navigation->setObjectName("navigation");
        navigation->setIconSize(QSize(16, 16));
        const QList<QPair<QString, QString>> navItems{
            {"任务列表", "profile"},
            {"执行进度", "clock-circle"},
            {"转发路由", "swap"},
            {"一键部署 MCP", "api"},
        };
        for (const auto &item : navItems) {
            auto *row = new QListWidgetItem(Theme::icon(item.second), item.first);
            row->setSizeHint(QSize(0, 40));
            navigation->addItem(row);
        }
        navigation->setCurrentRow(PageTasks);
        railLayout->addWidget(navigation, 1);

        railLayout->addWidget(restartBtn);
        body->addWidget(rail);

        // Right workspace area: Top bar + Stacked 4 views
        auto *rightPane = new QWidget;
        auto *rightLayout = new QVBoxLayout(rightPane);
        rightLayout->setContentsMargins(0, 0, 0, 0);
        rightLayout->setSpacing(8);

        auto *topStrip = new QHBoxLayout;
        topStrip->setSpacing(10);
        projectSwitcher->setObjectName("projectSwitcher");
        projectSwitcher->setPopupMode(QToolButton::InstantPopup);
        projectSwitcher->setMenu(projectMenu);
        projectPathHint->setObjectName("muted");
        statusDot->setFixedSize(8, 8);
        connectionLabel->setObjectName("muted");
        topStrip->addWidget(projectSwitcher);
        topStrip->addWidget(projectPathHint, 1);
        topStrip->addWidget(statusDot);
        topStrip->addWidget(connectionLabel);
        rightLayout->addLayout(topStrip);

        pages->addWidget(tasksView);
        pages->addWidget(progressView);
        pages->addWidget(routingView);
        pages->addWidget(mcpView);
        rightLayout->addWidget(pages, 1);

        body->addWidget(rightPane, 1);
        outer->addLayout(body, 1);

        toast = new ToastOverlay(root);
        updateProjectMenu();
        setStatusIndicator(false, "正在连接…");

        // Navigation & shortcuts
        connect(navigation, &QListWidget::currentRowChanged, this, [this](int idx) {
            if (idx < 0 || idx >= pages->count()) return;
            pages->setCurrentIndex(idx);
            if (idx == PageProgress && !progressView->activeTaskId().isEmpty()) {
                refreshLogs(progressView->activeTaskId());
            } else if (idx == PageRouting && !routingView->hasLoadedModels()) {
                routingView->fetchModelsRequested(routingView->selectedConfigHost());
            }
        });
        connect(railToggle, &QToolButton::clicked, this, [this] { toggleRail(); });
        connect(restartBtn, &QPushButton::clicked, this, [this] { restartBackend(); });
        auto *openShortcut = new QShortcut(QKeySequence("Ctrl+Shift+O"), this);
        connect(openShortcut, &QShortcut::activated, this, [this] { chooseProject(); });

        // Wire view callbacks
        tasksView->openProgressRequested = [this](const QString &id) { openTaskProgress(id); };
        tasksView->cancelRequested = [this](const QString &id) { cancelTask(id); };
        tasksView->rerunRequested = [this](const QString &id) { rerunTask(id); };
        tasksView->deleteRequested = [this](const QString &id) { deleteTask(id); };
        tasksView->refreshRequested = [this] { refreshState(true); };
        tasksView->probeRefreshRequested = [this] {
            request("POST", "/api/probe/refresh", {}, [this](const QJsonObject &res) {
                if (res.contains("error")) notify("探针采样失败", "danger");
                else notify("探针已完成最新采样", "success");
                refreshState(true);
            });
        };

        progressView->taskSelected = [this](const QString &id) { refreshLogs(id); };
        progressView->cancelRequested = [this](const QString &id) { cancelTask(id); };
        progressView->rerunRequested = [this](const QString &id) { rerunTask(id); };
        progressView->refreshLogsRequested = [this] { refreshLogs(progressView->activeTaskId()); };

        routingView->openProgressRequested = [this](const QString &id) { openTaskProgress(id); };
        routingView->cancelRequested = [this](const QString &id) { cancelTask(id); };
        routingView->refreshRequested = [this] { refreshState(true); };
        routingView->fetchModelsRequested = [this](const QString &host) {
            routingView->setFetchBusy(true);
            const QByteArray route = "/api/models?host=" + QUrl::toPercentEncoding(host);
            request("GET", route, {}, [this, host](const QJsonObject &res) {
                routingView->setFetchBusy(false);
                if (res.contains("error")) {
                    notify("获取模型失败：" + res.value("message").toString(), "danger");
                    return;
                }
                routingView->setModelsPayload(res);
                const int count = res.value("by_host").toObject().value(host).toObject().value("models").toArray().size();
                notify(QString("已获取 %1 的 %2 个可用模型").arg(host).arg(count), "success");
            });
        };
        routingView->saveDefaultRequested = [this](const QJsonObject &cfg) {
            request("POST", "/api/routing/defaults", cfg, [this, cfg](const QJsonObject &res) {
                if (res.contains("error")) {
                    notify("保存默认模型失败：" + res.value("message").toString(), "danger");
                    return;
                }
                if (res.contains("defaults")) routingView->setDefaults(res.value("defaults").toObject());
                const QString m = cfg.value("model").toString();
                notify(QString("已指定 %1 默认模型：%2").arg(cfg.value("host").toString(), m.isEmpty() ? QString("自动") : m), "success");
            });
        };

        mcpView->refreshRequested = [this] { refreshState(true); };
        mcpView->installRequested = [this](const QString &host) {
            mcpView->setHostBusy(host, true, "部署中");
            request("POST", "/api/mcp/install", {{"host", host}}, [this, host](const QJsonObject &res) {
                mcpView->setHostBusy(host, false);
                if (res.contains("error")) {
                    const QString msg = res.value("message").toString("部署失败");
                    mcpView->setReceipt(host + " 部署失败 · " + msg, res, false);
                    notify(msg, "danger");
                    refreshState(true);
                    return;
                }
                const QString label = host + " MCP 已开启";
                mcpView->setReceipt(label, res.value("receipt").toObject(), true);
                if (res.contains("mcp")) mcpView->setState(res.value("mcp").toObject());
                notify(label, "success");
            });
        };
        mcpView->uninstallRequested = [this](const QString &host) {
            mcpView->setHostBusy(host, true, "卸载中");
            request("POST", "/api/mcp/uninstall", {{"host", host}}, [this, host](const QJsonObject &res) {
                mcpView->setHostBusy(host, false);
                if (res.contains("error")) {
                    const QString msg = res.value("message").toString("卸载失败");
                    mcpView->setReceipt(host + " 卸载失败 · " + msg, res, false);
                    notify(msg, "danger");
                    refreshState(true);
                    return;
                }
                const QString label = host + " MCP 已关闭";
                mcpView->setReceipt(label, res.value("receipt").toObject(), true);
                if (res.contains("mcp")) mcpView->setState(res.value("mcp").toObject());
                notify(label, "info");
            });
        };
        mcpView->probeRequested = [this] {
            mcpView->setProbeBusy(true);
            request("POST", "/api/mcp/probe", {}, [this](const QJsonObject &res) {
                mcpView->setProbeBusy(false);
                const auto p = res.value("probe").toObject();
                const bool ok = p.value("ok").toBool();
                const QString summary = ok
                    ? QString("握手成功 · %1 个工具 · %2 ms")
                        .arg(p.value("tool_count").toInt())
                        .arg(p.value("latency_ms").toDouble(), 0, 'f', 0)
                    : QString("握手失败 · %1").arg(p.value("error").toString(res.value("message").toString()));
                mcpView->setReceipt(summary, p.isEmpty() ? res : p, ok);
                notify(summary, ok ? "success" : "danger");
            });
        };

        // Polling timers
        auto *stateTimer = new QTimer(this);
        connect(stateTimer, &QTimer::timeout, this, [this] { refreshState(); });
        stateTimer->start(2000);

        auto *logTimer = new QTimer(this);
        connect(logTimer, &QTimer::timeout, this, [this] {
            if (pages->currentIndex() == PageProgress && progressView->isSelectedActive()) {
                refreshLogs(progressView->activeTaskId());
            }
        });
        logTimer->start(1000);

        refreshState(true);
    }
};

int main(int argc, char *argv[]) {
    QApplication app(argc, argv);
    app.setApplicationName("Agent Bridge");
    app.setApplicationVersion(QStringLiteral(CONDUCTOR_VERSION));
    Theme::apply(app);

    QCommandLineParser parser;
    parser.addOption({"project", "Project workspace directory", "path"});
    parser.addOption({"python", "Python executable path", "path"});
    parser.addOption({"source", "Agent Bridge source directory", "path"});
    parser.addOption({"smoke-output", "Optional screenshot output directory", "path"});
    parser.addOption({"smoke-close-ms", "Auto close window after N ms", "ms"});
    parser.process(app);

    const QString source = Launcher::resolveSource(parser.value("source"));
    const QString python = Launcher::resolvePython(parser.value("python"), source);
    QString project = parser.value("project");
    if (project.isEmpty()) project = Launcher::lastProject();
    if (project.isEmpty()) project = Launcher::chooseProjectDialog();
    if (project.isEmpty()) return 0;

    const QString smokeDir = parser.value("smoke-output");
    if (smokeDir.isEmpty()) Launcher::recordRecentProject(project);

    char *err = nullptr;
    void *raw = bridge_open(project.toUtf8().constData(), python.toUtf8().constData(), source.toUtf8().constData(), &err);
    if (!raw) {
        const QString msg = err ? QString::fromUtf8(err) : QString("无法启动后端服务");
        if (err) bridge_free(err);
        QMessageBox::critical(nullptr, "Agent Bridge 启动失败", msg);
        return 1;
    }

    Runtime rt(raw, [](void *ptr) { bridge_close(ptr); });
    Window win(rt, QDir::cleanPath(QDir(project).absolutePath()), smokeDir);
    win.show();

    const int closeMs = parser.value("smoke-close-ms").toInt();
    if (closeMs > 0) {
        QTimer::singleShot(closeMs, &win, [&win] { win.closeFromCaption(); });
    }
    return app.exec();
}
