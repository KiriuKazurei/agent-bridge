#pragma once
#include <QtWidgets>
#include <functional>

class McpView : public QDialog {
    QLabel *heading = new QLabel;
    QLabel *summary = new QLabel;
    QLabel *status = new QLabel;
    QPlainTextEdit *detail = new QPlainTextEdit;
    QPlainTextEdit *receipt = new QPlainTextEdit;
    QPushButton *updateBtn = new QPushButton("更新注册");
    QPushButton *reloadBtn = new QPushButton("热重载全部 MCP");
    QPushButton *probeBtn = new QPushButton("MCP 握手自检");
    QString host;

public:
    explicit McpView(QWidget *parent = nullptr);
    std::function<void(QString)> updateRequested;
    std::function<void(QByteArray)> toolRequested;
    const QString &selectedHost() const { return host; }
    void openHost(const QString &value);
    void setContext(const QJsonObject &server, const QJsonObject &entry, bool busy, const QString &error);
    void setReceipt(const QString &message, const QJsonObject &result = {});
};
