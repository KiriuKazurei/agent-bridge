#pragma once
#include <QtWidgets>
#include <functional>
#include "elidedlabel.h"

class ProgressView : public QWidget {
    QJsonArray knownTasks;
    QJsonObject currentTask;
    QJsonObject currentProbe;
    QString currentTaskId;
    QComboBox *taskPicker = new QComboBox;
    QCheckBox *autoScroll = new QCheckBox("自动滚动到底部");
    QLabel *titleLabel = new QLabel("未选择任务");
    QLabel *statusBadge = new QLabel;
    QLabel *modeBadge = new QLabel;
    QLabel *healthBadge = new QLabel;
    ElidedLabel *routeLabel = new ElidedLabel;
    ElidedLabel *telemetryLabel = new ElidedLabel;
    QPushButton *cancelBtn = new QPushButton("中止执行");
    QPushButton *rerunBtn = new QPushButton("原样重跑");
    QPushButton *copyBtn = new QPushButton("复制输出");
    QTabWidget *tabs = new QTabWidget;
    QTreeWidget *eventList = new QTreeWidget;
    QPlainTextEdit *eventDetail = new QPlainTextEdit;
    QStackedWidget *activityPage = new QStackedWidget;
    QLabel *emptyActivity = new QLabel;
    QJsonArray events;
    QPlainTextEdit *stdoutEdit = new QPlainTextEdit;
    QPlainTextEdit *stderrEdit = new QPlainTextEdit;
    QPlainTextEdit *promptEdit = new QPlainTextEdit;
    QPlainTextEdit *resultEdit = new QPlainTextEdit;

    void renderHeader();
    void clearLogs();
    void setEvents(const QJsonArray &items);
    void showEventDetail();

public:
    explicit ProgressView(QWidget *parent = nullptr);

    std::function<void(QString)> taskSelected;
    std::function<void(QString)> cancelRequested;
    std::function<void(QString)> rerunRequested;
    std::function<void()> refreshLogsRequested;

    QString activeTaskId() const { return currentTaskId; }
    bool isSelectedActive() const;
    void selectTask(const QString &taskId);
    void setTasks(const QJsonArray &tasks, const QJsonObject &probe);
    void setLogs(const QJsonObject &payload);
};
