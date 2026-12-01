#pragma once
#include <QtWidgets>
#include <QSvgRenderer>
#include <QDateTime>
#include "theme.h"

namespace BridgeUi {

inline QString hostLabel(const QString &host) {
    const QString h = host.trimmed().toLower();
    if (h == "antigravity") return "Antigravity";
    if (h == "cursor") return "Cursor";
    if (h == "codex") return "Codex";
    if (h == "claude") return "Claude Code";
    if (h == "gui") return "桌面端";
    return host.isEmpty() ? QString("未知端") : host;
}

inline QString brandIconResource(const QString &host) {
    const QString h = host.trimmed().toLower();
    if (h == "antigravity") return ":/icons/brands/antigravity.svg";
    if (h == "cursor") return ":/icons/brands/cursor.svg";
    if (h == "codex") return ":/icons/brands/openai.svg";
    if (h == "claude") return ":/icons/brands/claude-color.svg";
    return ":/icons/cluster.svg";
}

inline QPixmap brandPixmap(const QString &host, int size = 24) {
    const QString res = brandIconResource(host);
    QFile file(res);
    if (!file.open(QIODevice::ReadOnly)) return {};
    QByteArray data = file.readAll();
    const QString h = host.trimmed().toLower();
    if (h != "claude") {
        data.replace("currentColor", "#f0f0f0");
        if (!data.contains("fill=")) data.replace("<svg ", "<svg fill=\"#f0f0f0\" ");
    }
    QSvgRenderer renderer(data);
    QPixmap pix(size * 2, size * 2);
    pix.setDevicePixelRatio(2.0);
    pix.fill(Qt::transparent);
    QPainter painter(&pix);
    renderer.render(&painter, QRectF(0, 0, size, size));
    painter.end();
    return pix;
}

inline QString statusText(const QString &status) {
    if (status == "queued") return "排队中";
    if (status == "running") return "执行中";
    if (status == "completed") return "已完成";
    if (status == "failed") return "失败";
    if (status == "cancelled") return "已中止";
    return status;
}

inline QString statusTone(const QString &status) {
    if (status == "running") return "info";
    if (status == "queued") return "warning";
    if (status == "completed") return "success";
    if (status == "failed" || status == "cancelled") return "danger";
    return "";
}

inline QString healthText(const QString &health) {
    if (health == "active") return "活跃";
    if (health == "queued" || health == "awaiting_worker") return "等待接单";
    if (health == "quiet") return "静默";
    if (health == "looping") return "疑似循环";
    if (health == "exited") return "进程已退";
    if (health == "worker_offline") return "执行端离线";
    return "未知";
}

inline QString healthTone(const QString &health) {
    if (health == "active") return "success";
    if (health == "queued" || health == "awaiting_worker" || health == "quiet") return "warning";
    if (health == "looping" || health == "exited" || health == "worker_offline") return "danger";
    return "";
}

inline QString formatTime(double epochSec) {
    if (epochSec <= 0.0) return "—";
    return QDateTime::fromSecsSinceEpoch(static_cast<qint64>(epochSec)).toLocalTime().toString("MM-dd HH:mm:ss");
}

inline QString formatDuration(double startedAt, double finishedAt, bool active) {
    if (startedAt <= 0.0) return "—";
    const double end = active ? static_cast<double>(QDateTime::currentSecsSinceEpoch()) : finishedAt;
    const qint64 secs = qMax<qint64>(0, static_cast<qint64>(end - startedAt));
    if (secs < 60) return QString("%1s").arg(secs);
    const qint64 mins = secs / 60;
    const qint64 rem = secs % 60;
    if (mins < 60) return QString("%1m %2s").arg(mins).arg(rem, 2, 10, QChar('0'));
    return QString("%1h %2m").arg(mins / 60).arg(mins % 60, 2, 10, QChar('0'));
}

inline QString formatModelDisplay(const QString &model, const QString &provider = {}, const QString &effort = {}) {
    QString base = model.trimmed();
    const QString prov = provider.trimmed();
    if (!prov.isEmpty() && !base.isEmpty()) base = prov + " / " + base;
    else if (!prov.isEmpty()) base = prov;
    if (base.isEmpty()) base = "默认模型";
    if (!effort.trimmed().isEmpty()) base += " · " + effort.trimmed();
    return base;
}

inline QLabel *makeBadge(const QString &text, const QString &tone = {}) {
    auto *label = new QLabel(text);
    label->setObjectName("statusBadge");
    label->setProperty("tone", tone);
    label->setAlignment(Qt::AlignCenter);
    label->setSizePolicy(QSizePolicy::Maximum, QSizePolicy::Fixed);
    return label;
}

inline void updateBadge(QLabel *label, const QString &text, const QString &tone) {
    label->setText(text);
    if (label->property("tone").toString() != tone) {
        label->setProperty("tone", tone);
        label->style()->unpolish(label);
        label->style()->polish(label);
    }
}

inline QFrame *makeKpiCard(const QString &caption, QLabel **valueOut) {
    auto *card = new QFrame;
    card->setObjectName("surfaceCard");
    auto *layout = new QVBoxLayout(card);
    layout->setContentsMargins(14, 10, 14, 10);
    layout->setSpacing(4);
    auto *cap = new QLabel(caption);
    cap->setObjectName("muted");
    auto *val = new QLabel("0");
    val->setObjectName("taskHeading");
    layout->addWidget(cap);
    layout->addWidget(val);
    if (valueOut) *valueOut = val;
    return card;
}

} // namespace BridgeUi
