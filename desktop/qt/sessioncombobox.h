#pragma once
#include <QtWidgets>

// Session titles and project paths are unbounded; keep their popup local to the field.
class SessionComboBox : public QComboBox {
    class ListStyle : public QProxyStyle {
    public:
        ListStyle() : QProxyStyle(QStyleFactory::create("Fusion")) {}
        int styleHint(StyleHint hint, const QStyleOption *option = nullptr, const QWidget *widget = nullptr,
                      QStyleHintReturn *result = nullptr) const override {
            if (hint == SH_ComboBox_Popup) return 0;
            return QProxyStyle::styleHint(hint, option, widget, result);
        }
    };
public:
    explicit SessionComboBox(QWidget *parent = nullptr) : QComboBox(parent) {
        auto *listStyle = new ListStyle; listStyle->setParent(this); setStyle(listStyle);
        setMaxVisibleItems(8); setMinimumWidth(0);
        setSizeAdjustPolicy(AdjustToMinimumContentsLengthWithIcon);
        view()->setTextElideMode(Qt::ElideRight);
        view()->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
        view()->setVerticalScrollBarPolicy(Qt::ScrollBarAsNeeded);
        view()->setStyleSheet("QAbstractItemView::item { min-height: 28px; padding: 2px 8px; }");
        if (auto *list = qobject_cast<QListView *>(view())) list->setUniformItemSizes(true);
    }
    void showPopup() override {
        QComboBox::showPopup();
        auto *popup = view()->window();
        const QRect available = screen()->availableGeometry();
        const int popupWidth = qMin(width(), available.width());
        const int popupHeight = qMin(popup->height(), qMin(360, available.height()));
        QPoint origin = mapToGlobal(QPoint(0, height()));
        if (origin.y() + popupHeight > available.bottom() + 1)
            origin.setY(mapToGlobal(QPoint()).y() - popupHeight);
        origin.setX(qBound(available.left(), origin.x(), available.right() - popupWidth + 1));
        origin.setY(qBound(available.top(), origin.y(), available.bottom() - popupHeight + 1));
        popup->setGeometry(QRect(origin, QSize(popupWidth, popupHeight)));
    }
};
