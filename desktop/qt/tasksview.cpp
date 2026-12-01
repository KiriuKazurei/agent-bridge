#include "tasksview.h"
#include "bridgehelpers.h"
#include "elidedlabel.h"

TasksView::TasksView(QWidget *parent) : QWidget(parent) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(0, 8, 0, 0);
    root->setSpacing(12);

    // Header bar
    auto *header = new QHBoxLayout;
    auto *heading = new QLabel("任务列表");
    heading->setObjectName("taskHeading");
    probeHint->setObjectName("muted");
    auto *probeBtn = new QPushButton("主动探测");
    auto *refreshBtn = new QPushButton("刷新");
    header->addWidget(heading);
    header->addSpacing(12);
    header->addWidget(probeHint, 1);
    header->addWidget(probeBtn);
    header->addWidget(refreshBtn);
    root->addLayout(header);

    // KPI strip
    auto *kpis = new QHBoxLayout;
    kpis->setSpacing(10);
    kpis->addWidget(BridgeUi::makeKpiCard("执行中", &runningCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("排队中", &queuedCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("已完成", &doneCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("失败 / 中止", &failCount), 1);
    root->addLayout(kpis);

    // Filter toolbar
    auto *filters = new QHBoxLayout;
    filters->setSpacing(8);
    searchEdit->setPlaceholderText("按任务标题、ID、发派模型或执行模型筛选…");
    searchEdit->setClearButtonEnabled(true);
    statusFilter->addItem("全部状态", "all");
    statusFilter->addItem("仅活跃（执行中 / 排队中）", "active");
    statusFilter->addItem("已完成", "completed");
    statusFilter->addItem("失败 / 已中止", "stopped");
    filters->addWidget(searchEdit, 1);
    filters->addWidget(statusFilter);
    root->addLayout(filters);

    // Table
    table->setColumnCount(5);
    table->setHorizontalHeaderLabels({"任务", "指挥路由（谁指挥谁）", "状态与探针活跃度", "耗时 / 更新", "操作"});
    table->setSelectionBehavior(QAbstractItemView::SelectRows);
    table->setSelectionMode(QAbstractItemView::SingleSelection);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setAlternatingRowColors(true);
    table->verticalHeader()->setVisible(false);
    table->verticalHeader()->setDefaultSectionSize(58);
    table->horizontalHeader()->setStretchLastSection(false);
    table->horizontalHeader()->setSectionResizeMode(0, QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(1, QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(2, QHeaderView::ResizeToContents);
    table->horizontalHeader()->setSectionResizeMode(3, QHeaderView::ResizeToContents);
    table->horizontalHeader()->setSectionResizeMode(4, QHeaderView::ResizeToContents);
    root->addWidget(table, 1);

    emptyLabel->setObjectName("emptyState");
    emptyLabel->setAlignment(Qt::AlignCenter);
    emptyLabel->setWordWrap(true);
    root->addWidget(emptyLabel);

    connect(probeBtn, &QPushButton::clicked, this, [this] { if (probeRefreshRequested) probeRefreshRequested(); });
    connect(refreshBtn, &QPushButton::clicked, this, [this] { if (refreshRequested) refreshRequested(); });
    connect(searchEdit, &QLineEdit::textChanged, this, [this] { lastSignature.clear(); renderTable(); });
    connect(statusFilter, &QComboBox::currentIndexChanged, this, [this] { lastSignature.clear(); renderTable(); });
    connect(table, &QTableWidget::cellDoubleClicked, this, [this](int row, int) {
        if (auto *item = table->item(row, 0)) {
            const QString id = item->data(Qt::UserRole).toString();
            if (!id.isEmpty() && openProgressRequested) openProgressRequested(id);
        }
    });
}

void TasksView::setState(const QJsonArray &tasks, const QJsonObject &probe) {
    allTasks = tasks;
    probeExecutors = probe.value("executors").toObject();

    int running = 0, queued = 0, done = 0, stopped = 0;
    for (const auto &val : tasks) {
        const QString st = val.toObject().value("status").toString();
        if (st == "running") ++running;
        else if (st == "queued") ++queued;
        else if (st == "completed") ++done;
        else ++stopped;
    }
    runningCount->setText(QString::number(running));
    queuedCount->setText(QString::number(queued));
    doneCount->setText(QString::number(done));
    failCount->setText(QString::number(stopped));

    const auto summary = probe.value("summary").toObject();
    const int attention = summary.value("attention_tasks").toInt();
    const double checkedAt = probe.value("checked_at").toDouble();
    probeHint->setText(QString("探针采样 %1 · 活跃任务 %2%3")
        .arg(BridgeUi::formatTime(checkedAt))
        .arg(summary.value("active_tasks").toInt())
        .arg(attention > 0 ? QString(" · 需关注 %1").arg(attention) : QString()));

    const QByteArray sig = QJsonDocument(tasks).toJson(QJsonDocument::Compact)
        + "|" + QJsonDocument(probeExecutors).toJson(QJsonDocument::Compact);
    if (sig != lastSignature) {
        lastSignature = sig;
        renderTable();
    }
}

void TasksView::renderTable() {
    const QString query = searchEdit->text().trimmed().toLower();
    const QString mode = statusFilter->currentData().toString();

    QList<QJsonObject> filtered;
    for (const auto &val : allTasks) {
        const auto task = val.toObject();
        const QString st = task.value("status").toString();
        if (mode == "active" && st != "running" && st != "queued") continue;
        if (mode == "completed" && st != "completed") continue;
        if (mode == "stopped" && st != "failed" && st != "cancelled") continue;
        if (!query.isEmpty()) {
            const QString hay = (task.value("title").toString() + " " + task.value("task_id").toString() + " "
                + task.value("caller_host").toString() + " " + task.value("caller_model").toString() + " "
                + task.value("executor_host").toString() + " " + task.value("executor_model").toString()).toLower();
            if (!hay.contains(query)) continue;
        }
        filtered.append(task);
    }

    const bool hasRows = !filtered.isEmpty();
    table->setVisible(hasRows);
    emptyLabel->setVisible(!hasRows);
    table->setRowCount(filtered.size());

    for (int row = 0; row < filtered.size(); ++row) {
        const auto &task = filtered.at(row);
        const QString taskId = task.value("task_id").toString();
        const QString status = task.value("status").toString();
        const bool isActive = (status == "running" || status == "queued");
        const auto probeInfo = probeExecutors.value(taskId).toObject();

        // Col 0: Title + progress preview
        const QString title = task.value("title").toString();
        const QString progress = probeInfo.value("detail").toString(task.value("progress_text").toString());
        auto *titleItem = new QTableWidgetItem(title + (progress.isEmpty() ? QString() : QString("\n%1").arg(progress.left(72))));
        titleItem->setData(Qt::UserRole, taskId);
        titleItem->setToolTip(QString("ID: %1\n目录: %2\n进展: %3")
            .arg(taskId, task.value("cwd").toString(), progress));
        table->setItem(row, 0, titleItem);

        // Col 1: Two-line Model-to-model route cell (never clips model names)
        auto *routeCell = new QWidget;
        auto *routeOuter = new QHBoxLayout(routeCell);
        routeOuter->setContentsMargins(6, 4, 6, 4);
        routeOuter->setSpacing(8);
        const QString callerHost = task.value("caller_host").toString();
        const QString callerModel = task.value("caller_model").toString();
        const QString execHost = task.value("executor_host").toString();
        const QString execModel = BridgeUi::formatModelDisplay(
            task.value("executor_model").toString(),
            task.value("executor_provider").toString(),
            task.value("reasoning_effort").toString());
        const QString execMode = task.value("executor_mode").toString().toUpper();
        const QString callerFull = BridgeUi::hostLabel(callerHost) + (callerModel.isEmpty() ? QString() : (" · " + callerModel));
        const QString execFull = BridgeUi::hostLabel(execHost) + " · " + execModel;

        auto *lines = new QVBoxLayout;
        lines->setContentsMargins(0, 0, 0, 0);
        lines->setSpacing(2);

        auto *topLine = new QHBoxLayout;
        topLine->setContentsMargins(0, 0, 0, 0);
        topLine->setSpacing(5);
        auto *cIcon = new QLabel;
        cIcon->setPixmap(BridgeUi::brandPixmap(callerHost, 14));
        auto *cText = new ElidedLabel;
        cText->setText(callerFull);
        cText->setToolTip("发派端：" + callerFull);
        topLine->addWidget(cIcon);
        topLine->addWidget(cText, 1);

        auto *botLine = new QHBoxLayout;
        botLine->setContentsMargins(0, 0, 0, 0);
        botLine->setSpacing(5);
        auto *arrow = new QLabel("↳");
        arrow->setStyleSheet(QString("color:%1; font-weight:700;").arg(Theme::primary));
        auto *eIcon = new QLabel;
        eIcon->setPixmap(BridgeUi::brandPixmap(execHost, 14));
        auto *eText = new ElidedLabel;
        eText->setText(execFull);
        eText->setToolTip("执行端：" + execFull);
        botLine->addWidget(arrow);
        botLine->addWidget(eIcon);
        botLine->addWidget(eText, 1);

        lines->addLayout(topLine);
        lines->addLayout(botLine);
        auto *modeBadge = BridgeUi::makeBadge(execMode, execMode == "CLI" ? "info" : "warning");
        routeOuter->addLayout(lines, 1);
        routeOuter->addWidget(modeBadge, 0, Qt::AlignVCenter);
        table->setCellWidget(row, 1, routeCell);

        // Col 2: Status + Probe health
        auto *statusCell = new QWidget;
        auto *statusLayout = new QHBoxLayout(statusCell);
        statusLayout->setContentsMargins(6, 4, 6, 4);
        statusLayout->setSpacing(6);
        statusLayout->addWidget(BridgeUi::makeBadge(BridgeUi::statusText(status), BridgeUi::statusTone(status)));
        if (isActive && !probeInfo.isEmpty()) {
            const QString h = probeInfo.value("health").toString();
            statusLayout->addWidget(BridgeUi::makeBadge("● " + BridgeUi::healthText(h), BridgeUi::healthTone(h)));
        }
        statusLayout->addStretch();
        table->setCellWidget(row, 2, statusCell);

        // Col 3: Duration & updated
        const QString dur = BridgeUi::formatDuration(
            task.value("started_at").toDouble(),
            task.value("finished_at").toDouble(),
            isActive);
        const QString stamp = BridgeUi::formatTime(task.value("updated_at").toDouble());
        auto *timeItem = new QTableWidgetItem(QString("%1\n%2").arg(dur, stamp));
        timeItem->setTextAlignment(Qt::AlignVCenter | Qt::AlignLeft);
        table->setItem(row, 3, timeItem);

        // Col 4: Direct Actions (including one-click Cancel!)
        auto *actCell = new QWidget;
        auto *actLayout = new QHBoxLayout(actCell);
        actLayout->setContentsMargins(10, 4, 10, 4);
        actLayout->setSpacing(8);
        actLayout->setAlignment(Qt::AlignCenter);

        auto *viewBtn = new QPushButton("进度");
        viewBtn->setObjectName("compactBtn");
        connect(viewBtn, &QPushButton::clicked, this, [this, taskId] {
            if (openProgressRequested) openProgressRequested(taskId);
        });
        actLayout->addWidget(viewBtn);

        if (isActive) {
            auto *stopBtn = new QPushButton("中止");
            stopBtn->setObjectName("compactDanger");
            connect(stopBtn, &QPushButton::clicked, this, [this, taskId] {
                if (cancelRequested) cancelRequested(taskId);
            });
            actLayout->addWidget(stopBtn);
        } else {
            auto *rerunBtn = new QPushButton("重跑");
            rerunBtn->setObjectName("compactBtn");
            connect(rerunBtn, &QPushButton::clicked, this, [this, taskId] {
                if (rerunRequested) rerunRequested(taskId);
            });
            auto *delBtn = new QPushButton("删除");
            delBtn->setObjectName("compactBtn");
            connect(delBtn, &QPushButton::clicked, this, [this, taskId] {
                if (deleteRequested) deleteRequested(taskId);
            });
            actLayout->addWidget(rerunBtn);
            actLayout->addWidget(delBtn);
        }
        for (auto *button : actCell->findChildren<QPushButton *>()) {
            button->ensurePolished();
            button->setMinimumWidth(qMax(64, button->sizeHint().width() + 8));
        }
        actCell->setMinimumWidth(actLayout->minimumSize().width() + 2);
        table->setCellWidget(row, 4, actCell);
    }
}
