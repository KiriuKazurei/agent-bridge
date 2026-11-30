#include "windowchrome.h"
#include "theme.h"
#include <memory>
#ifdef Q_OS_WIN
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <windowsx.h>
#include <dwmapi.h>
#endif

CaptionButton::CaptionButton(Action value, QWidget *parent) : QAbstractButton(parent), action(value) {
    setFixedSize(44, 35); setFocusPolicy(Qt::StrongFocus); setAttribute(Qt::WA_Hover);
    const QString name = action == Minimize ? "最小化" : action == Maximize ? "最大化" : "关闭";
    setAccessibleName(name); setToolTip(name);
}
void CaptionButton::setRestored(bool maximized) {
    restored = maximized; setAccessibleName(maximized ? "还原窗口" : "最大化"); setToolTip(accessibleName()); update();
}
void CaptionButton::enterEvent(QEnterEvent *event) { QAbstractButton::enterEvent(event); update(); }
void CaptionButton::leaveEvent(QEvent *event) { QAbstractButton::leaveEvent(event); update(); }
void CaptionButton::paintEvent(QPaintEvent *) {
    QPainter painter(this); painter.setRenderHint(QPainter::Antialiasing);
    if (underMouse() || isDown()) painter.fillRect(rect(), QColor(isDown() ? "#383838" : Theme::selected));
    painter.setPen(QPen(QColor(Theme::text), 1.2));
    const QRectF box(width() / 2.0 - 5, height() / 2.0 - 5, 10, 10);
    if (action == Minimize) painter.drawLine(QPointF(box.left(), height() / 2.0), QPointF(box.right(), height() / 2.0));
    else if (action == Close) { painter.drawLine(box.topLeft(), box.bottomRight()); painter.drawLine(box.topRight(), box.bottomLeft()); }
    else if (!restored) painter.drawRect(box);
    else {
        painter.drawPolyline(QPolygonF{box.topLeft() + QPointF(2, 2), box.topLeft() + QPointF(2, 0), box.topRight(), box.bottomRight() - QPointF(0, 2), box.bottomRight() - QPointF(2, 2)});
        painter.drawRect(box.adjusted(0, 2, -2, 0));
    }
}

ChromeWindow::ChromeWindow() {
    setWindowFlags(Qt::Window | Qt::FramelessWindowHint | Qt::WindowMinMaxButtonsHint | Qt::WindowCloseButtonHint);
    connect(minimizeButton, &QAbstractButton::clicked, this, &QWidget::showMinimized);
    connect(maximizeButton, &QAbstractButton::clicked, this, [this]() { toggleMaximized(); });
    connect(closeButton, &QAbstractButton::clicked, this, &QWidget::close);
}
QWidget *ChromeWindow::createCaptionBar(QLabel *heading) {
    captionBar = new QWidget(this); captionBar->setObjectName("captionBar");
    auto *layout = new QHBoxLayout(captionBar); layout->setContentsMargins(0, 0, 0, 0); layout->setSpacing(0);
    layout->addWidget(heading, 1); layout->addSpacing(3 * minimizeButton->width());
    captionBar->setFixedHeight(35);
    captionControls = new QWidget(this); auto *controls = new QHBoxLayout(captionControls);
    controls->setContentsMargins(0, 0, 0, 0); controls->setSpacing(0);
    controls->addWidget(minimizeButton); controls->addWidget(maximizeButton); controls->addWidget(closeButton);
    captionControls->setFixedSize(3 * minimizeButton->width(), minimizeButton->height());
    captionControls->move(width() - captionControls->width(), 0); captionControls->raise();
    addTitleDragWidget(captionBar); addTitleDragWidget(heading); return captionBar;
}
void ChromeWindow::addTitleDragWidget(QWidget *widget) { dragWidgets.append(widget); widget->installEventFilter(this); }
bool ChromeWindow::isDragPoint(const QPoint &point) const {
    for (QWidget *child = childAt(point); child && child != this; child = child->parentWidget())
        if (qobject_cast<QAbstractButton *>(child)) return false;
    for (auto *widget : dragWidgets) if (widget->isVisible() && widget->rect().contains(widget->mapFrom(this, point))) return true;
    return point.y() < 15;
}
void ChromeWindow::toggleMaximized() {
    if (isMaximized()) {
        showNormal();
        if (restoreBounds.isValid()) setGeometry(restoreBounds);
    } else { restoreBounds = geometry(); showMaximized(); }
}
void ChromeWindow::resizeEvent(QResizeEvent *event) {
    QMainWindow::resizeEvent(event);
    if (captionControls) { captionControls->move(width() - captionControls->width(), 0); captionControls->raise(); }
}
void ChromeWindow::showEvent(QShowEvent *event) {
    QMainWindow::showEvent(event);
#ifdef Q_OS_WIN
    if (!nativeConfigured) {
        nativeConfigured = true;
        const auto handle = reinterpret_cast<HWND>(winId());
        const auto style = GetWindowLongPtrW(handle, GWL_STYLE);
        SetWindowLongPtrW(handle, GWL_STYLE, style | WS_THICKFRAME | WS_CAPTION | WS_SYSMENU | WS_MAXIMIZEBOX | WS_MINIMIZEBOX);
        const BOOL dark = TRUE; DwmSetWindowAttribute(handle, DWMWA_USE_IMMERSIVE_DARK_MODE, &dark, sizeof(dark));
        const DWORD rounded = 2; DwmSetWindowAttribute(handle, DWMWA_WINDOW_CORNER_PREFERENCE, &rounded, sizeof(rounded));
        const COLORREF border = RGB(48, 48, 48); DwmSetWindowAttribute(handle, DWMWA_BORDER_COLOR, &border, sizeof(border));
        const MARGINS shadow{1, 1, 1, 1}; DwmExtendFrameIntoClientArea(handle, &shadow);
        SetWindowPos(handle, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED);
    }
#endif
}
void ChromeWindow::changeEvent(QEvent *event) {
    QMainWindow::changeEvent(event);
    if (event->type() == QEvent::WindowStateChange) maximizeButton->setRestored(isMaximized());
}
bool ChromeWindow::eventFilter(QObject *watched, QEvent *event) {
#ifndef Q_OS_WIN
    if (event->type() == QEvent::MouseButtonDblClick) { toggleMaximized(); return true; }
    if (event->type() == QEvent::MouseButtonPress && static_cast<QMouseEvent *>(event)->button() == Qt::LeftButton && windowHandle()) return windowHandle()->startSystemMove();
#endif
    return QMainWindow::eventFilter(watched, event);
}
bool ChromeWindow::nativeEvent(const QByteArray &type, void *message, qintptr *result) {
#ifdef Q_OS_WIN
    const auto *msg = static_cast<MSG *>(message);
    if (msg->message == WM_NCCALCSIZE) {
        if (IsZoomed(msg->hwnd)) {
            MONITORINFO monitor{sizeof(MONITORINFO)};
            if (GetMonitorInfoW(MonitorFromWindow(msg->hwnd, MONITOR_DEFAULTTONEAREST), &monitor)) {
                auto *area = msg->wParam ? &reinterpret_cast<NCCALCSIZE_PARAMS *>(msg->lParam)->rgrc[0] : reinterpret_cast<RECT *>(msg->lParam);
                *area = monitor.rcWork;
            }
        }
        *result = 0; return true;
    }
    if (msg->message == WM_GETMINMAXINFO) {
        MONITORINFO monitor{sizeof(MONITORINFO)};
        if (GetMonitorInfoW(MonitorFromWindow(msg->hwnd, MONITOR_DEFAULTTONEAREST), &monitor)) {
            auto *info = reinterpret_cast<MINMAXINFO *>(msg->lParam);
            info->ptMaxPosition = {monitor.rcWork.left - monitor.rcMonitor.left, monitor.rcWork.top - monitor.rcMonitor.top};
            info->ptMaxSize = {monitor.rcWork.right - monitor.rcWork.left, monitor.rcWork.bottom - monitor.rcWork.top};
            info->ptMinTrackSize = {qRound(minimumWidth() * devicePixelRatioF()), qRound(minimumHeight() * devicePixelRatioF())};
            *result = 0; return true;
        }
    }
    if (msg->message == WM_NCHITTEST) {
        RECT frame; GetWindowRect(msg->hwnd, &frame);
        const int x = GET_X_LPARAM(msg->lParam), y = GET_Y_LPARAM(msg->lParam);
        const int grip = qRound(6 * devicePixelRatioF());
        if (!isMaximized()) {
            const bool left = x < frame.left + grip, right = x >= frame.right - grip;
            const bool top = y < frame.top + grip, bottom = y >= frame.bottom - grip;
            const int edge = top ? (left ? HTTOPLEFT : right ? HTTOPRIGHT : HTTOP) : bottom ? (left ? HTBOTTOMLEFT : right ? HTBOTTOMRIGHT : HTBOTTOM) : left ? HTLEFT : right ? HTRIGHT : 0;
            if (edge) { *result = edge; return true; }
        }
        POINT client{x, y}; ScreenToClient(msg->hwnd, &client);
        const QPoint local(qRound(client.x / devicePixelRatioF()), qRound(client.y / devicePixelRatioF()));
        *result = isDragPoint(local) ? HTCAPTION : HTCLIENT; return true;
    }
    if (msg->message == WM_NCLBUTTONDBLCLK && msg->wParam == HTCAPTION) { toggleMaximized(); *result = 0; return true; }
#endif
    return QMainWindow::nativeEvent(type, message, result);
}

void ChromeWindow::inspectChrome(std::function<void(QJsonObject)> done) {
    auto checks = std::make_shared<QJsonObject>();
    auto hasBlueRing = [](QWidget *widget) {
        const QImage bitmap = widget->grab().toImage();
        for (int y = 0; y < bitmap.height(); ++y) for (int x = 0; x < bitmap.width(); ++x) {
            const auto pixel = bitmap.pixelColor(x, y);
            if (pixel.blue() > 140 && pixel.blue() > pixel.red() + 40 && pixel.blue() > pixel.green() + 20) return true;
        }
        return false;
    };
    bool noRing = true, samePressedFeedback = true;
    QColor pressedColor;
    for (auto *button : {minimizeButton, maximizeButton, closeButton}) {
        for (const auto reason : {Qt::TabFocusReason, Qt::MouseFocusReason, Qt::ActiveWindowFocusReason}) {
            button->clearFocus(); button->setFocus(reason); noRing &= !hasBlueRing(button);
        }
        button->setDown(true); const QColor background = button->grab().toImage().pixelColor(2, 2); button->setDown(false);
        if (pressedColor.isValid()) samePressedFeedback &= background == pressedColor;
        pressedColor = background;
    }
    checks->insert("caption_focus_has_no_ring", noRing);
    checks->insert("caption_pressed_feedback_consistent", samePressedFeedback);
    checks->insert("frameless", windowFlags().testFlag(Qt::FramelessWindowHint));
    checks->insert("caption_height_35", captionBar && captionBar->height() == 35 && minimizeButton->height() == 35);
    checks->insert("header_at_top", captionBar && captionBar->mapTo(this, QPoint()).y() <= 20);
    const QRect original = geometry();
    auto rectJson = [](const QRect &rect) { return QJsonArray{rect.x(), rect.y(), rect.width(), rect.height()}; };
    checks->insert("original_geometry", rectJson(original));
    checks->insert("controls_at_corner", captionControls && captionControls->mapTo(this, QPoint()).y() == 0
        && captionControls->geometry().right() == rect().right());
#ifdef Q_OS_WIN
    const auto handle = reinterpret_cast<HWND>(winId()); RECT frame; GetWindowRect(handle, &frame);
    RECT clientArea; GetClientRect(handle, &clientArea); POINT clientOrigin{0, 0}; ClientToScreen(handle, &clientOrigin);
    checks->insert("native_titlebar_removed", clientOrigin.x == frame.left && clientOrigin.y == frame.top
        && clientArea.right == frame.right - frame.left && clientArea.bottom == frame.bottom - frame.top);
    auto hit = [handle](int x, int y) { return SendMessageW(handle, WM_NCHITTEST, 0, MAKELPARAM(x, y)); };
    checks->insert("resize_edges", hit(frame.left + 1, (frame.top + frame.bottom) / 2) == HTLEFT
        && hit(frame.right - 1, frame.bottom - 1) == HTBOTTOMRIGHT && hit((frame.left + frame.right) / 2, frame.top + 1) == HTTOP);
    auto nativePoint = [this, handle](QWidget *widget, const QPoint &local) {
        const QPoint windowPoint = widget->mapTo(this, local); POINT point{qRound(windowPoint.x() * devicePixelRatioF()), qRound(windowPoint.y() * devicePixelRatioF())};
        ClientToScreen(handle, &point); return point;
    };
    const POINT drag = nativePoint(captionBar, QPoint(captionBar->width() / 2, captionBar->height() / 2));
    const POINT button = nativePoint(maximizeButton, maximizeButton->rect().center());
    checks->insert("native_drag_region", hit(drag.x, drag.y) == HTCAPTION);
    const POINT extraDrag = nativePoint(this, QPoint(8, 14));
    checks->insert("top_drag_strip_increased_3px", hit(extraDrag.x, extraDrag.y) == HTCAPTION);
    checks->insert("buttons_excluded_from_drag", hit(button.x, button.y) == HTCLIENT);
#endif
    maximizeButton->click();
    QTimer::singleShot(180, this, [this, checks, original, done, rectJson]() {
        checks->insert("maximize_button", isMaximized());
        const QRect client(mapToGlobal(QPoint()), size());
        checks->insert("maximized_client", rectJson(client)); checks->insert("available_geometry", rectJson(screen()->availableGeometry()));
        checks->insert("maximize_within_workarea", screen()->availableGeometry().adjusted(-1, -1, 1, 1).contains(client));
        maximizeButton->click();
        QTimer::singleShot(180, this, [this, checks, original, done, rectJson]() {
            checks->insert("restored_geometry", rectJson(geometry()));
            checks->insert("restore_button", !isMaximized() && geometry() == original);
#ifdef Q_OS_WIN
            const auto handle = reinterpret_cast<HWND>(winId());
            SendMessageW(handle, WM_NCLBUTTONDBLCLK, HTCAPTION, 0); const bool expanded = isMaximized();
            SendMessageW(handle, WM_NCLBUTTONDBLCLK, HTCAPTION, 0);
            checks->insert("double_click_maximize_restore", expanded && !isMaximized());
#endif
            minimizeButton->click();
            QTimer::singleShot(180, this, [this, checks, done]() {
                checks->insert("minimize_button", isMinimized()); showNormal();
                QTimer::singleShot(180, this, [this, checks, done]() { checks->insert("visible_after_restore", isVisible() && !isMinimized()); done(*checks); });
            });
        });
    });
}
