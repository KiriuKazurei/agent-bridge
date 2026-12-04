#pragma once
#include <QtWidgets>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSettings>
#include <QStandardPaths>

namespace Launcher {

inline QSettings preferences() {
    return QSettings("Conductor", "AgentBridge");
}

inline QString resolveSource(const QString &explicitSource) {
    if (!explicitSource.isEmpty() && QFileInfo::exists(explicitSource + "/conductor/panel.py")) {
        return QDir(explicitSource).absolutePath();
    }
    QDir dir(QCoreApplication::applicationDirPath());
    for (int depth = 0; depth < 6; ++depth) {
        if (QFileInfo::exists(dir.filePath("conductor/panel.py"))) {
            return dir.absolutePath();
        }
        if (!dir.cdUp()) break;
    }
    const QDir cwd(QDir::currentPath());
    if (QFileInfo::exists(cwd.filePath("conductor/panel.py"))) {
        return cwd.absolutePath();
    }
    return explicitSource;
}

inline QString resolvePython(const QString &explicitPython, const QString &sourceDir) {
    if (!explicitPython.isEmpty() && QFileInfo::exists(explicitPython)) {
        return QFileInfo(explicitPython).absoluteFilePath();
    }
    const QString appDir = QCoreApplication::applicationDirPath();
    const QStringList candidates = {
        appDir + "/runtime/python/python.exe",
        appDir + "/python/python.exe",
        sourceDir + "/.venv/Scripts/python.exe",
        sourceDir + "/.venv/bin/python",
    };
    for (const auto &candidate : candidates) {
        if (QFileInfo::exists(candidate)) {
            return QFileInfo(candidate).absoluteFilePath();
        }
    }
    const QString onPath = QStandardPaths::findExecutable("python");
    if (!onPath.isEmpty()) return onPath;
    return QStandardPaths::findExecutable("python3");
}

inline QString sharedProjectsFile() {
    const QString overridePath = qEnvironmentVariable("AGENT_BRIDGE_PROJECTS_FILE").trimmed();
    if (!overridePath.isEmpty()) return QDir::cleanPath(overridePath);
    return QDir::cleanPath(QDir::homePath() + "/.conductor/projects.json");
}

inline QStringList readSharedRecentProjects() {
    QStringList out;
    QFile file(sharedProjectsFile());
    if (!file.open(QIODevice::ReadOnly)) return out;
    const auto doc = QJsonDocument::fromJson(file.readAll());
    QJsonArray items;
    if (doc.isObject()) {
        items = doc.object().value("projects").toArray();
    } else if (doc.isArray()) {
        items = doc.array();
    }
    for (const auto &entry : items) {
        QString rawPath;
        if (entry.isString()) {
            rawPath = entry.toString();
        } else if (entry.isObject()) {
            rawPath = entry.toObject().value("path").toString();
        }
        const QString normalized = QDir::cleanPath(rawPath);
        if (!normalized.isEmpty() && QDir(normalized).exists() && !out.contains(normalized, Qt::CaseInsensitive)) {
            out.append(normalized);
        }
    }
    return out;
}

inline QStringList recentProjects(const QStringList &extra = {}) {
    auto settings = preferences();
    const QStringList stored = settings.value("projects/recent").toStringList();
    const QStringList shared = readSharedRecentProjects();
    QStringList valid;
    auto appendUnique = [&](const QStringList &source) {
        for (const auto &item : source) {
            const QString normalized = QDir::cleanPath(item);
            if (!normalized.isEmpty() && QDir(normalized).exists() && !valid.contains(normalized, Qt::CaseInsensitive)) {
                valid.append(normalized);
                if (valid.size() >= 20) return;
            }
        }
    };
    appendUnique(extra);
    appendUnique(shared);
    appendUnique(stored);
    return valid;
}

inline void recordRecentProject(const QString &projectPath) {
    const QString normalized = QDir::cleanPath(QDir(projectPath).absolutePath());
    if (normalized.isEmpty() || !QDir(normalized).exists()) return;
    auto settings = preferences();
    const QStringList stored = settings.value("projects/recent").toStringList();
    QStringList list;
    list.append(normalized);
    for (const auto &item : stored) {
        const QString cleaned = QDir::cleanPath(item);
        if (!cleaned.isEmpty() && QDir(cleaned).exists() && !list.contains(cleaned, Qt::CaseInsensitive)) {
            list.append(cleaned);
            if (list.size() >= 20) break;
        }
    }
    settings.setValue("projects/recent", list);
    settings.setValue("projects/last", normalized);
}

inline QString lastProject() {
    auto settings = preferences();
    const QString last = QDir::cleanPath(settings.value("projects/last").toString());
    if (!last.isEmpty() && QDir(last).exists()) return last;
    const auto recent = recentProjects();
    return recent.isEmpty() ? QString() : recent.first();
}

inline QString chooseProjectDialog(QWidget *parent = nullptr) {
    QDialog dialog(parent);
    dialog.setWindowTitle("打开项目 · Conductor Agent Bridge");
    dialog.setMinimumWidth(520);
    auto *layout = new QVBoxLayout(&dialog);
    layout->setContentsMargins(20, 20, 20, 18);
    layout->setSpacing(12);

    auto *title = new QLabel("选择要连接的项目工作区");
    title->setObjectName("taskHeading");
    layout->addWidget(title);

    auto *subtitle = new QLabel("Agent Bridge 将在所选目录下读写 .conductor/bridge.db 并采集任务与探针状态。");
    subtitle->setObjectName("muted");
    subtitle->setWordWrap(true);
    layout->addWidget(subtitle);

    QString chosen;
    const auto recent = recentProjects();
    if (!recent.isEmpty()) {
        auto *recentLabel = new QLabel("最近打开的项目");
        recentLabel->setObjectName("paneTitle");
        layout->addWidget(recentLabel);
        auto *list = new QListWidget;
        list->setMaximumHeight(180);
        for (const auto &path : recent) {
            auto *item = new QListWidgetItem(QFileInfo(path).fileName() + "  —  " + path);
            item->setData(Qt::UserRole, path);
            list->addItem(item);
        }
        list->setCurrentRow(0);
        layout->addWidget(list);
        QObject::connect(list, &QListWidget::itemDoubleClicked, &dialog, [&](QListWidgetItem *item) {
            chosen = item->data(Qt::UserRole).toString();
            dialog.accept();
        });
        auto *openRecentBtn = new QPushButton("打开选中项目");
        openRecentBtn->setObjectName("primary");
        openRecentBtn->setMinimumHeight(36);
        QObject::connect(openRecentBtn, &QPushButton::clicked, &dialog, [&]() {
            if (auto *item = list->currentItem()) {
                chosen = item->data(Qt::UserRole).toString();
                dialog.accept();
            }
        });
        auto *browseBtn = new QPushButton("浏览其他文件夹…");
        browseBtn->setMinimumHeight(36);
        QObject::connect(browseBtn, &QPushButton::clicked, &dialog, [&]() {
            const QString dir = QFileDialog::getExistingDirectory(&dialog, "选择项目工作区目录", recent.first());
            if (!dir.isEmpty()) {
                chosen = dir;
                dialog.accept();
            }
        });
        auto *row = new QHBoxLayout;
        row->addWidget(browseBtn);
        row->addStretch();
        row->addWidget(openRecentBtn);
        layout->addLayout(row);
    } else {
        auto *browseBtn = new QPushButton("选择项目文件夹…");
        browseBtn->setObjectName("primary");
        browseBtn->setMinimumHeight(40);
        QObject::connect(browseBtn, &QPushButton::clicked, &dialog, [&]() {
            const QString dir = QFileDialog::getExistingDirectory(&dialog, "选择项目工作区目录", QDir::homePath());
            if (!dir.isEmpty()) {
                chosen = dir;
                dialog.accept();
            }
        });
        layout->addWidget(browseBtn);
    }
    return dialog.exec() == QDialog::Accepted ? chosen : QString();
}

} // namespace Launcher
