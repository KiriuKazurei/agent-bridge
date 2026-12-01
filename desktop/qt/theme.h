#pragma once
#include <QtWidgets>
#include <QSvgRenderer>

// Ant Design dark/compact conventions, mapped to native Qt Widgets.
// Neutral selection and the rounded rail are deliberate reference-image overrides.
namespace Theme {
inline constexpr int navigationIconSize = 16;
inline constexpr auto canvas = "#141414";
inline constexpr auto surface = "#1b1b1b";
inline constexpr auto elevated = "#1f1f1f";
inline constexpr auto selected = "#303030";
inline constexpr auto border = "#424242";
inline constexpr auto connector = "#595959";
inline constexpr auto selectionBorder = "#a6a6a6";
inline constexpr auto text = "#f0f0f0";
inline constexpr auto secondary = "#a6a6a6";
inline constexpr auto primary = "#69b1ff";
inline constexpr auto success = "#95de64";
inline constexpr auto warning = "#ffd666";
inline constexpr auto danger = "#ff7875";

inline QIcon icon(const QString &name) {
    QFile file(":/icons/" + name + ".svg"); file.open(QIODevice::ReadOnly);
    auto data = file.readAll(); data.replace("<svg ", "<svg fill=\"#f0f0f0\" "); data.replace("currentColor", text);
    QSvgRenderer renderer(data); QIcon result;
    for (qreal dpi : {1.0, 1.25, 1.5, 2.0, 2.5, 3.0}) {
        QPixmap pixels(qRound(navigationIconSize * dpi), qRound(navigationIconSize * dpi));
        pixels.setDevicePixelRatio(dpi); pixels.fill(Qt::transparent); QPainter painter(&pixels);
        renderer.render(&painter, QRectF(0, 0, navigationIconSize, navigationIconSize)); painter.end(); result.addPixmap(pixels);
    }
    return result;
}

inline void apply(QApplication &app) {
    QPalette palette;
    palette.setColor(QPalette::Window, QColor(canvas)); palette.setColor(QPalette::WindowText, QColor(text));
    palette.setColor(QPalette::Base, QColor(elevated)); palette.setColor(QPalette::AlternateBase, QColor(surface));
    palette.setColor(QPalette::Text, QColor(text)); palette.setColor(QPalette::Button, QColor(elevated));
    palette.setColor(QPalette::ButtonText, QColor(text)); palette.setColor(QPalette::Highlight, QColor(selected));
    palette.setColor(QPalette::HighlightedText, QColor(text)); palette.setColor(QPalette::PlaceholderText, QColor(secondary));
    palette.setColor(QPalette::ToolTipBase, QColor(selected)); palette.setColor(QPalette::ToolTipText, QColor(text));
    palette.setColor(QPalette::Link, QColor(primary)); app.setPalette(palette);
    QString css = R"(
      QWidget { color:$text; font-family:"Segoe UI Variable","Microsoft YaHei UI"; font-size:14px; }
      QMainWindow, QDialog, QWidget#root { background:$canvas; }
      QLabel { background:transparent; border:0; }
      QWidget#rail { background:$surface; border:1px solid #2e2e2e; border-radius:16px; }
      QLabel#brand { font-size:15px; font-weight:600; letter-spacing:1px; padding:8px 2px 2px; }
      QLabel#title { font-size:22px; font-weight:600; }
      QLabel#pageTitle { font-size:13px; color:$secondary; font-weight:600; }
      QLabel#taskHeading { font-size:20px; font-weight:600; }
      QLabel#timelineHeading { font-size:16px; font-weight:600; }
      QWidget#timelineHost { background:$canvas; }
      QWidget#timelineEvent { background:transparent; border-bottom:1px solid #262626; }
      QTextBrowser#taskSummary { background:transparent; border:0; padding:0; }
      QFrame#transferPanel, QFrame#surfaceCard { background:$surface; border:1px solid #2c2c2c; border-radius:10px; }
      QFrame#onboardingCard { background:$surface; border:1px solid #303c4d; border-radius:12px; }
      QFrame#bannerWarning { background:#2b2116; border:1px solid #594214; border-radius:8px; }
      QFrame#toastBanner { background:#23272e; border:1px solid #424242; border-radius:10px; }
      QFrame#toastBanner[tone="success"] { border-color:#3b6b28; }
      QFrame#toastBanner[tone="warning"] { border-color:#7c5e1a; }
      QFrame#toastBanner[tone="danger"] { border-color:#7a2e2e; }
      QFrame#toastBanner[tone="info"] { border-color:#26548c; }
      QToolButton#projectSwitcher { background:$surface; border:1px solid #303030; border-radius:8px; padding:5px 10px; text-align:left; }
      QToolButton#projectSwitcher:hover { background:#262626; border-color:#595959; }
      QLabel#diagBadge { font-size:11px; font-weight:600; padding:2px 8px; border-radius:9px; background:#2a2a2a; color:$secondary; }
      QLabel#diagBadge[status="ok"] { color:$success; background:#1c2d17; }
      QLabel#diagBadge[status="warn"] { color:$warning; background:#302814; }
      QLabel#diagBadge[status="error"] { color:$danger; background:#331c1c; }
      QLabel#transferNotice { color:$warning; padding:10px; background:#242019; border-radius:6px; }
      QLabel#muted, QLabel#summary { color:$secondary; }
      QToolButton#harnessTile { background:transparent; border:1px solid transparent; border-radius:8px; padding:0; }
      QToolButton#harnessTile:hover { background:#262626; }
      QToolButton#harnessTile:checked { background:$elevated; border-color:#303030; }
      QToolButton#harnessTile:focus { border-color:$selectionBorder; }
      QLabel#summary { padding:4px 0 8px; }
      QListWidget#navigation { background:transparent; border:0; outline:0; margin-top:20px; }
      QListWidget#navigation::item { border:1px solid transparent; border-left:3px solid transparent; border-radius:8px; padding:0 10px; margin:3px 0; }
      QListWidget#navigation::item:hover { background:#262626; }
      QListWidget#navigation::item:selected { background:$selected; color:$text; border-left:3px solid $primary; font-weight:600; }
      QListWidget#navigation::item:focus { border-color:$selectionBorder; }
      QTreeWidget, QPlainTextEdit, QTextBrowser, QLineEdit { background:$surface; border:1px solid $border; border-radius:6px; selection-background-color:$selected; }
      QTreeWidget::item { padding:8px 4px; }
      QTreeWidget#agentTree { background:transparent; border:0; outline:0; }
      QTreeWidget#agentTree::item { padding:0; border-radius:6px; }
      QTreeWidget#agentTree::item:hover { background:#262626; }
      QTreeWidget#agentTree::item:selected { background:$selected; }
      QTreeWidget#agentTree:focus { border:1px solid $selectionBorder; }
      QHeaderView::section { background:$elevated; color:$secondary; border:0; border-bottom:1px solid $border; padding:10px 8px; }
      QLineEdit { padding:7px 11px; }
      QPushButton, QToolButton { background:$elevated; border:1px solid $border; border-radius:6px; padding:7px 12px; }
      QPushButton:hover, QToolButton:hover { background:$selected; border-color:#767676; }
      QPushButton:pressed, QToolButton:pressed { background:#383838; }
      QPushButton:disabled { color:#767676; border-color:#303030; background:$surface; }
      QPushButton#primary:enabled { background:#1668dc; border-color:#1668dc; color:white; }
      QPushButton#primary:hover { background:#1677ff; }
      QPushButton#danger:enabled { background:#a61d24; border-color:#cf1322; color:white; }
      QPushButton#danger:hover { background:#cf1322; border-color:#ff4d4f; }
      QPushButton#danger:pressed { background:#820014; }
      QPushButton#compactBtn { padding:0px 12px; font-size:12px; min-height:28px; }
      QPushButton#compactDanger { padding:0px 12px; font-size:12px; min-height:28px; }
      QPushButton#compactDanger:enabled { background:#a61d24; border-color:#cf1322; color:white; }
      QPushButton#compactDanger:hover { background:#cf1322; }
      QPlainTextEdit#consoleLog { background:#0d0f12; border:1px solid #2b2f36; font-family:"Cascadia Mono","Consolas","Courier New",monospace; font-size:13px; padding:10px; }
      QTableWidget { background:$surface; border:1px solid #2c2c2c; border-radius:8px; gridline-color:#262626; alternate-background-color:#181818; }
      QTableWidget::item { padding:6px 8px; }
      QTableWidget::item:selected { background:$selected; color:$text; }
      QPushButton:focus, QToolButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border-color:$primary; }
      QToolButton#railToggle { background:transparent; border:1px solid transparent; border-radius:8px; padding:8px; }
      QToolButton#railToggle:hover { background:$selected; border-color:$border; }
      QToolButton#railToggle:focus { border-color:$primary; }
      QSplitter::handle { background:$canvas; width:8px; height:8px; }
      QSplitter::handle:hover { background:$border; }
      QScrollBar:vertical { background:transparent; width:8px; margin:0; }
      QScrollBar:horizontal { background:transparent; height:8px; margin:0; }
      QScrollBar::handle { background:#595959; border-radius:4px; min-height:24px; min-width:24px; }
      QScrollBar::handle:hover { background:#8c8c8c; }
      QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
      QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
      QFrame#workPane { background:$surface; border:0; border-radius:10px; }
      QLabel#paneTitle { color:$secondary; font-size:13px; font-weight:600; padding:2px 0 6px; }
      QScrollArea, QScrollArea > QWidget > QWidget { background:$canvas; border:0; }
      QPushButton#taskCard { background:$elevated; border:1px solid #333333; border-left:3px solid #595959; border-radius:10px; padding:0; text-align:left; }
      QPushButton#taskCard[tone="success"] { border-left-color:$success; }
      QPushButton#taskCard[tone="info"] { border-left-color:$primary; }
      QPushButton#taskCard[tone="warning"] { border-left-color:$warning; }
      QPushButton#taskCard[tone="danger"] { border-left-color:$danger; }
      QPushButton#taskCard:hover { background:#262626; border-color:#686868; }
      QPushButton#taskCard:checked { background:#252c36; border:1px solid $primary; border-left:3px solid $primary; }
      QPushButton#taskCard:focus { border:1px solid $primary; }
      QPushButton#taskCard QLabel { background:transparent; border:0; padding:0; }
      QLabel#cardTitle { font-size:14px; font-weight:600; color:$text; }
      QLabel#statusBadge { font-size:11px; font-weight:600; padding:2px 7px; border-radius:9px; background:#2a2a2a; color:$secondary; }
      QLabel#statusBadge[tone="success"] { color:$success; background:#1c2d17; }
      QLabel#statusBadge[tone="warning"], QLabel#attentionText { color:$warning; background:#302814; }
      QLabel#statusBadge[tone="danger"] { color:$danger; background:#331c1c; }
      QLabel#statusBadge[tone="info"] { color:$primary; background:#17273b; }
      QLabel#typeBadge { font-size:11px; font-weight:500; padding:2px 6px; border-radius:8px; background:#262626; color:#bfbfbf; }
      QLabel#typeBadge[kind="media"] { color:#d3adf7; background:#261a36; }
      QLabel#typeBadge[kind="hybrid"] { color:#87e8de; background:#142b2b; }
      QPushButton#taskCard QLabel#phaseStep { font-size:12px; color:$secondary; background:transparent; border:0; border-top:2px solid #383838; padding:4px 0 0; }
      QPushButton#taskCard QLabel#phaseStep[phase="done"] { color:#bfbfbf; border-top-color:#8c8c8c; }
      QPushButton#taskCard QLabel#phaseStep[phase="current"] { color:$text; border-top-color:#d9d9d9; }
      QPushButton#taskCard QLabel#phaseStep[phase="current"][tone="info"] { border-top-color:$primary; }
      QPushButton#taskCard QLabel#phaseStep[phase="current"][tone="warning"] { border-top-color:$warning; }
      QPushButton#taskCard QLabel#phaseStep[phase="current"][tone="danger"] { border-top-color:$danger; }
      QLabel#emptyState { color:$secondary; padding:30px; }
      QComboBox { background:$surface; border:1px solid $border; padding:7px 10px; border-radius:6px; min-width:100px; }
      QComboBox QAbstractItemView { background:$elevated; border:1px solid $border; selection-background-color:$selected; }
      QCheckBox { color:$secondary; spacing:8px; }
      QCheckBox:focus { color:$text; }
      QProgressBar { border:0; background:#383838; border-radius:2px; }
      QProgressBar::chunk { background:#a6a6a6; border-radius:2px; }
      QTextBrowser { padding:6px; }
      QTabWidget::pane { border:0; }
      QTabBar::tab { background:transparent; padding:8px 10px; color:$secondary; border-bottom:2px solid transparent; }
      QTabBar::tab:selected { color:$text; border-bottom-color:$selectionBorder; }
      QTabBar::tab:hover { color:$text; }
      QToolTip { color:$text; background:$selected; border:1px solid $border; padding:6px; }
    )";
    const QMap<QString, QString> tokens{{"canvas", canvas}, {"surface", surface}, {"elevated", elevated},
        {"selected", selected}, {"border", border}, {"selectionBorder", selectionBorder}, {"text", text},
        {"secondary", secondary}, {"primary", primary}, {"success", success}, {"warning", warning}, {"danger", danger}};
    for (auto it = tokens.begin(); it != tokens.end(); ++it) css.replace("$" + it.key(), it.value());
    app.setStyleSheet(css);
}
}
