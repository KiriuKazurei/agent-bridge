#pragma once
#include <QtWidgets>
#include <QJsonObject>
#include <functional>
#include "elidedlabel.h"

class VersionsView : public QWidget {
    struct VersionCard {
        QString id;
        QString name;
        QString category;
        QLabel *statusBadge = nullptr;
        QLabel *versionLabel = nullptr;
        ElidedLabel *pathLabel = nullptr;
        QLabel *rollbackHint = nullptr;
        QPushButton *updateBtn = nullptr;
        QPushButton *rollbackBtn = nullptr;
        QString rollbackVersion;
        bool busy = false;
    };

    ElidedLabel *summaryMeta = new ElidedLabel;
    QLabel *checkingBadge = nullptr;
    QPushButton *checkBtn = new QPushButton("检测全部版本");
    QPushButton *cleanupBtn = new QPushButton("清理过期备份");
    QMap<QString, VersionCard> cards;
    QPlainTextEdit *logView = new QPlainTextEdit;
    bool loadedOnce = false;
    bool activeWork = false;
    QString lastJobSignature;

    QFrame *buildCard(const QString &id, const QString &name, const QString &host, const QString &category);

public:
    explicit VersionsView(QWidget *parent = nullptr);

    std::function<void()> checkRequested;
    std::function<void(QString)> updateRequested;
    std::function<void(QString)> rollbackRequested;
    std::function<void()> cleanupRequested;

    bool hasLoaded() const { return loadedOnce; }
    bool hasActiveWork() const { return activeWork; }

    void setState(const QJsonObject &payload);
    void appendLog(const QString &line);
};
