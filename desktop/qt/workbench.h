#pragma once
#include <QtWidgets>
#include <functional>
#include "elidedlabel.h"

class AgentTree : public QTreeWidget {
protected:
    void drawBranches(QPainter *painter, const QRect &rect, const QModelIndex &index) const override;
    void mouseDoubleClickEvent(QMouseEvent *event) override;
    void keyPressEvent(QKeyEvent *event) override;
public:
    explicit AgentTree(QWidget *parent = nullptr);
    std::function<void(QString, bool)> foldChanged;
    static bool canFold(const QModelIndex &index);
    void setFolded(QTreeWidgetItem *item, bool folded);
};

class DependencyView : public QGraphicsView {
    QGraphicsScene graphScene;
    QByteArray signature;
    QString selectedTask;
    QPointF pressPosition;
protected:
    void mousePressEvent(QMouseEvent *event) override;
    void mouseReleaseEvent(QMouseEvent *event) override;
    void keyPressEvent(QKeyEvent *event) override;
    void resizeEvent(QResizeEvent *event) override;
public:
    explicit DependencyView(QWidget *parent = nullptr);
    std::function<void(QString)> taskSelected;
    void setGraph(const QJsonArray &tasks, const QJsonArray &edges, const QString &focus);
    void fit();
    int nodeCount() const;
    int edgeCount() const;
};

class Workbench : public QWidget {
    QJsonObject state, loadedDetail;
    QJsonArray taskModels, agentModels, edgeModels;
    QMap<QString, QJsonObject> tasksById;
    QMap<QString, QTreeWidgetItem *> agentRows;
    QMap<QString, QPushButton *> cards;
    QMap<QString, QPushButton *> groupCards;
    QMap<QString, QJsonObject> agentsById;
    QSet<QString> collapsedNodes;
    bool directTasksVisible = true;
    QComboBox *treeDepth = new QComboBox;
    QLineEdit *agentSearch = new QLineEdit;
    AgentTree *agents = new AgentTree;
    QWidget *agentPane = nullptr;
    QPushButton *agentToggle = new QPushButton;
    int agentWidth = 280;
    QLineEdit *search = new QLineEdit;
    QComboBox *statusFilter = new QComboBox;
    QCheckBox *history = new QCheckBox("历史会话");
    ElidedLabel *scopeLabel = new ElidedLabel, *selectionTitle = new ElidedLabel;
    QLabel *empty = new QLabel;
    QScrollArea *cardScroll = new QScrollArea;
    QWidget *cardHost = new QWidget;
    QGridLayout *cardLayout = new QGridLayout;
    QSplitter *split = new QSplitter;
    QSplitter *lowerSplit = new QSplitter;
    QTabWidget *lowerTabs = new QTabWidget;
    QStackedWidget *lowerModes = new QStackedWidget;
    QWidget *relationPane = nullptr, *inspectorPane = nullptr;
    QTextBrowser *description = new QTextBrowser;
    QScrollArea *timelineScroll = new QScrollArea;
    QWidget *timelineHost = new QWidget;
    QVBoxLayout *timelineLayout = new QVBoxLayout;
    QTabWidget *activityTabs = new QTabWidget;
    ElidedLabel *selectionMeta = new ElidedLabel;
    QPlainTextEdit *raw = new QPlainTextEdit;
    DependencyView *dependency = new DependencyView;
    QString selectedId, scopeId;
    QByteArray renderedState, selectedVersion;
    QByteArray timelineSignature;
    int columnCount = 0;
    bool rebuilding = false;
    bool compact = false;
    void renderAgents();
    void filterAgents();
    void renderCards();
    void layoutCards();
    void adaptPanels();
    void renderSelection();
    void renderTimeline();
    void selectTask(const QString &id, bool reveal = false);
    void scopeChanged(QTreeWidgetItem *item);
    void resetScope();
    void normalizeScope();
    QString foldedGroup(const QJsonObject &task) const;
    void setHierarchyDepth(int depth);
    void applyHierarchyDepth(int depth);
protected:
    bool eventFilter(QObject *watched, QEvent *event) override;
public:
    explicit Workbench(QWidget *parent = nullptr);
    std::function<void(QString)> taskSelected;
    void setState(const QJsonObject &value);
    void setTaskDetail(const QJsonObject &value);
    QString selectedTaskId() const { return selectedId; }
    int taskCount() const { return taskModels.size(); }
    void toggleAgents();
    bool agentsCollapsed() const { return agentPane->isHidden(); }
    QJsonObject inspectInteractions();
    QJsonObject inspectHierarchy(const QString &captureDirectory);
};
