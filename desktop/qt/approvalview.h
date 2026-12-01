#pragma once
#include <QtWidgets>
#include <functional>

class ApprovalView : public QWidget {
    QTreeWidget *list = new QTreeWidget;
    QSplitter *split = new QSplitter(Qt::Vertical);
    QFrame *summaryCard = new QFrame;
    QLabel *statusBadge = new QLabel;
    QLabel *toolHeading = new QLabel("未选中审批请求");
    QLabel *metaLabel = new QLabel;
    QLabel *reasonLabel = new QLabel;
    QPlainTextEdit *detail = new QPlainTextEdit;
    QLabel *emptyState = new QLabel("暂无待审批请求\n\n新的原生权限请求到达后会显示在这里。\n若 DSH 正在等待但这里没有请求，请到「连接与设置」检查插件状态。");
    QWidget *actionBar = new QWidget;
    QPushButton *allowBtn = new QPushButton("仅允许这一次");
    QPushButton *rejectBtn = new QPushButton("拒绝请求");
    QJsonArray items;
    QString selectedId, displayedId, taskScope;
    QJsonArray allItems;
    QLabel *scopeLabel = new QLabel;
    QPushButton *back = new QPushButton("返回任务"), *clearScope = new QPushButton("全部请求");
    bool decisionBusy = false, serviceBusy = false;

    static QString pretty(const QJsonValue &value) {
        return QString::fromUtf8(value.isArray()
            ? QJsonDocument(value.toArray()).toJson(QJsonDocument::Indented)
            : QJsonDocument(value.toObject()).toJson(QJsonDocument::Indented));
    }

    static QString approvalStatusText(const QString &s) {
        static const QMap<QString, QString> names{
            {"pending", "待决定"}, {"decided", "已决定 · 等待原生回执"},
            {"resolved", "原生已回执"}, {"expired", "已过期"}, {"rejected", "已拒绝"},
        };
        return names.value(s, s);
    }

public:
    std::function<void(QString)> decisionRequested, taskRequested;

    explicit ApprovalView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0, 10, 0, 0);
        layout->setSpacing(10);

        auto *header = new QHBoxLayout;
        auto *heading = new QLabel("审批收件箱");
        heading->setObjectName("taskHeading");
        header->addWidget(heading);
        header->addStretch();
        auto *notice = new QLabel("桌面与主控聊天共享同一次决定 · 允许仅适用于本次动作");
        notice->setObjectName("muted");
        header->addWidget(notice);
        layout->addLayout(header);

        auto *scopeBar = new QHBoxLayout;
        scopeBar->addWidget(scopeLabel, 1);
        scopeBar->addWidget(clearScope);
        scopeBar->addWidget(back);
        layout->addLayout(scopeBar);
        connect(back, &QPushButton::clicked, this, [this]() { if (taskRequested) taskRequested(taskScope); });
        connect(clearScope, &QPushButton::clicked, this, [this]() { focusTask({}); });
        emptyState->setObjectName("emptyState");
        emptyState->setAlignment(Qt::AlignCenter);
        emptyState->setWordWrap(true);
        layout->addWidget(emptyState, 1);

        list->setHeaderLabels({"状态", "工具", "任务", "父聊天"});
        list->setRootIsDecorated(false);
        list->setAlternatingRowColors(true);
        list->setSelectionMode(QAbstractItemView::SingleSelection);
        list->setUniformRowHeights(true);
        list->setWordWrap(false);
        list->header()->setStretchLastSection(true);
        list->setColumnWidth(0, 180);
        list->setColumnWidth(1, 110);
        list->setColumnWidth(2, 180);

        auto *detailPane = new QWidget;
        auto *detailLayout = new QVBoxLayout(detailPane);
        detailLayout->setContentsMargins(0, 4, 0, 0);
        detailLayout->setSpacing(8);

        summaryCard->setObjectName("surfaceCard");
        auto *cardLayout = new QVBoxLayout(summaryCard);
        cardLayout->setContentsMargins(14, 12, 14, 12);
        cardLayout->setSpacing(6);
        auto *topRow = new QHBoxLayout;
        toolHeading->setStyleSheet("font-size:15px; font-weight:600;");
        statusBadge->setObjectName("statusBadge");
        topRow->addWidget(toolHeading, 1);
        topRow->addWidget(statusBadge);
        cardLayout->addLayout(topRow);
        metaLabel->setObjectName("muted");
        metaLabel->setWordWrap(true);
        metaLabel->setTextInteractionFlags(Qt::TextSelectableByMouse);
        reasonLabel->setWordWrap(true);
        cardLayout->addWidget(metaLabel);
        cardLayout->addWidget(reasonLabel);
        detailLayout->addWidget(summaryCard);

        detail->setReadOnly(true);
        detail->setLineWrapMode(QPlainTextEdit::WidgetWidth);
        detail->setFont(QFont("Cascadia Mono", 10));
        detailLayout->addWidget(detail, 1);

        split->addWidget(list);
        split->addWidget(detailPane);
        split->setSizes({200, 340});
        layout->addWidget(split, 1);

        auto *actions = new QHBoxLayout(actionBar);
        actions->setContentsMargins(0, 4, 0, 0);
        actions->setSpacing(10);
        actions->addStretch();
        rejectBtn->setMinimumHeight(40);
        allowBtn->setMinimumHeight(40);
        allowBtn->setObjectName("primary");
        actions->addWidget(rejectBtn);
        actions->addWidget(allowBtn);
        layout->addWidget(actionBar);

        connect(list, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) {
            selectedId = item ? item->data(0, Qt::UserRole).toString() : QString();
            renderDetail(decisionBusy, serviceBusy);
        });
        focusTask({});
        connect(allowBtn, &QPushButton::clicked, this, [this]() { if (decisionRequested) decisionRequested("allowed-once"); });
        connect(rejectBtn, &QPushButton::clicked, this, [this]() { if (decisionRequested) decisionRequested("rejected"); });
    }

    QTreeWidget *tableWidget() const { return list; }
    QPushButton *allowButton() const { return allowBtn; }
    QPushButton *rejectButton() const { return rejectBtn; }

    QJsonObject selectedRequest() const {
        for (const auto &a : items) {
            if (a.toObject().value("approval_id").toString() == selectedId) return a.toObject();
        }
        return {};
    }

    bool scoped() const { return !taskScope.isEmpty(); }

    void focusTask(const QString &task) {
        taskScope = task;
        selectedId.clear();
        updateItems(allItems, decisionBusy, serviceBusy);
        if (!task.isEmpty() && list->topLevelItemCount() == 1)
            list->setCurrentItem(list->topLevelItem(0));
    }

    void updateItems(const QJsonArray &next, bool deciding, bool restarting) {
        allItems = next;
        items = {};
        for (const auto &entry : allItems) {
            const auto item = entry.toObject();
            if (taskScope.isEmpty() || (item.value("task_id").toString() == taskScope && item.value("status") == "pending"))
                items.append(entry);
        }
        if (selectedRequest().isEmpty()) selectedId.clear();
        scopeLabel->setText("任务 " + taskScope + " · 待审批");
        scopeLabel->setVisible(!taskScope.isEmpty());
        back->setVisible(!taskScope.isEmpty());
        clearScope->setVisible(!taskScope.isEmpty());
        emptyState->setText(taskScope.isEmpty() ? "暂无审批请求。若执行端正在等待，请到「Agent 接入」检查连接。" : "此任务当前没有待审批请求。");
        {
            QSignalBlocker blocker(list);
            list->clear();
            for (const auto &a : items) {
                const auto item = a.toObject();
                const auto parent = item.value("parent").toObject();
                auto *row = new QTreeWidgetItem(list, {
                    approvalStatusText(item.value("status").toString()),
                    item.value("tool_name").toString(),
                    item.value("task_id").toString(),
                    parent.value("host").toString() + " / " + parent.value("session_id").toString(),
                });
                row->setData(0, Qt::UserRole, item.value("approval_id").toString());
                if (item.value("approval_id").toString() == selectedId) list->setCurrentItem(row);
            }
        }
        renderDetail(deciding, restarting);
    }

    void renderDetail(bool deciding, bool restarting) {
        decisionBusy = deciding;
        serviceBusy = restarting;
        const bool hasItems = !items.isEmpty();
        emptyState->setVisible(!hasItems);
        split->setVisible(hasItems);
        actionBar->setVisible(hasItems);

        const auto item = selectedRequest();
        const bool pending = item.value("status") == "pending" && !deciding && !restarting;
        allowBtn->setEnabled(pending);
        rejectBtn->setEnabled(pending);

        if (item.isEmpty()) {
            summaryCard->hide();
            detail->setPlainText("请选择一条审批请求查看完整动作与执行目录。");
            return;
        }
        summaryCard->show();
        const auto action = item.value("action").toObject();
        const auto parent = item.value("parent").toObject();
        const auto expires = QDateTime::fromSecsSinceEpoch(static_cast<qint64>(item.value("expires_at").toDouble()));
        const QString st = item.value("status").toString();

        toolHeading->setText(item.value("tool_name").toString() + "  ·  任务 " + item.value("task_id").toString());
        statusBadge->setText(approvalStatusText(st));
        statusBadge->setProperty("tone", st == "pending" ? "warning" : st == "resolved" ? "success" : "muted");
        statusBadge->style()->unpolish(statusBadge);
        statusBadge->style()->polish(statusBadge);
        metaLabel->setText("目录：" + action.value("cwd").toString()
            + "  ·  接收方：" + parent.value("host").toString() + "/" + parent.value("session_id").toString()
            + "  ·  有效至：" + expires.toLocalTime().toString("MM-dd HH:mm:ss"));
        reasonLabel->setText("原因：" + item.value("reason").toString());

        const QString text = "完整动作\n" + pretty(action)
            + "\n执行尝试：" + item.value("attempt_id").toString()
            + "\n原生会话：" + item.value("native_session_id").toString()
            + "\n原生审批：" + item.value("native_approval_id").toString()
            + "\n动作指纹：" + item.value("fingerprint").toString()
            + "\n\n用户决定\n" + (item.value("decision").isNull() ? QString("尚未决定\n") : pretty(item.value("decision")))
            + "\n原生回执\n" + (item.value("native_ack").isNull() ? QString("尚未收到\n") : pretty(item.value("native_ack")));
        if (text != detail->toPlainText()) {
            const int scroll = detail->verticalScrollBar()->value();
            detail->setPlainText(text);
            if (displayedId == selectedId) detail->verticalScrollBar()->setValue(scroll);
            displayedId = selectedId;
        }
    }
};
