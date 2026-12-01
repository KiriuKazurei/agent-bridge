#pragma once
#include <QtWidgets>
#include <functional>

class TasksView : public QWidget {
    QJsonArray allTasks;
    QJsonObject probeExecutors;
    QLabel *runningCount = nullptr;
    QLabel *queuedCount = nullptr;
    QLabel *doneCount = nullptr;
    QLabel *failCount = nullptr;
    QLabel *probeHint = new QLabel("探针就绪");
    QLineEdit *searchEdit = new QLineEdit;
    QComboBox *statusFilter = new QComboBox;
    QTableWidget *table = new QTableWidget;
    QLabel *emptyLabel = new QLabel("暂无任务记录。通过 MCP 派发任务后，将在此实时显示。");
    QByteArray lastSignature;

    void renderTable();

public:
    explicit TasksView(QWidget *parent = nullptr);

    std::function<void(QString)> openProgressRequested;
    std::function<void(QString)> cancelRequested;
    std::function<void(QString)> rerunRequested;
    std::function<void(QString)> deleteRequested;
    std::function<void()> probeRefreshRequested;
    std::function<void()> refreshRequested;

    void setState(const QJsonArray &tasks, const QJsonObject &probe);
};
