#include "progressview.h"
#include "bridgehelpers.h"
#include "theme.h"

ProgressView::ProgressView(QWidget *parent) : QWidget(parent) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(0, 8, 0, 0);
    root->setSpacing(12);

    // Top selector bar
    auto *topBar = new QHBoxLayout;
    auto *heading = new QLabel("执行进度");
    heading->setObjectName("taskHeading");
    taskPicker->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
    autoScroll->setChecked(true);
    auto *refreshBtn = new QPushButton("刷新日志");
    topBar->addWidget(heading);
    topBar->addSpacing(12);
    topBar->addWidget(taskPicker, 1);
    topBar->addWidget(autoScroll);
    topBar->addWidget(refreshBtn);
    root->addLayout(topBar);

    // Header & Telemetry Surface Card
    auto *card = new QFrame;
    card->setObjectName("surfaceCard");
    auto *cardLayout = new QVBoxLayout(card);
    cardLayout->setContentsMargins(14, 12, 14, 12);
    cardLayout->setSpacing(8);

    auto *row1 = new QHBoxLayout;
    titleLabel->setObjectName("timelineHeading");
    statusBadge->setObjectName("statusBadge");
    modeBadge->setObjectName("statusBadge");
    healthBadge->setObjectName("statusBadge");
    cancelBtn->setObjectName("danger");
    row1->addWidget(titleLabel, 1);
    row1->addWidget(statusBadge);
    row1->addWidget(modeBadge);
    row1->addWidget(healthBadge);
    row1->addSpacing(8);
    row1->addWidget(cancelBtn);
    row1->addWidget(rerunBtn);
    row1->addWidget(copyBtn);
    cardLayout->addLayout(row1);

    routeLabel->setObjectName("muted");
    telemetryLabel->setObjectName("muted");
    cardLayout->addWidget(routeLabel);
    cardLayout->addWidget(telemetryLabel);
    root->addWidget(card);

    // Output tabs
    for (auto *editor : {stdoutEdit, stderrEdit, promptEdit, resultEdit}) {
        editor->setReadOnly(true);
        editor->setObjectName("consoleLog");
    }

    auto *summarySplit = new QSplitter(Qt::Vertical);
    auto *promptBox = new QWidget;
    auto *promptLayout = new QVBoxLayout(promptBox);
    promptLayout->setContentsMargins(0, 4, 0, 0);
    auto *pTitle = new QLabel("下发指令 (Prompt)");
    pTitle->setObjectName("paneTitle");
    promptLayout->addWidget(pTitle);
    promptLayout->addWidget(promptEdit, 1);

    auto *resultBox = new QWidget;
    auto *resultLayout = new QVBoxLayout(resultBox);
    resultLayout->setContentsMargins(0, 4, 0, 0);
    auto *rTitle = new QLabel("最终结果 / 错误摘要");
    rTitle->setObjectName("paneTitle");
    resultLayout->addWidget(rTitle);
    resultLayout->addWidget(resultEdit, 1);

    summarySplit->addWidget(promptBox);
    summarySplit->addWidget(resultBox);
    summarySplit->setStretchFactor(0, 1);
    summarySplit->setStretchFactor(1, 2);

    tabs->addTab(stdoutEdit, "实时输出 (stdout)");
    tabs->addTab(stderrEdit, "错误日志 (stderr)");
    tabs->addTab(summarySplit, "任务指令与结果");
    root->addWidget(tabs, 1);

    connect(taskPicker, &QComboBox::currentIndexChanged, this, [this](int idx) {
        if (idx < 0) return;
        const QString id = taskPicker->itemData(idx).toString();
        if (id != currentTaskId) {
            currentTaskId = id;
            if (taskSelected) taskSelected(id);
        }
    });
    connect(refreshBtn, &QPushButton::clicked, this, [this] {
        if (refreshLogsRequested) refreshLogsRequested();
    });
    connect(cancelBtn, &QPushButton::clicked, this, [this] {
        if (!currentTaskId.isEmpty() && cancelRequested) cancelRequested(currentTaskId);
    });
    connect(rerunBtn, &QPushButton::clicked, this, [this] {
        if (!currentTaskId.isEmpty() && rerunRequested) rerunRequested(currentTaskId);
    });
    connect(copyBtn, &QPushButton::clicked, this, [this] {
        const QString content = tabs->currentIndex() == 1 ? stderrEdit->toPlainText() : stdoutEdit->toPlainText();
        QApplication::clipboard()->setText(content);
    });
    renderHeader();
}

bool ProgressView::isSelectedActive() const {
    const QString st = currentTask.value("status").toString();
    return st == "running" || st == "queued";
}

void ProgressView::selectTask(const QString &taskId) {
    if (taskId.isEmpty()) return;
    currentTaskId = taskId;
    const int idx = taskPicker->findData(taskId);
    if (idx >= 0 && taskPicker->currentIndex() != idx) {
        const QSignalBlocker block(taskPicker);
        taskPicker->setCurrentIndex(idx);
    }
    for (const auto &val : knownTasks) {
        const auto obj = val.toObject();
        if (obj.value("task_id").toString() == taskId) {
            currentTask = obj;
            break;
        }
    }
    renderHeader();
}

void ProgressView::setTasks(const QJsonArray &tasks, const QJsonObject &probe) {
    knownTasks = tasks;
    const auto executors = probe.value("executors").toObject();

    {
        const QSignalBlocker block(taskPicker);
        taskPicker->clear();
        for (const auto &val : tasks) {
            const auto t = val.toObject();
            const QString id = t.value("task_id").toString();
            const QString label = QString("[%1] %2  —  %3 → %4")
                .arg(BridgeUi::statusText(t.value("status").toString()),
                     t.value("title").toString().left(48),
                     BridgeUi::hostLabel(t.value("caller_host").toString()),
                     BridgeUi::hostLabel(t.value("executor_host").toString()));
            taskPicker->addItem(label, id);
        }
        if (currentTaskId.isEmpty() && !tasks.isEmpty()) {
            // Prefer first active task, otherwise newest task
            QString pick = tasks.first().toObject().value("task_id").toString();
            for (const auto &val : tasks) {
                const auto t = val.toObject();
                const QString st = t.value("status").toString();
                if (st == "running" || st == "queued") {
                    pick = t.value("task_id").toString();
                    break;
                }
            }
            currentTaskId = pick;
        }
        const int idx = taskPicker->findData(currentTaskId);
        if (idx >= 0) taskPicker->setCurrentIndex(idx);
        else if (taskPicker->count() > 0) {
            taskPicker->setCurrentIndex(0);
            currentTaskId = taskPicker->itemData(0).toString();
        } else {
            currentTaskId.clear();
        }
    }

    currentTask = {};
    for (const auto &val : tasks) {
        const auto t = val.toObject();
        if (t.value("task_id").toString() == currentTaskId) {
            currentTask = t;
            break;
        }
    }
    currentProbe = executors.value(currentTaskId).toObject();
    renderHeader();
}

void ProgressView::setLogs(const QJsonObject &payload) {
    if (payload.isEmpty()) return;
    const auto task = payload.value("task").toObject();
    if (!task.isEmpty() && task.value("task_id").toString() == currentTaskId) {
        currentTask = task;
    }
    if (payload.contains("probe") && payload.value("probe").isObject()) {
        currentProbe = payload.value("probe").toObject();
    }
    renderHeader();

    auto updateEditor = [this](QPlainTextEdit *edit, const QString &text) {
        if (edit->toPlainText() == text) return;
        const bool shouldScroll = autoScroll->isChecked();
        edit->setPlainText(text);
        if (shouldScroll) {
            auto *bar = edit->verticalScrollBar();
            bar->setValue(bar->maximum());
        }
    };

    const QString out = payload.value("stdout").toString();
    const QString err = payload.value("stderr").toString();
    updateEditor(stdoutEdit, out.isEmpty() ? QString("（暂无标准输出，若为 MCP 模式请查看任务指令与结果页）") : out);
    updateEditor(stderrEdit, err.isEmpty() ? QString("（暂无错误输出）") : err);

    promptEdit->setPlainText(currentTask.value("prompt").toString());
    const QString res = currentTask.value("result_text").toString();
    const QString errTxt = currentTask.value("error_text").toString();
    QString combined;
    if (!res.isEmpty()) combined += res;
    if (!errTxt.isEmpty()) combined += (combined.isEmpty() ? QString() : QString("\n\n--- 错误信息 ---\n")) + errTxt;
    resultEdit->setPlainText(combined.isEmpty() ? QString("（尚无最终结果）") : combined);
}

void ProgressView::renderHeader() {
    if (currentTask.isEmpty()) {
        titleLabel->setText("暂无选中任务");
        BridgeUi::updateBadge(statusBadge, "空闲", "");
        modeBadge->hide();
        healthBadge->hide();
        routeLabel->setText("通过 MCP 派发任务后，可在此实时查看输出与探针活跃度");
        telemetryLabel->setText("");
        cancelBtn->setEnabled(false);
        rerunBtn->setEnabled(false);
        copyBtn->setEnabled(false);
        return;
    }

    const QString status = currentTask.value("status").toString();
    const bool active = (status == "running" || status == "queued");
    titleLabel->setText(currentTask.value("title").toString());
    BridgeUi::updateBadge(statusBadge, BridgeUi::statusText(status), BridgeUi::statusTone(status));

    const QString mode = currentTask.value("executor_mode").toString().toUpper();
    const int pid = currentTask.value("pid").toInt();
    modeBadge->show();
    BridgeUi::updateBadge(modeBadge,
        (mode == "CLI" && pid > 0) ? QString("CLI · PID %1").arg(pid) : mode,
        mode == "CLI" ? "info" : "warning");

    if (active && !currentProbe.isEmpty()) {
        const QString h = currentProbe.value("health").toString();
        healthBadge->show();
        BridgeUi::updateBadge(healthBadge, "探针: " + BridgeUi::healthText(h), BridgeUi::healthTone(h));
    } else {
        healthBadge->hide();
    }

    const QString caller = BridgeUi::hostLabel(currentTask.value("caller_host").toString())
        + (currentTask.value("caller_model").toString().isEmpty() ? QString() : (" · " + currentTask.value("caller_model").toString()));
    const QString exec = BridgeUi::hostLabel(currentTask.value("executor_host").toString()) + " · "
        + BridgeUi::formatModelDisplay(
            currentTask.value("executor_model").toString(),
            currentTask.value("executor_provider").toString(),
            currentTask.value("reasoning_effort").toString());
    routeLabel->setText(QString("路由：%1  ──[%2]──▶  %3   |   目录：%4")
        .arg(caller, mode, exec, currentTask.value("cwd").toString()));

    const QString dur = BridgeUi::formatDuration(
        currentTask.value("started_at").toDouble(),
        currentTask.value("finished_at").toDouble(),
        active);
    const qint64 bytes = currentProbe.value("output_bytes").toInteger();
    const QString detail = currentProbe.value("detail").toString(currentTask.value("progress_text").toString());
    telemetryLabel->setText(QString("耗时 %1  ·  输出 %2 KB  ·  进展：%3")
        .arg(dur)
        .arg(bytes / 1024.0, 0, 'f', 1)
        .arg(detail.isEmpty() ? QString("—") : detail));

    cancelBtn->setEnabled(active);
    rerunBtn->setEnabled(true);
    copyBtn->setEnabled(true);
}
