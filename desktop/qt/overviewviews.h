#pragma once
#include <QtWidgets>
#include <functional>

class RequirementsView : public QWidget {
    QLabel *summaryLabel = new QLabel("0 项需求");
    QLineEdit *searchInput = new QLineEdit;
    QComboBox *statusFilter = new QComboBox;
    QTreeWidget *tree = new QTreeWidget;
    QLabel *emptyState = new QLabel("暂无需求记录\n\n在主控聊天（Antigravity / Cursor / Codex）中调用 conductor_plan_apply 或 conductor_requirement_upsert 后，需求将自动同步到这里。");
    QJsonArray items;

    static QString reqStatusText(const QString &status) {
        static const QMap<QString, QString> names{
            {"draft", "草稿"}, {"planned", "已规划"}, {"in_progress", "进行中"},
            {"done", "已完成"}, {"closed", "已关闭"}, {"cancelled", "已取消"},
        };
        return names.value(status, status);
    }

    void render() {
        const QString query = searchInput->text().trimmed();
        const QString filterStatus = statusFilter->currentData().toString();
        tree->clear();
        int shown = 0, closable = 0;
        for (const auto &val : items) {
            const auto obj = val.toObject();
            if (obj.value("closable").toBool()) ++closable;
            const QString id = obj.value("requirement_id").toString();
            const QString title = obj.value("title").toString();
            const QString status = obj.value("status").toString();
            if (!filterStatus.isEmpty() && status != filterStatus) continue;
            if (!query.isEmpty() && !title.contains(query, Qt::CaseInsensitive) && !id.contains(query, Qt::CaseInsensitive)) continue;
            const auto linked = obj.value("task_ids").toArray();
            auto *row = new QTreeWidgetItem(tree, {
                title,
                obj.value("priority").toString().toUpper(),
                reqStatusText(status) + (obj.value("closable").toBool() ? " · 可关闭" : ""),
                QString::number(linked.size()) + " 项",
                id,
            });
            row->setToolTip(0, obj.value("description").toString());
            ++shown;
        }
        summaryLabel->setText(QString("共 %1 项需求 · 显示 %2 项 · %3 项可关闭").arg(items.size()).arg(shown).arg(closable));
        emptyState->setVisible(items.isEmpty());
        tree->setVisible(!items.isEmpty());
    }

public:
    explicit RequirementsView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0, 10, 0, 0);
        layout->setSpacing(10);

        auto *header = new QHBoxLayout;
        auto *heading = new QLabel("需求追踪");
        heading->setObjectName("taskHeading");
        header->addWidget(heading);
        header->addStretch();
        summaryLabel->setObjectName("muted");
        header->addWidget(summaryLabel);
        layout->addLayout(header);

        auto *toolbar = new QHBoxLayout;
        toolbar->setSpacing(8);
        searchInput->setPlaceholderText("搜索需求标题或 ID…");
        searchInput->setClearButtonEnabled(true);
        statusFilter->addItem("全部状态", "");
        statusFilter->addItem("草稿", "draft");
        statusFilter->addItem("已规划", "planned");
        statusFilter->addItem("进行中", "in_progress");
        statusFilter->addItem("已完成", "done");
        statusFilter->addItem("已关闭", "closed");
        toolbar->addWidget(searchInput, 1);
        toolbar->addWidget(statusFilter);
        layout->addLayout(toolbar);

        tree->setHeaderLabels({"需求标题", "优先级", "状态", "关联任务", "需求 ID"});
        tree->setRootIsDecorated(false);
        tree->setAlternatingRowColors(true);
        tree->setUniformRowHeights(true);
        tree->setWordWrap(false);
        tree->header()->setStretchLastSection(true);
        tree->setColumnWidth(0, 340);
        tree->setColumnWidth(1, 80);
        tree->setColumnWidth(2, 130);
        tree->setColumnWidth(3, 90);
        layout->addWidget(tree, 1);

        emptyState->setObjectName("emptyState");
        emptyState->setAlignment(Qt::AlignCenter);
        emptyState->setWordWrap(true);
        layout->addWidget(emptyState, 1);

        connect(searchInput, &QLineEdit::textChanged, this, [this]() { render(); });
        connect(statusFilter, &QComboBox::currentIndexChanged, this, [this]() { render(); });
        render();
    }

    void setRequirements(const QJsonArray &value) {
        if (value == items) return;
        items = value;
        render();
    }

    void focusSearch() { searchInput->setFocus(); searchInput->selectAll(); }
};

class DependenciesView : public QWidget {
    QLabel *summaryLabel = new QLabel("0 条依赖关系");
    QLineEdit *searchInput = new QLineEdit;
    QComboBox *typeFilter = new QComboBox;
    QTreeWidget *tree = new QTreeWidget;
    QLabel *emptyState = new QLabel("暂无任务依赖关系\n\n当计划中定义 blocks（硬依赖）或 soft（软依赖）边时，可在此查看并双击直接跳转到对应任务。");
    QJsonArray edgeItems;
    QMap<QString, QString> taskTitles;

    void render() {
        const QString query = searchInput->text().trimmed();
        const QString filterType = typeFilter->currentData().toString();
        tree->clear();
        int shown = 0, hard = 0;
        for (const auto &val : edgeItems) {
            const auto obj = val.toObject();
            const QString fromId = obj.value("from_task").toString();
            const QString toId = obj.value("to_task").toString();
            const QString edgeType = obj.value("edge_type").toString();
            if (edgeType == "blocks") ++hard;
            if (!filterType.isEmpty() && edgeType != filterType) continue;
            const QString fromLabel = taskTitles.contains(fromId) ? taskTitles.value(fromId) + " (" + fromId + ")" : fromId;
            const QString toLabel = taskTitles.contains(toId) ? taskTitles.value(toId) + " (" + toId + ")" : toId;
            if (!query.isEmpty() && !fromLabel.contains(query, Qt::CaseInsensitive) && !toLabel.contains(query, Qt::CaseInsensitive)) continue;
            auto *row = new QTreeWidgetItem(tree, {
                fromLabel,
                edgeType == "blocks" ? "硬阻塞 (blocks)" : "软参考 (soft)",
                toLabel,
            });
            row->setData(0, Qt::UserRole, toId);
            row->setData(0, Qt::UserRole + 1, fromId);
            row->setToolTip(0, "双击在工作台中查看下游任务：" + toId);
            ++shown;
        }
        summaryLabel->setText(QString("共 %1 条依赖 · %2 条硬阻塞 · 显示 %3 条").arg(edgeItems.size()).arg(hard).arg(shown));
        emptyState->setVisible(edgeItems.isEmpty());
        tree->setVisible(!edgeItems.isEmpty());
    }

public:
    std::function<void(QString)> openTaskRequested;

    explicit DependenciesView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0, 10, 0, 0);
        layout->setSpacing(10);

        auto *header = new QHBoxLayout;
        auto *heading = new QLabel("任务依赖关系");
        heading->setObjectName("taskHeading");
        header->addWidget(heading);
        header->addStretch();
        summaryLabel->setObjectName("muted");
        header->addWidget(summaryLabel);
        layout->addLayout(header);

        auto *toolbar = new QHBoxLayout;
        toolbar->setSpacing(8);
        searchInput->setPlaceholderText("搜索上游或下游任务标题 / ID…");
        searchInput->setClearButtonEnabled(true);
        typeFilter->addItem("全部类型", "");
        typeFilter->addItem("硬阻塞 (blocks)", "blocks");
        typeFilter->addItem("软参考 (soft)", "soft");
        toolbar->addWidget(searchInput, 1);
        toolbar->addWidget(typeFilter);
        layout->addLayout(toolbar);

        tree->setHeaderLabels({"上游前置任务", "依赖类型", "下游目标任务"});
        tree->setRootIsDecorated(false);
        tree->setAlternatingRowColors(true);
        tree->setUniformRowHeights(true);
        tree->setWordWrap(false);
        tree->header()->setStretchLastSection(true);
        tree->setColumnWidth(0, 340);
        tree->setColumnWidth(1, 140);
        layout->addWidget(tree, 1);

        emptyState->setObjectName("emptyState");
        emptyState->setAlignment(Qt::AlignCenter);
        emptyState->setWordWrap(true);
        layout->addWidget(emptyState, 1);

        connect(searchInput, &QLineEdit::textChanged, this, [this]() { render(); });
        connect(typeFilter, &QComboBox::currentIndexChanged, this, [this]() { render(); });
        connect(tree, &QTreeWidget::itemDoubleClicked, this, [this](QTreeWidgetItem *item) {
            if (item && openTaskRequested) {
                openTaskRequested(item->data(0, Qt::UserRole).toString());
            }
        });
        render();
    }

    void setGraph(const QJsonArray &tasks, const QJsonArray &edges) {
        QMap<QString, QString> nextTitles;
        for (const auto &t : tasks) {
            const auto obj = t.toObject();
            nextTitles.insert(obj.value("task_id").toString(), obj.value("title").toString());
        }
        if (edges == edgeItems && nextTitles == taskTitles) return;
        taskTitles = std::move(nextTitles);
        edgeItems = edges;
        render();
    }

    void focusSearch() { searchInput->setFocus(); searchInput->selectAll(); }
};
