#pragma once
#include <QtWidgets>
#include <functional>
#include "elidedlabel.h"
#include "theme.h"

class RoutingView : public QWidget {
    QJsonObject routing;
    QList<QPair<QString, QString>> listedAttempts;
    QComboBox *attempts = new QComboBox;
    QLabel *clock = new QLabel("等待项目状态");
    QLabel *empty = new QLabel("派发任务后，这里会显示实际经过的执行链路。");
    QFrame *route = new QFrame;
    QLabel *source = new QLabel, *target = new QLabel;
    ElidedLabel *sourceSession = new ElidedLabel, *targetModel = new ElidedLabel;
    QLabel *decision = new QLabel, *progress = new QLabel, *native = new QLabel;
    QLabel *outbound = new QLabel("→");
    QPushButton *open = new QPushButton("查看任务详情");
    QMap<QString, QLabel *> counters;

    static QString field(const QJsonObject &object, const char *key) {
        return object.value(key).toString();
    }
    static QString stamp(const QString &value) {
        const auto time = QDateTime::fromString(value, Qt::ISODate);
        return time.isValid() ? time.toLocalTime().toString("MM-dd HH:mm:ss") : QString("未记录");
    }
    static QFrame *node(const QString &role, QLabel *name, ElidedLabel *detail) {
        auto *card = new QFrame;
        card->setObjectName("surfaceCard");
        card->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
        auto *layout = new QVBoxLayout(card);
        layout->setContentsMargins(12, 12, 12, 12);
        auto *label = new QLabel(role);
        label->setObjectName("muted");
        name->setObjectName("taskHeading");
        name->setWordWrap(true);
        if (detail) detail->setObjectName("muted");
        layout->addWidget(label);
        layout->addWidget(name);
        if (detail) layout->addWidget(detail);
        return card;
    }
    static QLabel *plain(const QString &text = {}) {
        auto *label = new QLabel(text);
        label->setTextFormat(Qt::PlainText);
        label->setWordWrap(true);
        return label;
    }
    QJsonObject selection() const {
        const auto records = routing.value("attempts").toArray();
        return attempts->currentIndex() < 0 ? QJsonObject{} : records.at(attempts->currentIndex()).toObject();
    }
    void render() {
        const auto selected = selection();
        route->setVisible(!selected.isEmpty());
        empty->setVisible(selected.isEmpty());
        if (selected.isEmpty()) return;

        const auto origin = selected.value("source").toObject();
        const auto host = field(origin, "host");
        const auto session = field(origin, "session_id");
        const auto executor = field(selected, "executor");
        source->setText(host.isEmpty() ? QString("主控未记录") : host.toUpper());
        sourceSession->setText(session.isEmpty() ? QString("会话未记录") : session);
        sourceSession->setToolTip(session);
        target->setText(executor.section(':', 0, 0).toUpper());
        target->setToolTip(executor);
        const auto provider = field(selected, "provider");
        const auto model = field(selected, "model");
        const auto modelLabel = provider.isEmpty() ? model : (model.isEmpty() ? provider : provider + " / " + model);
        targetModel->setText(modelLabel.isEmpty() ? QString("模型未记录") : modelLabel);
        targetModel->setToolTip(modelLabel);

        const auto state = field(selected, "dispatch_state");
        outbound->setStyleSheet(QString("color:%1; font-weight:600;").arg(
            state == "delivered" ? Theme::success : state == "not_delivered" || state == "unknown" ? Theme::warning : Theme::secondary));
        static const QMap<QString, QString> decisions{
            {"prepared", "正在准备派发"}, {"sending", "转发中 · 等待送达确认"},
            {"unknown", "送达待确认 · 保留原尝试"}, {"delivered", "已送达执行端"},
            {"not_delivered", "未送达 · 派发准备失败"}};
        const auto requested = field(selected, "requested_executor");
        const auto picked = requested.isEmpty() || requested == executor ? executor : requested + " → " + executor;
        decision->setText(decisions.value(state, "送达状态未记录") + "  ·  " + picked);
        decision->setStyleSheet(QString("color:%1; font-weight:600;").arg(
            state == "delivered" ? Theme::success : state == "not_delivered" || state == "unknown" ? Theme::warning : Theme::text));

        static const QMap<QString, QString> statuses{{"queued", "排队中"}, {"prepared", "准备中"}, {"dispatched", "已派发"},
            {"running", "执行中"}, {"blocked", "阻塞"}, {"completed", "已交付"}, {"in_review", "审查中"},
            {"accepted", "已验收"}, {"failed", "失败"}, {"cancelled", "已取消"}, {"cancelling", "正在取消"},
            {"rework", "待整改"}, {"unknown", "待确认"}};
        const auto status = field(selected, "status");
        progress->setText(QString("%1  ·  %2\n派发记录时间 %3  ·  最近变更 %4")
            .arg(field(selected, "attempt_id"), statuses.value(status, status),
                 stamp(field(selected, "created_at")), stamp(field(selected, "updated_at"))));
        const auto parent = field(selected, "parent_session_id");
        const auto child = field(selected, "native_session_id");
        const auto effort = field(selected, "reasoning_effort");
        QStringList facts;
        if (!parent.isEmpty()) facts << "目标父会话  " + parent;
        if (!child.isEmpty()) facts << "原生执行会话  " + child;
        if (!effort.isEmpty()) facts << "推理强度  " + effort;
        native->setText(facts.join("\n"));
        native->setVisible(!facts.isEmpty());
    }
public:
    std::function<void(QString, QString)> taskRequested;
    std::function<void()> refreshRequested;

    explicit RoutingView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *outer = new QVBoxLayout(this);
        outer->setContentsMargins(0, 10, 0, 0);
        auto *bar = new QHBoxLayout;
        auto *heading = new QLabel("转发路由");
        heading->setObjectName("taskHeading");
        clock->setObjectName("muted");
        auto *refresh = new QPushButton("刷新路由");
        bar->addWidget(heading, 1);
        bar->addWidget(clock);
        bar->addWidget(refresh);
        outer->addLayout(bar);
        connect(refresh, &QPushButton::clicked, this, [this] { if (refreshRequested) refreshRequested(); });

        auto *scroll = new QScrollArea;
        scroll->setFrameShape(QFrame::NoFrame);
        scroll->setWidgetResizable(true);
        auto *content = new QWidget;
        auto *layout = new QVBoxLayout(content);
        layout->setContentsMargins(0, 10, 6, 0);
        layout->setSpacing(12);
        scroll->setWidget(content);
        outer->addWidget(scroll, 1);
        auto *stats = new QHBoxLayout;
        for (const auto &entry : {qMakePair("attempts", "派发尝试"), qMakePair("delivered", "已送达"),
                                  qMakePair("uncertain", "待确认"), qMakePair("not_delivered", "未送达")}) {
            auto *count = new QLabel("—");
            counters.insert(entry.first, count);
            stats->addWidget(node(entry.second, count, nullptr), 1);
        }
        layout->addLayout(stats);
        attempts->setAccessibleName("最近派发记录");
        attempts->setEnabled(false);
        attempts->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
        auto *selector = new QHBoxLayout;
        selector->addWidget(new QLabel("最近派发"));
        selector->addWidget(attempts, 1);
        layout->addLayout(selector);
        empty->setObjectName("emptyState");
        empty->setWordWrap(true);
        layout->addWidget(empty);

        route->setObjectName("surfaceCard");
        auto *body = new QVBoxLayout(route);
        body->setContentsMargins(14, 14, 14, 14);
        body->setSpacing(12);
        auto *flow = new QHBoxLayout;
        auto *bridge = new ElidedLabel;
        bridge->setText("项目调度与回执");
        flow->addWidget(node("发起端", source, sourceSession), 1);
        flow->addWidget(new QLabel("→"));
        flow->addWidget(node("转发服务", new QLabel("Conductor"), bridge), 1);
        flow->addWidget(outbound);
        flow->addWidget(node("执行端", target, targetModel), 1);
        body->addLayout(flow);
        for (auto *label : {source, target, decision, progress, native}) label->setTextFormat(Qt::PlainText);
        auto *headingDecision = plain("路由决定与进度");
        headingDecision->setObjectName("paneTitle");
        body->addWidget(headingDecision);
        for (auto *label : {decision, progress, native}) { label->setWordWrap(true); body->addWidget(label); }
        body->addWidget(open, 0, Qt::AlignLeft);
        layout->addWidget(route);
        layout->addStretch();
        connect(attempts, &QComboBox::currentIndexChanged, this, [this] { render(); });
        connect(open, &QPushButton::clicked, this, [this] { if (taskRequested) taskRequested(field(selection(), "task_id"), field(selection(), "attempt_id")); });
        render();
    }
    void setState(const QJsonObject &value) {
        clock->setText("自动更新 · " + QTime::currentTime().toString("HH:mm:ss"));
        if (routing == value) return;
        const auto previous = attempts->currentData().toString();
        const bool followLatest = attempts->currentIndex() <= 0;
        routing = value;
        const auto totals = value.value("totals").toObject();
        for (auto i = counters.cbegin(); i != counters.cend(); ++i) i.value()->setText(QString::number(totals.value(i.key()).toInt()));
        QList<QPair<QString, QString>> items;
        for (const auto &item : value.value("attempts").toArray()) {
            const auto record = item.toObject();
            items.append({field(record, "attempt_id"), QString("%1  ·  %2  ·  尝试 %3")
                .arg(stamp(field(record, "created_at")), field(record, "title")).arg(record.value("seq").toInt())});
        }
        if (listedAttempts != items) {
            listedAttempts = items;
            const QSignalBlocker block(attempts);
            attempts->clear();
            for (const auto &item : items) attempts->addItem(item.second, item.first);
            const int retained = attempts->findData(previous);
            attempts->setCurrentIndex(!followLatest && retained >= 0 ? retained : (attempts->count() ? 0 : -1));
            attempts->setEnabled(attempts->count() > 0);
        }
        render();
    }
    void unavailable() { clock->setText("连接异常 · 显示最近记录"); }
};
