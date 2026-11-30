#pragma once
#include <QtWidgets>
#include <functional>
#include "elidedlabel.h"
#include "sessioncombobox.h"

class MigrationView : public QWidget {
    QString sourcePath, outputPath, operationId;
    QJsonObject inspected;
    QComboBox *sourceHarness = new QComboBox, *targetHarness = new QComboBox;
    QComboBox *nativeSources = new SessionComboBox;
    QPushButton *refreshNative = new QPushButton("刷新原生会话"), *importNative = new QPushButton("导入到 DSH");
    QCheckBox *allProjects = new QCheckBox("其他项目");
    QString nativeOperationId;
    QLineEdit *leaf = new QLineEdit;
    ElidedLabel *fileName = new ElidedLabel, *filePath = new ElidedLabel, *output = new ElidedLabel;
    QLabel *status = new QLabel, *counts = new QLabel;
    QPushButton *choose = new QPushButton("选择会话文件"), *inspect = new QPushButton("检查并预览"), *generate = new QPushButton("生成交接包");
    QPushButton *copy = new QPushButton("复制交接文本"), *open = new QPushButton("打开文件夹");
    QPlainTextEdit *preview = new QPlainTextEdit;
    QTabWidget *previewTabs = new QTabWidget;
    QLabel *compatibility = new QLabel;
    bool busy = false;
    std::function<void(QJsonObject)> smokeDone;
    QJsonObject smokeChecks;
    void invalidate();
    void setSource(const QString &path);
    void setBusy(bool value);
    QJsonObject parameters() const;
    void inspectSource();
    void exportSource();
    void fail(const QJsonObject &result);
    void loadNativeSources();
    void importSource();
    void pollImport();
    void showEvent(QShowEvent *event) override;
public:
    explicit MigrationView(QWidget *parent = nullptr);
    std::function<void(QByteArray, QByteArray, QJsonObject, std::function<void(QJsonObject)>)> request;
    void runSmoke(const QString &source, std::function<void(QJsonObject)> done);
};
