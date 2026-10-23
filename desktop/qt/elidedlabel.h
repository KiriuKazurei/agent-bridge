#pragma once
#include <QtWidgets>

// Keep the full value for hover/accessibility; never let a long name widen a pane.
class ElidedLabel : public QLabel {
    QString fullText;
    void updateText() {
        const int available = qMax(0, contentsRect().width() - 2 * margin());
        QLabel::setText(fontMetrics().elidedText(fullText.simplified(), Qt::ElideRight, available));
    }
protected:
    void resizeEvent(QResizeEvent *event) override { QLabel::resizeEvent(event); updateText(); }
    void changeEvent(QEvent *event) override {
        QLabel::changeEvent(event);
        if (event->type() == QEvent::FontChange || event->type() == QEvent::StyleChange) updateText();
    }
public:
    explicit ElidedLabel(QWidget *parent = nullptr) : QLabel(parent) {
        setTextFormat(Qt::PlainText); setWordWrap(false);
        setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred); setMinimumWidth(0);
    }
    void setText(const QString &value) {
        fullText = value; setToolTip(value); setAccessibleName(value); updateText();
    }
    QString fullValue() const { return fullText; }
};
