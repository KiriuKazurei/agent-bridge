#pragma once
#include <QtWidgets>
#include <functional>
#include <memory>

class McpView;

class ConnectionView : public QWidget {
    QTreeWidget *agents = new QTreeWidget;
    QWidget *harnesses = new QWidget;
    QGridLayout *harnessGrid = new QGridLayout(harnesses);
    QMap<QString, QToolButton *> tiles;
    QMap<QString, QJsonObject> groups;
    QMap<QString, QAbstractButton *> accessSwitches;
    QJsonArray mcpHosts, dshProfiles;
    QJsonObject mcpServer;
    QMap<QString, QPushButton *> mcpDetails;
    McpView *mcpDialog;
    QSet<QString> accessPending;
    QMap<QString, QString> accessErrors;
    QString dshProfile;
    QPushButton *chooseProfile = nullptr;
    QLabel *accessFeedback = new QLabel;
    QPlainTextEdit *detail = new QPlainTextEdit;
    QLabel *observation = new QLabel, *verification = new QLabel, *sessionHeading = new QLabel;
    QLineEdit *search = new QLineEdit;
    QLabel *empty = new QLabel;
    QProgressBar *progress = new QProgressBar;
    QPushButton *refresh = new QPushButton("刷新状态"), *probe = new QPushButton("验证 DSH 连接");
    QPushButton *codexConfig = new QPushButton("配置 Codex 模型");
    QPushButton *bridge = new QPushButton("连接 Codex 与 DSH");
    QJsonObject snapshot, codexRoute;
    QByteArray sessionRowsSignature;
    QString selected, selectedHarness = "dsh";
    bool busy = false;
    std::function<void(QJsonObject)> smokeDone;
    void render();
    void reloadAccess(bool dsh);
    void updateAccessSwitches();
    void openMcp(const QString &host = {});
    void runMcpTool(const QByteArray &route);
    void toggleAccess(const QString &host, bool enabled);
    void selectAccessProfile();
    QJsonObject accessEntry(const QString &host) const;
    QJsonObject inspectAccessSwitches();
    void showDetail();
    QString sessionDetail(const QString &harness, const QString &id) const;
    void updateSessionDialogs();
    static void updateDetail(QPlainTextEdit *view, const QString &text);
    void verify();
    void selectBridge();
    void selectCodexModel();
protected:
    void showEvent(QShowEvent *event) override;
public:
    explicit ConnectionView(QWidget *parent = nullptr);
    std::function<void(QByteArray, QByteArray, QJsonObject, std::function<void(QJsonObject)>)> request;
    void setProjectRoutes(const QJsonObject &value);
    void updateState(const QJsonObject &value);
    void unavailable(const QString &reason);
    void runSmoke(std::function<void(QJsonObject)> done);
};
