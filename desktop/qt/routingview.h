#pragma once
#include <QtWidgets>
#include <functional>
#include "elidedlabel.h"

class RouteArrowWidget : public QWidget {
    QString modeText = "CLI";
    QString statusText = "等待派发";
    QColor lineColor = QColor("#69b1ff");
    QVariantAnimation flowAnimation;
    QString routeKey;
    bool awaitingReply = false;
    bool returning = false;
    bool motionEnabled() const;

protected:
    void paintEvent(QPaintEvent *) override;
    void showEvent(QShowEvent *event) override;
    void hideEvent(QHideEvent *event) override;

public:
    explicit RouteArrowWidget(QWidget *parent = nullptr);
    void setFlow(const QString &mode, const QString &status, const QColor &color, const QString &key, bool running, bool completed);
};

class RoutingView : public QWidget {
    QJsonObject routeData;
    QJsonObject probeData;
    QJsonObject defaultsData;
    QJsonObject modelsByHost;
    QString selectedTaskId;
    QString lastNewestTaskId_;
    QHash<QString, QString> activeStatuses;
    QByteArray lastSignature;
    bool editingDirty = false;
    bool modelsLoadedOnce = false;

    // Default Model Pinning Controls
    QComboBox *hostCombo = new QComboBox;
    QComboBox *modelCombo = new QComboBox;
    QComboBox *providerCombo = new QComboBox;
    QComboBox *effortCombo = new QComboBox;
    QComboBox *modeCombo = new QComboBox;
    QPushButton *fetchModelsBtn = new QPushButton("获取模型");
    QPushButton *saveDefaultBtn = new QPushButton("保存指定");
    ElidedLabel *defaultsSummary = new ElidedLabel;

    QLabel *totalCount = nullptr;
    QLabel *activeCount = nullptr;
    QLabel *pairCount = nullptr;
    QLabel *completedCount = nullptr;

    QFrame *heroCard = new QFrame;
    QLabel *emptyHero = new QLabel("派发任务后，这里会直观展示「哪个模型指挥哪个模型」的实时转发链路。");

    QLabel *callerIcon = new QLabel;
    QLabel *callerHostLabel = new QLabel;
    QLabel *callerModelLabel = new QLabel;
    QLabel *callerProbeBadge = new QLabel;
    ElidedLabel *callerSessionLabel = new ElidedLabel;

    RouteArrowWidget *arrowWidget = new RouteArrowWidget;

    QLabel *execIcon = new QLabel;
    QLabel *execHostLabel = new QLabel;
    QLabel *execModelLabel = new QLabel;
    QLabel *execProbeBadge = new QLabel;
    ElidedLabel *execDetailLabel = new ElidedLabel;

    ElidedLabel *heroTaskTitle = new ElidedLabel;
    QPushButton *openTaskBtn = new QPushButton("查看执行进度");
    QPushButton *cancelTaskBtn = new QPushButton("中止此任务");

    QTableWidget *pairsTable = new QTableWidget;
    QListWidget *recentList = new QListWidget;

    void syncControlsFromHost(const QString &host);
    void updateEffortsForModel(const QString &host, const QString &modelSlug);
    void renderDefaultsSummary();
    void renderAll();
    void renderHero(const QJsonObject &record);

public:
    explicit RoutingView(QWidget *parent = nullptr);

    std::function<void(QString)> openProgressRequested;
    std::function<void(QString)> cancelRequested;
    std::function<void()> refreshRequested;
    std::function<void(QString)> fetchModelsRequested;
    std::function<void(QJsonObject)> saveDefaultRequested;

    bool hasLoadedModels() const { return modelsLoadedOnce; }
    QString selectedConfigHost() const { return hostCombo->currentData().toString(); }
    void setFetchBusy(bool busy);
    void setModelsPayload(const QJsonObject &payload);
    void setDefaults(const QJsonObject &defaults);
    void setState(const QJsonObject &routes, const QJsonObject &probe, const QJsonObject &defaults);
};
