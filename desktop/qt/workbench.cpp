#include "workbench.h"
#include "theme.h"
#include <cmath>

namespace {
QString str(const QJsonObject &o, const char *key) { return o.value(QLatin1String(key)).toString(); }
QString json(const QJsonValue &v) {
    return QString::fromUtf8(v.isArray() ? QJsonDocument(v.toArray()).toJson(QJsonDocument::Indented)
                                        : QJsonDocument(v.toObject()).toJson(QJsonDocument::Indented));
}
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
}
bool AgentTree::canFold(const QModelIndex &index) {
    const auto kind = index.data(Qt::UserRole + 3).toString();
    return (kind == "controller" || kind == "worker") && index.model()->rowCount(index) > 0;
}
void AgentTree::setFolded(QTreeWidgetItem *item, bool folded) {
    if (!item || !canFold(indexFromItem(item))) return;
    item->setExpanded(!folded);
    if (foldChanged) foldChanged(item->data(0, Qt::UserRole).toString(), folded);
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
        positions[id] = QPointF(levels[id] * 222, rows[levels[id]]++ * 92);
    }
    for (const auto &v : edges) {
        const auto e = v.toObject(); const auto from = str(e, "from_task"), to = str(e, "to_task");
        if (!positions.contains(from) || !positions.contains(to)) continue;
        const QPointF a = positions[from] + QPointF(174, 36), b = positions[to] + QPointF(0, 36);
        QPainterPath path(a); path.cubicTo(a + QPointF(26, 0), b - QPointF(26, 0), b);
        const bool hard = str(e, "edge_type") == "blocks";
        auto *line = graphScene.addPath(path, QPen(QColor(hard ? "#a6a6a6" : "#767676"), 1.6, hard ? Qt::SolidLine : Qt::DashLine));
        line->setData(1, "edge"); line->setToolTip(hard ? "前置依赖" : "软依赖");
        graphScene.addPolygon(QPolygonF{b, b + QPointF(-7, -4), b + QPointF(-7, 4)}, Qt::NoPen, QColor("#a6a6a6"));
    }
    for (auto it = positions.begin(); it != positions.end(); ++it) {
        const auto t = byId.value(it.key()); const auto status = str(t, "status"); const bool chosen = it.key() == focus;
        auto *rect = graphScene.addRect(QRectF(it.value(), QSizeF(174, 72)), QPen(chosen ? QColor(Theme::selectionBorder) : QColor(Theme::border), chosen ? 1.5 : 1), QBrush(chosen ? QColor(Theme::selected) : QColor(Theme::elevated)));
        rect->setData(0, it.key()); rect->setData(1, "node"); rect->setFlag(QGraphicsItem::ItemIsFocusable);
        rect->setToolTip(str(t, "title") + "\n" + it.key() + "\n" + statusName(status));
        auto *title = new QGraphicsTextItem(rect); title->setFont(QFont("Microsoft YaHei UI", 10));
        title->setPlainText(QFontMetrics(title->font()).elidedText(str(t, "title"), Qt::ElideRight, 154));
        title->setToolTip(str(t, "title")); title->setDefaultTextColor(QColor(Theme::text)); title->setPos(it.value() + QPointF(6, 2));
        // The title belongs to the rectangle, whose scene coordinates are already absolute.
        title->setTextInteractionFlags(Qt::NoTextInteraction); title->setAcceptedMouseButtons(Qt::NoButton);
        auto *state = new QGraphicsSimpleTextItem(statusName(status), rect); state->setBrush(color(status)); state->setFont(QFont("Microsoft YaHei UI", 9)); state->setPos(it.value() + QPointF(10, 49));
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
    split->setChildrenCollapsible(false); split->addWidget(agentPane);
    auto *right = new QWidget; auto *rightLayout = new QVBoxLayout(right); rightLayout->setContentsMargins(0, 0, 0, 0); rightLayout->setSpacing(10);
    auto *header = new QVBoxLayout; header->setSpacing(4);
    selectionTitle->setObjectName("taskHeading"); selectionTitle->setFixedHeight(32); header->addWidget(selectionTitle);
    selectionMeta->setObjectName("muted"); selectionMeta->setFixedHeight(22); header->addWidget(selectionMeta); rightLayout->addLayout(header); rightLayout->addLayout(toolbar);
    scopeLabel->setObjectName("paneTitle"); scopeLabel->setFixedHeight(24); rightLayout->addWidget(scopeLabel);
    cardScroll->setWidgetResizable(true); cardScroll->setFrameShape(QFrame::NoFrame);
    cardScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAsNeeded); cardScroll->setVerticalScrollBarPolicy(Qt::ScrollBarAlwaysOff); cardScroll->setFixedHeight(120);
    cardHost->setLayout(cardLayout); cardLayout->setContentsMargins(0, 0, 0, 6); cardLayout->setSpacing(8); cardLayout->setAlignment(Qt::AlignLeft | Qt::AlignTop);
    cardScroll->setWidget(cardHost); cardScroll->viewport()->installEventFilter(this); rightLayout->addWidget(cardScroll);
    empty->setObjectName("emptyState"); empty->setWordWrap(true); empty->setAlignment(Qt::AlignCenter); rightLayout->addWidget(empty); empty->hide();
    lowerSplit->setChildrenCollapsible(false);
    timelineHost->setObjectName("timelineHost"); timelineHost->setLayout(timelineLayout); timelineLayout->setContentsMargins(4, 8, 10, 8); timelineLayout->setSpacing(0); timelineLayout->setAlignment(Qt::AlignTop);
    timelineScroll->setObjectName("taskTimeline"); timelineScroll->setWidgetResizable(true); timelineScroll->setFrameShape(QFrame::NoFrame); timelineScroll->setWidget(timelineHost);
    timelineScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff); timelineScroll->setAccessibleName("所选任务执行时间线");
    auto *graphBody = new QWidget; auto *graphLayout = new QVBoxLayout(graphBody); graphLayout->setContentsMargins(0, 8, 0, 0); graphLayout->setSpacing(6);
    auto *fitButton = new QPushButton("适应"); fitButton->setAccessibleName("缩放以显示当前任务的上下游");
    auto *graphTools = new QHBoxLayout; graphTools->addWidget(label("前置 → 后续 · 点击切换", "muted"), 1); graphTools->addWidget(fitButton); graphLayout->addLayout(graphTools); graphLayout->addWidget(dependency, 1);
    raw->setReadOnly(true); raw->setAccessibleName("任务原始记录"); raw->setLineWrapMode(QPlainTextEdit::WidgetWidth);
    activityTabs->setObjectName("activityTabs"); activityTabs->addTab(timelineScroll, "执行时间线"); activityTabs->addTab(graphBody, "依赖关系"); activityTabs->addTab(raw, "原始记录");
    relationPane = activityTabs; lowerSplit->addWidget(relationPane);
    description->setObjectName("taskSummary"); description->setOpenLinks(false); description->setAccessibleName("当前任务摘要及上下游链接"); description->setMinimumWidth(230);
    inspectorPane = pane("任务摘要", description); inspectorPane->setMinimumWidth(250); lowerSplit->addWidget(inspectorPane); lowerSplit->setSizes({600, 290}); lowerSplit->setStretchFactor(0, 1);
    lowerModes->addWidget(lowerSplit); lowerModes->addWidget(lowerTabs); lowerTabs->setAccessibleName("任务活动与详情"); rightLayout->addWidget(lowerModes, 1);
    split->addWidget(right); split->setSizes({agentWidth, 940}); split->setStretchFactor(1, 1); layout->addWidget(split, 1);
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
    connect(description, &QTextBrowser::anchorClicked, this, [this](const QUrl &url) { if (url.scheme() == "task") selectTask(QUrl::fromPercentEncoding(url.toString().mid(5).toUtf8()), true); });
    connect(fitButton, &QPushButton::clicked, this, [this]() { dependency->fit(); });
    dependency->taskSelected = [this](const QString &id) { selectTask(id, true); };
    auto *find = new QShortcut(QKeySequence::Find, this); connect(find, &QShortcut::activated, this, [this]() { search->setFocus(); search->selectAll(); });
    auto *escape = new QShortcut(QKeySequence(Qt::Key_Escape), this); connect(escape, &QShortcut::activated, this, [this]() { search->clear(); statusFilter->setCurrentIndex(0); resetScope(); });
}

void Workbench::toggleAgents() {
    const bool collapsed = !agentPane->isHidden();
    if (collapsed) agentWidth = split->sizes().value(0, agentWidth);
    agentPane->setVisible(!collapsed);
    agentToggle->setChecked(!collapsed); agentToggle->setText(collapsed ? "展开 Agent 栏" : "收起 Agent 栏");
    agentToggle->setIcon(Theme::icon(collapsed ? "menu-unfold" : "menu-fold"));
    if (!collapsed) split->setSizes({agentWidth, qMax(1, split->width() - agentWidth - split->handleWidth())});
}

void Workbench::setState(const QJsonObject &value) {
    state = value; const auto projection = value.value("workbench").toObject();
    const auto signature = QJsonDocument(projection).toJson(QJsonDocument::Compact); if (signature == renderedState) return;
    renderedState = signature; taskModels = projection.value("tasks").toArray(); agentModels = projection.value("agents").toArray(); edgeModels = projection.value("edges").toArray();
    agentModels = sessionAgents(agentModels, taskModels);
    if (treeDepth->currentIndex() >= 0) applyHierarchyDepth(treeDepth->currentIndex());
    tasksById.clear(); for (const auto &v : taskModels) tasksById.insert(str(v.toObject(), "task_id"), v.toObject());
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
        card->setProperty("taskId", id); card->setProperty("tone", tone(status)); card->setFixedSize(228, 86);
        card->setAccessibleName(str(t, "title") + "，" + statusName(status)); card->setAccessibleDescription(str(t.value("phase").toObject(), "label") + "；" + str(t, "controller_label"));
        card->setToolTip(str(t, "title") + "\n任务：" + id + "\n子会话：" + str(t, "native_session_id"));
        auto *body = new QVBoxLayout(card); body->setContentsMargins(12, 10, 12, 10); body->setSpacing(4);
        auto *title = new ElidedLabel; title->setObjectName("cardTitle"); title->setText(str(t, "title")); title->setFixedHeight(24); body->addWidget(title);
        auto *line = new QHBoxLayout; auto *badge = label(statusName(status), "statusBadge"); badge->setProperty("tone", tone(status));
        line->addWidget(badge); line->addStretch(); line->addWidget(label(str(t, "executor").section(':', 0, 0).toUpper(), "muted")); body->addLayout(line);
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
    empty->setVisible(noItems); cardScroll->setVisible(!noItems); columnCount = 0; layoutCards();
    cardScroll->horizontalScrollBar()->setValue(scroll); if (cards.contains(focused)) cards.value(focused)->setFocus(Qt::OtherFocusReason);
}

void Workbench::layoutCards() {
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
    const auto t = tasksById.value(selectedId); selectionMeta->setText(t.isEmpty() ? QString() : statusName(str(t, "status")) + "  ·  " + str(t, "executor").section(':', 0, 0).toUpper() + "  ·  " + shortSession(str(t, "native_session_id"))); selectionTitle->setText(t.isEmpty() ? "选择任务以查看详情" : str(t, "title"));
    lowerModes->setVisible(foldedGroup(t).isEmpty());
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
    if (t.isEmpty()) { description->setPlainText("选择任务或 Agent，查看执行记录和任务摘要。"); renderTimeline(); return; }
    QString body = "<p><b>" + statusName(str(t, "status")).toHtmlEscaped() + "</b> · " + str(t.value("phase").toObject(), "label").toHtmlEscaped() + "</p>";
    const QString routing = "<p>主控：" + str(t, "controller_label").toHtmlEscaped() + "<br>执行器：" + str(t, "executor").toHtmlEscaped()
        + "<br>执行父会话：" + (str(t, "native_parent_session_id").isEmpty() ? QString("未记录") : shortSession(str(t, "native_parent_session_id")).toHtmlEscaped())
        + "<br>子会话：" + (str(t, "native_session_id").isEmpty() ? QString("未记录") : shortSession(str(t, "native_session_id")).toHtmlEscaped())
        + "<br>执行尝试：" + QString::number(t.value("attempt_count").toInt()) + " 次</p>";
    if (!t.value("blocked_reason").isNull()) body += "<p><b>阻塞原因：</b>" + str(t, "blocked_reason").toHtmlEscaped() + "</p>";
    for (const auto &direction : {QString("upstream"), QString("downstream")}) {
        body += "<p><b>" + QString(direction == "upstream" ? "前置任务" : "后续任务") + "</b><br>";
        const auto ids = t.value(direction).toArray();
        if (ids.isEmpty()) body += "无";
        for (const auto &id : ids) body += link(id.toString(), tasksById) + " · " + statusName(str(tasksById.value(id.toString()), "status")) + "<br>";
        body += "</p>";
    }
    if (str(loadedDetail.value("task").toObject(), "task_id") == selectedId) {
        const auto delivery = loadedDetail.value("delivery").toObject();
        if (!delivery.isEmpty()) body += "<p><b>交付摘要</b><br>" + str(delivery, "summary").toHtmlEscaped().replace('\n', "<br>") + "</p>";
        const auto reviews = loadedDetail.value("reviews").toArray();
        if (!reviews.isEmpty()) body += "<p><b>最新审查</b> · " + str(reviews.last().toObject(), "status").toHtmlEscaped() + "</p>";
        const auto criteria = loadedDetail.value("task").toObject().value("acceptance_criteria").toArray();
        if (!criteria.isEmpty()) { body += "<p><b>验收条件</b><br>"; for (const auto &c : criteria) body += c.toString().toHtmlEscaped() + "<br>"; body += "</p>"; }
    }
    body += routing;
    const int scroll = description->verticalScrollBar()->value();
    description->setHtml("<html><style>body{color:#f0f0f0;}a{color:#69b1ff;}p{margin-top:4px;margin-bottom:10px;}</style><body>" + body + "</body></html>");
    description->verticalScrollBar()->setValue(scroll); renderTimeline();
}
void Workbench::setTaskDetail(const QJsonObject &value) {
    if (str(value.value("task").toObject(), "task_id") != selectedId) return;
    loadedDetail = value;
    const auto snapshot = json(value); if (raw->toPlainText() != snapshot) { const int scroll = raw->verticalScrollBar()->value(); raw->setPlainText(snapshot); raw->verticalScrollBar()->setValue(scroll); }
    renderSelection();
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
                event(QString("派发 · 尝试 %1").arg(attempt.value("seq").toInt()),
                    str(attempt, "executor_ref") + " · " + statusName(str(attempt, "status")), attempt.value("created_at"), true);
            }
            const auto runtime = detail.value("runtime").toObject();
            if (!detail.value("attempts").toArray().isEmpty()) {
                QString text = "最近观测：" + statusName(str(task, "status"));
                if (runtime.contains("native_tool_calls")) text += QString(" · %1 次工具调用").arg(runtime.value("native_tool_calls").toInt());
                if (runtime.contains("drained")) text += runtime.value("drained").toBool() ? " · 原生执行已排空" : " · 尚未确认排空";
                event("原生执行", text, runtime.value("native_progress").toObject().value("last_event_at"), runtime.value("drained").toBool());
            }
            const auto delivery = detail.value("delivery").toObject();
            if (!delivery.isEmpty()) event("交付", str(delivery, "summary"), delivery.value("created_at"), true);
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
    agentToggle->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    const bool hidden = agentPane->isHidden() && !agentToggle->isChecked();
    // Refresh must not reopen the panel or lose selection/scope.
    renderAgents();
    const bool hiddenRetained = agentPane->isHidden() && selectedId == original && scopeId == originalScope;
    agentToggle->click(); QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    const bool collapseOk = hidden && hiddenRetained && !agentPane->isHidden() && agentToggle->isChecked()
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
    resetScope(); search->setText("__no_matching_task__"); const bool emptyFilter = cards.isEmpty() && !empty->isHidden(); search->clear();
    if (!original.isEmpty()) selectTask(original, true);
    const auto before = selectedId; setState(state); const bool retained = selectedId == before;
    bool graphClick = true;
    const auto neighbors = tasksById.value(original).value("upstream").toArray();
    if (!neighbors.isEmpty()) {
        const int previousTab = activityTabs->currentIndex(); activityTabs->setCurrentIndex(1);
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
    bool noOverlap = true, contentFits = true, namesElide = true;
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
        {"graph_click_ok", graphClick}, {"card_overlap_free", noOverlap}, {"card_content_fits", contentFits}, {"compact", compact},
        {"agent_collapse_ok", collapseOk}, {"agent_tree_links", parentLinks},
        {"agent_tree_default_expanded", allExpanded}, {"agent_tree_lines_preserved", !agents->itemsExpandable() && !agents->expandsOnDoubleClick()},
        {"single_line_names_ok", namesElide}, {"elided_name_count", elidedNames},
        {"compact_task_switcher", cardScroll->height() <= 120},
        {"timeline_selected_task_matches", timelineHost->property("taskId").toString() == selectedId},
        {"activity_tabs_available", activityTabs->count() == 3}, {"agent_tree_search_ok", treeSearch},
        {"selected_task_in_switcher_view", !cards.contains(original) || cardScroll->viewport()->rect().intersects(
            QRect(cards.value(original)->mapTo(cardScroll->viewport(), QPoint()), cards.value(original)->size()))}};
}

QJsonObject Workbench::inspectHierarchy(const QString &captureDirectory) {
    const auto snapshot = state; const auto savedFold = collapsedNodes; const bool savedDirect = directTasksVisible;
    const QString original = selectedId, savedScope = scopeId; const int savedDepth = treeDepth->currentIndex();
    auto settle = []() { QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents); };
    auto depth = [this, &settle](int value) { treeDepth->setCurrentIndex(value); setHierarchyDepth(value); settle(); };
    bool singleClickFilters = true, doubleClickOnce = true;
    auto doubleClickFold = [this, &settle, &singleClickFilters, &doubleClickOnce](const QString &id) {
        auto *row = agentRows.value(id, nullptr); if (!row) return;
        agents->scrollToItem(row); settle();
        row = agentRows.value(id, nullptr); if (!row) { doubleClickOnce = false; return; }
        const QPointF point = agents->visualItemRect(row).center();
        const bool expanded = row->isExpanded();
        QMouseEvent press(QEvent::MouseButtonPress, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
        QMouseEvent release(QEvent::MouseButtonRelease, point, point, Qt::LeftButton, Qt::NoButton, Qt::NoModifier);
        QApplication::sendEvent(agents->viewport(), &press); QApplication::sendEvent(agents->viewport(), &release);
        row = agentRows.value(id, nullptr);
        singleClickFilters &= scopeId == id && row && row->isExpanded() == expanded;
        QMouseEvent doubleClick(QEvent::MouseButtonDblClick, point, point, Qt::LeftButton, Qt::LeftButton, Qt::NoModifier);
        QApplication::sendEvent(agents->viewport(), &doubleClick); QApplication::sendEvent(agents->viewport(), &release); settle();
        row = agentRows.value(id, nullptr);
        doubleClickOnce &= row && row->isExpanded() != expanded;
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
    bool workerFold = true, rootFold = true, refreshRetains = true, nestedRetains = true, keyboard = true, summaryExpand = true;
    if (!worker.isEmpty()) {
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
    result.insert("worker_tasks_fold", workerFold); result.insert("controller_group_fold", rootFold);
    result.insert("fold_retained_on_refresh", refreshRetains); result.insert("nested_fold_retained", nestedRetains);
    result.insert("keyboard_expand", keyboard); result.insert("agents_only_view", agentsOnly); result.insert("controllers_only_view", controllersOnly);
    result.insert("expand_restores_tasks_and_selection", restored); result.insert("multiple_controllers_independent", independent);
    result.insert("summary_card_expands_tasks", summaryExpand); result.insert("unassigned_tasks_can_expand", unassignedExpand);
    result.insert("new_agents_follow_selected_depth", incomingPresets);
    return result;
}
