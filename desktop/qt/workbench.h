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
    QFrame *onboardingCard = new QFrame;
    ElidedLabel *controllerBinding = new ElidedLabel, *executorBinding = new ElidedLabel;
    QLabel *bridgeHint = new QLabel;
    QPushButton *copyDispatch = new QPushButton("复制任务模板");
    QPushButton *editBinding = new QPushButton("Agent 接入");
    ElidedLabel *dispatchSummary = new ElidedLabel, *dispatchNext = new ElidedLabel;
    QPushButton *showDispatch = new QPushButton("查看任务");
    QPushButton *stopTask = new QPushButton("停止任务");
    QPushButton *showApproval = new QPushButton("查看审批");
    QWidget *dispatchRow = new QWidget;
    QWidget *deliveryRow = new QWidget;
    ElidedLabel *deliverySummary = new ElidedLabel, *deliveryPreview = new ElidedLabel;
    QPushButton *showDelivery = new QPushButton("查看结果");
    QJsonObject bridgeState, connectionState;
    QString boundChatId, controllerHost, dispatchExecutor, chosenExecutor, latestDispatchId;
    QPushButton *chooseExecutor = new QPushButton("选择执行端");
    QString pinnedTask, pinnedAttempt, guideTask, chosenController;
    QPushButton *chooseController = new QPushButton("选择主控");
    QMap<QString, QJsonObject> connectedControllers;
    void renderGuide();
    QString latestDeliveryTaskId, latestDeliveryAttemptId, pendingDeliveryAnchor;
    QScrollArea *cardScroll = new QScrollArea;
    QScrollArea *taskPaneScroll = new QScrollArea;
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
    QWidget *transcriptPane = new QWidget;
    QComboBox *transcriptAttempts = new QComboBox;
    QPlainTextEdit *transcriptText = new QPlainTextEdit;
    QString transcriptTask, newestTranscriptAttempt;
    bool transcriptHasReplies = false;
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
    void renderDispatch();
    void renderTimeline();
    void updateTranscriptAttempts();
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
    std::function<void(QString, QString)> stopRequested;
    std::function<void(QString)> taskSelected;
    std::function<void(int)> navigateRequested;
    std::function<void(QString)> approvalsRequested;
    std::function<void()> transcriptRequested;
    void setState(const QJsonObject &value);
    QString newTaskTemplate(const QString &project);
    void setBridgeState(const QJsonObject &bridge, const QJsonObject &connections);
    void setTaskDetail(const QJsonObject &value);
    QString visibleTranscriptAttempt() const;
    void setTranscript(const QJsonObject &value);
    void openAttempt(const QString &task, const QString &attempt);
    void inspectTranscript(const QString &attempt);
    void focusSearch() { search->setFocus(); search->selectAll(); }
    void openTask(const QString &id) { selectTask(id, true); }
    QString selectedTaskId() const { return selectedId; }
    int taskCount() const { return taskModels.size(); }
    void toggleAgents();
    bool agentsCollapsed() const { return agentPane->isHidden(); }
    QJsonObject inspectInteractions();
    QJsonObject inspectHierarchy(const QString &captureDirectory);
};
