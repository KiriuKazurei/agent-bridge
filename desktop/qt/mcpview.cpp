#include "mcpview.h"

McpView::McpView(QWidget *parent) : QDialog(parent) {
    setObjectName("agentMcpDetails");
    setWindowTitle("MCP 配置与维护");
    setWindowModality(Qt::WindowModal);
    resize(660, 500);
    setReceipt({});

    auto *layout = new QVBoxLayout(this);
    heading->setObjectName("taskHeading");
    heading->setTextFormat(Qt::PlainText);
    layout->addWidget(heading);
    summary->setObjectName("muted");
    summary->setWordWrap(true);
    summary->setTextFormat(Qt::PlainText);
    layout->addWidget(summary);

    auto *actions = new QHBoxLayout;
    updateBtn->setObjectName("agentMcpUpdate");
    for (auto *button : {updateBtn, reloadBtn, probeBtn}) actions->addWidget(button);
    actions->addStretch();
    layout->addLayout(actions);

    detail->setAccessibleName("MCP 配置与脱敏预览");
    receipt->setAccessibleName("MCP 操作回执");
    for (auto *record : {detail, receipt}) {
        record->setReadOnly(true);
        layout->addWidget(record, 1);
    }
    status->setObjectName("muted");
    status->setTextFormat(Qt::PlainText);
    status->setWordWrap(true);
    layout->addWidget(status);
    auto *close = new QDialogButtonBox(QDialogButtonBox::Close);
    connect(close, &QDialogButtonBox::rejected, this, &QDialog::reject);
    layout->addWidget(close);

    connect(updateBtn, &QPushButton::clicked, this, [this] { if (updateRequested) updateRequested(host); });
    connect(reloadBtn, &QPushButton::clicked, this, [this] { if (toolRequested) toolRequested("/api/mcp/reload"); });
    connect(probeBtn, &QPushButton::clicked, this, [this] { if (toolRequested) toolRequested("/api/mcp/probe"); });
}

void McpView::openHost(const QString &value) {
    if (host != value) setReceipt({});
    host = value;
}

void McpView::setContext(const QJsonObject &server, const QJsonObject &entry, bool busy, const QString &error) {
    heading->setText(host.isEmpty() ? QString("MCP 工具") : entry.value("label").toString(host) + " · MCP");
    summary->setText(server.isEmpty() ? QString("正在读取 MCP 服务信息…") :
        QString("Conductor %1 · 协议 %2 · %3 个工具")
            .arg(server.value("version").toString("-"), server.value("protocol").toString("-"))
            .arg(server.value("tool_count").toInt()));
    const auto state = entry.value("status").toString();
    updateBtn->setVisible(!host.isEmpty());
    updateBtn->setEnabled(!busy && error.isEmpty() && entry.value("registered").toBool() && state != "invalid");
    reloadBtn->setEnabled(!busy && error.isEmpty() && !server.isEmpty());
    probeBtn->setEnabled(!busy);
    detail->setVisible(!host.isEmpty() || !error.isEmpty());
    QString text = error;
    if (!host.isEmpty()) {
        const auto registration = state == "invalid" ? QString("配置异常")
            : entry.isEmpty() ? QString("待读取") : entry.value("registered").toBool() ? QString("已注册") : QString("未注册");
        text += (text.isEmpty() ? QString() : QString("\n\n")) + "注册状态  " + registration;
        text += "\n配置文件  " + entry.value("config_path").toString();
        text += "\n传输方式  " + entry.value("transport").toString("stdio");
        text += "\n当前代次  " + entry.value("reload_generation").toString("未设置");
        text += "\n" + entry.value("detail").toString();
        const auto preview = entry.value("entry_preview");
        if (preview.isObject()) {
            text += "\n\n脱敏后的 conductor 条目\n" + QString::fromUtf8(QJsonDocument(preview.toObject()).toJson());
        }
    }
    if (detail->toPlainText() != text) detail->setPlainText(text);
}

void McpView::setReceipt(const QString &message, const QJsonObject &result) {
    status->setText(message);
    status->setVisible(!message.isEmpty());
    receipt->setVisible(!result.isEmpty());
    receipt->setPlainText(result.isEmpty() ? QString() : QString::fromUtf8(QJsonDocument(result).toJson()));
}
