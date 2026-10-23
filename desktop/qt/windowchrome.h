#pragma once
#include <QtWidgets>
#include <functional>

class CaptionButton : public QAbstractButton {
public:
    enum Action { Minimize, Maximize, Close };
    explicit CaptionButton(Action action, QWidget *parent = nullptr);
    void setRestored(bool maximized);
protected:
    void paintEvent(QPaintEvent *) override;
    void enterEvent(QEnterEvent *event) override;
    void leaveEvent(QEvent *event) override;
private:
    Action action;
    bool restored = false;
};

class ChromeWindow : public QMainWindow {
    QWidget *captionBar = nullptr;
    QWidget *captionControls = nullptr;
    QRect restoreBounds;
    QList<QWidget *> dragWidgets;
    CaptionButton *minimizeButton = new CaptionButton(CaptionButton::Minimize, this);
    CaptionButton *maximizeButton = new CaptionButton(CaptionButton::Maximize, this);
    CaptionButton *closeButton = new CaptionButton(CaptionButton::Close, this);
    bool nativeConfigured = false;
    bool isDragPoint(const QPoint &point) const;
    void toggleMaximized();
protected:
    void showEvent(QShowEvent *event) override;
    void changeEvent(QEvent *event) override;
    void resizeEvent(QResizeEvent *event) override;
    bool eventFilter(QObject *watched, QEvent *event) override;
    bool nativeEvent(const QByteArray &type, void *message, qintptr *result) override;
public:
    ChromeWindow();
    QWidget *createCaptionBar(QLabel *heading);
    void addTitleDragWidget(QWidget *widget);
    void inspectChrome(std::function<void(QJsonObject)> done);
    void closeFromCaption() { closeButton->click(); }
};
