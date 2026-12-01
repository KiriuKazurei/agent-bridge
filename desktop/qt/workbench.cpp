#include "workbench.h"
#include "theme.h"
#include <cmath>

namespace {
QString str(const QJsonObject &o, const char *key) { return o.value(QLatin1String(key)).toString(); }
QString json(const QJsonValue &v) {
    return QString::fromUtf8(v.isArray() ? QJsonDocument(v.toArray()).toJson(QJsonDocument::Indented)
                                        : QJsonDocument(v.toObject()).toJson(QJsonDocument::Indented));
}
const QStringList templateExecutors{"codex:cli", "cursor:cli", "antigravity:cli", "dsh:desktop",
                                    "codex:mailbox", "cursor:desktop", "antigravity:mailbox"};
QString statusName(const QString &s) {
    static const QMap<QString, QString> names{{"pending", "等待依赖"}, {"ready", "就绪"}, {"dispatched", "已派发"},
        {"running", "执行中"}, {"blocked", "需要关注"}, {"completed", "待验收"}, {"in_review", "审查中"},
        {"accepted", "已验收"}, {"rework", "待整改"}, {"failed", "失败"}, {"cancelling", "取消中"},
        {"cancelled", "已取消"}, {"idle", "空闲"}};
    return names.value(s, s);
}
QString tone(const QString &status) {
    if (status == "accepted") return "success";
    if (status == "failed") return "danger";
    if (QStringList{"blocked", "completed", "rework", "cancelling"}.contains(status)) return "warning";
    if (QStringList{"running", "dispatched", "ready", "in_review"}.contains(status)) return "info";
    return "muted";
}
QColor color(const QString &status) {
    static const QMap<QString, QColor> palette{{"success", QColor(Theme::success)}, {"warning", QColor(Theme::warning)},
        {"danger", QColor(Theme::danger)}, {"info", QColor(Theme::primary)}, {"muted", QColor(Theme::secondary)}};
    return palette.value(tone(status));
}
QLabel *label(const QString &text, const QString &name = {}) {
    auto *v = new QLabel(text); v->setTextFormat(Qt::PlainText); v->setObjectName(name); return v;
}
QString shortSession(QString value) {
    if (value.isEmpty()) return "会话未记录";
    if (value.startsWith("session-")) value = value.mid(8);
    return value.size() > 17 ? value.left(8) + "…" + value.right(5) : value;
}
// The navigation tree groups tasks by the bound Harness session, not by attempt.
// Raw attempts and native child-session metadata remain in state/task detail.
QJsonArray sessionAgents(const QJsonArray &source, QJsonArray &tasks) {
    QMap<QString, QJsonObject> nodes, sessions;
    QMap<QString, QString> attemptSessions;
    QJsonArray result;
    for (const auto &value : source) {
        const auto node = value.toObject(); nodes.insert(str(node, "id"), node);
        if (str(node, "kind") == "controller") result.append(node);
    }
    for (const auto &value : source) {
        const auto attempt = value.toObject(); if (str(attempt, "kind") != "worker") continue;
        const auto parent = nodes.value(str(attempt, "parent_id"));
        const bool bound = str(parent, "kind") == "native_parent";
        const auto session = str(bound ? parent : attempt, "session_id");
        if (session.isEmpty()) continue; // Missing metadata must not invent an Agent.
        const auto controller = bound ? str(parent, "parent_id") : str(attempt, "parent_id");
        const auto id = bound ? str(parent, "id") : "session:" + controller + ":" + str(attempt, "host") + ":" + session;
        attemptSessions.insert(str(attempt, "id"), id);
        auto group = sessions.value(id, QJsonObject{{"id", id}, {"kind", "worker"}, {"parent_id", controller},
            {"host", str(attempt, "host")}, {"session_id", session}, {"label", str(attempt, "host").toUpper() + " · 执行会话"},
            {"latest", false}, {"task_ids", QJsonArray{}}, {"current_task_ids", QJsonArray{}}});
        auto ids = group.value("task_ids").toArray();
        auto currentIds = group.value("current_task_ids").toArray();
        for (const auto &task : attempt.value("task_ids").toArray()) {
            if (!ids.contains(task)) ids.append(task);
            if (attempt.value("latest").toBool() && !currentIds.contains(task)) currentIds.append(task);
        }
        group.insert("task_ids", ids); group.insert("current_task_ids", currentIds);
        group.insert("latest", group.value("latest").toBool() || attempt.value("latest").toBool());
        sessions.insert(id, group);
    }
    for (const auto &node : sessions) result.append(node);
    for (int i = 0; i < tasks.size(); ++i) {
        auto task = tasks[i].toObject(); task.insert("worker_id", attemptSessions.value(str(task, "worker_id"))); tasks[i] = task;
    }
    return result;
}
QFrame *pane(const QString &title, QWidget *body, QWidget *parent = nullptr) {
    auto *frame = new QFrame(parent); frame->setObjectName("workPane");
    auto *layout = new QVBoxLayout(frame); layout->setContentsMargins(12, 10, 12, 12); layout->setSpacing(8);
    layout->addWidget(label(title, "paneTitle")); layout->addWidget(body, 1); return frame;
}
QString link(const QString &id, const QMap<QString, QJsonObject> &tasks) {
    const auto title = str(tasks.value(id), "title");
    return "<a href='task:" + QString::fromLatin1(QUrl::toPercentEncoding(id)) + "'>" + (title.isEmpty() ? id : title).toHtmlEscaped() + "</a>";
}
}

namespace {
class AgentDelegate : public QStyledItemDelegate {
public:
    using QStyledItemDelegate::QStyledItemDelegate;
    void paint(QPainter *painter, const QStyleOptionViewItem &option, const QModelIndex &index) const override {
        QStyleOptionViewItem opt(option); initStyleOption(&opt, index);
        // initStyleOption normalizes newlines into Unicode line separators.
        // Read the model text so each line keeps its own measured rectangle.
        const QStringList lines = index.data(Qt::DisplayRole).toString().split('\n'); opt.text.clear();
        const auto *widget = opt.widget;
        painter->save();
        (widget ? widget->style() : QApplication::style())->drawControl(QStyle::CE_ItemViewItem, &opt, painter, widget);
        painter->restore();
        painter->save();
        const QRect area = option.rect.adjusted(6, 5, -8, -5);
        auto font = opt.font; font.setPixelSize(14); font.setBold(index.data(Qt::UserRole + 2).toBool()); painter->setFont(font);
        painter->setPen(Theme::text);
        painter->drawText(QRect(area.left(), area.top(), area.width(), 23), Qt::AlignVCenter,
            QFontMetrics(font).elidedText(lines.value(0), Qt::ElideRight, area.width()));
        font.setBold(false); font.setPixelSize(12); painter->setFont(font); painter->setPen(Theme::secondary);
        painter->drawText(QRect(area.left(), area.top() + 23, area.width(), 19), Qt::AlignVCenter,
            QFontMetrics(font).elidedText(lines.value(1), Qt::ElideRight, area.width()));
        painter->restore();
    }
};
}
AgentTree::AgentTree(QWidget *parent) : QTreeWidget(parent) {
    setObjectName("agentTree"); setItemDelegate(new AgentDelegate(this));
    setItemsExpandable(false); setExpandsOnDoubleClick(false); setIndentation(18);
    // Native/accessibility changes must update the same state as mouse and keyboard folds.
    connect(this, &QTreeWidget::itemExpanded, this, [this](QTreeWidgetItem *item) {
        if (foldChanged && canFold(indexFromItem(item))) foldChanged(item->data(0, Qt::UserRole).toString(), false);
    });
    connect(this, &QTreeWidget::itemCollapsed, this, [this](QTreeWidgetItem *item) {
        if (foldChanged && canFold(indexFromItem(item))) foldChanged(item->data(0, Qt::UserRole).toString(), true);
    });
}
bool AgentTree::canFold(const QModelIndex &index) {
    const auto kind = index.data(Qt::UserRole + 3).toString();
    return (kind == "controller" || kind == "worker") && index.model()->rowCount(index) > 0;
}
void AgentTree::setFolded(QTreeWidgetItem *item, bool folded) {
    if (!item || !canFold(indexFromItem(item))) return;
    item->setExpanded(!folded);
}
void AgentTree::mouseDoubleClickEvent(QMouseEvent *event) {
    const auto index = indexAt(event->position().toPoint());
    if (event->button() == Qt::LeftButton && index.isValid() && canFold(index)) {
        setFolded(itemFromIndex(index), isExpanded(index)); event->accept(); return;
    }
    QTreeWidget::mouseDoubleClickEvent(event);
}
void AgentTree::keyPressEvent(QKeyEvent *event) {
    if ((event->key() == Qt::Key_Left || event->key() == Qt::Key_Right) && currentItem() && canFold(currentIndex())) {
        setFolded(currentItem(), event->key() == Qt::Key_Left); event->accept(); return;
    }
    QTreeWidget::keyPressEvent(event);
}
void AgentTree::drawBranches(QPainter *painter, const QRect &rect, const QModelIndex &index) const {
    // Gray lineage remains visible without disclosure controls.
    painter->save(); painter->setPen(QPen(QColor(Theme::connector), 1));
    const int mid = rect.center().y(), x = rect.right() - indentation() / 2;
    if (index.parent().isValid()) {
        const bool last = index.row() == model()->rowCount(index.parent()) - 1;
        painter->drawLine(x, rect.top(), x, last ? mid : rect.bottom());
        painter->drawLine(x, mid, rect.right(), mid);
    }
    int ancestorX = x - indentation();
    for (auto ancestor = index.parent(); ancestor.isValid(); ancestor = ancestor.parent(), ancestorX -= indentation()) {
        if (ancestor.parent().isValid() && ancestor.row() < model()->rowCount(ancestor.parent()) - 1)
            painter->drawLine(ancestorX, rect.top(), ancestorX, rect.bottom());
    }
    painter->restore();
}

DependencyView::DependencyView(QWidget *parent) : QGraphicsView(parent), graphScene(this) {
    setScene(&graphScene); setRenderHint(QPainter::Antialiasing); setFrameShape(QFrame::NoFrame);
    setBackgroundBrush(QColor(Theme::surface)); setDragMode(QGraphicsView::ScrollHandDrag);
    setAccessibleName("任务依赖图"); setAccessibleDescription("箭头从前置任务指向后续任务。任务摘要提供可用键盘访问的上游与下游链接。");
    setMinimumSize(200, 175);
}
void DependencyView::setGraph(const QJsonArray &tasks, const QJsonArray &edges, const QString &focus) {
    const auto next = QJsonDocument(QJsonObject{{"tasks", tasks}, {"edges", edges}, {"focus", focus}}).toJson(QJsonDocument::Compact);
    if (signature == next) return;
    signature = next; selectedTask = focus; graphScene.clear();
    QMap<QString, QJsonObject> byId;
    for (const auto &v : tasks) byId.insert(str(v.toObject(), "task_id"), v.toObject());
    QSet<QString> visible;
    if (focus.isEmpty()) { for (auto it = byId.begin(); it != byId.end(); ++it) visible.insert(it.key()); }
    else {
        visible.insert(focus);
        for (const auto &v : edges) {
            const auto e = v.toObject();
            if (str(e, "from_task") == focus) visible.insert(str(e, "to_task"));
            if (str(e, "to_task") == focus) visible.insert(str(e, "from_task"));
        }
    }
    QMap<QString, int> levels;
    for (const auto &id : visible) levels[id] = 0;
    // Input is the validated task DAG. Cap passes so malformed projections cannot hang the UI.
    for (int pass = 0; pass < visible.size(); ++pass) {
        bool changed = false;
        for (const auto &v : edges) {
            const auto e = v.toObject(); const auto from = str(e, "from_task"), to = str(e, "to_task");
            if (str(e, "edge_type") != "blocks" || !visible.contains(from) || !visible.contains(to)) continue;
            if (levels[to] <= levels[from]) { levels[to] = levels[from] + 1; changed = true; }
        }
        if (!changed) break;
    }
    QMap<int, int> rows; QMap<QString, QPointF> positions;
    for (const auto &v : tasks) {
        const auto t = v.toObject(); const auto id = str(t, "task_id"); if (!visible.contains(id)) continue;
        positions[id] = QPointF(levels[id] * 244, rows[levels[id]]++ * 96);
    }
    for (const auto &v : edges) {
        const auto e = v.toObject(); const auto from = str(e, "from_task"), to = str(e, "to_task");
        if (!positions.contains(from) || !positions.contains(to)) continue;
        const QPointF a = positions[from] + QPointF(192, 38), b = positions[to] + QPointF(0, 38);
        QPainterPath path(a); path.cubicTo(a + QPointF(30, 0), b - QPointF(30, 0), b);
        const bool hard = str(e, "edge_type") == "blocks";
        const bool activeEdge = !focus.isEmpty() && (from == focus || to == focus);
        const QColor edgeColor = activeEdge ? QColor(Theme::primary) : QColor(hard ? "#8c8c8c" : "#595959");
        auto *line = graphScene.addPath(path, QPen(edgeColor, activeEdge ? 2.2 : 1.5, hard ? Qt::SolidLine : Qt::DashLine));
        line->setData(1, "edge"); line->setToolTip(hard ? "前置硬依赖" : "软依赖");
        graphScene.addPolygon(QPolygonF{b, b + QPointF(-8, -4.5), b + QPointF(-8, 4.5)}, Qt::NoPen, edgeColor);
    }
    for (auto it = positions.begin(); it != positions.end(); ++it) {
        const auto t = byId.value(it.key()); const auto status = str(t, "status"); const bool chosen = it.key() == focus;
        const QRectF box(it.value(), QSizeF(192, 76));
        QPainterPath cardPath; cardPath.addRoundedRect(box, 10, 10);
        auto *rect = graphScene.addPath(cardPath,
            QPen(chosen ? QColor(Theme::primary) : QColor("#3c3c3c"), chosen ? 1.8 : 1.0),
            QBrush(chosen ? QColor("#242c38") : QColor(Theme::elevated)));
        rect->setData(0, it.key()); rect->setData(1, "node"); rect->setFlag(QGraphicsItem::ItemIsFocusable);
        rect->setToolTip(str(t, "title") + "\n任务 ID：" + it.key() + "\n状态：" + statusName(status) + "\n执行器：" + str(t, "executor"));
        // Left semantic status bar
        QPainterPath barPath; barPath.addRoundedRect(QRectF(it.value() + QPointF(2, 10), QSizeF(4, 56)), 2, 2);
        auto *bar = new QGraphicsPathItem(barPath, rect); bar->setPen(Qt::NoPen); bar->setBrush(color(status));
        bar->setAcceptedMouseButtons(Qt::NoButton);
        auto *title = new QGraphicsTextItem(rect); QFont titleFont("Microsoft YaHei UI", 9); titleFont.setBold(true); title->setFont(titleFont);
        title->setPlainText(QFontMetrics(titleFont).elidedText(str(t, "title"), Qt::ElideRight, 168));
        title->setToolTip(str(t, "title")); title->setDefaultTextColor(QColor(Theme::text)); title->setPos(it.value() + QPointF(12, 8));
        title->setTextInteractionFlags(Qt::NoTextInteraction); title->setAcceptedMouseButtons(Qt::NoButton);
        // Status dot + label
        auto *dot = new QGraphicsEllipseItem(QRectF(it.value() + QPointF(15, 51), QSizeF(7, 7)), rect);
        dot->setPen(Qt::NoPen); dot->setBrush(color(status)); dot->setAcceptedMouseButtons(Qt::NoButton);
        auto *state = new QGraphicsSimpleTextItem(statusName(status), rect); state->setBrush(color(status));
        state->setFont(QFont("Microsoft YaHei UI", 8)); state->setPos(it.value() + QPointF(26, 47));
        state->setAcceptedMouseButtons(Qt::NoButton);
        // Executor tag on bottom-right
        const QString execLabel = str(t, "executor").section(':', 0, 0).toUpper();
        auto *exec = new QGraphicsSimpleTextItem(execLabel, rect); exec->setBrush(QColor(Theme::secondary));
        QFont execFont("Microsoft YaHei UI", 8); exec->setFont(execFont);
        const qreal execW = QFontMetrics(execFont).horizontalAdvance(execLabel);
        exec->setPos(it.value() + QPointF(182 - execW, 47)); exec->setAcceptedMouseButtons(Qt::NoButton);
    }
    if (positions.isEmpty()) {
        auto *message = graphScene.addText("暂无任务依赖", QFont("Microsoft YaHei UI", 10)); message->setDefaultTextColor(QColor("#a6a6a6"));
    }
    graphScene.setSceneRect(graphScene.itemsBoundingRect().adjusted(-18, -18, 18, 18)); fit();
}
void DependencyView::fit() {
    if (graphScene.items().isEmpty()) return;
    fitInView(graphScene.sceneRect(), Qt::KeepAspectRatio);
    if (transform().m11() > 1) { resetTransform(); centerOn(graphScene.sceneRect().center()); }
}
void DependencyView::resizeEvent(QResizeEvent *event) { QGraphicsView::resizeEvent(event); fit(); }
void DependencyView::mousePressEvent(QMouseEvent *event) { pressPosition = event->position(); QGraphicsView::mousePressEvent(event); }
void DependencyView::mouseReleaseEvent(QMouseEvent *event) {
    QGraphicsView::mouseReleaseEvent(event);
    if (event->button() != Qt::LeftButton || QLineF(pressPosition, event->position()).length() > QApplication::startDragDistance()) return;
    auto *item = itemAt(event->position().toPoint());
    while (item && item->data(0).toString().isEmpty()) item = item->parentItem();
    if (item && taskSelected) taskSelected(item->data(0).toString());
}
void DependencyView::keyPressEvent(QKeyEvent *event) {
    auto *item = graphScene.focusItem();
    if (event->key() == Qt::Key_Return && item && taskSelected) { taskSelected(item->data(0).toString()); return; }
    QGraphicsView::keyPressEvent(event);
}
int DependencyView::nodeCount() const { int n = 0; for (auto *item : graphScene.items()) if (item->data(1) == "node") ++n; return n; }
int DependencyView::edgeCount() const { int n = 0; for (auto *item : graphScene.items()) if (item->data(1) == "edge") ++n; return n; }

Workbench::Workbench(QWidget *parent) : QWidget(parent) {
    auto *layout = new QVBoxLayout(this); layout->setContentsMargins(0, 0, 0, 0); layout->setSpacing(10);
    auto *toolbar = new QHBoxLayout;
    search->setAccessibleName("查找任务"); search->setPlaceholderText("搜索名称、状态或会话");
    statusFilter->addItems({"全部状态", "需要关注", "执行中", "等待派发", "已验收", "已取消"}); statusFilter->setAccessibleName("任务状态筛选");
    auto *reset = new QPushButton("所有 Agent"); reset->setAccessibleName("清除 Agent 范围筛选");
    agentToggle->setText("收起 Agent 栏"); agentToggle->setCheckable(true); agentToggle->setChecked(true);
    agentToggle->setAccessibleName("显示 Agent 栏"); agentToggle->setToolTip("显示或收起 Agent 栏 · Ctrl+Shift+B");
    agentToggle->setIcon(Theme::icon("menu-fold"));
    toolbar->addWidget(agentToggle);  toolbar->addWidget(search, 1); toolbar->addWidget(statusFilter); toolbar->addWidget(reset);
    auto *agentBody = new QWidget; auto *agentLayout = new QVBoxLayout(agentBody); agentLayout->setContentsMargins(0, 0, 0, 0); agentLayout->setSpacing(6);
    agentSearch->setPlaceholderText("搜索 Agent、会话或任务"); agentSearch->setAccessibleName("搜索 Agent 会话树"); agentLayout->addWidget(agentSearch);
    treeDepth->addItems({"显示任务", "仅看 Agent", "仅看主控"}); treeDepth->setPlaceholderText("自定义层级"); treeDepth->setAccessibleName("Agent 树显示层级");
    agentLayout->addWidget(treeDepth);
    agents->setHeaderHidden(true); agents->setColumnCount(1); agents->setRootIsDecorated(true);
    agents->setAccessibleName("父子 Agent 调度树"); agents->setWordWrap(false); agents->setUniformRowHeights(true); agents->setMinimumWidth(190);
    agents->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff); agents->setTextElideMode(Qt::ElideRight); agents->setSelectionMode(QAbstractItemView::SingleSelection);
    agents->setAccessibleDescription("单击筛选任务，双击主控或子 Agent 折叠展开；左右键同样可用。");
    agentLayout->addWidget(agents, 1); history->setAccessibleName("显示历史执行会话及其关联任务"); agentLayout->addWidget(history);
    auto *treeLegend = label("单击名称筛选 · 双击收起展开\n左右键切换层级 · 灰线表示关系", "muted"); treeLegend->setWordWrap(true); agentLayout->addWidget(treeLegend);
    agentPane = pane("Agent 会话", agentBody); agentPane->setMinimumWidth(240);
    auto *paneLayout = qobject_cast<QVBoxLayout *>(agentPane->layout());
    auto *headingItem = paneLayout->takeAt(0); auto *heading = headingItem->widget(); delete headingItem;
    auto *paneHeader = new QHBoxLayout; paneHeader->addWidget(heading, 1);
    auto *collapseAgents = new QToolButton; collapseAgents->setIcon(Theme::icon("menu-fold"));
    collapseAgents->setObjectName("agentPaneCollapse"); collapseAgents->setIconSize(QSize(18, 18));
    collapseAgents->setStyleSheet("QToolButton { padding: 0px; }");
    collapseAgents->setAccessibleName("收起 Agent 栏"); collapseAgents->setToolTip("收起 Agent 栏 · Ctrl+Shift+B");
    collapseAgents->setFixedSize(30, 30); paneHeader->addWidget(collapseAgents); paneLayout->insertLayout(0, paneHeader);
    agentToggle->hide();
    connect(collapseAgents, &QToolButton::clicked, this, [this]() { toggleAgents(); });
    split->setChildrenCollapsible(false); split->addWidget(agentPane);
    auto *right = new QWidget; auto *rightLayout = new QVBoxLayout(right); rightLayout->setContentsMargins(0, 0, 0, 0); rightLayout->setSpacing(10);
    auto *header = new QVBoxLayout; header->setSpacing(4);
    auto *titleRow = new QHBoxLayout;
    selectionTitle->setObjectName("taskHeading"); selectionTitle->setFixedHeight(32);
    titleRow->addWidget(selectionTitle, 1); titleRow->addWidget(stopTask); header->addLayout(titleRow);
    stopTask->setObjectName("stopSelectedTask");
    stopTask->setAccessibleName("停止所选任务的当前尝试");
    stopTask->hide();
    connect(stopTask, &QPushButton::clicked, this, [this]() {
        const auto attempt = str(tasksById.value(selectedId), "current_attempt_id");
        if (stopRequested && !attempt.isEmpty()) {
            stopTask->setEnabled(false);
            stopRequested(selectedId, attempt);
        }
    });
    selectionMeta->setObjectName("muted"); selectionMeta->setFixedHeight(22); header->addWidget(selectionMeta); rightLayout->addLayout(header); rightLayout->addLayout(toolbar);
    scopeLabel->setObjectName("paneTitle"); scopeLabel->setFixedHeight(24); rightLayout->addWidget(scopeLabel);
    cardScroll->setWidgetResizable(true); cardScroll->setFrameShape(QFrame::NoFrame);
    cardScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAsNeeded); cardScroll->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff); cardScroll->setFixedHeight(120);
    cardHost->setLayout(cardLayout); cardLayout->setContentsMargins(0, 0, 0, 6); cardLayout->setSpacing(8); cardLayout->setAlignment(Qt::AlignLeft | Qt::AlignTop);
    cardScroll->setWidget(cardHost); cardScroll->viewport()->installEventFilter(this); rightLayout->addWidget(cardScroll);
    empty->setObjectName("emptyState"); empty->setWordWrap(true); empty->setAlignment(Qt::AlignCenter); rightLayout->addWidget(empty); empty->hide();
    onboardingCard->setObjectName("onboardingCard");
    onboardingCard->setSizePolicy(QSizePolicy::Preferred, QSizePolicy::Minimum);
    {
        auto *obLayout = new QVBoxLayout(onboardingCard);
        obLayout->setContentsMargins(12, 8, 12, 8);
        obLayout->setSpacing(4);
        for (auto *text : {controllerBinding, executorBinding, dispatchSummary, dispatchNext, deliverySummary, deliveryPreview})
            text->setMinimumHeight(text->fontMetrics().height());
        for (auto *action : {editBinding, copyDispatch, showDispatch, showApproval, showDelivery})
            action->setMinimumSize(action->sizeHint());
        obLayout->addWidget(controllerBinding);
        obLayout->addWidget(executorBinding);
        auto *bindingActions = new QHBoxLayout;
        bridgeHint->setObjectName("muted");
        bridgeHint->setWordWrap(true);
        bindingActions->addWidget(bridgeHint, 1);
        bindingActions->addWidget(chooseController);
        bindingActions->addWidget(chooseExecutor);
        bindingActions->addWidget(copyDispatch);
        bindingActions->addWidget(editBinding);
        obLayout->addLayout(bindingActions);
        auto *dispatchLayout = new QHBoxLayout(dispatchRow);
        dispatchLayout->setContentsMargins(0, 4, 0, 0);
        auto *dispatchText = new QVBoxLayout;
        dispatchText->setSpacing(2);
        dispatchText->addWidget(dispatchSummary);
        dispatchText->addWidget(dispatchNext);
        dispatchLayout->addLayout(dispatchText, 1);
        dispatchLayout->addWidget(showApproval);
        dispatchLayout->addWidget(showDispatch);
        obLayout->addWidget(dispatchRow);
        dispatchRow->hide();
        auto *deliveryLayout = new QHBoxLayout(deliveryRow);
        deliveryLayout->setContentsMargins(0, 4, 0, 0);
        auto *deliveryText = new QVBoxLayout;
        deliveryText->setSpacing(2);
        deliveryText->addWidget(deliverySummary);
        deliveryText->addWidget(deliveryPreview);
        deliveryLayout->addLayout(deliveryText, 1);
        deliveryLayout->addWidget(showDelivery);
        obLayout->addWidget(deliveryRow);
        deliveryRow->hide();
        connect(showDelivery, &QPushButton::clicked, this, [this]() {
            pendingDeliveryAnchor = latestDeliveryAttemptId;
            openTask(latestDeliveryTaskId);
            if (compact) lowerTabs->setCurrentWidget(inspectorPane);
            taskPaneScroll->ensureWidgetVisible(lowerModes, 0, 8);
        });
        connect(editBinding, &QPushButton::clicked, this, [this]() { if (navigateRequested) navigateRequested(6); });
        connect(chooseController, &QPushButton::clicked, this, [this]() {
            bool ok = false;
            const auto choice = QInputDialog::getItem(this, "选择主控", "当前项目已连接的主控聊天",
                                                       connectedControllers.keys(), 0, false, &ok);
            if (ok) { chosenController = choice; renderGuide(); }
        });
        connect(chooseExecutor, &QPushButton::clicked, this, [this]() {
            bool ok = false;
            const auto choice = QInputDialog::getItem(this, "选择执行端", "用于本次任务模板的执行方式",
                                                       templateExecutors, 0, false, &ok);
            if (ok) { chosenExecutor = choice; renderGuide(); }
        });
        connect(copyDispatch, &QPushButton::clicked, this, [this]() {
            if (boundChatId.isEmpty() || dispatchExecutor.isEmpty()) return;
            QApplication::clipboard()->setText(QString("请使用 Conductor 处理以下任务。先确认当前项目和 %1 主控聊天（%2），"
                "检查执行端 %3 是否可用，按该路由拟定计划、派发并跟踪交付与独立验收。\n\n任务目标：\n验收标准：")
                .arg(controllerHost, boundChatId, dispatchExecutor));
            QToolTip::showText(copyDispatch->mapToGlobal(QPoint(0, copyDispatch->height())),
                               "已复制，请在上方主控聊天填写目标和验收标准", copyDispatch);
        });
        connect(showDispatch, &QPushButton::clicked, this, [this]() {
            openTask(latestDispatchId);
            if (compact) lowerTabs->setCurrentWidget(inspectorPane);
            taskPaneScroll->ensureWidgetVisible(lowerModes, 0, 8);
        });
        connect(showApproval, &QPushButton::clicked, this, [this]() { if (approvalsRequested) approvalsRequested(latestDispatchId); });
    }
    rightLayout->insertWidget(rightLayout->indexOf(scopeLabel), onboardingCard);
    setBridgeState({}, {});
    lowerSplit->setChildrenCollapsible(false);
    timelineHost->setObjectName("timelineHost"); timelineHost->setLayout(timelineLayout); timelineLayout->setContentsMargins(4, 8, 10, 8); timelineLayout->setSpacing(0); timelineLayout->setAlignment(Qt::AlignTop);
    timelineScroll->setObjectName("taskTimeline"); timelineScroll->setWidgetResizable(true); timelineScroll->setFrameShape(QFrame::NoFrame); timelineScroll->setWidget(timelineHost);
    timelineScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff); timelineScroll->setAccessibleName("所选任务执行时间线");
    auto *graphBody = new QWidget; auto *graphLayout = new QVBoxLayout(graphBody); graphLayout->setContentsMargins(0, 8, 0, 0); graphLayout->setSpacing(6);
    auto *fitButton = new QPushButton("适应"); fitButton->setAccessibleName("缩放以显示当前任务的上下游");
    auto *graphTools = new QHBoxLayout; graphTools->addWidget(label("前置 → 后续 · 点击切换", "muted"), 1); graphTools->addWidget(fitButton); graphLayout->addLayout(graphTools); graphLayout->addWidget(dependency, 1);
    raw->setReadOnly(true); raw->setAccessibleName("任务原始记录"); raw->setLineWrapMode(QPlainTextEdit::WidgetWidth);
    activityTabs->setObjectName("activityTabs"); activityTabs->addTab(timelineScroll, "执行时间线"); activityTabs->addTab(graphBody, "依赖关系"); activityTabs->addTab(raw, "原始记录");
    auto *transcriptLayout = new QVBoxLayout(transcriptPane);
    transcriptLayout->setContentsMargins(0, 8, 0, 0);
    transcriptAttempts->setAccessibleName("按执行尝试查看 Agent 消息");
    auto *transcriptToolbar = new QHBoxLayout;
    auto *latestMessage = new QPushButton("跳到最新");
    latestMessage->setMinimumSize(latestMessage->sizeHint());
    transcriptToolbar->addWidget(transcriptAttempts, 1);
    transcriptToolbar->addWidget(latestMessage);
    transcriptLayout->addLayout(transcriptToolbar);
    transcriptText->setReadOnly(true);
    transcriptText->setAccessibleName("Agent 派发与回复");
    transcriptText->setLineWrapMode(QPlainTextEdit::WidgetWidth);
    transcriptLayout->addWidget(transcriptText, 1);
    activityTabs->insertTab(1, transcriptPane, "Agent 消息");
    const auto sizeActivity = [this]() {
        const bool showingTranscript = activityTabs->currentWidget() == transcriptPane
            && (!compact || lowerTabs->currentWidget() == relationPane);
        lowerModes->setMinimumHeight(showingTranscript ? 280 : 155);
        if (showingTranscript)
            QTimer::singleShot(0, this, [this]() { taskPaneScroll->ensureWidgetVisible(lowerModes, 0, 8); });
    };
    connect(lowerTabs, &QTabWidget::currentChanged, this, sizeActivity);
    connect(activityTabs, &QTabWidget::currentChanged, this, [this, sizeActivity]() {
        sizeActivity();
        if (transcriptRequested && !visibleTranscriptAttempt().isEmpty()) transcriptRequested();
    });
    connect(transcriptAttempts, &QComboBox::currentIndexChanged, this, [this]() {
        pinnedTask.clear(); pinnedAttempt.clear();
        transcriptHasReplies = false;
        transcriptText->setPlainText("正在读取本次尝试的消息…");
        if (transcriptRequested) transcriptRequested();
    });
    connect(latestMessage, &QPushButton::clicked, this, [this]() {
        auto *bar = transcriptText->verticalScrollBar();
        bar->setValue(bar->maximum());
    });
    relationPane = activityTabs; lowerSplit->addWidget(relationPane);
    description->setObjectName("taskSummary"); description->setOpenLinks(false); description->setAccessibleName("当前任务摘要及上下游链接"); description->setMinimumWidth(230);
    inspectorPane = pane("任务摘要", description); inspectorPane->setMinimumWidth(250); lowerSplit->addWidget(inspectorPane); lowerSplit->setSizes({600, 290}); lowerSplit->setStretchFactor(0, 1);
    lowerModes->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Ignored);
    lowerModes->setMinimumHeight(155);
    lowerModes->addWidget(lowerSplit); lowerModes->addWidget(lowerTabs); lowerTabs->setAccessibleName("任务活动与详情"); rightLayout->addWidget(lowerModes, 1);
    taskPaneScroll->setFrameShape(QFrame::NoFrame);
    taskPaneScroll->setMinimumWidth(350);
    taskPaneScroll->setWidgetResizable(true);
    taskPaneScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    taskPaneScroll->setAccessibleName("工作台任务窗格");
    taskPaneScroll->setWidget(right);
    split->addWidget(taskPaneScroll); split->setSizes({agentWidth, 940}); split->setStretchFactor(1, 1); layout->addWidget(split, 1);
    connect(agentToggle, &QPushButton::clicked, this, [this]() { toggleAgents(); });
    auto *toggle = new QShortcut(QKeySequence("Ctrl+Shift+B"), this); connect(toggle, &QShortcut::activated, this, [this]() { toggleAgents(); });
    connect(search, &QLineEdit::textChanged, this, [this]() { renderCards(); });
    connect(statusFilter, &QComboBox::currentIndexChanged, this, [this]() { renderCards(); });
    connect(reset, &QPushButton::clicked, this, [this]() { resetScope(); });
    connect(history, &QCheckBox::toggled, this, [this]() { renderAgents(); renderCards(); });
    connect(agentSearch, &QLineEdit::textChanged, this, [this]() { resetScope(); renderAgents(); renderCards(); });
    connect(agents, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) { if (!rebuilding) scopeChanged(item); });
    agents->foldChanged = [this](const QString &id, bool folded) {
        if (folded) collapsedNodes.insert(id); else collapsedNodes.remove(id);
        { QSignalBlocker blocker(treeDepth); treeDepth->setCurrentIndex(-1); }
        normalizeScope();
        renderCards(); renderSelection();
    };
    connect(treeDepth, &QComboBox::currentIndexChanged, this, [this](int depth) { if (depth >= 0) setHierarchyDepth(depth); });
    connect(description, &QTextBrowser::anchorClicked, this, [this](const QUrl &url) {
        if (url.scheme() == "task") selectTask(QUrl::fromPercentEncoding(url.toString().mid(5).toUtf8()), true);
        else if (url.scheme() == "approval" && approvalsRequested) approvalsRequested(selectedId);
        else if (url.isLocalFile()) QDesktopServices::openUrl(url);
    });
    connect(fitButton, &QPushButton::clicked, this, [this]() { dependency->fit(); });
    dependency->taskSelected = [this](const QString &id) { selectTask(id, true); };
    auto *find = new QShortcut(QKeySequence::Find, this); connect(find, &QShortcut::activated, this, [this]() { search->setFocus(); search->selectAll(); });
    auto *escape = new QShortcut(QKeySequence(Qt::Key_Escape), this); connect(escape, &QShortcut::activated, this, [this]() { search->clear(); statusFilter->setCurrentIndex(0); resetScope(); });
}

void Workbench::toggleAgents() {
    const bool collapsed = !agentPane->isHidden();
    if (collapsed) agentWidth = split->sizes().value(0, agentWidth);
    agentPane->setVisible(!collapsed);
    agentToggle->setVisible(collapsed);
    agentToggle->setChecked(!collapsed); agentToggle->setText(collapsed ? "展开 Agent 栏" : "收起 Agent 栏");
    agentToggle->setIcon(Theme::icon(collapsed ? "menu-unfold" : "menu-fold"));
    if (!collapsed) split->setSizes({agentWidth, qMax(1, split->width() - agentWidth - split->handleWidth())});
}

static QString nextActionText(const QJsonObject &task) {
    static const QMap<QString, QString> actions{
        {"human_approval", "你 · 处理权限请求"}, {"dependencies", "上游任务 · 等待验收"},
        {"controller_dispatch", "主控 · 派发任务"}, {"executor", "执行端 · 执行并提交交付"},
        {"executor_cancel", "执行端 · 确认取消"}, {"controller_check", "主控 · 排查并决定如何恢复"},
        {"controller_review", "主控 · 验收交付"}, {"controller_rework", "主控 · 安排整改"},
        {"done", "已结束"}};
    return actions.value(str(task, "next_action"), "等待状态确认");
}

static QString liveProgressText(const QJsonObject &task) {
    const auto progress = task.value("live_progress").toObject();
    const auto native = progress.value("native_progress").toObject();
    const auto tool = native.value("current_tool").toObject();
    QStringList parts;
    if (!str(tool, "tool_name").isEmpty()) {
        parts << "正在运行 " + str(tool, "tool_name");
        if (tool.value("overdue").toBool()) parts << "已超出工具预计时限";
    }
    if (progress.contains("native_tool_calls"))
        parts << QString("工具已返回 %1/%2").arg(progress.value("native_tool_results").toInt())
            .arg(progress.value("native_tool_calls").toInt());
    return parts.join(" · ");
}

void Workbench::setBridgeState(const QJsonObject &bridge, const QJsonObject &connections) {
    bridgeState = bridge;
    connectionState = connections;
    renderGuide();
}

QString Workbench::newTaskTemplate(const QString &project) {
    QDialog dialog(window());
    dialog.setWindowTitle("发起新任务");
    dialog.setMinimumWidth(440);
    QFormLayout form(&dialog);
    QComboBox controllers, executors;
    const auto current = boundChatId.isEmpty() ? QString() : controllerHost + " · " + boundChatId;
    QStringList chats = connectedControllers.keys();
    if (!current.isEmpty()) { chats.removeAll(current); chats.prepend(current); }
    if (chats.isEmpty()) chats.append("接收此模板的主控聊天");
    controllers.addItems(chats);
    executors.setObjectName("newTaskExecutor");
    executors.addItems(templateExecutors);
    if (!dispatchExecutor.isEmpty()) {
        if (executors.findText(dispatchExecutor) < 0) executors.addItem(dispatchExecutor);
        executors.setCurrentText(dispatchExecutor);
    } else {
        executors.setPlaceholderText("选择执行端");
        executors.setCurrentIndex(-1);
    }
    QPlainTextEdit goal, criteria;
    goal.setPlaceholderText("要完成什么？也可复制后在聊天中填写");
    criteria.setPlaceholderText("怎样判断任务完成？");
    goal.setMaximumHeight(84);
    criteria.setMaximumHeight(84);
    QLabel path(project);
    path.setTextFormat(Qt::PlainText);
    path.setWordWrap(true);
    form.addRow("项目", &path);
    form.addRow("主控聊天", &controllers);
    form.addRow("执行端", &executors);
    form.addRow("任务目标", &goal);
    form.addRow("验收标准", &criteria);
    QDialogButtonBox buttons(QDialogButtonBox::Ok | QDialogButtonBox::Cancel);
    auto *copy = buttons.button(QDialogButtonBox::Ok);
    copy->setText("复制任务模板");
    buttons.button(QDialogButtonBox::Cancel)->setText("取消");
    copy->setEnabled(executors.currentIndex() >= 0);
    connect(&executors, &QComboBox::currentIndexChanged, &dialog, [copy](int index) { copy->setEnabled(index >= 0); });
    form.addRow(&buttons);
    connect(&buttons, &QDialogButtonBox::accepted, &dialog, &QDialog::accept);
    connect(&buttons, &QDialogButtonBox::rejected, &dialog, &QDialog::reject);
    if (dialog.exec() != QDialog::Accepted) return {};
    return QString("请使用 Conductor 处理新任务。项目：%1。主控：%2。请确认执行端 %3 可用，"
        "按该路由拟定计划、派发并跟踪交付与独立验收。\n\n任务目标：%4\n验收标准：%5")
        .arg(project, controllers.currentText(), executors.currentText(), goal.toPlainText().trimmed(), criteria.toPlainText().trimmed());
}

void Workbench::renderGuide() {
    const auto task = tasksById.value(selectedId);
    const auto controller = agentsById.value(str(task, "controller_id"));
    boundChatId = str(controller, "session_id");
    controllerHost = str(controller, "host");
    const bool savedBridge = str(bridgeState, "binding_status") == "bound";
    connectedControllers.clear();
    for (const auto &entry : connectionState.value("agents").toArray()) {
        const auto agent = entry.toObject();
        if (str(agent, "id").startsWith("brain:") && str(agent, "status") == "connected" && !str(agent, "session_id").isEmpty())
            connectedControllers.insert(str(agent, "harness") + " · " + str(agent, "session_id"), agent);
    }
    if (!connectedControllers.contains(chosenController)) chosenController.clear();
    chooseController->setVisible(task.isEmpty() && !connectedControllers.isEmpty()
                                 && (savedBridge || connectedControllers.size() > 1));
    if (task.isEmpty() && chosenController.isEmpty() && savedBridge) {
        boundChatId = str(bridgeState, "controller_session_id");
        controllerHost = "Codex";
    } else if (task.isEmpty() && (!chosenController.isEmpty() || connectedControllers.size() == 1)) {
        const auto agent = chosenController.isEmpty() ? connectedControllers.first() : connectedControllers.value(chosenController);
        boundChatId = str(agent, "session_id");
        controllerHost = str(agent, "harness");
    }
    const bool matchesBridge = savedBridge && boundChatId == str(bridgeState, "controller_session_id")
        && controllerHost.compare("codex", Qt::CaseInsensitive) == 0;
    dispatchExecutor = !chosenExecutor.isEmpty() ? chosenExecutor : str(task, "executor");
    if (dispatchExecutor.isEmpty() && task.isEmpty() && matchesBridge) dispatchExecutor = "dsh:desktop";
    const auto sessionLabel = [this](const QString &host, const QString &id) {
        for (const auto &entry : connectionState.value("agents").toArray()) {
            const auto agent = entry.toObject();
            if (str(agent, "harness").compare(host, Qt::CaseInsensitive) != 0) continue;
            for (const auto &value : agent.value("sessions").toArray()) {
                const auto session = value.toObject();
                if (str(session, "session_id") == id && !str(session, "title").isEmpty())
                    return str(session, "title") + " · " + id;
            }
        }
        return id;
    };
    controllerBinding->setText(boundChatId.isEmpty() ? "主控聊天 · 尚未确认" :
        QString("%1 · %2 · %3").arg(task.isEmpty() ? "主控聊天" : "所选任务的主控聊天", controllerHost, sessionLabel(controllerHost, boundChatId)));
    QString executor = dispatchExecutor.isEmpty() ? QString("执行端 · 尚未选择") :
        (chosenExecutor.isEmpty() && !task.isEmpty() ? QString("所选任务的执行端 · ") : QString("模板执行端 · ")) + dispatchExecutor;
    if (dispatchExecutor == "dsh:desktop" && matchesBridge && task.isEmpty()) {
        executor += " · " + sessionLabel("dsh", str(bridgeState, "executor_session_id"));
        for (const auto &key : {"provider", "model"})
            if (!str(bridgeState, key).isEmpty()) executor += " · " + str(bridgeState, key);
    }
    executorBinding->setText(executor);
    chooseExecutor->setVisible(task.isEmpty() || dispatchExecutor.isEmpty() || !chosenExecutor.isEmpty());
    copyDispatch->setVisible(!boundChatId.isEmpty() && !dispatchExecutor.isEmpty());
    if (boundChatId.isEmpty() && !chooseController->isHidden()) bridgeHint->setText("请选择发起任务的主控聊天。");
    else if (boundChatId.isEmpty()) bridgeHint->setText("在主控聊天连接此项目，可在 Agent 接入查看会话。");
    else if (dispatchExecutor.isEmpty()) bridgeHint->setText("选择执行端后，可复制任务模板到此主控聊天。");
    else if (dispatchExecutor == "dsh:desktop" && task.isEmpty()) {
        bool ready = false;
        for (const auto &entry : connectionState.value("agents").toArray())
            if (str(entry.toObject(), "id") == "dsh:desktop")
                ready = entry.toObject().value("route").toObject().value("ready").toBool();
        if (matchesBridge && ready) bridgeHint->setText("桥接就绪。在上方主控聊天发送任务。");
        else bridgeHint->setText("请在 Agent 接入确认 DSH 父会话与执行路由，再派发任务。");
    } else bridgeHint->setText("复制任务模板，在此主控聊天填写目标并确认派发。");
}

void Workbench::renderDispatch() {
    const auto receipt = state.value("workbench").toObject().value("latest_delivery").toObject();
    latestDeliveryTaskId = str(receipt, "task_id");
    latestDeliveryAttemptId = str(receipt, "attempt_id");
    const auto deliveredTask = tasksById.value(latestDeliveryTaskId);
    deliveryRow->setVisible(!deliveredTask.isEmpty());
    if (!deliveredTask.isEmpty()) {
        deliverySummary->setText(QString("最近收到结果 · %1 · 尝试 %2")
            .arg(str(deliveredTask, "title")).arg(receipt.value("seq").toInt()));
        deliveryPreview->setText(str(receipt, "summary"));
    }
    const auto attempt = state.value("workbench").toObject().value("latest_dispatch").toObject();
    latestDispatchId = str(attempt, "task_id");
    const auto task = tasksById.value(latestDispatchId);
    dispatchRow->setVisible(!task.isEmpty());
    if (task.isEmpty()) return;
    dispatchSummary->setText("项目最近派发 · " + str(task, "title"));
    const auto progress = liveProgressText(task);
    dispatchNext->setText(nextActionText(task) + " · " + (progress.isEmpty() ? statusName(str(task, "status")) : progress));
    showApproval->setVisible(str(task, "next_action") == "human_approval");
}

void Workbench::setState(const QJsonObject &value) {
    if (state.value("project") != value.value("project") || value.isEmpty()) {
        chosenExecutor.clear(); chosenController.clear(); pinnedTask.clear(); pinnedAttempt.clear();
        loadedDetail = {};
        pendingDeliveryAnchor.clear();
        selectedVersion.clear();
        renderedState.clear();
        timelineSignature.clear();
        transcriptTask.clear();
        newestTranscriptAttempt.clear();
        transcriptHasReplies = false;
        transcriptText->clear();
        raw->clear();
    }
    state = value; const auto projection = value.value("workbench").toObject();
    const auto signature = QJsonDocument(projection).toJson(QJsonDocument::Compact); if (signature == renderedState) return;
    renderedState = signature; taskModels = projection.value("tasks").toArray(); agentModels = projection.value("agents").toArray(); edgeModels = projection.value("edges").toArray();
    agentModels = sessionAgents(agentModels, taskModels);
    if (treeDepth->currentIndex() >= 0) applyHierarchyDepth(treeDepth->currentIndex());
    tasksById.clear(); for (const auto &v : taskModels) tasksById.insert(str(v.toObject(), "task_id"), v.toObject());
    renderDispatch();
    renderAgents();
    const bool initialSelection = !tasksById.contains(selectedId);
    if (initialSelection) {
        selectedId.clear();
        for (const auto &priority : {QString("blocked"), QString("failed"), QString("completed"), QString("in_review"), QString("running")}) {
            for (const auto &v : taskModels) if (str(v.toObject(), "status") == priority) { selectedId = str(v.toObject(), "task_id"); break; }
            if (!selectedId.isEmpty()) break;
        }
        if (selectedId.isEmpty()) {
            int degree = -1;
            for (const auto &v : taskModels) {
                const auto t = v.toObject(); const int n = t.value("upstream").toArray().size() + t.value("downstream").toArray().size();
                if (n > degree) { degree = n; selectedId = str(t, "task_id"); }
            }
        }
    }
    renderCards(); renderSelection();
    if (initialSelection) QTimer::singleShot(60, this, [this]() { cardLayout->activate(); if (cards.contains(selectedId)) cardScroll->ensureWidgetVisible(cards.value(selectedId), 10, 10); });
    const auto version = QJsonDocument(tasksById.value(selectedId)).toJson(QJsonDocument::Compact);
    if (!selectedId.isEmpty() && version != selectedVersion) { selectedVersion = version; if (taskSelected) taskSelected(selectedId); }
}

void Workbench::renderAgents() {
    rebuilding = true; QSignalBlocker blocker(agents);
    const int scroll = agents->verticalScrollBar()->value(); agents->clear(); agentRows.clear(); agentsById.clear();
    for (const auto &value : agentModels) { const auto node = value.toObject(); agentsById.insert(str(node, "id"), node); }
    QMap<QString, int> controllerNames;
    for (const auto &value : agentModels) { const auto node = value.toObject(); if (str(node, "kind") == "controller") ++controllerNames[str(node, "label")]; }
    QMap<QString, int> workerCounts;
    for (const auto &value : agentModels) {
        auto node = value.toObject(); if (str(node, "kind") != "worker" || !node.value("latest").toBool()) continue;
        for (int limit = 0; limit < agentModels.size(); ++limit) {
            const auto parent = str(node, "parent_id"); if (!agentsById.contains(parent)) break;
            node = agentsById.value(parent);
            if (str(node, "kind") == "controller") { ++workerCounts[parent]; break; }
        }
    }
    for (const auto &value : agentModels) {
        auto node = value.toObject(); const auto kind = str(node, "kind");
        if (kind == "worker" && !node.value("latest").toBool() && !history->isChecked()) continue;
        if (kind == "worker" && !history->isChecked()) node.insert("task_ids", node.value("current_task_ids"));
        const auto id = str(node, "id"), parentId = str(node, "parent_id");
        auto *row = parentId.isEmpty() || !agentRows.contains(parentId) ? new QTreeWidgetItem(agents) : new QTreeWidgetItem(agentRows.value(parentId));
        QString title = str(node, "label");
        if (kind == "controller" && controllerNames.value(title) > 1) title += " · " + (str(node, "session_id").isEmpty() ? id.right(6) : shortSession(str(node, "session_id")));
        if (!node.value("latest").toBool()) title = "历史 · " + title;
        const int count = node.value("task_ids").toArray().size();
        const QString sub = kind == "worker" ? shortSession(str(node, "session_id")) + QString(" · %1 个任务").arg(count)
            : kind == "controller" ? QString("主控 · %1 个子 Agent · %2 个任务").arg(workerCounts.value(id)).arg(count)
            : "桥接入口 · " + shortSession(str(node, "session_id"));
        row->setText(0, title + "\n" + sub); row->setData(0, Qt::UserRole, id);
        row->setData(0, Qt::UserRole + 1, node.value("task_ids").toArray().toVariantList()); row->setData(0, Qt::UserRole + 3, kind);
        if (kind == "controller") row->setData(0, Qt::UserRole + 5, workerCounts.value(id));
        row->setToolTip(0, title + "\n" + sub + "\n会话：" + str(node, "session_id") + "\n" + str(node, "label") + "\n" + str(node, "attempt_id"));
        row->setSizeHint(0, QSize(205, 48)); agentRows.insert(id, row); agentsById.insert(id, node);
    }
    auto addTask = [this](const QString &parentId, const QString &taskId) {
        if (!agentRows.contains(parentId) || !tasksById.contains(taskId)) return;
        const auto task = tasksById.value(taskId); const auto key = "task:" + parentId + ":" + taskId;
        auto *row = new QTreeWidgetItem(agentRows.value(parentId));
        row->setText(0, str(task, "title").simplified() + "\n任务 · " + statusName(str(task, "status")));
        row->setData(0, Qt::UserRole, key); row->setData(0, Qt::UserRole + 1, QVariantList{taskId});
        row->setData(0, Qt::UserRole + 3, "task"); row->setData(0, Qt::UserRole + 4, taskId);
        row->setToolTip(0, str(task, "title") + "\n任务：" + taskId); row->setSizeHint(0, QSize(205, 48)); agentRows.insert(key, row);
    };
    for (const auto &value : agentModels) {
        const auto node = agentsById.value(str(value.toObject(), "id")); if (str(node, "kind") != "worker") continue;
        for (const auto &taskId : node.value("task_ids").toArray()) addTask(str(node, "id"), taskId.toString());
    }
    for (const auto &value : taskModels) {
        const auto task = value.toObject(); if (str(task, "worker_id").isEmpty()) addTask(str(task, "controller_id"), str(task, "task_id"));
    }
    for (auto it = agentRows.begin(); it != agentRows.end(); ++it) {
        it.value()->setExpanded(!collapsedNodes.contains(it.key()));
        if (it.value()->data(0, Qt::UserRole + 3).toString() == "task" && it.value()->parent()
            && it.value()->parent()->data(0, Qt::UserRole + 3).toString() == "controller") it.value()->setHidden(!directTasksVisible);
    }
    if (!scopeId.isEmpty() && !agentRows.contains(scopeId)) scopeId.clear();
    filterAgents();
    normalizeScope();
    agents->verticalScrollBar()->setValue(scroll); rebuilding = false;
}

void Workbench::filterAgents() {
    const auto query = agentSearch->text().trimmed();
    std::function<bool(QTreeWidgetItem *, bool)> filter = [&](QTreeWidgetItem *row, bool ancestorMatched) {
        const bool own = query.isEmpty() || row->toolTip(0).contains(query, Qt::CaseInsensitive) || row->text(0).contains(query, Qt::CaseInsensitive);
        bool child = false;
        for (int i = 0; i < row->childCount(); ++i) child = filter(row->child(i), ancestorMatched || own) || child;
        const bool directTaskHidden = !directTasksVisible && row->parent()
            && row->parent()->data(0, Qt::UserRole + 3) == "controller" && row->data(0, Qt::UserRole + 3) == "task";
        row->setHidden(directTaskHidden || !(own || ancestorMatched || child));
        return !row->isHidden();
    };
    for (int i = 0; i < agents->topLevelItemCount(); ++i) filter(agents->topLevelItem(i), false);
}

QString Workbench::foldedGroup(const QJsonObject &task) const {
    for (const auto *key : {"controller_id", "worker_id"}) {
        const auto id = str(task, key); if (collapsedNodes.contains(id)) return id;
    }
    if (!directTasksVisible && str(task, "worker_id").isEmpty()) return str(task, "controller_id");
    return {};
}
void Workbench::applyHierarchyDepth(int depth) {
    directTasksVisible = depth == 0;
    for (const auto &value : agentModels) {
        const auto node = value.toObject(); const auto kind = str(node, "kind"), id = str(node, "id");
        if (kind != "controller" && kind != "worker") continue;
        const bool folded = kind == "controller" ? depth == 2 : depth > 0;
        if (folded) collapsedNodes.insert(id); else collapsedNodes.remove(id);
    }
}
void Workbench::setHierarchyDepth(int depth) {
    applyHierarchyDepth(depth); renderAgents(); renderCards(); renderSelection();
}

void Workbench::renderCards() {
    const int scroll = cardScroll->horizontalScrollBar()->value();
    const QString focused = qApp->focusWidget() ? qApp->focusWidget()->property("taskId").toString() : QString();
    qDeleteAll(cards); cards.clear();
    qDeleteAll(groupCards); groupCards.clear();
    while (auto *item = cardLayout->takeAt(0)) delete item;
    QSet<QString> scope;
    if (agentRows.contains(scopeId)) for (const auto &id : agentRows.value(scopeId)->data(0, Qt::UserRole + 1).toList()) scope.insert(id.toString());
    const QString query = search->text().trimmed();
    QMap<QString, QJsonArray> foldedTasks;
    int matched = 0, foldedCount = 0;
    for (const auto &v : taskModels) {
        const auto t = v.toObject(); const auto id = str(t, "task_id"), status = str(t, "status");
        if (!scopeId.isEmpty() && !scope.contains(id)) continue;
        const auto names = statusName(status) + str(t, "title") + id + str(t, "native_session_id") + str(t, "native_parent_session_id") + str(t, "controller_label");
        if (!names.contains(query, Qt::CaseInsensitive)) continue;
        const int filter = statusFilter->currentIndex();
        if (filter == 1 && !QStringList{"blocked", "failed", "completed", "in_review", "rework"}.contains(status)) continue;
        if (filter == 2 && !QStringList{"running", "dispatched", "cancelling"}.contains(status)) continue;
        if (filter == 3 && !QStringList{"pending", "ready"}.contains(status)) continue;
        if (filter == 4 && status != "accepted") continue; if (filter == 5 && status != "cancelled") continue;
        ++matched;
        const auto group = foldedGroup(t);
        if (!group.isEmpty()) { foldedTasks[group].append(t); ++foldedCount; continue; }
        auto *card = new QPushButton(cardHost); card->setObjectName("taskCard"); card->setCheckable(true); card->setChecked(id == selectedId);
        const auto progress = liveProgressText(t);
        card->setProperty("taskId", id); card->setProperty("tone", tone(status)); card->setFixedSize(238, progress.isEmpty() ? 88 : 106);
        card->setAccessibleName(str(t, "title") + "，" + statusName(status)); card->setAccessibleDescription(str(t.value("phase").toObject(), "label") + "；" + str(t, "controller_label"));
        card->setToolTip(str(t, "title") + "\n任务：" + id + "\n执行器：" + str(t, "executor") + "\n子会话：" + str(t, "native_session_id"));
        auto *body = new QVBoxLayout(card); body->setContentsMargins(12, 10, 12, 10); body->setSpacing(6);
        auto *title = new ElidedLabel; title->setObjectName("cardTitle"); title->setText(str(t, "title")); title->setFixedHeight(24); body->addWidget(title);
        auto *line = new QHBoxLayout; line->setSpacing(6);
        auto *badge = label(statusName(status), "statusBadge"); badge->setProperty("tone", tone(status));
        line->addWidget(badge);
        const QString ttype = str(t, "task_type");
        const int artCount = t.value("artifact_count").toInt();
        if (ttype == "media" || ttype == "hybrid" || artCount > 0) {
            const QString kindText = ttype == "hybrid" ? "混合" : "媒体";
            auto *tb = label(artCount > 0 ? QString("%1 · %2").arg(kindText).arg(artCount) : kindText, "typeBadge");
            tb->setProperty("kind", ttype.isEmpty() ? QString("media") : ttype);
            line->addWidget(tb);
        }
        line->addStretch();
        line->addWidget(label(str(t, "executor").section(':', 0, 0).toUpper(), "muted"));
        body->addLayout(line);
        if (!progress.isEmpty()) {
            auto *current = new ElidedLabel;
            current->setObjectName("muted");
            current->setText(progress);
            body->addWidget(current);
        }
        for (auto *child : card->findChildren<QWidget *>()) child->setAttribute(Qt::WA_TransparentForMouseEvents);
        connect(card, &QPushButton::clicked, this, [this, id]() { selectTask(id); }); cards.insert(id, card);
    }
    for (auto it = foldedTasks.begin(); it != foldedTasks.end(); ++it) {
        const auto id = it.key(); const auto node = agentsById.value(id);
        auto *card = new QPushButton(cardHost); card->setObjectName("taskCard"); card->setFixedSize(270, 100);
        card->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed); card->setProperty("groupId", id);
        auto *body = new QVBoxLayout(card); body->setContentsMargins(12, 8, 12, 8); body->setSpacing(2);
        body->addWidget(label(str(node, "kind") == "controller" ? "主控 · 任务已收起" : "子 Agent · 任务已收起", "muted"));
        auto *name = new ElidedLabel; name->setObjectName("cardTitle"); name->setText(agentRows.value(id)->text(0).section('\n', 0, 0)); name->setFixedHeight(22); body->addWidget(name);
        int accepted = 0, attention = 0;
        for (const auto &value : it.value()) { const auto status = str(value.toObject(), "status"); accepted += status == "accepted"; attention += tone(status) == "warning" || tone(status) == "danger"; }
        auto *counts = new ElidedLabel; counts->setObjectName("muted");
        counts->setText(QString("%1 个匹配任务 / 共 %2 个 · %3 已验收 · %4 需关注").arg(it.value().size()).arg(node.value("task_ids").toArray().size()).arg(accepted).arg(attention));
        counts->setFixedHeight(20); body->addWidget(counts);
        body->addWidget(label(str(node, "kind") == "controller"
            ? QString("%1 个子 Agent · 展开子 Agent").arg(agentRows.value(id)->data(0, Qt::UserRole + 5).toInt()) : "展开查看任务", "muted"));
        card->setAccessibleName(name->fullValue() + "，" + counts->fullValue() + "，展开任务"); card->setToolTip(card->accessibleName());
        for (auto *child : card->findChildren<QWidget *>()) child->setAttribute(Qt::WA_TransparentForMouseEvents);
        connect(card, &QPushButton::clicked, this, [this, id]() {
            QTimer::singleShot(0, this, [this, id]() {
                if (!agentRows.contains(id)) return;
                if (!collapsedNodes.contains(id) && !directTasksVisible) {
                    directTasksVisible = true; { QSignalBlocker blocker(treeDepth); treeDepth->setCurrentIndex(-1); }
                    renderAgents(); renderCards(); renderSelection();
                } else agents->setFolded(agentRows.value(id), false);
            });
        }); groupCards.insert(id, card);
    }
    QString scopeText = QString("%1  ·  %2 / %3 个任务").arg(scopeId.isEmpty() ? "所有任务" : agentRows.value(scopeId)->text(0).section('\n', 0, 0)).arg(matched).arg(taskModels.size());
    if (foldedCount) scopeText += QString(" · %1 已折叠").arg(foldedCount);
    for (const auto &node : agentModels) if (str(node.toObject(), "id") == scopeId && !node.toObject().value("latest").toBool()) scopeText += "\n历史尝试关联的任务 · 窗格显示当前执行与验收状态";
    scopeLabel->setText(scopeText);
    empty->setText(taskModels.isEmpty() ? "暂无任务计划\n在主控聊天创建计划后，Agent 与任务将出现在这里。" : "当前范围没有匹配的任务\n清空搜索、切换状态或选择“所有 Agent”。");
    const bool noItems = cards.isEmpty() && groupCards.isEmpty();
    empty->setVisible(noItems);
    cardScroll->setVisible(!noItems); columnCount = 0; layoutCards();
    cardScroll->horizontalScrollBar()->setValue(scroll); if (cards.contains(focused)) cards.value(focused)->setFocus(Qt::OtherFocusReason);
}

void Workbench::layoutCards() {
    const int width = cardScroll->viewport()->width();
    const int taskWidth = qBound(200, (width - cardLayout->horizontalSpacing()) / 2, 238);
    for (auto *card : cards) card->setFixedWidth(taskWidth);
    for (auto *card : groupCards) card->setFixedWidth(width < 548 ? taskWidth : 270);
    const int columns = qMax(1, int(cards.size() + groupCards.size()));
    if (columns == columnCount) return; columnCount = columns;
    while (auto *item = cardLayout->takeAt(0)) delete item;
    for (int c = 0; c < qMax(columnCount, columns) + 1; ++c) cardLayout->setColumnStretch(c, 0);
    int index = 0;
    QSet<QString> placed;
    for (const auto &v : taskModels) {
        const auto task = v.toObject(); const auto id = str(task, "task_id"), group = foldedGroup(task);
        QPushButton *card = cards.value(id, nullptr);
        if (!group.isEmpty() && groupCards.contains(group) && !placed.contains(group)) { placed.insert(group); card = groupCards.value(group); }
        if (card) { cardLayout->addWidget(card, 0, index, Qt::AlignTop); ++index; }
    }
}
bool Workbench::eventFilter(QObject *watched, QEvent *event) {
    if (watched == cardScroll->viewport() && event->type() == QEvent::Resize) QTimer::singleShot(0, this, [this]() { adaptPanels(); layoutCards(); });
    return QWidget::eventFilter(watched, event);
}
void Workbench::adaptPanels() {
    const int width = cardScroll->viewport()->width(); const bool nextCompact = compact ? width < 820 : width < 780;
    agentToggle->setMaximumWidth(nextCompact ? 44 : QWIDGETSIZE_MAX);
    agentToggle->setMinimumWidth(nextCompact ? 44 : 0);
    agentToggle->setText(nextCompact ? QString() : (agentPane->isHidden() ? "展开 Agent 栏" : "收起 Agent 栏"));
    if (compact == nextCompact) return;
    compact = nextCompact;
    if (compact) {
        lowerTabs->addTab(relationPane, "执行活动"); lowerTabs->addTab(inspectorPane, "当前任务");
        lowerModes->setCurrentWidget(lowerTabs); dependency->setMinimumHeight(150);
    } else {
        lowerTabs->removeTab(1); lowerTabs->removeTab(0);
        lowerSplit->addWidget(relationPane); lowerSplit->addWidget(inspectorPane); lowerSplit->setSizes({600, 290});
        lowerModes->setCurrentWidget(lowerSplit); dependency->setMinimumHeight(175);
    }
    renderCards();
}
void Workbench::scopeChanged(QTreeWidgetItem *item) {
    scopeId = item ? item->data(0, Qt::UserRole).toString() : QString(); renderCards();
    if (item && item->data(0, Qt::UserRole + 3).toString() == "task") selectTask(item->data(0, Qt::UserRole + 4).toString());
}
void Workbench::resetScope() { QSignalBlocker blocker(agents); agents->setCurrentItem(nullptr); scopeId.clear(); renderCards(); }
void Workbench::normalizeScope() {
    auto *row = agentRows.value(scopeId, nullptr); auto *visible = row;
    for (auto *ancestor = row; ancestor; ancestor = ancestor->parent()) {
        if (ancestor->isHidden()) visible = ancestor->parent();
        if (ancestor->parent() && !ancestor->parent()->isExpanded()) visible = ancestor->parent();
    }
    if (visible) {
        scopeId = visible->data(0, Qt::UserRole).toString();
        QSignalBlocker blocker(agents); agents->setCurrentItem(visible);
    }
}
void Workbench::selectTask(const QString &id, bool reveal) {
    if (!tasksById.contains(id)) return;
    if (id != latestDeliveryTaskId) pendingDeliveryAnchor.clear();
    if (reveal && !cards.contains(id)) {
        const auto task = tasksById.value(id); collapsedNodes.remove(str(task, "controller_id")); collapsedNodes.remove(str(task, "worker_id"));
        if (str(task, "worker_id").isEmpty()) directTasksVisible = true;
        renderAgents(); search->clear(); statusFilter->setCurrentIndex(0); resetScope();
    }
    selectedId = id; for (auto it = cards.begin(); it != cards.end(); ++it) it.value()->setChecked(it.key() == id);
    if (cards.contains(id)) QTimer::singleShot(0, this, [this, id]() { if (cards.contains(id)) cardScroll->ensureWidgetVisible(cards.value(id), 10, 10); });
    renderSelection(); selectedVersion = QJsonDocument(tasksById.value(id)).toJson(QJsonDocument::Compact); if (taskSelected) taskSelected(id);
}
void Workbench::renderSelection() {
    const auto selected = tasksById.value(selectedId);
    const auto status = str(selected, "status");
    stopTask->setVisible(!str(selected, "current_attempt_id").isEmpty() &&
        (status == "dispatched" || status == "running" || status == "blocked" || status == "cancelling"));
    stopTask->setEnabled(status != "cancelling");
    stopTask->setText(status == "cancelling" ? "正在停止…" : "停止任务");
    if (guideTask != selectedId) { chosenExecutor.clear(); guideTask = selectedId; }
    if (pinnedTask != selectedId) { pinnedTask.clear(); pinnedAttempt.clear(); }
    renderGuide();
    updateTranscriptAttempts();
    const auto t = tasksById.value(selectedId); selectionMeta->setText(t.isEmpty() ? QString() : statusName(str(t, "status")) + "  ·  " + str(t, "executor").section(':', 0, 0).toUpper() + "  ·  " + shortSession(str(t, "native_session_id"))); selectionTitle->setText(t.isEmpty() ? "选择任务以查看详情" : str(t, "title"));
    // Tree/list folding never hides the independently selected task's detail pane.
    lowerModes->show();
    QSet<QString> path;
    QString ancestor = "task:" + (str(t, "worker_id").isEmpty() ? str(t, "controller_id") : str(t, "worker_id")) + ":" + selectedId;
    while (agentRows.contains(ancestor) && !path.contains(ancestor)) {
        path.insert(ancestor); auto *parent = agentRows.value(ancestor)->parent(); ancestor = parent ? parent->data(0, Qt::UserRole).toString() : QString();
    }
    for (auto it = agentRows.begin(); it != agentRows.end(); ++it) {
        it.value()->setData(0, Qt::UserRole + 2, path.contains(it.key()));
        it.value()->setBackground(0, it.key() == str(t, "worker_id") ? QBrush(QColor(Theme::selected)) : QBrush(Qt::NoBrush));
    }
    dependency->setGraph(taskModels, edgeModels, selectedId);
    if (t.isEmpty()) { description->setPlainText("选择任务或 Agent，查看执行记录和任务摘要。"); raw->clear(); renderTimeline(); return; }
    const QString statusHex = color(str(t, "status")).name();
    const QString ttype = str(t, "task_type");
    const QString typePill = ttype == "media" ? " <span class='pill media'>多模态媒体</span>"
                           : ttype == "hybrid" ? " <span class='pill hybrid'>混合任务</span>" : QString();
    QString body = "<div class='card'><span style='color:" + statusHex + ";font-weight:600;'>● " + statusName(str(t, "status")).toHtmlEscaped()
        + "</span>" + typePill + "<div class='sub'>" + str(t.value("phase").toObject(), "label").toHtmlEscaped()
        + "</div><div class='kv'>" + nextActionText(t).toHtmlEscaped() + "</div></div>";
    if (str(t, "next_action") == "human_approval")
        body += "<div><a href='approval:pending'>查看本任务的待审批请求</a></div>";
    const QString routing = "<div class='sec'><div class='secTitle'>路由与会话</div>"
        "<div class='kv'>主控：" + str(t, "controller_label").toHtmlEscaped() + "</div>"
        "<div class='kv'>执行器：<code>" + str(t, "executor").toHtmlEscaped() + "</code></div>"
        "<div class='kv'>执行父会话：" + (str(t, "native_parent_session_id").isEmpty() ? QString("未记录") : shortSession(str(t, "native_parent_session_id")).toHtmlEscaped()) + "</div>"
        "<div class='kv'>子会话：" + (str(t, "native_session_id").isEmpty() ? QString("未记录") : shortSession(str(t, "native_session_id")).toHtmlEscaped()) + "</div>"
        "<div class='kv'>执行尝试：" + QString::number(t.value("attempt_count").toInt()) + " 次</div></div>";
    if (!t.value("blocked_reason").isNull()) body += "<div class='warn'><b>阻塞原因：</b>" + str(t, "blocked_reason").toHtmlEscaped() + "</div>";
    const auto progress = liveProgressText(t);
    if (!progress.isEmpty()) body += "<div class='kv'>" + progress.toHtmlEscaped() + "</div>";
    QString dependencies;
    for (const auto &direction : {QString("upstream"), QString("downstream")}) {
        const auto ids = t.value(direction).toArray();
        if (ids.isEmpty()) continue;
        dependencies += "<div class='sec'><div class='secTitle'>" + QString(direction == "upstream" ? "前置依赖" : "后续任务") + "</div>";
        for (const auto &id : ids) dependencies += "<div class='kv'>" + link(id.toString(), tasksById) + " · " + statusName(str(tasksById.value(id.toString()), "status")) + "</div>";
        dependencies += "</div>";
    }
    bool focusResult = false;
    if (str(loadedDetail.value("task").toObject(), "task_id") == selectedId) {
        const auto taskObj = loadedDetail.value("task").toObject();
        for (const auto &value : loadedDetail.value("deliveries").toArray()) {
            const auto receipt = value.toObject();
            const auto delivery = receipt.value("delivery").toObject();
            const bool focused = !pendingDeliveryAnchor.isEmpty() && str(receipt, "attempt_id") == pendingDeliveryAnchor;
            focusResult |= focused;
            body += "<div class='sec'>" + QString(focused ? "<a name='selected-result'></a>" : "")
                + QString("<div class='secTitle'>交付结果 · 尝试 %1</div>").arg(receipt.value("seq").toInt())
                + "<div class='prose'>" + str(delivery, "summary").toHtmlEscaped().replace('\n', "<br>") + "</div>";
            const auto diff = str(delivery, "diff_stat");
            if (!diff.isEmpty()) body += "<div class='kv'>" + diff.toHtmlEscaped().replace('\n', "<br>") + "</div>";
            for (const auto &file : delivery.value("files").toArray())
                body += "<div class='kv'><code>" + file.toString().toHtmlEscaped() + "</code></div>";
            for (const auto &entry : delivery.value("checklist").toArray()) {
                const auto check = entry.toObject();
                body += QString("<div class='kv'>%1 · ").arg(check.value("ok").toBool() ? "通过" : "未通过")
                    + str(check, "item").toHtmlEscaped() + "</div>";
            }
            for (const auto &entry : delivery.value("commands").toArray()) {
                const auto command = entry.toObject();
                body += "<div class='kv'><code>" + str(command, "command").toHtmlEscaped() + "</code>";
                if (command.value("exit_code").isDouble())
                    body += QString(" · 退出码 %1").arg(command.value("exit_code").toInt());
                body += "</div>";
            }
            const auto artifacts = delivery.value("artifacts").toArray();
            if (!artifacts.isEmpty()) {
                body += "<div class='sec'><div class='secTitle'>多模态交付产物（" + QString::number(artifacts.size()) + "）</div>";
                for (const auto &v : artifacts) {
                    const auto art = v.toObject();
                    const QString kind = str(art, "kind");
                    const QString artPath = str(art, "path");
                    const QString fileUrl = QUrl::fromLocalFile(artPath).toString();
                    const QString dirUrl = QUrl::fromLocalFile(QFileInfo(artPath).absolutePath()).toString();
                    QStringList meta{kind.toUpper(), str(art, "mime_type")};
                    if (art.value("width").toInt() > 0 && art.value("height").toInt() > 0)
                        meta << QString("%1×%2").arg(art.value("width").toInt()).arg(art.value("height").toInt());
                    if (art.value("duration_seconds").toDouble() > 0)
                        meta << QString("%1s").arg(art.value("duration_seconds").toDouble(), 0, 'f', 1);
                    const qint64 bytes = static_cast<qint64>(art.value("size_bytes").toDouble());
                    meta << (bytes >= 1048576 ? QString("%1 MiB").arg(bytes / 1048576.0, 0, 'f', 2) : QString("%1 KiB").arg(qMax<qint64>(1, bytes / 1024)));
                    if (!str(art, "model_used").isEmpty()) meta << str(art, "model_used");
                    body += "<div class='artCard'><div class='artTitle'>" + str(art, "artifact_id").toHtmlEscaped() + "</div>"
                        "<div class='sub'>" + meta.join(" · ").toHtmlEscaped() + "</div>";
                    if (kind == "image" && QFileInfo::exists(artPath)) {
                        body += "<div style='margin:6px 0;'><a href=\"" + fileUrl.toHtmlEscaped() + "\"><img src=\"" + fileUrl.toHtmlEscaped() + "\" width=\"236\"/></a></div>";
                    }
                    body += "<div class='artActions'><a href=\"" + fileUrl.toHtmlEscaped() + "\">打开原文件</a> &nbsp;·&nbsp; <a href=\"" + dirUrl.toHtmlEscaped() + "\">打开目录</a></div></div>";
                }
                body += "</div>";
            }
            body += "</div>";
        }
        body += "<div class='sec'><div class='secTitle'>任务内容</div><div class='prose'>"
            + str(taskObj, "description").toHtmlEscaped().replace('\n', "<br>") + "</div>";
        for (const auto &key : {QString("scope"), QString("out_of_scope")}) {
            const auto content = taskObj.value(key).toString();
            if (!content.isEmpty()) body += QString("<div class='kv'>%1 · ").arg(key == "scope" ? "范围" : "不在范围内")
                + content.toHtmlEscaped().replace('\n', "<br>") + "</div>";
        }
        body += "</div>";
        const auto reviews = loadedDetail.value("reviews").toArray();
        if (!reviews.isEmpty()) body += "<div class='sec'><div class='secTitle'>最新审查</div><div class='kv'>" + str(reviews.last().toObject(), "status").toHtmlEscaped() + " · " + str(reviews.last().toObject(), "reviewer_ref").toHtmlEscaped() + "</div></div>";
        const auto criteria = taskObj.value("acceptance_criteria").toArray();
        if (!criteria.isEmpty()) {
            body += "<div class='sec'><div class='secTitle'>验收条件</div>";
            for (const auto &c : criteria) body += "<div class='kv'>• " + c.toString().toHtmlEscaped() + "</div>";
            body += "</div>";
        }
    }
    body += dependencies + routing;
    const int scroll = description->verticalScrollBar()->value();
    description->setHtml(
        "<html><style>"
        "body{color:#f0f0f0;font-size:13px;line-height:1.45;}"
        "a{color:#69b1ff;text-decoration:none;}"
        "code{color:#91caff;font-family:'Cascadia Mono';font-size:12px;}"
        ".card{background:#1f1f1f;border:1px solid #303030;border-radius:8px;padding:10px;margin-bottom:10px;}"
        ".artCard{background:#1b1b1b;border:1px solid #333333;border-radius:8px;padding:8px;margin-top:6px;}"
        ".artTitle{font-weight:600;color:#f0f0f0;margin-bottom:2px;}"
        ".artActions{margin-top:4px;font-size:12px;}"
        ".sec{border-top:1px solid #262626;padding-top:8px;margin-top:8px;}"
        ".secTitle{color:#a6a6a6;font-size:12px;font-weight:600;margin-bottom:4px;}"
        ".sub{color:#a6a6a6;font-size:12px;margin-top:2px;}"
        ".kv{color:#d9d9d9;margin:2px 0;}"
        ".prose{color:#e6e6e6;}"
        ".warn{background:#2c2214;border:1px solid #5c4318;border-radius:6px;padding:8px;color:#ffd666;margin:8px 0;}"
        ".pill{font-size:11px;padding:1px 6px;border-radius:6px;margin-left:4px;}"
        ".media{background:#261a36;color:#d3adf7;}"
        ".hybrid{background:#142b2b;color:#87e8de;}"
        "</style><body>" + body + "</body></html>");
    description->verticalScrollBar()->setValue(scroll); renderTimeline();
    if (str(loadedDetail.value("task").toObject(), "task_id") != selectedId) {
        raw->setPlainText("正在读取任务详情…");
        return;
    }
    if (raw->toPlainText().isEmpty()) raw->setPlainText(json(loadedDetail));
    if (focusResult) {
        pendingDeliveryAnchor.clear();
        description->scrollToAnchor("selected-result");
    }
}
void Workbench::setTaskDetail(const QJsonObject &value) {
    if (str(value.value("task").toObject(), "task_id") != selectedId || loadedDetail == value) return;
    loadedDetail = value;
    const auto snapshot = json(value); if (raw->toPlainText() != snapshot) { const int scroll = raw->verticalScrollBar()->value(); raw->setPlainText(snapshot); raw->verticalScrollBar()->setValue(scroll); }
    renderSelection();
}

void Workbench::updateTranscriptAttempts() {
    const auto attempts = str(loadedDetail.value("task").toObject(), "task_id") == selectedId
        ? loadedDetail.value("attempts").toArray() : QJsonArray{};
    const auto newest = attempts.isEmpty() ? QString() : str(attempts.last().toObject(), "attempt_id");
    if (transcriptTask == selectedId && newestTranscriptAttempt == newest
            && transcriptAttempts->count() == attempts.size()
            && (pinnedAttempt.isEmpty() || transcriptAttempts->currentData().toString() == pinnedAttempt)) return;
    const auto previous = transcriptTask == selectedId ? transcriptAttempts->currentData().toString() : QString();
    const bool followNewest = previous.isEmpty() || previous == newestTranscriptAttempt;
    transcriptTask = selectedId;
    newestTranscriptAttempt = newest;
    {
        QSignalBlocker blocker(transcriptAttempts);
        transcriptAttempts->clear();
        for (qsizetype i = attempts.size(); i > 0; --i) {
            const auto attempt = attempts.at(i - 1).toObject();
            const auto id = str(attempt, "attempt_id");
            transcriptAttempts->addItem(QString("尝试 %1 · %2").arg(attempt.value("seq").toInt())
                .arg(str(attempt, "executor_ref")), id);
        }
        if (!pinnedAttempt.isEmpty()) transcriptAttempts->setCurrentIndex(transcriptAttempts->findData(pinnedAttempt));
        else if (!followNewest) {
            const int index = transcriptAttempts->findData(previous);
            if (index >= 0) transcriptAttempts->setCurrentIndex(index);
        }
    }
    if (!pinnedAttempt.isEmpty() && transcriptAttempts->currentIndex() < 0) {
        transcriptHasReplies = false;
        transcriptText->setPlainText(attempts.isEmpty() ? "正在读取所选尝试…" : "任务详情中未找到所选尝试。");
        return;
    }
    if (previous != transcriptAttempts->currentData().toString() || newest.isEmpty()) {
        transcriptHasReplies = false;
        transcriptText->setPlainText(newest.isEmpty() ? "选择有执行尝试的任务以查看消息。" : "正在读取本次尝试的消息…");
    }
    if (transcriptRequested && !visibleTranscriptAttempt().isEmpty()) transcriptRequested();
}

QString Workbench::visibleTranscriptAttempt() const {
    return transcriptPane->isVisible() ? transcriptAttempts->currentData().toString() : QString();
}

void Workbench::openAttempt(const QString &task, const QString &attempt) {
    if (!tasksById.contains(task)) return;
    pinnedTask = task;
    pinnedAttempt = attempt;
    openTask(task);
    inspectTranscript(attempt);
}

void Workbench::inspectTranscript(const QString &attempt) {
    if (compact) lowerTabs->setCurrentWidget(relationPane);
    activityTabs->setCurrentWidget(transcriptPane);
    const int index = transcriptAttempts->findData(attempt);
    if (index >= 0) transcriptAttempts->setCurrentIndex(index);
    taskPaneScroll->ensureWidgetVisible(lowerModes, 0, 8);
}

void Workbench::setTranscript(const QJsonObject &value) {
    if (str(value, "task_id") != selectedId || str(value, "attempt_id") != visibleTranscriptAttempt()) return;
    const QMap<QString, QString> names{{"prepared", "准备发送"}, {"dispatch", "派发正文"},
        {"intermediate", "中间回复"}, {"final", "最终回复"}, {"delivery", "结构化交付"}};
    QStringList sections;
    bool hasReplies = false;
    for (const auto &item : value.value("messages").toArray()) {
        const auto message = item.toObject();
        const auto kind = str(message, "kind");
        hasReplies |= kind == "intermediate" || kind == "final" || kind == "delivery";
        QString heading = str(message, "source") + " · " + names.value(kind, kind);
        const auto stamp = message.value("time");
        const auto time = stamp.isDouble() ? QDateTime::fromMSecsSinceEpoch(qint64(stamp.toDouble()))
            : QDateTime::fromString(stamp.toString(), Qt::ISODateWithMs);
        if (time.isValid()) heading += " · " + time.toLocalTime().toString("MM-dd HH:mm:ss");
        sections << heading + "\n" + str(message, "text");
    }
    if (sections.isEmpty()) sections << "本次尝试尚无已关联的消息。";
    if (value.value("limited").toBool()) sections << "本次读取已达到消息大小上限。";
    const auto content = sections.join("\n\n");
    if (transcriptText->toPlainText() == content) return;
    const QSignalBlocker blocker(transcriptText);
    auto *bar = transcriptText->verticalScrollBar();
    const int scroll = bar->value();
    const bool wasAtEnd = bar->maximum() > 0 && scroll == bar->maximum();
    const bool firstReply = !transcriptHasReplies && hasReplies;
    transcriptHasReplies = hasReplies;
    transcriptText->setPlainText(content);
    bar->setValue(wasAtEnd || firstReply ? bar->maximum() : scroll);
}

void Workbench::renderTimeline() {
    const auto task = tasksById.value(selectedId);
    const auto detail = str(loadedDetail.value("task").toObject(), "task_id") == selectedId ? loadedDetail : QJsonObject{};
    const auto signature = QJsonDocument(QJsonObject{{"task", task}, {"detail", detail}}).toJson(QJsonDocument::Compact);
    if (signature == timelineSignature) return;
    timelineSignature = signature;
    const int scroll = timelineHost->property("taskId").toString() == selectedId ? timelineScroll->verticalScrollBar()->value() : 0;
    timelineHost->setProperty("taskId", selectedId);
    while (auto *item = timelineLayout->takeAt(0)) { delete item->widget(); delete item; }
    auto timestamp = [](const QJsonValue &value) {
        QDateTime time;
        if (value.isDouble()) time = QDateTime::fromSecsSinceEpoch(qint64(value.toDouble()));
        else { time = QDateTime::fromString(value.toString(), Qt::ISODateWithMs); if (!time.isValid()) time = QDateTime::fromString(value.toString(), Qt::ISODate); }
        return time.isValid() ? time.toLocalTime().toString("MM-dd HH:mm") : QString("时间未记录");
    };
    auto event = [this, &timestamp](const QString &title, const QString &text, const QJsonValue &time, bool completed) {
        auto *row = new QWidget; row->setObjectName("timelineEvent"); auto *layout = new QHBoxLayout(row);
        layout->setContentsMargins(8, 18, 10, 18); layout->setSpacing(14);
        auto *icon = new QLabel; icon->setFixedSize(20, 20); icon->setPixmap(Theme::icon(completed ? "check-circle" : "clock-circle").pixmap(16, 16)); layout->addWidget(icon, 0, Qt::AlignTop);
        auto *body = new QVBoxLayout; body->setSpacing(8);
        auto *head = new QHBoxLayout; head->addWidget(label(title, "timelineHeading"), 1); head->addWidget(label(timestamp(time), "muted")); body->addLayout(head);
        auto *content = label(text, "muted"); content->setWordWrap(true); content->setTextInteractionFlags(Qt::TextSelectableByMouse); body->addWidget(content);
        layout->addLayout(body, 1); timelineLayout->addWidget(row);
    };
    if (task.isEmpty()) {
        event("暂无执行记录", "选择左侧任务，查看实际计划、派发、交付与主控验收记录。", {}, false);
    } else {
        event("计划", "已记录任务目标与验收条件。", detail.value("task").toObject().value("created_at").isString() ? detail.value("task").toObject().value("created_at") : task.value("created_at"), true);
        if (detail.isEmpty()) {
            event("读取执行记录", "正在读取所选任务的尝试、交付和验收；当前状态：" + statusName(str(task, "status")), {}, false);
        } else {
            for (const auto &value : detail.value("attempts").toArray()) {
                const auto attempt = value.toObject();
                const auto runtime = QJsonDocument::fromJson(str(attempt, "runtime_json").toUtf8()).object();
                const auto dispatch = str(runtime, "dispatch_state");
                const bool delivered = dispatch == "delivered" || (dispatch.isEmpty() && !str(attempt, "dispatch_ref").isEmpty());
                const auto phase = delivered ? "已派发" : dispatch == "not_delivered" ? "派发失败" : "派发未确认";
                event(QString("%1 · 尝试 %2").arg(phase).arg(attempt.value("seq").toInt()),
                    str(attempt, "executor_ref") + " · " + statusName(str(attempt, "status")), attempt.value("created_at"), delivered);
            }
            const auto runtime = detail.value("runtime").toObject();
            if (!detail.value("attempts").toArray().isEmpty()) {
                QString text = "最近观测：" + statusName(str(task, "status"));
                const auto progress = liveProgressText(task);
                if (!progress.isEmpty()) text += " · " + progress;
                if (runtime.contains("drained")) text += runtime.value("drained").toBool() ? " · 原生执行已排空" : " · 尚未确认排空";
                event("原生执行", text, runtime.value("native_progress").toObject().value("last_event_at"), runtime.value("drained").toBool());
            }
            const auto deliveries = detail.value("deliveries").toArray();
            for (qsizetype i = deliveries.size(); i > 0; --i) {
                const auto receipt = deliveries.at(i - 1).toObject();
                event(QString("交付 · 尝试 %1").arg(receipt.value("seq").toInt()),
                    str(receipt.value("delivery").toObject(), "summary"), receipt.value("received_at"), true);
            }
            for (const auto &value : detail.value("reviews").toArray()) {
                const auto review = value.toObject(); const auto status = str(review, "status");
                event("主控验收", (status == "accepted" || status == "accept" || status == "passed" ? QString("验收通过") : statusName(status))
                    + " · " + str(review, "reviewer_ref"), review.value("updated_at"), status == "accepted" || status == "accept" || status == "passed");
            }
            if (detail.value("attempts").toArray().isEmpty()) event("等待派发", str(task.value("phase").toObject(), "label"), {}, false);
        }
    }
    auto *note = label("时间来自账本或原生事件；缺失时间不推测。工具明细与完整会话 ID 可在原始记录中查看。", "muted"); note->setWordWrap(true);
    timelineLayout->addWidget(note); timelineLayout->addStretch(); timelineScroll->verticalScrollBar()->setValue(scroll);
}
QJsonObject Workbench::inspectInteractions() {
    const QString original = selectedId;
    const int originalWidth = split->sizes().value(0);
    const QString originalScope = scopeId;
    findChild<QToolButton *>("agentPaneCollapse")->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    const bool hidden = agentPane->isHidden() && !agentToggle->isChecked() && agentToggle->isVisible();
    // Refresh must not reopen the panel or lose selection/scope.
    renderAgents();
    const bool hiddenRetained = agentPane->isHidden() && selectedId == original && scopeId == originalScope;
    agentToggle->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    const bool collapseOk = hidden && hiddenRetained && !agentPane->isHidden() && agentToggle->isChecked() && agentToggle->isHidden()
        && qAbs(split->sizes().value(0) - originalWidth) <= 2;
    int parentLinks = 0; bool allExpanded = true;
    for (auto *row : agentRows) { if (row->parent()) ++parentLinks; if (row->childCount() && !row->isExpanded()) allExpanded = false; }
    bool agentFilter = true;
    for (const auto &v : agentModels) {
        const auto n = v.toObject(); const auto id = str(n, "id");
        if (str(n, "kind") == "worker" && agentRows.contains(id)) {
            agents->setCurrentItem(agentRows.value(id)); agentFilter = cards.size() == agentRows.value(id)->data(0, Qt::UserRole + 1).toList().size(); break;
        }
    }
    bool treeSearch = true;
    if (agents->topLevelItemCount()) {
        agentSearch->setText("__no_matching_agent__");
        for (int i = 0; i < agents->topLevelItemCount(); ++i) treeSearch &= agents->topLevelItem(i)->isHidden();
        agentSearch->clear();
        for (int i = 0; i < agents->topLevelItemCount(); ++i) treeSearch &= !agents->topLevelItem(i)->isHidden();
    }
    resetScope(); search->setText("__no_matching_task__"); const bool emptyFilter = cards.isEmpty() && !empty->isHidden();
    bool latestDispatchRevealsTask = dispatchRow->isHidden();
    const int previousLowerTab = lowerTabs->currentIndex();
    if (!latestDispatchId.isEmpty()) {
        showDispatch->click();
        latestDispatchRevealsTask = selectedId == latestDispatchId && cards.contains(latestDispatchId)
            && (!compact || lowerTabs->currentWidget() == inspectorPane);
    }
    lowerTabs->setCurrentIndex(previousLowerTab);
    search->clear();
    if (!original.isEmpty()) selectTask(original, true);
    const auto before = selectedId; setState(state); const bool retained = selectedId == before;
    bool graphClick = true;
    const auto neighbors = tasksById.value(original).value("upstream").toArray();
    if (!neighbors.isEmpty()) {
        const int previousTab = activityTabs->currentIndex(); activityTabs->setCurrentIndex(2);
        QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents); dependency->fit();
        const auto neighbor = neighbors.first().toString();
        for (auto *node : dependency->scene()->items()) {
            if (node->data(1) != "node" || node->data(0).toString() != neighbor) continue;
            const QPointF point = dependency->mapFromScene(node->sceneBoundingRect().center());
            QMouseEvent press(QEvent::MouseButtonPress, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
            QMouseEvent release(QEvent::MouseButtonRelease, point, point, Qt::LeftButton, Qt::NoButton, Qt::NoModifier);
            QApplication::sendEvent(dependency->viewport(), &press); QApplication::sendEvent(dependency->viewport(), &release);
            graphClick = selectedId == neighbor; break;
        }
        selectTask(original, true);
        activityTabs->setCurrentIndex(previousTab);
    }
    cardLayout->activate(); QCoreApplication::sendPostedEvents(nullptr, QEvent::LayoutRequest);
    if (cards.contains(original)) cardScroll->ensureWidgetVisible(cards.value(original), 10, 10);
    bool noOverlap = true, contentFits = true, namesElide = true, actionLabelsFit = true;
    for (auto *action : {editBinding, copyDispatch, showDispatch, showApproval, showDelivery}) {
        if (!action->isVisibleTo(onboardingCard)) continue;
        actionLabelsFit &= action->width() >= action->sizeHint().width() && action->height() >= action->sizeHint().height()
            && onboardingCard->rect().contains(QRect(action->mapTo(onboardingCard, QPoint()), action->size()));
    }
    int elidedNames = 0;
    const auto widgets = cards.values();
    for (int i = 0; i < widgets.size(); ++i) {
        for (int j = i + 1; j < widgets.size(); ++j) if (widgets[i]->geometry().intersects(widgets[j]->geometry())) noOverlap = false;
        for (auto *child : widgets[i]->findChildren<QLabel *>()) {
            if (child->isHidden()) continue;
            if (!widgets[i]->rect().contains(QRect(child->mapTo(widgets[i], QPoint()), child->size()))) contentFits = false;
            if (const auto *name = dynamic_cast<ElidedLabel *>(child)) {
                if (name->wordWrap() || name->text().contains('\n') || name->toolTip().isEmpty() || name->accessibleName() != name->fullValue()) namesElide = false;
                if (name->fontMetrics().horizontalAdvance(name->fullValue().simplified()) > name->contentsRect().width()) {
                    ++elidedNames;
                    if (!name->text().endsWith(QChar(0x2026))) namesElide = false;
                }
            }
        }
    }
    int taskNodes = 0; for (auto *row : agentRows) if (row->data(0, Qt::UserRole + 3).toString() == "task") ++taskNodes;
    return {{"agent_nodes", agentRows.size() - taskNodes}, {"task_nodes", taskNodes}, {"visible_tasks", cards.size()}, {"task_count", taskModels.size()},
        {"selected_task", selectedId}, {"dependency_nodes", dependency->nodeCount()}, {"dependency_edges", dependency->edgeCount()},
        {"agent_filter_ok", agentFilter}, {"search_empty_ok", emptyFilter}, {"selection_retained", retained}, {"columns", columnCount},
        {"latest_dispatch_reveals_task", latestDispatchRevealsTask},
        {"workbench_action_labels_fit", actionLabelsFit},
        {"bound_chat_visible", (boundChatId.isEmpty() || dispatchExecutor.isEmpty()) ? copyDispatch->isHidden() :
            !copyDispatch->isHidden() && controllerBinding->fullValue().contains(boundChatId)},
        {"graph_click_ok", graphClick}, {"card_overlap_free", noOverlap}, {"card_content_fits", contentFits}, {"compact", compact},
        {"agent_collapse_ok", collapseOk}, {"agent_tree_links", parentLinks},
        {"agent_tree_default_expanded", allExpanded}, {"agent_tree_lines_preserved", !agents->itemsExpandable() && !agents->expandsOnDoubleClick()},
        {"single_line_names_ok", namesElide}, {"elided_name_count", elidedNames},
        {"compact_task_switcher", cardScroll->height() <= 120},
        {"timeline_selected_task_matches", timelineHost->property("taskId").toString() == selectedId},
        {"activity_tabs_available", activityTabs->count() == 4}, {"agent_tree_search_ok", treeSearch},
        {"selected_task_in_switcher_view", !cards.contains(original) || cardScroll->viewport()->rect().intersects(
            QRect(cards.value(original)->mapTo(cardScroll->viewport(), QPoint()), cards.value(original)->size()))}};
}

QJsonObject Workbench::inspectHierarchy(const QString &captureDirectory) {
    const auto snapshot = state; const auto savedFold = collapsedNodes; const bool savedDirect = directTasksVisible;
    const QString original = selectedId, savedScope = scopeId; const int savedDepth = treeDepth->currentIndex();
    auto settle = []() { QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents); };
    auto depth = [this, &settle](int value) { treeDepth->setCurrentIndex(value); setHierarchyDepth(value); settle(); };
    bool singleClickFilters = true, doubleClickOnce = true, detailRetained = true, headerAnchored = true;
    auto doubleClickFold = [this, &settle, &singleClickFilters, &doubleClickOnce, &detailRetained, &headerAnchored](const QString &id) {
        auto *row = agentRows.value(id, nullptr); if (!row) return;
        agents->scrollToItem(row); settle();
        row = agentRows.value(id, nullptr); if (!row) { doubleClickOnce = false; return; }
        const QPointF point = agents->visualItemRect(row).center();
        const bool expanded = row->isExpanded();
        const QString selectedBefore = selectedId;
        QMouseEvent press(QEvent::MouseButtonPress, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
        QMouseEvent release(QEvent::MouseButtonRelease, point, point, Qt::LeftButton, Qt::NoButton, Qt::NoModifier);
        QApplication::sendEvent(agents->viewport(), &press); QApplication::sendEvent(agents->viewport(), &release);
        row = agentRows.value(id, nullptr);
        singleClickFilters &= scopeId == id && row && row->isExpanded() == expanded;
        // A live status refresh may replace the model between the two clicks.
        renderAgents(); settle();
        QMouseEvent doubleClick(QEvent::MouseButtonDblClick, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
        QApplication::sendEvent(agents->viewport(), &doubleClick); QApplication::sendEvent(agents->viewport(), &release); settle();
        row = agentRows.value(id, nullptr);
        doubleClickOnce &= row && row->isExpanded() != expanded;
        detailRetained &= lowerModes->isVisibleTo(this) && selectedId == selectedBefore
            && timelineHost->property("taskId").toString() == selectedBefore;
        headerAnchored &= selectionTitle->mapTo(this, QPoint()).y() <= 8
            && lowerModes->height() >= 150;
    };
    auto capture = [this, &settle, &captureDirectory](const QString &name) { settle(); window()->grab().save(captureDirectory + "/" + name + ".png"); };
    auto tasksHidden = [this]() {
        for (auto *row : agentRows) if (row->data(0, Qt::UserRole + 3).toString() == "task" && !agents->visualItemRect(row).isEmpty()) return false;
        return true;
    };
    QJsonObject result;
    resetScope(); depth(0);
    QString worker, controller;
    for (const auto &value : taskModels) {
        const auto task = value.toObject();
        if (!str(task, "worker_id").isEmpty()) { worker = str(task, "worker_id"); controller = str(task, "controller_id"); break; }
    }
    result.insert("fold_scenario_has_session", !worker.isEmpty());
    bool workerFold = true, rootFold = true, refreshRetains = true, nestedRetains = true, keyboard = true, summaryExpand = true;
    if (!worker.isEmpty()) {
        auto *nativeRow = agentRows.value(worker);
        nativeRow->setExpanded(false); settle();
        renderAgents(); settle();
        result.insert("native_fold_retained_on_refresh", !agentRows.value(worker)->isExpanded() && groupCards.contains(worker));
        agents->setFolded(agentRows.value(worker), false); settle();
        agents->setCurrentItem(agentRows.value(worker));
        doubleClickFold(worker);
        workerFold = !agentRows.value(worker)->isExpanded() && groupCards.contains(worker);
        for (const auto &id : agentsById.value(worker).value("task_ids").toArray()) workerFold &= !cards.contains(id.toString());
        capture("child-tasks-collapsed");
        groupCards.value(worker)->click(); settle();
        summaryExpand = agentRows.value(worker)->isExpanded() && !groupCards.contains(worker);
        doubleClickFold(worker);
        auto refreshed = state; auto projection = refreshed.value("workbench").toObject(); projection.insert("_smoke_refresh", 1); refreshed.insert("workbench", projection);
        setState(refreshed); settle(); refreshRetains = collapsedNodes.contains(worker) && !agentRows.value(worker)->isExpanded() && groupCards.contains(worker);
        doubleClickFold(controller); rootFold = !agentRows.value(controller)->isExpanded() && groupCards.contains(controller) && !groupCards.contains(worker);
        projection.insert("_smoke_refresh", 2); refreshed.insert("workbench", projection); setState(refreshed); settle();
        refreshRetains &= !agentRows.value(controller)->isExpanded() && scopeId == controller && groupCards.contains(controller);
        capture("controller-collapsed");
        doubleClickFold(controller); nestedRetains = !agentRows.value(worker)->isExpanded() && groupCards.contains(worker);
        agents->setCurrentItem(agentRows.value(worker));
        QKeyEvent right(QEvent::KeyPress, Qt::Key_Right, Qt::NoModifier); QApplication::sendEvent(agents, &right);
        keyboard = agentRows.value(worker)->isExpanded(); resetScope();
    }
    depth(1); const bool agentsOnly = cards.isEmpty() && tasksHidden(); capture("agents-only");
    bool unassignedExpand = true;
    for (const auto &value : taskModels) {
        const auto task = value.toObject(); if (!str(task, "worker_id").isEmpty()) continue;
        const auto id = str(task, "controller_id");
        if (groupCards.contains(id)) { groupCards.value(id)->click(); settle(); unassignedExpand = cards.contains(str(task, "task_id")); }
        break;
    }
    depth(2); const bool controllersOnly = cards.isEmpty() && tasksHidden() && groupCards.size() == agents->topLevelItemCount(); capture("controllers-only");
    depth(0); const bool restored = cards.size() == taskModels.size() && selectedId == original;
    bool independent = true, incomingPresets = true;
    if (!controller.isEmpty() && !taskModels.isEmpty()) {
        auto synthetic = snapshot; auto projection = synthetic.value("workbench").toObject();
        auto nodes = projection.value("agents").toArray(), tasks = projection.value("tasks").toArray();
        auto peerTask = tasks.first().toObject(); peerTask.insert("task_id", "smoke-peer-task"); peerTask.insert("controller_id", "controller:smoke-peer"); peerTask.insert("worker_id", "attempt:smoke-peer");
        peerTask.insert("title", "第二主控的独立任务（仅界面夹具）");
        nodes.append(QJsonObject{{"id", "controller:smoke-peer"}, {"kind", "controller"}, {"label", str(agentsById.value(controller), "label")}, {"session_id", "session-ui-peer"},
            {"latest", true}, {"task_ids", QJsonArray{"smoke-peer-task"}}});
        nodes.append(QJsonObject{{"id", "attempt:smoke-peer"}, {"kind", "worker"}, {"parent_id", "controller:smoke-peer"}, {"host", "dsh"}, {"session_id", "session-smoke-peer"},
            {"label", "界面夹具"}, {"latest", true}, {"task_ids", QJsonArray{"smoke-peer-task"}}});
        auto repeated = nodes.last().toObject(); repeated.insert("id", "attempt:smoke-peer-repeat"); nodes.append(repeated);
        const QString peerSession = "session:controller:smoke-peer:dsh:session-smoke-peer";
        tasks.append(peerTask); projection.insert("agents", nodes); projection.insert("tasks", tasks); synthetic.insert("workbench", projection);
        depth(1); setState(synthetic); settle();
        incomingPresets = !agentRows.value(peerSession)->isExpanded() && groupCards.contains(peerSession) && cards.isEmpty();
        setState(snapshot); depth(2); setState(synthetic); settle();
        incomingPresets &= !agentRows.value("controller:smoke-peer")->isExpanded() && groupCards.contains("controller:smoke-peer") && cards.isEmpty();
        depth(0);
        result.insert("same_session_attempts_grouped", agentRows.value(peerSession)->childCount() == 1
            && agentRows.value("controller:smoke-peer")->childCount() == 1);
        result.insert("same_name_controllers_distinguished", agentRows.value(controller)->text(0).section('\n', 0, 0)
            != agentRows.value("controller:smoke-peer")->text(0).section('\n', 0, 0));
        doubleClickFold(controller); resetScope(); settle(); independent = cards.contains("smoke-peer-task") && groupCards.contains(controller);
        doubleClickFold(peerSession); resetScope(); settle(); independent &= !cards.contains("smoke-peer-task") && groupCards.contains(peerSession) && groupCards.contains(controller);
        doubleClickFold(controller); resetScope(); settle(); independent &= !groupCards.contains(controller) && groupCards.contains(peerSession);
        result.insert("multi_controller_scenario", "synthetic view only; ledger unchanged");
    } else result.insert("multi_controller_scenario", "not applicable to empty or unassigned-only input");
    collapsedNodes = savedFold; directTasksVisible = savedDirect; scopeId = savedScope; selectedId = original;
    { QSignalBlocker blocker(treeDepth); treeDepth->setCurrentIndex(savedDepth); }
    setState(snapshot); renderAgents(); renderCards(); renderSelection(); settle();
    bool sessionHierarchy = true;
    for (auto *row : agentRows) {
        const auto kind = row->data(0, Qt::UserRole + 3).toString();
        if (kind == "worker") sessionHierarchy &= row->parent() && row->parent()->data(0, Qt::UserRole + 3) == "controller";
        if (kind == "task") for (int i = 0; i < row->childCount(); ++i) sessionHierarchy = false;
        sessionHierarchy &= kind != "native_parent";
    }
    result.insert("session_hierarchy_has_no_attempt_level", sessionHierarchy);
    result.insert("single_click_filters_without_folding", singleClickFilters);
    result.insert("double_click_toggles_once", doubleClickOnce);
    result.insert("fold_keeps_selected_task_details", detailRetained);
    result.insert("fold_keeps_header_at_top", headerAnchored);
    result.insert("worker_tasks_fold", workerFold); result.insert("controller_group_fold", rootFold);
    result.insert("fold_retained_on_refresh", refreshRetains); result.insert("nested_fold_retained", nestedRetains);
    result.insert("keyboard_expand", keyboard); result.insert("agents_only_view", agentsOnly); result.insert("controllers_only_view", controllersOnly);
    result.insert("expand_restores_tasks_and_selection", restored); result.insert("multiple_controllers_independent", independent);
    result.insert("summary_card_expands_tasks", summaryExpand); result.insert("unassigned_tasks_can_expand", unassignedExpand);
    result.insert("new_agents_follow_selected_depth", incomingPresets);
    return result;
}
