#pragma once
#include <QtWidgets>
#include <functional>

class DiagnosticsView : public QWidget {
    QPushButton *restartBtn = new QPushButton("重启 Conductor 服务");
    QPushButton *runDiagBtn = new QPushButton("运行系统自检");
    QPushButton *copyDiagBtn = new QPushButton("复制诊断报告");
    QLabel *restartStatus = new QLabel;
    QLabel *projectValue = new QLabel("—");
    QLabel *routeValue = new QLabel("—");
    QLabel *serviceValue = new QLabel("—");
    QWidget *checksHost = new QWidget;
    QVBoxLayout *checksLayout = new QVBoxLayout(checksHost);
    QPushButton *rawToggle = new QPushButton("展开开发者原始 JSON ▸");
    QPlainTextEdit *rawJson = new QPlainTextEdit;
    QJsonObject lastState, lastDiag;
    bool busy = false;

    static QString pretty(const QJsonValue &value) {
        return QString::fromUtf8(value.isArray()
            ? QJsonDocument(value.toArray()).toJson(QJsonDocument::Indented)
            : QJsonDocument(value.toObject()).toJson(QJsonDocument::Indented));
    }

    void renderChecks(const QJsonArray &checks) {
        while (auto *item = checksLayout->takeAt(0)) {
            if (auto *w = item->widget()) w->deleteLater();
            delete item;
        }
        if (checks.isEmpty()) {
            auto *hint = new QLabel("点击「运行系统自检」检查 Python、SQLite 账本、Git、MCP 注册与 DSH 插件状态。");
            hint->setObjectName("muted");
            hint->setWordWrap(true);
            checksLayout->addWidget(hint);
            return;
        }
        for (const auto &val : checks) {
            const auto item = val.toObject();
            auto *rowWidget = new QWidget;
            auto *row = new QHBoxLayout(rowWidget);
            row->setContentsMargins(0, 4, 0, 4);
            row->setSpacing(10);
            const QString st = item.value("status").toString("warn");
            auto *badge = new QLabel(st == "ok" ? "正常" : st == "error" ? "异常" : "提示");
            badge->setObjectName("diagBadge");
            badge->setProperty("status", st);
            badge->setFixedWidth(48);
            badge->setAlignment(Qt::AlignCenter);
            auto *label = new QLabel(item.value("label").toString());
            label->setMinimumWidth(130);
            label->setStyleSheet("font-weight:600;");
            auto *detail = new QLabel(item.value("detail").toString());
            detail->setObjectName("muted");
            detail->setWordWrap(true);
            detail->setTextInteractionFlags(Qt::TextSelectableByMouse);
            row->addWidget(badge, 0, Qt::AlignTop);
            row->addWidget(label, 0, Qt::AlignTop);
            row->addWidget(detail, 1);
            checksLayout->addWidget(rowWidget);
        }
    }

public:
    std::function<void(QByteArray, QByteArray, QJsonObject, std::function<void(QJsonObject)>)> request;
    std::function<void()> restartRequested;
    std::function<void(QString, QString)> notify;

    explicit DiagnosticsView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *outer = new QVBoxLayout(this);
        outer->setContentsMargins(0, 10, 0, 0);
        outer->setSpacing(12);

        auto *scroll = new QScrollArea;
        scroll->setWidgetResizable(true);
        auto *body = new QWidget;
        auto *layout = new QVBoxLayout(body);
        layout->setContentsMargins(0, 0, 8, 12);
        layout->setSpacing(12);

        // Card 1: Service & Project Overview
        auto *overviewCard = new QFrame;
        overviewCard->setObjectName("surfaceCard");
        auto *overviewLayout = new QVBoxLayout(overviewCard);
        overviewLayout->setContentsMargins(16, 14, 16, 14);
        overviewLayout->setSpacing(10);
        auto *ovTitle = new QLabel("运行环境与服务控制");
        ovTitle->setObjectName("paneTitle");
        overviewLayout->addWidget(ovTitle);

        auto *grid = new QFormLayout;
        grid->setLabelAlignment(Qt::AlignLeft);
        grid->setHorizontalSpacing(16);
        grid->setVerticalSpacing(6);
        for (auto *lbl : {projectValue, routeValue, serviceValue}) {
            lbl->setWordWrap(true);
            lbl->setTextInteractionFlags(Qt::TextSelectableByMouse);
        }
        grid->addRow("当前项目", projectValue);
        grid->addRow("DSH 默认路由", routeValue);
        grid->addRow("本地服务进程", serviceValue);
        overviewLayout->addLayout(grid);

        auto *restartHelp = new QLabel("「重启 Conductor 服务」仅更换桌面后端并通知当前项目 MCP 更换工作进程，原生任务和审批记录保持不变。");
        restartHelp->setObjectName("muted");
        restartHelp->setWordWrap(true);
        overviewLayout->addWidget(restartHelp);

        restartBtn->setObjectName("restartService");
        restartBtn->setMinimumHeight(36);
        restartBtn->setAccessibleName("重启 Conductor 服务");
        restartStatus->setObjectName("muted");
        restartStatus->setWordWrap(true);
        auto *restartRow = new QHBoxLayout;
        restartRow->addWidget(restartBtn);
        restartRow->addWidget(restartStatus, 1);
        overviewLayout->addLayout(restartRow);
        layout->addWidget(overviewCard);

        // Card 2: System Health Diagnostics
        auto *diagCard = new QFrame;
        diagCard->setObjectName("surfaceCard");
        auto *diagLayout = new QVBoxLayout(diagCard);
        diagLayout->setContentsMargins(16, 14, 16, 14);
        diagLayout->setSpacing(10);
        auto *diagHeader = new QHBoxLayout;
        auto *diagTitle = new QLabel("系统健康自检");
        diagTitle->setObjectName("paneTitle");
        diagHeader->addWidget(diagTitle);
        diagHeader->addStretch();
        runDiagBtn->setObjectName("primary");
        runDiagBtn->setMinimumHeight(34);
        copyDiagBtn->setMinimumHeight(34);
        copyDiagBtn->setEnabled(false);
        diagHeader->addWidget(runDiagBtn);
        diagHeader->addWidget(copyDiagBtn);
        diagLayout->addLayout(diagHeader);

        checksLayout->setContentsMargins(0, 0, 0, 0);
        checksLayout->setSpacing(4);
        diagLayout->addWidget(checksHost);
        renderChecks({});
        layout->addWidget(diagCard);

        // Card 3: Collapsible Raw JSON
        rawToggle->setCheckable(true);
        rawToggle->setFlat(true);
        rawToggle->setStyleSheet("text-align:left; border:0; background:transparent; color:#a6a6a6; padding:4px 0;");
        layout->addWidget(rawToggle);

        rawJson->setReadOnly(true);
        rawJson->setLineWrapMode(QPlainTextEdit::WidgetWidth);
        rawJson->setFont(QFont("Cascadia Mono", 10));
        rawJson->setMinimumHeight(220);
        rawJson->hide();
        layout->addWidget(rawJson);
        layout->addStretch();

        scroll->setWidget(body);
        outer->addWidget(scroll, 1);

        connect(restartBtn, &QPushButton::clicked, this, [this]() { if (restartRequested) restartRequested(); });
        connect(runDiagBtn, &QPushButton::clicked, this, [this]() { runDiagnostics(); });
        connect(copyDiagBtn, &QPushButton::clicked, this, [this]() {
            if (lastDiag.isEmpty()) return;
            QGuiApplication::clipboard()->setText(pretty(lastDiag));
            if (notify) notify("已复制脱敏诊断报告到剪贴板", "success");
        });
        connect(rawToggle, &QPushButton::toggled, this, [this](bool checked) {
            rawJson->setVisible(checked);
            rawToggle->setText(checked ? "收起开发者原始 JSON ▾" : "展开开发者原始 JSON ▸");
        });
    }

    QPushButton *restartButton() const { return restartBtn; }
    QLabel *restartStatusLabel() const { return restartStatus; }

    void updateState(const QJsonObject &state) {
        lastState = state;
        projectValue->setText(state.value("project").toString("—"));
        const auto dsh = state.value("dsh").toObject();
        const QString provider = dsh.value("provider").toString();
        const QString model = dsh.value("model").toString();
        const QString sid = dsh.value("parent_session_id").toString();
        routeValue->setText(provider.isEmpty() && model.isEmpty()
            ? "尚未配置（请到「连接状态 → 选择会话桥接」配置）"
            : QString("%1 / %2 · 父会话 %3").arg(provider, model, sid.isEmpty() ? "未指定" : sid));
        const int pid = state.value("service").toObject().value("pid").toInt();
        const auto caps = state.value("capabilities").toObject();
        serviceValue->setText(QString("PID %1 · Conductor v%2 · 可用执行器 %3 个")
            .arg(pid)
            .arg(caps.value("version").toString(QCoreApplication::applicationVersion()))
            .arg(caps.value("executors").toArray().size()));
        rawJson->setPlainText(
            "项目\n" + state.value("project").toString()
            + "\n\nDSH 绑定\n" + pretty(dsh)
            + "\n执行器与主控\n" + pretty(caps)
            + (lastDiag.isEmpty() ? QString() : "\n最近诊断报告\n" + pretty(lastDiag)));
    }

    void runDiagnostics() {
        if (busy || !request) return;
        busy = true;
        runDiagBtn->setEnabled(false);
        runDiagBtn->setText("自检中…");
        request("GET", "/api/diagnostics", {}, [this](QJsonObject value) {
            busy = false;
            runDiagBtn->setEnabled(true);
            runDiagBtn->setText("运行系统自检");
            if (value.contains("error")) {
                if (notify) notify("系统自检失败：" + value.value("message").toString(value.value("error").toString()), "danger");
                return;
            }
            lastDiag = value;
            copyDiagBtn->setEnabled(true);
            renderChecks(value.value("checks").toArray());
            updateState(lastState);
            if (notify) notify("系统健康自检已完成", "success");
        });
    }
};
