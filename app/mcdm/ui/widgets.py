"""Shared widgets and formatters."""
import ctypes
import time

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QStyledItemDelegate, QStyleOptionProgressBar, QStyle, QApplication, QWidget

from ..i18n import _
from ..store import fmt_size
from ..system import is_windows

ACCENT = QColor("#2f6feb")
DONE = QColor("#2ebd59")
FAIL = QColor("#d64545")
PAUSE = QColor("#d29922")


def bring_to_front(w):
    """Shows w above the browser that sent the request. Windows refuses activateWindow() to a background
    app, but a window made topmost for a moment (and back) still ends up in front."""
    w.show()
    w.raise_()
    w.activateWindow()
    if not is_windows():   # Linux: the window manager decides; raise_/activateWindow are all we can ask for
        return
    try:
        u, hwnd, flags = ctypes.windll.user32, int(w.winId()), 0x0001 | 0x0002 | 0x0040   # NOSIZE|NOMOVE|SHOWWINDOW
        u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)    # HWND_TOPMOST
        u.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)    # HWND_NOTOPMOST
        u.SetForegroundWindow(hwnd)
    except Exception:
        pass


def fmt_speed(bps):
    return f"{fmt_size(int(bps))}/s" if bps and bps > 0 else ""


def fmt_eta(seconds):
    if seconds is None:
        return ""
    s = int(seconds)
    if s >= 86400:
        return f"{s // 86400}d {s % 86400 // 3600}h"
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def fmt_date(ts):
    if not ts:
        return ""
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


def state_label(state, disk_wait=False):
    if state == "queued" and disk_wait:
        return _("Waiting for disk space")
    return {
        "queued": _("Queued"), "probing": _("Connecting"), "downloading": _("Downloading"),
        "paused": _("Paused"), "completed": _("Completed"), "failed": _("Error"), "cancelled": _("Cancelled"),
    }.get(state, state)


def state_color(state):
    return {"completed": DONE, "failed": FAIL, "paused": PAUSE, "cancelled": QColor("#888888")}.get(state, ACCENT)


class ProgressDelegate(QStyledItemDelegate):
    """Draws a progress bar with the state text for the status column. Model gives (progress, text, state)."""

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole)
        if not data:
            return super().paint(painter, option, index)
        progress, text, state = data
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
        r = option.rect.adjusted(4, 5, -4, -5)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        base = option.palette.color(QPalette.Base).darker(112)
        painter.setBrush(base)
        painter.drawRoundedRect(QRectF(r), 4, 4)
        if progress > 0:
            fill = QRectF(r.x(), r.y(), r.width() * min(1.0, progress), r.height())
            painter.setBrush(state_color(state))
            painter.drawRoundedRect(fill, 4, 4)
        painter.setPen(option.palette.color(QPalette.Text) if progress < 0.5 else QColor("white"))
        painter.drawText(r, Qt.AlignCenter, painter.fontMetrics().elidedText(text, Qt.ElideRight, r.width()))
        painter.restore()


class SegmentBar(QWidget):
    """IDM-style bar: one lane per byte range, filled as each connection receives data."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.total = 0
        self.segments = []
        self.progress = 0.0
        self.color = ACCENT
        self.setMinimumHeight(22)

    def set_state(self, total, segments, progress, color):
        self.total, self.segments, self.progress, self.color = total, segments, progress, color
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        r = self.rect().adjusted(0, 0, -1, -1)
        p.fillRect(r, self.palette().color(QPalette.Base).darker(110))
        p.setPen(self.palette().color(QPalette.Mid))
        p.drawRect(r)
        w = r.width() - 1
        if self.total > 0 and self.segments:
            for s in self.segments:
                x = r.x() + 1 + w * s.start / self.total
                fw = w * min(s.received, s.length) / self.total
                p.fillRect(QRectF(x, r.y() + 1, fw, r.height() - 1), self.color)
                p.setPen(self.palette().color(QPalette.Mid))
                p.drawLine(int(x), r.y(), int(x), r.bottom())
        elif self.progress > 0:
            p.fillRect(QRectF(r.x() + 1, r.y() + 1, w * self.progress, r.height() - 1), self.color)
