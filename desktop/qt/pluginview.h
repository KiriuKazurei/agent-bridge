#pragma once
#include <QtWidgets>
#include <functional>

class PluginView : public QWidget {
    QComboBox *profiles = new QComboBox;
    QLineEdit *path = new QLineEdit;
    QLabel *summaryLabel = new QLabel("正在扫描 DSH 配置目录…");
    QLabel *statusBadge = new QLabel("待检查");
    QLabel *status = new QLabel("选择 DSH 配置目录，管理 Conductor 桥接插件。");
    QPlainTextEdit *receipt = new QPlainTextEdit;
    QPushButton *install = new QPushButton("一键安装 / 更新");
    QPushButton *remove = new QPushButton("安全移除");
    QPushButton *recover = new QPushButton("恢复中断操作");
    QPushButton *refresh = new QPushButton("刷新");
    QPushButton *browse = new QPushButton("选择目录…");
    QJsonArray pluginEntries;
    bool busy = false;

    void setBusy(bool value) {
        busy = value;
        for (auto *button : {install, remove, recover, refresh, browse}) button->setEnabled(!value);
        profiles->setEnabled(!value);
        path->setEnabled(!value);
    }

    void updateSelectedBadge() {
        const QString currentPath = path->text().trimmed();
        for (const auto &entry : pluginEntries) {
            const auto item = entry.toObject();
            if (item.value("profile").toString() == currentPath) {
                if (item.contains("error")) {
                    statusBadge->setText("无法读取");
                    statusBadge->setProperty("status", "error");
                } else if (item.value("recovery_pending").toBool()) {
                    statusBadge->setText("待恢复");
                    statusBadge->setProperty("status", "warn");
                } else if (item.value("installed").toBool()) {
                    statusBadge->setText("已安装 " + item.value("version").toString());
                    statusBadge->setProperty("status", "ok");
                } else {
                    statusBadge->setText("未安装");
                    statusBadge->setProperty("status", "warn");
                }
                statusBadge->style()->unpolish(statusBadge);
                statusBadge->style()->polish(statusBadge);
                return;
            }
        }
        statusBadge->setText("自定义目录");
        statusBadge->setProperty("status", "warn");
        statusBadge->style()->unpolish(statusBadge);
        statusBadge->style()->polish(statusBadge);
    }

    void act(const QString &action) {
        if (busy || !request) return;
        if (path->text().trimmed().isEmpty()) {
            status->setText("请先选择 DSH profile 目录。");
            return;
        }
        setBusy(true);
        status->setText("正在检查未排空任务、备份配置并处理插件，请稍候…");
        request("POST", "/api/plugins/manage", {{"profile", path->text().trimmed()}, {"action", action}},
            [this](QJsonObject result) {
                setBusy(false);
                const QString msg = result.value("message").toString(result.value("error").toString("操作未返回结果"));
                status->setText(msg);
                receipt->setPlainText(QString::fromUtf8(QJsonDocument(result).toJson(QJsonDocument::Indented)));
                if (notify) notify(msg, result.value("ok").toBool() ? "success" : "warning");
                reload();
            });
    }

protected:
    void showEvent(QShowEvent *event) override {
        QWidget::showEvent(event);
        reload();
    }

public:
    std::function<void(QByteArray, QByteArray, QJsonObject, std::function<void(QJsonObject)>)> request;
    std::function<void(QString, QString)> notify;

    explicit PluginView(QWidget *parent = nullptr) : QWidget(parent) {
        auto *layout = new QVBoxLayout(this);
        layout->setContentsMargins(0, 10, 0, 0);
        layout->setSpacing(12);

        auto *header = new QHBoxLayout;
        auto *heading = new QLabel("DSH 桥接插件管理");
        heading->setObjectName("taskHeading");
        header->addWidget(heading);
        header->addStretch();
        summaryLabel->setObjectName("muted");
        header->addWidget(summaryLabel);
        layout->addLayout(header);

        auto *card = new QFrame;
        card->setObjectName("surfaceCard");
        auto *cardLayout = new QVBoxLayout(card);
        cardLayout->setContentsMargins(16, 14, 16, 14);
        cardLayout->setSpacing(10);

        auto *cardTop = new QHBoxLayout;
        auto *cardTitle = new QLabel("Conductor · DSH Profile 配置");
        cardTitle->setObjectName("paneTitle");
        statusBadge->setObjectName("diagBadge");
        cardTop->addWidget(cardTitle);
        cardTop->addStretch();
        cardTop->addWidget(statusBadge);
        cardLayout->addLayout(cardTop);

        auto *help = new QLabel("自动获取 DSH 活跃状态、关联执行会话与派发任务。所有变更前自动备份，失败自动回滚；存在未排空任务时自动拒绝变更。");
        help->setObjectName("muted");
        help->setWordWrap(true);
        cardLayout->addWidget(help);

        auto *form = new QFormLayout;
        form->setHorizontalSpacing(14);
        form->setVerticalSpacing(8);
        form->addRow("发现的配置", profiles);
        auto *row = new QHBoxLayout;
        row->addWidget(path, 1);
        row->addWidget(browse);
        form->addRow("配置目录", row);
        cardLayout->addLayout(form);

        profiles->setAccessibleName("DSH 配置列表");
        path->setAccessibleName("DSH profile 绝对路径");

        auto *actions = new QHBoxLayout;
        actions->setSpacing(8);
        install->setObjectName("primary");
        for (auto *button : {install, remove, recover, refresh}) {
            button->setMinimumHeight(36);
            actions->addWidget(button);
        }
        actions->addStretch();
        cardLayout->addLayout(actions);

        status->setObjectName("muted");
        status->setWordWrap(true);
        status->setTextInteractionFlags(Qt::TextSelectableByMouse);
        cardLayout->addWidget(status);
        layout->addWidget(card);

        auto *receiptTitle = new QLabel("操作回执与备份位置");
        receiptTitle->setObjectName("paneTitle");
        layout->addWidget(receiptTitle);

        receipt->setReadOnly(true);
        receipt->setFont(QFont("Cascadia Mono", 10));
        receipt->setAccessibleName("插件操作结果与备份位置");
        layout->addWidget(receipt, 1);

        connect(profiles, &QComboBox::currentIndexChanged, this, [this](int index) {
            if (index >= 0) path->setText(profiles->itemData(index).toString());
            updateSelectedBadge();
        });
        connect(path, &QLineEdit::textChanged, this, [this]() { updateSelectedBadge(); });
        connect(browse, &QPushButton::clicked, this, [this]() {
            const auto selected = QFileDialog::getExistingDirectory(this, "选择包含 package.json 的 DSH profile", path->text());
            if (!selected.isEmpty()) path->setText(selected);
        });
        connect(install, &QPushButton::clicked, this, [this]() { act("install"); });
        connect(remove, &QPushButton::clicked, this, [this]() { act("remove"); });
        connect(recover, &QPushButton::clicked, this, [this]() { act("recover"); });
        connect(refresh, &QPushButton::clicked, this, [this]() { reload(); });
    }

    void reload() {
        if (busy || !request) return;
        setBusy(true);
        request("GET", "/api/plugins", {}, [this](QJsonObject value) {
            setBusy(false);
            if (value.contains("error")) {
                status->setText(value.value("message").toString(value.value("error").toString()));
                return;
            }
            pluginEntries = value.value("plugins").toArray();
            const auto selected = path->text();
            QSignalBlocker block(profiles);
            profiles->clear();
            for (const auto &entry : pluginEntries) {
                const auto item = entry.toObject();
                const auto state = item.contains("error") ? "无法读取"
                    : item.value("recovery_pending").toBool() ? "待恢复"
                    : item.value("installed").toBool() ? "已安装 " + item.value("version").toString()
                    : "未安装";
                profiles->addItem(item.value("name").toString() + " · " + state, item.value("profile").toString());
            }
            const int index = profiles->findData(selected);
            profiles->setCurrentIndex(index < 0 ? 0 : index);
            if (selected.isEmpty() && profiles->count()) path->setText(profiles->currentData().toString());
            summaryLabel->setText("内置插件版本 v" + value.value("available_version").toString() + " · 发现 " + QString::number(pluginEntries.size()) + " 个配置");
            status->setText("选择配置目录后即可一键安装、更新或安全移除；变更后请在 DSH 插件页重载生效。");
            updateSelectedBadge();
        });
    }
};
