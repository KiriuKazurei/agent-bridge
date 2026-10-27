#pragma once
#include <QtWidgets>
#include <functional>

class ConnectionView : public QWidget {
    QTreeWidget *agents = new QTreeWidget;
    QWidget *harnesses = new QWidget;
    QGridLayout *harnessGrid = new QGridLayout(harnesses);
    QMap<QString, QToolButton *> tiles;
    QMap<QString, QJsonObject> groups;
    QPlainTextEdit *detail = new QPlainTextEdit;
    QLabel *observation = new QLabel, *verification = new QLabel, *sessionHeading = new QLabel;
    QProgressBar *progress = new QProgressBar;
    QPushButton *refresh = new QPushButton("刷新状态"), *probe = new QPushButton("验证 DSH 连接");
    QPushButton *bridge = new QPushButton("选择会话桥接");
    QJsonObject snapshot;
    QString selected, selectedHarness = "dsh";
    bool busy = false;
    std::function<void(QJsonObject)> smokeDone;
    void render();
    void showDetail();
    void verify();
    void selectBridge();
public:
    explicit ConnectionView(QWidget *parent = nullptr);
    std::function<void(QByteArray, QByteArray, QJsonObject, std::function<void(QJsonObject)>)> request;
    void updateState(const QJsonObject &value);
    void unavailable(const QString &reason);
    void runSmoke(std::function<void(QJsonObject)> done);
};
