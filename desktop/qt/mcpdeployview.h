#pragma once
#include <QtWidgets>
#include <QVariantAnimation>
#include <functional>
#include "elidedlabel.h"

class ToggleSwitch : public QAbstractButton {
    qreal thumbPos = 0.0;
    QVariantAnimation *anim = nullptr;
    bool hovered = false;

protected:
    void paintEvent(QPaintEvent *) override;
    void enterEvent(QEnterEvent *event) override;
    void leaveEvent(QEvent *event) override;

public:
    explicit ToggleSwitch(QWidget *parent = nullptr);
    void setCheckedAnimated(bool checked, bool animate = true);
};

class McpDeployView : public QWidget {
    struct HostCard {
        QString host;
        QLabel *statusBadge = nullptr;
        QLabel *cliBadge = nullptr;
        ElidedLabel *pathLabel = nullptr;
        QLabel *detailLabel = nullptr;
        ToggleSwitch *toggle = nullptr;
    };

    ElidedLabel *serverMeta = new ElidedLabel;
    QLabel *probeResultBadge = new QLabel;
    QPushButton *probeBtn = new QPushButton("连通性自检 (Handshake)");
    QMap<QString, HostCard> cards;
    QSet<QString> busyHosts;
    bool probeBusy = false;
    QPlainTextEdit *receiptView = new QPlainTextEdit;

    QFrame *buildCard(const QString &host, const QString &title);

public:
    explicit McpDeployView(QWidget *parent = nullptr);

    std::function<void(QString)> installRequested;
    std::function<void(QString)> uninstallRequested;
    std::function<void()> probeRequested;
    std::function<void()> refreshRequested;

    void setHostBusy(const QString &host, bool busy, const QString &hint = {});
    void setProbeBusy(bool busy);
    void setState(const QJsonObject &mcp);
    void setReceipt(const QString &summary, const QJsonObject &payload, bool ok = true);
};
