#pragma once
#include <QtWidgets>

class ToastOverlay : public QFrame {
    QLabel *iconLabel = new QLabel;
    QLabel *textLabel = new QLabel;
    QTimer hideTimer;

public:
    explicit ToastOverlay(QWidget *parent = nullptr) : QFrame(parent) {
        setObjectName("toastBanner");
        setAttribute(Qt::WA_StyledBackground, true);
        setCursor(Qt::PointingHandCursor);
        auto *layout = new QHBoxLayout(this);
        layout->setContentsMargins(14, 10, 16, 10);
        layout->setSpacing(10);
        iconLabel->setFixedSize(8, 8);
        iconLabel->setObjectName("toastDot");
        textLabel->setWordWrap(true);
        textLabel->setMaximumWidth(420);
        layout->addWidget(iconLabel, 0, Qt::AlignVCenter);
        layout->addWidget(textLabel, 1);
        hideTimer.setSingleShot(true);
        connect(&hideTimer, &QTimer::timeout, this, &QWidget::hide);
        hide();
    }

    void showMessage(const QString &message, const QString &tone = "info", int durationMs = 3200) {
        if (message.trimmed().isEmpty()) return;
        setProperty("tone", tone);
        style()->unpolish(this);
        style()->polish(this);
        const QString dotColor = tone == "success" ? "#95de64"
            : tone == "warning" ? "#ffd666"
            : tone == "danger" ? "#ff7875"
            : "#69b1ff";
        iconLabel->setStyleSheet("background:" + dotColor + "; border-radius:4px;");
        textLabel->setText(message);
        adjustSize();
        reposition();
        show();
        raise();
        hideTimer.start(qMax(1200, durationMs));
    }

    void reposition() {
        if (!parentWidget()) return;
        const int marginRight = 24;
        const int marginBottom = 64;
        adjustSize();
        const int x = qMax(16, parentWidget()->width() - width() - marginRight);
        const int y = qMax(48, parentWidget()->height() - height() - marginBottom);
        move(x, y);
    }

protected:
    void mousePressEvent(QMouseEvent *event) override {
        hide();
        QFrame::mousePressEvent(event);
    }
};
