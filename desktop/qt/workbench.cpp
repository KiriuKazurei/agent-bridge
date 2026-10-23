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
void AgentTree::drawBranches(QPainter *painter, const QRect &rect, const QModelIndex &index) const {
    // Always-visible lineage: no native disclosure arrows, even on parent nodes.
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
    auto *searchLabel = label("查找任务"); search->setAccessibleName("查找任务"); search->setPlaceholderText("搜索名称、状态或会话"); searchLabel->setBuddy(search);
    statusFilter->addItems({"全部状态", "需要关注", "执行中", "等待派发", "已验收", "已取消"}); statusFilter->setAccessibleName("任务状态筛选");
    auto *reset = new QPushButton("所有 Agent"); reset->setAccessibleName("清除 Agent 范围筛选");
    agentToggle->setText("收起 Agent 栏"); agentToggle->setCheckable(true); agentToggle->setChecked(true);
    agentToggle->setAccessibleName("显示 Agent 栏"); agentToggle->setToolTip("显示或收起 Agent 栏 · Ctrl+Shift+B");
    toolbar->addWidget(agentToggle); toolbar->addWidget(searchLabel); toolbar->addWidget(search, 1); toolbar->addWidget(statusFilter); toolbar->addWidget(reset); layout->addLayout(toolbar);
    auto *progressRow = new QHBoxLayout; progressSummary->setObjectName("muted"); progressRow->addWidget(progressSummary);
    progressRow->addStretch(); progress->setTextVisible(false); progress->setAccessibleName("任务验收完成数"); progress->setFixedSize(140, 4); progressRow->addWidget(progress); layout->addLayout(progressRow);
    auto *agentBody = new QWidget; auto *agentLayout = new QVBoxLayout(agentBody); agentLayout->setContentsMargins(0, 0, 0, 0); agentLayout->setSpacing(6);
    agents->setHeaderHidden(true); agents->setColumnCount(1); agents->setRootIsDecorated(true);
    agents->setAccessibleName("父子 Agent 调度树"); agents->setWordWrap(false); agents->setUniformRowHeights(true); agents->setMinimumWidth(190);
    agents->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff); agents->setTextElideMode(Qt::ElideRight); agents->setSelectionMode(QAbstractItemView::SingleSelection);
    agentLayout->addWidget(agents, 1); history->setAccessibleName("显示已替换的历史执行尝试"); agentLayout->addWidget(history);
    auto *treeLegend = label("点击节点筛选关联任务\n连线表示原生父子会话", "muted"); treeLegend->setWordWrap(true); agentLayout->addWidget(treeLegend);
    agentPane = pane("Agent 关系", agentBody); agentPane->setMinimumWidth(240);
    split->setChildrenCollapsible(false); split->addWidget(agentPane);
    auto *right = new QSplitter(Qt::Vertical); right->setChildrenCollapsible(false);
    auto *board = new QWidget; auto *boardLayout = new QVBoxLayout(board); boardLayout->setContentsMargins(0, 0, 0, 0); boardLayout->setSpacing(7);
    scopeLabel->setObjectName("paneTitle"); scopeLabel->setFixedHeight(28); boardLayout->addWidget(scopeLabel);
    cardScroll->setWidgetResizable(true); cardScroll->setFrameShape(QFrame::NoFrame); cardScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    cardHost->setLayout(cardLayout); cardLayout->setContentsMargins(0, 0, 4, 0); cardLayout->setSpacing(10); cardLayout->setAlignment(Qt::AlignTop); cardLayout->setSizeConstraint(QLayout::SetMinAndMaxSize);
    cardScroll->setWidget(cardHost); cardScroll->viewport()->installEventFilter(this); boardLayout->addWidget(cardScroll, 1);
    empty->setObjectName("emptyState"); empty->setWordWrap(true); empty->setAlignment(Qt::AlignCenter); boardLayout->addWidget(empty); empty->hide();
    right->addWidget(board);
    lowerSplit->setChildrenCollapsible(false);
    auto *graphBody = new QWidget; auto *graphLayout = new QVBoxLayout(graphBody); graphLayout->setContentsMargins(0, 0, 0, 0); graphLayout->setSpacing(6);
    auto *graphLegend = label("前置 → 后续 · 点击切换", "muted"); graphLegend->setWordWrap(true);
    auto *fitButton = new QPushButton("适应"); fitButton->setAccessibleName("缩放以显示当前任务的上下游");
    auto *graphTools = new QHBoxLayout; graphTools->addWidget(graphLegend, 1); graphTools->addWidget(fitButton); graphLayout->addLayout(graphTools); graphLayout->addWidget(dependency, 1);
    relationPane = pane("任务依赖", graphBody); lowerSplit->addWidget(relationPane);
    auto *details = new QWidget; auto *detailsLayout = new QVBoxLayout(details); detailsLayout->setContentsMargins(0, 0, 0, 0); detailsLayout->setSpacing(6);
    selectionTitle->setObjectName("paneTitle"); selectionTitle->setFixedHeight(28); detailsLayout->addWidget(selectionTitle);
    auto *tabs = new QTabWidget; description->setOpenLinks(false); description->setAccessibleName("当前任务摘要及上下游链接"); description->setMinimumWidth(230);
    raw->setReadOnly(true); raw->setAccessibleName("任务原始记录"); raw->setLineWrapMode(QPlainTextEdit::WidgetWidth);
    tabs->addTab(description, "任务摘要"); tabs->addTab(raw, "原始记录"); detailsLayout->addWidget(tabs, 1);
    inspectorPane = pane("任务详情", details); lowerSplit->addWidget(inspectorPane); lowerSplit->setSizes({360, 400});
    lowerModes->addWidget(lowerSplit); lowerModes->addWidget(lowerTabs); lowerTabs->setAccessibleName("当前任务关系与详情");
    right->addWidget(lowerModes); right->setSizes({430, 260});
    split->addWidget(right); split->setSizes({agentWidth, 940}); split->setStretchFactor(1, 1); layout->addWidget(split, 1);
    connect(agentToggle, &QPushButton::clicked, this, [this]() { toggleAgents(); });
    auto *toggle = new QShortcut(QKeySequence("Ctrl+Shift+B"), this); connect(toggle, &QShortcut::activated, this, [this]() { toggleAgents(); });
    connect(search, &QLineEdit::textChanged, this, [this]() { renderCards(); });
    connect(statusFilter, &QComboBox::currentIndexChanged, this, [this]() { renderCards(); });
    connect(reset, &QPushButton::clicked, this, [this]() { resetScope(); });
    connect(history, &QCheckBox::toggled, this, [this]() { renderAgents(); renderCards(); });
    connect(agents, &QTreeWidget::currentItemChanged, this, [this](QTreeWidgetItem *item) { if (!rebuilding) scopeChanged(item); });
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
    if (!collapsed) split->setSizes({agentWidth, qMax(1, split->width() - agentWidth - split->handleWidth())});
}

void Workbench::setState(const QJsonObject &value) {
    state = value; const auto projection = value.value("workbench").toObject();
    const auto signature = QJsonDocument(projection).toJson(QJsonDocument::Compact); if (signature == renderedState) return;
    renderedState = signature; taskModels = projection.value("tasks").toArray(); agentModels = projection.value("agents").toArray(); edgeModels = projection.value("edges").toArray();
    tasksById.clear(); for (const auto &v : taskModels) tasksById.insert(str(v.toObject(), "task_id"), v.toObject());
    const auto totals = projection.value("progress").toObject(); const int total = totals.value("total").toInt(), accepted = totals.value("accepted").toInt();
    progress->setRange(0, qMax(1, total)); progress->setValue(accepted);
    progressSummary->setText(total ? QString("验收完成 %1 / %2    ·    已取消 %3").arg(accepted).arg(total).arg(totals.value("cancelled").toInt()) : "暂无待验收任务");
    progress->setToolTip("按主控 accepted 计数，已取消任务不计入验收分母；卡片流程阶段不表示模型完成百分比。");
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
    if (initialSelection) QTimer::singleShot(0, this, [this]() { if (cards.contains(selectedId)) cardScroll->ensureWidgetVisible(cards.value(selectedId), 10, 10); });
    const auto version = QJsonDocument(tasksById.value(selectedId)).toJson(QJsonDocument::Compact);
    if (!selectedId.isEmpty() && version != selectedVersion) { selectedVersion = version; if (taskSelected) taskSelected(selectedId); }
}

void Workbench::renderAgents() {
    rebuilding = true; QSignalBlocker blocker(agents);
    const int scroll = agents->verticalScrollBar()->value(); agents->clear(); agentRows.clear();
    for (const auto &v : agentModels) {
        const auto node = v.toObject(); const auto kind = str(node, "kind"); if (kind == "worker" && !node.value("latest").toBool() && !history->isChecked()) continue;
        const auto id = str(node, "id"), parentId = str(node, "parent_id");
        auto *row = parentId.isEmpty() || !agentRows.contains(parentId) ? new QTreeWidgetItem(agents) : new QTreeWidgetItem(agentRows.value(parentId));
        QString title = str(node, "label");
        if (kind == "worker") {
            const QString host = str(node, "host").toUpper();
            if (title.startsWith(host + " ", Qt::CaseInsensitive)) title = title.mid(host.size()).trimmed();
            title = host + " · " + title;
        }
        if (!node.value("latest").toBool()) title = "历史 · " + title;
        const QString sub = kind == "worker" ? statusName(str(node, "status")) + " · a" + QString::number(node.value("attempt_seq").toInt())
            : kind == "controller" ? "主控 · " + QString::number(node.value("task_ids").toArray().size()) + " 个任务"
            : "桥接入口 · " + shortSession(str(node, "session_id"));
        row->setText(0, title + "\n" + sub); row->setData(0, Qt::UserRole, id); row->setData(0, Qt::UserRole + 1, node.value("task_ids").toArray().toVariantList());
        row->setToolTip(0, title + "\n" + sub + "\n会话：" + str(node, "session_id") + "\n" + str(node, "attempt_id"));
        row->setSizeHint(0, QSize(205, 56));
        row->setExpanded(true); agentRows.insert(id, row);
        if (id == scopeId) agents->setCurrentItem(row);
    }
    if (!scopeId.isEmpty() && !agentRows.contains(scopeId)) scopeId.clear();
    agents->verticalScrollBar()->setValue(scroll); rebuilding = false;
}

void Workbench::renderCards() {
    const int scroll = cardScroll->verticalScrollBar()->value();
    const QString focused = qApp->focusWidget() ? qApp->focusWidget()->property("taskId").toString() : QString();
    qDeleteAll(cards); cards.clear();
    while (auto *item = cardLayout->takeAt(0)) delete item;
    QSet<QString> scope;
    if (agentRows.contains(scopeId)) for (const auto &id : agentRows.value(scopeId)->data(0, Qt::UserRole + 1).toList()) scope.insert(id.toString());
    const QString query = search->text().trimmed();
    for (const auto &v : taskModels) {
        const auto t = v.toObject(); const auto id = str(t, "task_id"), status = str(t, "status");
        if (!scopeId.isEmpty() && !scope.contains(id)) continue;
        const auto names = statusName(status) + str(t, "title") + id + str(t, "native_session_id") + str(t, "controller_label");
        if (!names.contains(query, Qt::CaseInsensitive)) continue;
        const int filter = statusFilter->currentIndex();
        if (filter == 1 && !QStringList{"blocked", "failed", "completed", "in_review", "rework"}.contains(status)) continue;
        if (filter == 2 && !QStringList{"running", "dispatched", "cancelling"}.contains(status)) continue;
        if (filter == 3 && !QStringList{"pending", "ready"}.contains(status)) continue;
        if (filter == 4 && status != "accepted") continue; if (filter == 5 && status != "cancelled") continue;
        auto *card = new QPushButton(cardHost); card->setObjectName("taskCard"); card->setCheckable(true); card->setChecked(id == selectedId);
        card->setProperty("taskId", id); card->setProperty("tone", tone(status)); card->setFixedHeight((compact ? 168 : 184) + (t.value("pending_approvals").toInt() ? 26 : 0)); card->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
        card->setAccessibleName(str(t, "title") + "，" + statusName(status)); card->setAccessibleDescription(str(t.value("phase").toObject(), "label") + "；" + str(t, "controller_label"));
        card->setToolTip(str(t, "title") + "\n任务：" + id + "\n子会话：" + str(t, "native_session_id"));
        auto *body = new QVBoxLayout(card); body->setContentsMargins(13, compact ? 9 : 12, 13, compact ? 9 : 12); body->setSpacing(compact ? 4 : 7);
        auto *header = new QHBoxLayout; auto *badge = label(statusName(status), "statusBadge"); badge->setProperty("tone", tone(status));
        header->addWidget(badge); header->addStretch(); header->addWidget(label(str(t, "executor").section(':', 0, 0).toUpper(), "muted")); body->addLayout(header);
        auto *title = new ElidedLabel; title->setObjectName("cardTitle"); title->setText(str(t, "title")); title->setFixedHeight(28); body->addWidget(title);
        const QString childSession = str(t, "native_session_id");
        auto *owner = new ElidedLabel; owner->setObjectName("muted"); owner->setText(childSession.isEmpty() ? QString("子会话未记录") : "会话 " + shortSession(childSession));
        owner->setToolTip(childSession.isEmpty() ? QString("子会话未记录") : childSession); owner->setFixedHeight(24); body->addWidget(owner); owner->setVisible(!compact);
        const auto phase = t.value("phase").toObject(); const int step = phase.value("index").toInt();
        auto *steps = new QHBoxLayout; steps->setSpacing(4);
        for (int i = 0; i < 5; ++i) {
            auto *part = label(phase.value("steps").toArray().at(i).toString(), "phaseStep"); part->setAlignment(Qt::AlignCenter);
            part->setProperty("phase", i < step ? "done" : i == step ? "current" : "future"); part->setProperty("tone", tone(status)); steps->addWidget(part, 1);
        }
        body->addLayout(steps);
        const int deps = t.value("upstream").toArray().size();
        const QString relation = deps ? QString("上游 %1/%2 已验收").arg(t.value("upstream_accepted").toInt()).arg(deps) : "无前置依赖";
        auto *bottom = new ElidedLabel; bottom->setObjectName("muted"); bottom->setText(str(phase, "label") + "  ·  " + relation); bottom->setFixedHeight(24); body->addWidget(bottom);
        if (t.value("pending_approvals").toInt()) body->addWidget(label(QString("待审批 %1 项").arg(t.value("pending_approvals").toInt()), "attentionText"));
        for (auto *child : card->findChildren<QWidget *>()) child->setAttribute(Qt::WA_TransparentForMouseEvents);
        connect(card, &QPushButton::clicked, this, [this, id]() { selectTask(id); }); cards.insert(id, card);
    }
    QString scopeText = QString("%1  ·  %2 / %3 个任务").arg(scopeId.isEmpty() ? "所有任务" : agentRows.value(scopeId)->text(0).section('\n', 0, 0)).arg(cards.size()).arg(taskModels.size());
    for (const auto &node : agentModels) if (str(node.toObject(), "id") == scopeId && !node.toObject().value("latest").toBool()) scopeText += "\n历史尝试关联的任务 · 窗格显示当前执行与验收状态";
    scopeLabel->setText(scopeText);
    empty->setText(taskModels.isEmpty() ? "暂无任务计划\n在主控聊天创建计划后，Agent 与任务将出现在这里。" : "当前范围没有匹配的任务\n清空搜索、切换状态或选择“所有 Agent”。");
    empty->setVisible(cards.isEmpty()); cardScroll->setVisible(!cards.isEmpty()); columnCount = 0; layoutCards();
    cardScroll->verticalScrollBar()->setValue(scroll); if (cards.contains(focused)) cards.value(focused)->setFocus(Qt::OtherFocusReason);
}

void Workbench::layoutCards() {
    const int width = cardScroll->viewport()->width(); const int columns = width >= 900 ? 3 : width >= 610 ? 2 : 1;
    if (columns == columnCount) return; columnCount = columns;
    while (auto *item = cardLayout->takeAt(0)) delete item;
    for (int c = 0; c < 3; ++c) cardLayout->setColumnStretch(c, c < columns ? 1 : 0);
    int index = 0;
    for (const auto &v : taskModels) { const auto id = str(v.toObject(), "task_id"); if (cards.contains(id)) { cardLayout->addWidget(cards.value(id), index / columns, index % columns, Qt::AlignTop); ++index; } }
}
bool Workbench::eventFilter(QObject *watched, QEvent *event) {
    if (watched == cardScroll->viewport() && event->type() == QEvent::Resize) QTimer::singleShot(0, this, [this]() { adaptPanels(); layoutCards(); });
    return QWidget::eventFilter(watched, event);
}
void Workbench::adaptPanels() {
    const int width = cardScroll->viewport()->width(); const bool nextCompact = compact ? width < 760 : width < 720;
    if (compact == nextCompact) return;
    compact = nextCompact;
    if (compact) {
        lowerTabs->addTab(relationPane, "任务关系"); lowerTabs->addTab(inspectorPane, "当前任务");
        lowerModes->setCurrentWidget(lowerTabs); dependency->setMinimumHeight(150);
    } else {
        lowerTabs->removeTab(1); lowerTabs->removeTab(0);
        lowerSplit->addWidget(relationPane); lowerSplit->addWidget(inspectorPane); lowerSplit->setSizes({360, 400});
        lowerModes->setCurrentWidget(lowerSplit); dependency->setMinimumHeight(175);
    }
    renderCards();
}
void Workbench::scopeChanged(QTreeWidgetItem *item) { scopeId = item ? item->data(0, Qt::UserRole).toString() : QString(); renderCards(); }
void Workbench::resetScope() { QSignalBlocker blocker(agents); agents->setCurrentItem(nullptr); scopeId.clear(); renderCards(); }
void Workbench::selectTask(const QString &id, bool reveal) {
    if (!tasksById.contains(id)) return;
    if (reveal && !cards.contains(id)) { search->clear(); statusFilter->setCurrentIndex(0); resetScope(); }
    selectedId = id; for (auto it = cards.begin(); it != cards.end(); ++it) it.value()->setChecked(it.key() == id);
    if (cards.contains(id)) QTimer::singleShot(0, this, [this, id]() { if (cards.contains(id)) cardScroll->ensureWidgetVisible(cards.value(id), 10, 10); });
    renderSelection(); selectedVersion = QJsonDocument(tasksById.value(id)).toJson(QJsonDocument::Compact); if (taskSelected) taskSelected(id);
}
void Workbench::renderSelection() {
    const auto t = tasksById.value(selectedId); selectionTitle->setText(t.isEmpty() ? "选择任务以查看详情" : str(t, "title"));
    QSet<QString> path;
    QString ancestor = str(t, "worker_id");
    while (agentRows.contains(ancestor) && !path.contains(ancestor)) {
        path.insert(ancestor); auto *parent = agentRows.value(ancestor)->parent(); ancestor = parent ? parent->data(0, Qt::UserRole).toString() : QString();
    }
    for (auto it = agentRows.begin(); it != agentRows.end(); ++it) {
        it.value()->setData(0, Qt::UserRole + 2, path.contains(it.key()));
        it.value()->setBackground(0, it.key() == str(t, "worker_id") ? QBrush(QColor(Theme::selected)) : QBrush(Qt::NoBrush));
    }
    dependency->setGraph(taskModels, edgeModels, selectedId);
    if (t.isEmpty()) { description->setPlainText("选择任务窗格或 Agent；上下游关系与交付详情会同步显示。"); return; }
    QString body = "<p><b>" + statusName(str(t, "status")).toHtmlEscaped() + "</b> · " + str(t.value("phase").toObject(), "label").toHtmlEscaped() + "</p>";
    body += "<p>主控：" + str(t, "controller_label").toHtmlEscaped() + "<br>执行器：" + str(t, "executor").toHtmlEscaped()
        + "<br>执行父会话：" + (str(t, "native_parent_session_id").isEmpty() ? QString("未记录") : str(t, "native_parent_session_id").toHtmlEscaped())
        + "<br>子会话：" + (str(t, "native_session_id").isEmpty() ? QString("未记录") : str(t, "native_session_id").toHtmlEscaped())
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
    const int scroll = description->verticalScrollBar()->value();
    description->setHtml("<html><style>body{color:#f0f0f0;}a{color:#69b1ff;}p{margin-top:4px;margin-bottom:10px;}</style><body>" + body + "</body></html>");
    description->verticalScrollBar()->setValue(scroll);
}
void Workbench::setTaskDetail(const QJsonObject &value) {
    if (str(value.value("task").toObject(), "task_id") != selectedId) return;
    loadedDetail = value;
    const auto snapshot = json(value); if (raw->toPlainText() != snapshot) { const int scroll = raw->verticalScrollBar()->value(); raw->setPlainText(snapshot); raw->verticalScrollBar()->setValue(scroll); }
    renderSelection();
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
        if (str(n, "kind") == "worker" && agentRows.contains(id)) { agents->setCurrentItem(agentRows.value(id)); agentFilter = cards.size() == 1; break; }
    }
    resetScope(); search->setText("__no_matching_task__"); const bool emptyFilter = cards.isEmpty() && !empty->isHidden(); search->clear();
    if (!original.isEmpty()) selectTask(original, true);
    const auto before = selectedId; setState(state); const bool retained = selectedId == before;
    bool graphClick = true;
    const auto neighbors = tasksById.value(original).value("upstream").toArray();
    if (!neighbors.isEmpty()) {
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
    return {{"agent_nodes", agentRows.size()}, {"visible_tasks", cards.size()}, {"task_count", taskModels.size()},
        {"selected_task", selectedId}, {"dependency_nodes", dependency->nodeCount()}, {"dependency_edges", dependency->edgeCount()},
        {"agent_filter_ok", agentFilter}, {"search_empty_ok", emptyFilter}, {"selection_retained", retained}, {"columns", columnCount},
        {"graph_click_ok", graphClick}, {"card_overlap_free", noOverlap}, {"card_content_fits", contentFits}, {"compact", compact},
        {"agent_collapse_ok", collapseOk}, {"agent_tree_links", parentLinks},
        {"agent_tree_always_expanded", allExpanded && !agents->itemsExpandable() && !agents->expandsOnDoubleClick()},
        {"single_line_names_ok", namesElide}, {"elided_name_count", elidedNames}};
}
