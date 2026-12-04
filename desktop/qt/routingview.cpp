#include "routingview.h"
#include "bridgehelpers.h"
#include "theme.h"
#include <cmath>
#ifdef Q_OS_WIN
#include <qt_windows.h>
#endif

RouteArrowWidget::RouteArrowWidget(QWidget *parent) : QWidget(parent) {
    setMinimumSize(140, 84);
    flowAnimation.setStartValue(0.0);
    flowAnimation.setEndValue(1.0);
    flowAnimation.setDuration(1260);
    connect(&flowAnimation, &QVariantAnimation::valueChanged, this, [this] { update(); });
    connect(&flowAnimation, &QVariantAnimation::finished, this, [this] { update(); });
    setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Expanding);
}

bool RouteArrowWidget::motionEnabled() const {
    bool motion = style()->styleHint(QStyle::SH_Widget_Animate, nullptr, this);
#ifdef Q_OS_WIN
    BOOL enabled = TRUE;
    if (SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, &enabled, 0))
        motion = motion && enabled;
#endif
    return motion;
}

void RouteArrowWidget::setFlow(const QString &mode, const QString &status, const QColor &color,
                               const QString &key, bool running, bool completed) {
    const bool same = !key.isEmpty() && key == routeKey;
    const bool reply = same && awaitingReply && completed;
    modeText = mode;
    statusText = status;
    lineColor = color;
    routeKey = key;
    awaitingReply = running;

    if (running) {
        const bool alreadyLooping = !returning
            && flowAnimation.loopCount() == -1
            && flowAnimation.state() == QAbstractAnimation::Running;
        returning = false;
        flowAnimation.setLoopCount(-1);
        if (!alreadyLooping && isVisible() && motionEnabled()) {
            flowAnimation.stop();
            flowAnimation.start();
        }
    } else if (reply) {
        returning = true;
        flowAnimation.stop();
        flowAnimation.setLoopCount(1);
        if (isVisible() && motionEnabled()) {
            flowAnimation.start();
        }
    } else if (!same || !(returning && completed)) {
        returning = false;
        flowAnimation.stop();
    }
    update();
}

void RouteArrowWidget::showEvent(QShowEvent *event) {
    QWidget::showEvent(event);
    if (awaitingReply && flowAnimation.state() != QAbstractAnimation::Running && motionEnabled()) {
        returning = false;
        flowAnimation.setLoopCount(-1);
        flowAnimation.start();
    }
}

void RouteArrowWidget::hideEvent(QHideEvent *event) {
    flowAnimation.stop();
    QWidget::hideEvent(event);
}

void RouteArrowWidget::paintEvent(QPaintEvent *) {
    QPainter p(this);
    p.setRenderHint(QPainter::Antialiasing, true);

    const int w = width();
    const int cy = height() / 2;
    const int left = 10;
    const int right = w - 16;

    QFont pillFont = font();
    pillFont.setPixelSize(11);
    pillFont.setBold(true);
    p.setFont(pillFont);
    const QRect pillRect(w / 2 - 44, cy - 30, 88, 20);
    p.setPen(QPen(lineColor, 1.2));
    p.setBrush(QColor("#1e2530"));
    p.drawRoundedRect(pillRect, 9, 9);
    p.setPen(lineColor);
    p.drawText(pillRect, Qt::AlignCenter, modeText);

    const bool flying = flowAnimation.state() == QAbstractAnimation::Running;
    const qreal t = flowAnimation.currentValue().toReal();
    const qreal direction = returning ? -1.0 : 1.0;
    QColor wire = lineColor;
    wire.setAlphaF(awaitingReply || flying ? .65 : .4);
    QPen rail(wire, 1.5, Qt::SolidLine, Qt::RoundCap);
    rail.setDashPattern({2.0, 3.5});
    rail.setDashOffset(flying ? -direction * t * 11 : 0);
    p.setPen(rail);
    p.drawLine(left, cy, right, cy);
    p.setPen(Qt::NoPen);
    p.setBrush(lineColor);
    p.drawEllipse(QPointF(left, cy), 2.5, 2.5);
    p.drawEllipse(QPointF(right, cy), awaitingReply ? 4 : 2.5, awaitingReply ? 4 : 2.5);
    if (flying) {
        const qreal travel = t * t * (3 - 2 * t);
        const qreal x = left + (right - left) * (returning ? 1 - travel : travel);
        const qreal lift = std::sin(3.14159265 * t);
        const qreal fade = qBound<qreal>(0.0, qMin(t, 1.0 - t) / 0.12, 1.0);
        p.save();
        p.setOpacity(fade);
        p.translate(x, cy - 4 * lift);
        p.rotate(-direction * 6 * lift);
        p.setBrush(lineColor.lighter(150));
        p.drawRoundedRect(QRectF(-9, -6, 18, 12), 2, 2);
        p.setPen(QPen(QColor("#253043"), 1.4, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin));
        p.drawPolyline(QPolygonF{QPointF(-7.5, -4), QPointF(0, 1.5), QPointF(7.5, -4)});
        p.restore();
    }

    QFont subFont = font();
    subFont.setPixelSize(12);
    p.setFont(subFont);
    p.setPen(QColor(Theme::secondary));
    p.drawText(QRect(0, cy + 10, w, 20), Qt::AlignCenter, statusText);
}

RoutingView::RoutingView(QWidget *parent) : QWidget(parent) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(0, 8, 0, 0);
    root->setSpacing(10);

    // Header
    auto *bar = new QHBoxLayout;
    auto *heading = new QLabel("转发路由 · 模型指挥拓扑");
    heading->setObjectName("taskHeading");
    auto *sub = new QLabel("清晰展示「哪个模型指挥哪个模型」，并可手动指定各执行端默认模型");
    sub->setObjectName("muted");
    auto *refreshBtn = new QPushButton("刷新路由");
    bar->addWidget(heading);
    bar->addSpacing(10);
    bar->addWidget(sub, 1);
    bar->addWidget(refreshBtn);
    root->addLayout(bar);

    // Default Model Pinning Card
    auto *cfgCard = new QFrame;
    cfgCard->setObjectName("surfaceCard");
    auto *cfgLayout = new QVBoxLayout(cfgCard);
    cfgLayout->setContentsMargins(14, 12, 14, 12);
    cfgLayout->setSpacing(8);

    auto *cfgHeader = new QHBoxLayout;
    auto *cfgTitle = new QLabel("执行端默认模型指定");
    cfgTitle->setObjectName("paneTitle");
    auto *cfgTip = new QLabel("指定后，派发任务无需每次口头指名模型，将自动生效");
    cfgTip->setObjectName("muted");
    saveDefaultBtn->setObjectName("primary");
    cfgHeader->addWidget(cfgTitle);
    cfgHeader->addSpacing(8);
    cfgHeader->addWidget(cfgTip, 1);
    cfgHeader->addWidget(fetchModelsBtn);
    cfgHeader->addWidget(saveDefaultBtn);
    cfgLayout->addLayout(cfgHeader);

    auto *cfgRow = new QHBoxLayout;
    cfgRow->setSpacing(8);

    const QList<QPair<QString, QString>> hostEntries{
        {"codex", "Codex"},
        {"cursor", "Cursor"},
        {"claude", "Claude Code"},
        {"antigravity", "Antigravity"},
    };
    for (const auto &entry : hostEntries) {
        hostCombo->addItem(QIcon(BridgeUi::brandPixmap(entry.first, 16)), entry.second, entry.first);
    }
    hostCombo->setMinimumWidth(128);

    modelCombo->setEditable(true);
    modelCombo->setInsertPolicy(QComboBox::NoInsert);
    modelCombo->setMinimumWidth(210);
    if (auto *le = modelCombo->lineEdit()) {
        le->setPlaceholderText("选择或输入模型名（如 gpt-6.2-astra）");
    }

    providerCombo->setEditable(true);
    providerCombo->setInsertPolicy(QComboBox::NoInsert);
    providerCombo->setMinimumWidth(115);
    providerCombo->addItem("默认通道", "");
    if (auto *le = providerCombo->lineEdit()) {
        le->setPlaceholderText("Provider（可选）");
    }

    effortCombo->setMinimumWidth(100);
    effortCombo->addItem("默认强度", "");
    for (const auto &lvl : {"low", "medium", "high", "xhigh", "max", "ultra"}) {
        effortCombo->addItem(lvl, lvl);
    }

    modeCombo->setMinimumWidth(105);
    modeCombo->addItem("自动方式", "auto");
    modeCombo->addItem("CLI 直拉", "cli");
    modeCombo->addItem("MCP 托管", "mcp");

    cfgRow->addWidget(new QLabel("执行端"));
    cfgRow->addWidget(hostCombo);
    cfgRow->addWidget(new QLabel("模型"));
    cfgRow->addWidget(modelCombo, 2);
    cfgRow->addWidget(new QLabel("通道"));
    cfgRow->addWidget(providerCombo, 1);
    cfgRow->addWidget(new QLabel("推理"));
    cfgRow->addWidget(effortCombo);
    cfgRow->addWidget(new QLabel("方式"));
    cfgRow->addWidget(modeCombo);
    cfgLayout->addLayout(cfgRow);

    defaultsSummary->setObjectName("muted");
    defaultsSummary->setText("当前指定：正在读取…");
    cfgLayout->addWidget(defaultsSummary);
    root->addWidget(cfgCard);

    // KPI row
    auto *kpis = new QHBoxLayout;
    kpis->setSpacing(10);
    kpis->addWidget(BridgeUi::makeKpiCard("活跃链路", &activeCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("模型组合数", &pairCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("总转发次数", &totalCount), 1);
    kpis->addWidget(BridgeUi::makeKpiCard("已完成", &completedCount), 1);
    root->addLayout(kpis);

    // Empty state
    emptyHero->setObjectName("emptyState");
    emptyHero->setAlignment(Qt::AlignCenter);
    emptyHero->setWordWrap(true);
    root->addWidget(emptyHero);

    // Hero visual flow card
    heroCard->setObjectName("onboardingCard");
    auto *heroLayout = new QVBoxLayout(heroCard);
    heroLayout->setContentsMargins(16, 12, 16, 12);
    heroLayout->setSpacing(10);

    auto *heroHeader = new QHBoxLayout;
    heroTaskTitle->setObjectName("timelineHeading");
    cancelTaskBtn->setObjectName("danger");
    heroHeader->addWidget(heroTaskTitle, 1);
    heroHeader->addWidget(openTaskBtn);
    heroHeader->addWidget(cancelTaskBtn);
    heroLayout->addLayout(heroHeader);

    auto makeEndCard = [](const QString &roleTitle, QLabel *iconLbl, QLabel *hostLbl, QLabel *modelLbl,
                          QLabel *probeBadge, ElidedLabel *subLbl) {
        auto *card = new QFrame;
        card->setObjectName("surfaceCard");
        auto *lay = new QVBoxLayout(card);
        lay->setContentsMargins(14, 10, 14, 10);
        lay->setSpacing(5);

        auto *top = new QHBoxLayout;
        auto *role = new QLabel(roleTitle);
        role->setObjectName("paneTitle");
        probeBadge->setObjectName("statusBadge");
        top->addWidget(role);
        top->addStretch();
        top->addWidget(probeBadge);
        lay->addLayout(top);

        auto *mid = new QHBoxLayout;
        mid->setSpacing(10);
        iconLbl->setFixedSize(30, 30);
        auto *txt = new QVBoxLayout;
        txt->setSpacing(2);
        hostLbl->setObjectName("muted");
        modelLbl->setObjectName("taskHeading");
        modelLbl->setWordWrap(true);
        txt->addWidget(hostLbl);
        txt->addWidget(modelLbl);
        mid->addWidget(iconLbl, 0, Qt::AlignTop);
        mid->addLayout(txt, 1);
        lay->addLayout(mid);

        subLbl->setObjectName("muted");
        lay->addWidget(subLbl);
        return card;
    };

    auto *flowRow = new QHBoxLayout;
    flowRow->setSpacing(12);
    flowRow->addWidget(makeEndCard("指挥方（发派端）", callerIcon, callerHostLabel, callerModelLabel, callerProbeBadge, callerSessionLabel), 1);
    flowRow->addWidget(arrowWidget, 0, Qt::AlignVCenter);
    flowRow->addWidget(makeEndCard("执行方（执行端）", execIcon, execHostLabel, execModelLabel, execProbeBadge, execDetailLabel), 1);
    heroLayout->addLayout(flowRow);
    root->addWidget(heroCard);

    // Lower splitter: Model-to-Model Pairs Matrix + Recent Dispatches
    auto *lower = new QSplitter(Qt::Horizontal);

    auto *pairsPane = new QWidget;
    auto *pairsLayout = new QVBoxLayout(pairsPane);
    pairsLayout->setContentsMargins(0, 0, 4, 0);
    auto *pairsTitle = new QLabel("模型指挥关系汇总（谁指挥谁）");
    pairsTitle->setObjectName("paneTitle");
    pairsTable->setColumnCount(5);
    pairsTable->setHorizontalHeaderLabels({"指挥模型", "执行模型", "方式", "活跃 / 总计", "最近时间"});
    pairsTable->setEditTriggers(QAbstractItemView::NoEditTriggers);
    pairsTable->setSelectionBehavior(QAbstractItemView::SelectRows);
    pairsTable->setAlternatingRowColors(true);
    pairsTable->verticalHeader()->setVisible(false);
    pairsTable->horizontalHeader()->setSectionResizeMode(0, QHeaderView::Stretch);
    pairsTable->horizontalHeader()->setSectionResizeMode(1, QHeaderView::Stretch);
    pairsTable->horizontalHeader()->setSectionResizeMode(2, QHeaderView::ResizeToContents);
    pairsTable->horizontalHeader()->setSectionResizeMode(3, QHeaderView::ResizeToContents);
    pairsTable->horizontalHeader()->setSectionResizeMode(4, QHeaderView::ResizeToContents);
    pairsLayout->addWidget(pairsTitle);
    pairsLayout->addWidget(pairsTable, 1);

    auto *recentPane = new QWidget;
    auto *recentLayout = new QVBoxLayout(recentPane);
    recentLayout->setContentsMargins(4, 0, 0, 0);
    auto *recentTitle = new QLabel("最近转发记录（点击切换上方拓扑）");
    recentTitle->setObjectName("paneTitle");
    recentLayout->addWidget(recentTitle);
    recentLayout->addWidget(recentList, 1);

    lower->addWidget(pairsPane);
    lower->addWidget(recentPane);
    lower->setStretchFactor(0, 3);
    lower->setStretchFactor(1, 2);
    root->addWidget(lower, 1);

    // Signals
    connect(refreshBtn, &QPushButton::clicked, this, [this] { if (refreshRequested) refreshRequested(); });
    connect(fetchModelsBtn, &QPushButton::clicked, this, [this] {
        if (fetchModelsRequested) fetchModelsRequested(selectedConfigHost());
    });
    connect(hostCombo, &QComboBox::currentIndexChanged, this, [this](int) {
        editingDirty = false;
        syncControlsFromHost(selectedConfigHost());
    });
    connect(modelCombo, &QComboBox::currentTextChanged, this, [this](const QString &txt) {
        editingDirty = true;
        updateEffortsForModel(selectedConfigHost(), txt.trimmed());
    });
    connect(providerCombo, &QComboBox::currentTextChanged, this, [this] { editingDirty = true; });
    connect(effortCombo, &QComboBox::currentIndexChanged, this, [this] { editingDirty = true; });
    connect(modeCombo, &QComboBox::currentIndexChanged, this, [this] { editingDirty = true; });

    connect(saveDefaultBtn, &QPushButton::clicked, this, [this] {
        if (!saveDefaultRequested) return;
        const QString host = selectedConfigHost();
        QString modelVal = modelCombo->currentData().toString();
        const QString typedModel = modelCombo->currentText().trimmed();
        if (modelCombo->findText(typedModel) < 0) modelVal = typedModel;
        else if (modelVal.isEmpty() && typedModel != "跟随端默认") modelVal = typedModel;

        QString provVal = providerCombo->currentData().toString();
        const QString typedProv = providerCombo->currentText().trimmed();
        if (providerCombo->findText(typedProv) < 0) provVal = typedProv;
        else if (typedProv == "默认通道") provVal = "";

        editingDirty = false;
        saveDefaultRequested(QJsonObject{
            {"host", host},
            {"model", modelVal},
            {"provider", provVal},
            {"reasoning_effort", effortCombo->currentData().toString()},
            {"mode", modeCombo->currentData().toString()},
        });
    });

    connect(openTaskBtn, &QPushButton::clicked, this, [this] {
        if (!selectedTaskId.isEmpty() && openProgressRequested) openProgressRequested(selectedTaskId);
    });
    connect(cancelTaskBtn, &QPushButton::clicked, this, [this] {
        if (!selectedTaskId.isEmpty() && cancelRequested) cancelRequested(selectedTaskId);
    });
    connect(recentList, &QListWidget::currentItemChanged, this, [this](QListWidgetItem *cur, QListWidgetItem *) {
        if (!cur) return;
        selectedTaskId = cur->data(Qt::UserRole).toString();
        for (const auto &val : routeData.value("recent").toArray()) {
            const auto obj = val.toObject();
            if (obj.value("task_id").toString() == selectedTaskId) {
                renderHero(obj);
                break;
            }
        }
    });
    connect(recentList, &QListWidget::itemDoubleClicked, this, [this](QListWidgetItem *item) {
        if (!item) return;
        const QString id = item->data(Qt::UserRole).toString();
        if (!id.isEmpty() && openProgressRequested) openProgressRequested(id);
    });

    renderAll();
}

void RoutingView::setFetchBusy(bool busy) {
    fetchModelsBtn->setEnabled(!busy);
    fetchModelsBtn->setText(busy ? "获取中…" : "获取模型");
}

void RoutingView::setModelsPayload(const QJsonObject &payload) {
    if (payload.isEmpty()) return;
    modelsLoadedOnce = true;
    if (payload.contains("by_host")) {
        modelsByHost = payload.value("by_host").toObject();
    }
    if (payload.contains("defaults")) {
        defaultsData = payload.value("defaults").toObject();
        renderDefaultsSummary();
    }
    editingDirty = false;
    syncControlsFromHost(selectedConfigHost());
}

void RoutingView::setDefaults(const QJsonObject &defaults) {
    if (defaults.isEmpty()) return;
    defaultsData = defaults;
    renderDefaultsSummary();
    if (!editingDirty) {
        syncControlsFromHost(selectedConfigHost());
    }
}

void RoutingView::syncControlsFromHost(const QString &host) {
    const auto saved = defaultsData.value(host).toObject();
    const auto hostModels = modelsByHost.value(host).toObject();

    const QString savedModel = saved.value("model").toString();
    const QString activeModel = hostModels.value("active_model").toString();
    const QString savedProvider = saved.value("provider").toString();
    const QString savedEffort = saved.value("reasoning_effort").toString();
    const QString savedMode = saved.value("mode").toString("auto");

    {
        const QSignalBlocker block(modelCombo);
        modelCombo->clear();
        modelCombo->addItem("跟随端默认", "");
        QSet<QString> seen;
        for (const auto &val : hostModels.value("models").toArray()) {
            const auto m = val.toObject();
            const QString slug = m.value("slug").toString();
            if (slug.isEmpty() || seen.contains(slug)) continue;
            seen.insert(slug);
            const bool isDef = m.value("is_default").toBool();
            const QString label = isDef ? (slug + "  (端默认)") : slug;
            modelCombo->addItem(label, slug);
        }
        const QString target = !savedModel.isEmpty() ? savedModel : activeModel;
        if (!target.isEmpty()) {
            const int idx = modelCombo->findData(target);
            if (idx >= 0) modelCombo->setCurrentIndex(idx);
            else modelCombo->setEditText(target);
        } else {
            modelCombo->setCurrentIndex(0);
        }
    }

    {
        const QSignalBlocker block(providerCombo);
        providerCombo->clear();
        providerCombo->addItem("默认通道", "");
        for (const auto &val : hostModels.value("providers").toArray()) {
            const auto p = val.toObject();
            const QString id = p.value("id").toString();
            if (!id.isEmpty()) providerCombo->addItem(id, id);
        }
        if (!savedProvider.isEmpty()) {
            const int idx = providerCombo->findData(savedProvider);
            if (idx >= 0) providerCombo->setCurrentIndex(idx);
            else providerCombo->setEditText(savedProvider);
        } else {
            providerCombo->setCurrentIndex(0);
        }
    }

    updateEffortsForModel(host, savedModel.isEmpty() ? activeModel : savedModel);
    {
        const QSignalBlocker block(effortCombo);
        const int idx = effortCombo->findData(savedEffort);
        effortCombo->setCurrentIndex(idx >= 0 ? idx : 0);
    }

    {
        const QSignalBlocker block(modeCombo);
        const int idx = modeCombo->findData(savedMode);
        modeCombo->setCurrentIndex(idx >= 0 ? idx : 0);
    }
}

void RoutingView::updateEffortsForModel(const QString &host, const QString &modelSlug) {
    const QString prev = effortCombo->currentData().toString();
    QStringList levels;
    const auto hostModels = modelsByHost.value(host).toObject();
    for (const auto &val : hostModels.value("models").toArray()) {
        const auto m = val.toObject();
        if (m.value("slug").toString() == modelSlug) {
            for (const auto &lv : m.value("supported_reasoning_levels").toArray()) {
                levels.append(lv.toString());
            }
            break;
        }
    }
    if (levels.isEmpty()) {
        levels = {"low", "medium", "high", "xhigh", "max", "ultra"};
    }
    const QSignalBlocker block(effortCombo);
    effortCombo->clear();
    effortCombo->addItem("默认强度", "");
    for (const auto &lv : levels) effortCombo->addItem(lv, lv);
    const int idx = effortCombo->findData(prev);
    effortCombo->setCurrentIndex(idx >= 0 ? idx : 0);
}

void RoutingView::renderDefaultsSummary() {
    QStringList parts;
    for (const auto &host : {"codex", "cursor", "claude", "antigravity"}) {
        const auto d = defaultsData.value(host).toObject();
        const QString model = d.value("model").toString();
        const QString provider = d.value("provider").toString();
        const QString effort = d.value("reasoning_effort").toString();
        const QString mode = d.value("mode").toString("auto");
        QString val = model.isEmpty() ? QString("自动") : BridgeUi::formatModelDisplay(model, provider, effort);
        if (mode != "auto") val += " [" + mode.toUpper() + "]";
        parts << (BridgeUi::hostLabel(host) + " → " + val);
    }
    defaultsSummary->setText("当前指定：" + parts.join("   ·   "));
}

void RoutingView::setState(const QJsonObject &routes, const QJsonObject &probe, const QJsonObject &defaults) {
    if (!defaults.isEmpty() && defaults != defaultsData) {
        setDefaults(defaults);
    }
    const QByteArray sig = QJsonDocument(routes).toJson(QJsonDocument::Compact)
        + "|" + QJsonDocument(probe).toJson(QJsonDocument::Compact);
    if (sig == lastSignature) {
        const auto recent = routes.value("recent").toArray();
        const int row = recentList->currentRow();
        if (row >= 0 && row < recent.size()) renderHero(recent.at(row).toObject());
        return;
    }
    lastSignature = sig;
    routeData = routes;
    probeData = probe;
    renderAll();
}

void RoutingView::renderAll() {
    const auto totals = routeData.value("totals").toObject();
    activeCount->setText(QString::number(totals.value("active").toInt()));
    pairCount->setText(QString::number(totals.value("unique_pairs").toInt()));
    totalCount->setText(QString::number(totals.value("total").toInt()));
    completedCount->setText(QString::number(totals.value("completed").toInt()));

    const auto pairs = routeData.value("pairs").toArray();
    pairsTable->setRowCount(pairs.size());
    for (int r = 0; r < pairs.size(); ++r) {
        const auto p = pairs.at(r).toObject();
        const QString caller = BridgeUi::hostLabel(p.value("caller_host").toString()) + " · " + p.value("caller_model").toString();
        const QString exec = BridgeUi::hostLabel(p.value("executor_host").toString()) + " · "
            + BridgeUi::formatModelDisplay(p.value("executor_model").toString(), p.value("executor_provider").toString());
        const QString mode = p.value("mode").toString().toUpper();
        const QString stats = QString("%1 活跃 / %2 总计（%3 成）")
            .arg(p.value("running").toInt()).arg(p.value("total").toInt()).arg(p.value("completed").toInt());
        pairsTable->setItem(r, 0, new QTableWidgetItem(caller));
        pairsTable->setItem(r, 1, new QTableWidgetItem(exec));
        pairsTable->setItem(r, 2, new QTableWidgetItem(mode));
        pairsTable->setItem(r, 3, new QTableWidgetItem(stats));
        pairsTable->setItem(r, 4, new QTableWidgetItem(BridgeUi::formatTime(p.value("last_seen").toDouble())));
    }

    const auto recent = routeData.value("recent").toArray();
    {
        const QSignalBlocker block(recentList);
        recentList->clear();
        for (const auto &val : recent) {
            const auto rec = val.toObject();
            const QString id = rec.value("task_id").toString();
            const QString label = QString("[%1] %2 (%3) → %4 (%5)\n%6 · %7")
                .arg(BridgeUi::statusText(rec.value("status").toString()),
                     BridgeUi::hostLabel(rec.value("caller_host").toString()),
                     rec.value("caller_model").toString(),
                     BridgeUi::hostLabel(rec.value("executor_host").toString()),
                     rec.value("executor_model").toString(),
                     rec.value("title").toString().left(46),
                     BridgeUi::formatTime(rec.value("updated_at").toDouble()));
            auto *item = new QListWidgetItem(label);
            item->setData(Qt::UserRole, id);
            recentList->addItem(item);
        }
    }

    if (recent.isEmpty()) {
        selectedTaskId.clear();
        lastNewestTaskId_.clear();
        activeStatuses.clear();
        arrowWidget->setFlow({}, {}, {}, {}, false, false);
        heroCard->hide();
        emptyHero->show();
        return;
    }

    heroCard->show();
    emptyHero->hide();

    QJsonObject picked;
    const QString newest = recent.first().toObject().value("task_id").toString();
    QString newlyActive;
    QHash<QString, QString> currentActive;
    for (const auto &val : recent) {
        const auto rec = val.toObject();
        const QString id = rec.value("task_id").toString();
        const QString status = rec.value("status").toString();
        if (status == "running" || status == "queued") {
            currentActive.insert(id, status);
            if (newlyActive.isEmpty() && activeStatuses.value(id) != status) newlyActive = id;
        }
    }
    if (newest != lastNewestTaskId_) selectedTaskId = newest;
    else if (!newlyActive.isEmpty()) selectedTaskId = newlyActive;
    activeStatuses = currentActive;
    lastNewestTaskId_ = newest;
    for (const auto &val : recent) {
        const auto rec = val.toObject();
        if (rec.value("task_id").toString() == selectedTaskId) {
            picked = rec;
            break;
        }
    }
    if (picked.isEmpty()) {
        picked = recent.first().toObject();
        selectedTaskId = picked.value("task_id").toString();
    }

    for (int i = 0; i < recentList->count(); ++i) {
        if (recentList->item(i)->data(Qt::UserRole).toString() == selectedTaskId) {
            const QSignalBlocker block(recentList);
            recentList->setCurrentRow(i);
            break;
        }
    }
    renderHero(picked);
}

void RoutingView::renderHero(const QJsonObject &record) {
    if (record.isEmpty()) return;
    const QString taskId = record.value("task_id").toString();
    const QString status = record.value("status").toString();
    const bool active = (status == "running" || status == "queued");
    const QString mode = record.value("mode").toString().toUpper();

    heroTaskTitle->setText(QString("%1  (%2)").arg(record.value("title").toString(), taskId));
    cancelTaskBtn->setVisible(active);
    cancelTaskBtn->setEnabled(active);

    const QString cHost = record.value("caller_host").toString();
    const QString cModel = record.value("caller_model").toString();
    const QString cSession = record.value("caller_session_id").toString();
    callerIcon->setPixmap(BridgeUi::brandPixmap(cHost, 30));
    callerHostLabel->setText(BridgeUi::hostLabel(cHost));
    callerModelLabel->setText(cModel.isEmpty() ? QString("未上报模型") : cModel);
    callerSessionLabel->setText(cSession.isEmpty() ? QString("会话：默认") : ("会话：" + cSession));

    QString cProbeState = "未采样";
    QString cProbeTone = "";
    for (const auto &val : probeData.value("controllers").toArray()) {
        const auto ctrl = val.toObject();
        if (ctrl.value("host").toString() == cHost &&
            (cSession.isEmpty() || ctrl.value("session_id").toString() == cSession)) {
            const QString st = ctrl.value("state").toString();
            if (st == "working" || st == "active") { cProbeState = "探针: 活跃"; cProbeTone = "success"; }
            else if (st == "idle") { cProbeState = "探针: 空闲"; cProbeTone = ""; }
            else if (st == "aborted") { cProbeState = "探针: 已中止"; cProbeTone = "danger"; }
            else { cProbeState = "探针: " + st; }
            break;
        }
    }
    BridgeUi::updateBadge(callerProbeBadge, cProbeState, cProbeTone);

    QColor arrowColor(Theme::secondary);
    if (status == "running") arrowColor = QColor(Theme::primary);
    else if (status == "queued") arrowColor = QColor(Theme::warning);
    else if (status == "completed") arrowColor = QColor(Theme::success);
    else if (status == "failed" || status == "cancelled") arrowColor = QColor(Theme::danger);
    const QString modeTag = mode == "CLI" ? "CLI 直拉" : "MCP 托管";
    arrowWidget->setFlow(modeTag, BridgeUi::statusText(status), arrowColor, taskId + "/" + record.value("attempt_id").toString(),
                         status == "running", status == "completed");

    const QString eHost = record.value("executor_host").toString();
    const QString eModel = BridgeUi::formatModelDisplay(
        record.value("executor_model").toString(),
        record.value("executor_provider").toString(),
        record.value("reasoning_effort").toString());
    execIcon->setPixmap(BridgeUi::brandPixmap(eHost, 30));
    execHostLabel->setText(BridgeUi::hostLabel(eHost));
    execModelLabel->setText(eModel);

    const auto execProbe = probeData.value("executors").toObject().value(taskId).toObject();
    if (active && !execProbe.isEmpty()) {
        const QString h = execProbe.value("health").toString();
        BridgeUi::updateBadge(execProbeBadge, "探针: " + BridgeUi::healthText(h), BridgeUi::healthTone(h));
    } else {
        BridgeUi::updateBadge(execProbeBadge, BridgeUi::statusText(status), BridgeUi::statusTone(status));
    }
    QStringList details{QString("耗时 %1").arg(BridgeUi::formatDuration(
        record.value("started_at").toDouble(), record.value("finished_at").toDouble(), active))};
    const QString progress = record.value("progress_text").toString();
    const QString detail = execProbe.value("detail").toString();
    if (!progress.isEmpty()) details << progress;
    if (active && !detail.isEmpty() && detail != progress) details << detail;
    execDetailLabel->setText(details.join("  ·  "));
}
