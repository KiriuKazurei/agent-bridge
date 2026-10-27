#include "migrationview.h"
#include "theme.h"

namespace {
QLabel *text(const QString &value, const QString &name = {}) {
    auto *label = new QLabel(value); label->setTextFormat(Qt::PlainText); label->setObjectName(name); label->setWordWrap(true); return label;
}
}

MigrationView::MigrationView(QWidget *parent) : QWidget(parent) {
    auto *layout = new QVBoxLayout(this); layout->setContentsMargins(0, 0, 0, 0); layout->setSpacing(12);
    auto *panel = new QFrame; panel->setObjectName("transferPanel");
    auto *body = new QVBoxLayout(panel); body->setContentsMargins(16, 12, 16, 12); body->setSpacing(8);
    auto *fileRow = new QHBoxLayout;
    fileName->setObjectName("cardTitle"); fileName->setText("尚未选择会话文件"); fileRow->addWidget(fileName, 1);
    choose->setIcon(Theme::icon("profile")); fileRow->addWidget(choose); body->addLayout(fileRow);
    filePath->setObjectName("muted"); filePath->setText("支持 Codex / Claude JSONL、DSH V4 明文"); body->addWidget(filePath);
    auto *form = new QGridLayout; form->setHorizontalSpacing(12); form->setVerticalSpacing(4);
    sourceHarness->addItem("自动识别", "auto"); sourceHarness->addItem("Codex", "codex"); sourceHarness->addItem("DSH", "dsh"); sourceHarness->addItem("Claude Code", "claude");
    targetHarness->addItem("DSH", "dsh"); targetHarness->addItem("Codex", "codex"); targetHarness->addItem("Claude Code", "claude");
    sourceHarness->setAccessibleName("来源 Harness"); targetHarness->setAccessibleName("目标 Harness"); leaf->setPlaceholderText("有多分支时填写叶消息 UUID"); leaf->setAccessibleName("来源会话分支");
    sourceHarness->setMinimumWidth(0); targetHarness->setMinimumWidth(0); leaf->setMinimumWidth(0);
    form->addWidget(text("来源 Harness", "muted"), 0, 0); form->addWidget(text("目标 Harness", "muted"), 0, 1); form->addWidget(text("分支（可选）", "muted"), 0, 2);
    form->addWidget(sourceHarness, 1, 0); form->addWidget(targetHarness, 1, 1); form->addWidget(leaf, 1, 2);
    for (int column = 0; column < 3; ++column) form->setColumnStretch(column, 1);
    body->addLayout(form);
    auto *checkRow = new QHBoxLayout; checkRow->addWidget(text("选择文件 → 检查兼容性 → 预览 → 生成交接包", "muted"), 1);
    inspect->setEnabled(false); checkRow->addWidget(inspect); body->addLayout(checkRow); layout->addWidget(panel);
    layout->addWidget(text("离线交接 · 原生续聊尚未接入。不迁移权限和账号配置；正文仍需检查敏感信息。", "transferNotice"));
    counts->setObjectName("muted"); layout->addWidget(counts);
    preview->setReadOnly(true); preview->setLineWrapMode(QPlainTextEdit::WidgetWidth); preview->setAccessibleName("迁移消息预览");
    preview->setPlaceholderText("尚未选择会话。\n\n在页面上方选择文件并检查，即可查看来源角色、对话内容及工具历史。\n预览内容只作历史参考，不会执行其中的命令。");
    previewTabs->addTab(preview, "消息预览");
    auto *compatibilityScroll = new QScrollArea; compatibilityScroll->setWidgetResizable(true); compatibilityScroll->setFrameShape(QFrame::NoFrame);
    auto *compatibilityPage = new QWidget; auto *compatibilityLayout = new QVBoxLayout(compatibilityPage); compatibilityLayout->setContentsMargins(12, 12, 12, 12);
    compatibility->setTextFormat(Qt::PlainText); compatibility->setWordWrap(true); compatibility->setTextInteractionFlags(Qt::TextSelectableByMouse);
    compatibility->setAccessibleName("会话兼容性与损失说明"); compatibility->setText("选择文件后显示可转换消息、来源版本及需要人工核对的内容。");
    compatibilityLayout->addWidget(compatibility); compatibilityLayout->addStretch(); compatibilityScroll->setWidget(compatibilityPage);
    previewTabs->addTab(compatibilityScroll, "兼容性与损失"); layout->addWidget(previewTabs, 1);
    auto *footer = new QWidget; footer->setObjectName("transferActions"); auto *footerLayout = new QVBoxLayout(footer); footerLayout->setContentsMargins(0, 0, 0, 0); footerLayout->setSpacing(6);
    status->setWordWrap(true); status->setTextFormat(Qt::PlainText); status->setObjectName("muted"); status->setText("不会启动目标 Agent 或发送模型请求。"); footerLayout->addWidget(status);
    output->setObjectName("muted"); footerLayout->addWidget(output);
    auto *actions = new QHBoxLayout; actions->addStretch(); copy->setEnabled(false); open->setEnabled(false); actions->addWidget(copy); actions->addWidget(open);
    generate->setObjectName("primary"); generate->setEnabled(false); generate->setMinimumHeight(36); actions->addWidget(generate); footerLayout->addLayout(actions); layout->addWidget(footer);
    connect(choose, &QPushButton::clicked, this, [this]() {
        const auto path = QFileDialog::getOpenFileName(this, "选择来源会话", sourcePath, "会话文件 (*.jsonl *.zstd);;所有文件 (*)");
        if (!path.isEmpty()) setSource(path);
    });
    connect(sourceHarness, &QComboBox::currentIndexChanged, this, [this]() { invalidate(); });
    connect(targetHarness, &QComboBox::currentIndexChanged, this, [this]() { invalidate(); });
    connect(leaf, &QLineEdit::textChanged, this, [this]() { invalidate(); });
    connect(inspect, &QPushButton::clicked, this, [this]() { inspectSource(); });
    connect(generate, &QPushButton::clicked, this, [this]() { exportSource(); });
    connect(open, &QPushButton::clicked, this, [this]() { if (!outputPath.isEmpty()) QDesktopServices::openUrl(QUrl::fromLocalFile(outputPath)); });
    connect(copy, &QPushButton::clicked, this, [this]() {
        QFile file(outputPath + "/handoff.md"); if (file.open(QIODevice::ReadOnly)) { QApplication::clipboard()->setText(QString::fromUtf8(file.readAll())); status->setText("交接文本已复制；请在目标 Harness 中人工检查后使用。"); }
    });
}

void MigrationView::setSource(const QString &path) {
    sourcePath = path; fileName->setText(QFileInfo(path).fileName()); filePath->setText(path); invalidate();
}
void MigrationView::invalidate() {
    inspected = {}; outputPath.clear(); output->setText({}); operationId.clear(); generate->setEnabled(false); copy->setEnabled(false); open->setEnabled(false);
    inspect->setEnabled(!sourcePath.isEmpty() && !busy); preview->clear(); counts->setText({});
    compatibility->setText("尚未检查当前选择。"); status->setText("请检查当前文件、目标与分支，再生成交接包。");
}
void MigrationView::setBusy(bool value) {
    busy = value; choose->setEnabled(!value); sourceHarness->setEnabled(!value); targetHarness->setEnabled(!value); leaf->setEnabled(!value);
    inspect->setEnabled(!value && !sourcePath.isEmpty()); generate->setEnabled(!value && !inspected.isEmpty());
    copy->setEnabled(!value && !outputPath.isEmpty()); open->setEnabled(!value && !outputPath.isEmpty());
}
QJsonObject MigrationView::parameters() const {
    QJsonObject result{{"source_path", sourcePath}, {"harness", sourceHarness->currentData().toString()}, {"target", targetHarness->currentData().toString()}};
    if (!leaf->text().trimmed().isEmpty()) result.insert("leaf_id", leaf->text().trimmed()); return result;
}
void MigrationView::fail(const QJsonObject &result) {
    const auto reason = result.value("message").toString(result.value("error").toString());
    status->setText("未完成 · " + reason); inspected = {}; setBusy(false); generate->setEnabled(false);
    if (smokeDone) { auto done = std::move(smokeDone); done(QJsonObject{{"error", reason}}); }
}
void MigrationView::inspectSource() {
    if (busy || sourcePath.isEmpty() || !request) return;
    inspected = {}; outputPath.clear(); output->setText({}); setBusy(true); status->setText("正在只读检查来源文件…");
    request("/api/session-transfers/inspect", parameters(), [this](const QJsonObject &result) {
        if (result.contains("error")) { fail(result); return; }
        inspected = result.value("report").toObject(); operationId = QUuid::createUuid().toString(QUuid::WithoutBraces);
        QStringList sections;
        for (const auto &value : result.value("messages").toArray()) {
            const auto item = value.toObject();
            sections << "[" + item.value("role").toString() + "]  " + item.value("id").toString() + "\n" + item.value("text").toString()
                + (item.value("preview_truncated").toBool() ? QString("\n[本条预览已截断]") : QString());
        }
        preview->setPlainText(sections.join("\n\n"));
        previewTabs->setCurrentIndex(0);
        const auto source = inspected.value("source").toObject();
        counts->setText(QString("%1 → %2  ·  %3 条转换消息  ·  %4 条归档").arg(source.value("harness").toString(), inspected.value("target").toString())
            .arg(inspected.value("message_count").toInt()).arg(inspected.value("archive_count").toInt()));
        QStringList warnings; for (const auto &value : inspected.value("warnings").toArray()) warnings << value.toObject().value("message").toString();
        if (result.value("preview_limited").toBool()) warnings << "当前预览最多显示 40 条，每条最多 4000 字符；导出包保留完整转换记录。";
        compatibility->setText(warnings.join("\n\n"));
        status->setText("检查完成。请核对预览；生成离线包不会恢复原生会话。"); setBusy(false);
        if (smokeDone) { smokeChecks.insert("preview_loaded", !preview->toPlainText().isEmpty()); smokeChecks.insert("export_enabled_after_preview", generate->isEnabled()); QTimer::singleShot(50, this, [this]() { generate->click(); }); }
    });
}
void MigrationView::exportSource() {
    if (busy || inspected.isEmpty() || !request) return;
    auto body = parameters(); body.insert("expected_sha256", inspected.value("source").toObject().value("sha256")); body.insert("request_id", operationId);
    setBusy(true); status->setText("正在生成本地交接包…");
    request("/api/session-transfers/export", body, [this](const QJsonObject &result) {
        if (result.contains("error")) { fail(result); return; }
        outputPath = result.value("output_path").toString(); output->setText(outputPath); setBusy(false);
        status->setText("交接包已生成。可复制文本或打开目录；原生续聊尚未接入。");
        if (smokeDone) {
            smokeChecks.insert("offline_export_created", QFileInfo::exists(outputPath + "/bundle.json") && QFileInfo::exists(outputPath + "/handoff.md"));
            const auto report = result.value("report").toObject();
            smokeChecks.insert("native_resume_not_claimed", report.value("native_resume_verified") == false && report.value("automatic_execution") == false);
            smokeChecks.insert("artifact_actions_enabled", copy->isEnabled() && open->isEnabled());
            smokeChecks.insert("primary_action_within_window", window()->rect().contains(
                QRect(generate->mapTo(window(), QPoint()), generate->size())) && generate->isVisibleTo(window()));
            const auto *selection = findChild<QFrame *>("transferPanel");
            smokeChecks.insert("selection_above_preview", selection && selection->geometry().bottom() < previewTabs->geometry().top());
            smokeChecks.insert("preview_uses_page_width", previewTabs->width() >= width() - 2);
            smokeChecks.insert("actions_below_preview", findChild<QWidget *>("transferActions")->geometry().top() > previewTabs->geometry().bottom());
            previewTabs->setCurrentIndex(1);
            smokeChecks.insert("compatibility_tab_accessible", compatibility->isVisibleTo(this));
            previewTabs->setCurrentIndex(0);
            auto done = std::move(smokeDone); done(smokeChecks);
        }
    });
}
void MigrationView::runSmoke(const QString &source, std::function<void(QJsonObject)> done) {
    setSource(source); smokeChecks = {{"export_disabled_before_preview", !generate->isEnabled()}}; smokeDone = std::move(done); inspect->click();
}
