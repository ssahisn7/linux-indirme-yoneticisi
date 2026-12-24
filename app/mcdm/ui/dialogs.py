"""Add-download dialog and the per-file download window (IDM style)."""
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QButtonGroup,
)

from ..i18n import _
from ..logview import friendly_log
from ..store import fmt_size
from .widgets import SegmentBar, fmt_eta, fmt_speed, state_color, state_label


class AddDownloadDialog(QDialog):
    def __init__(self, store, text="", kind="file", parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(_("Add Download"))
        self.resize(560, 300)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(_("Links (one per line):")))
        self.urls = QPlainTextEdit(text)
        self.urls.setPlaceholderText("https://…")
        lay.addWidget(self.urls)
        row = QHBoxLayout()
        self.rb_file = QRadioButton(_("File"))
        self.rb_video = QRadioButton(_("Video on page (yt-dlp)"))
        g = QButtonGroup(self)
        g.addButton(self.rb_file)
        g.addButton(self.rb_video)
        (self.rb_video if kind == "video" else self.rb_file).setChecked(True)
        row.addWidget(self.rb_file)
        row.addWidget(self.rb_video)
        row.addStretch()
        row.addWidget(QLabel(_("Connections:")))
        self.segments = QSpinBox(minimum=1, maximum=16, value=int(store.settings.segmentCount))
        row.addWidget(self.segments)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(_("Download"))
        bb.button(QDialogButtonBox.Cancel).setText(_("Cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        if not text:
            clip = QGuiApplication.clipboard().text().strip()
            if clip.lower().startswith(("http://", "https://")) and " " not in clip:
                self.urls.setPlainText(clip)

    def accept(self):
        kind = "video" if self.rb_video.isChecked() else "file"
        seg = self.segments.value()
        self.store.add_urls(self.urls.toPlainText(), kind=kind,
                            segments=seg if seg != int(self.store.settings.segmentCount) else None)
        super().accept()


class DownloadWindow(QWidget):
    """Per-file window: progress, segment bar, connections table, yt-dlp log."""

    def __init__(self, store, item_id, manager):
        super().__init__(None, Qt.Window)
        self.store, self.id, self.manager = store, item_id, manager
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(620, 470)
        lay = QVBoxLayout(self)

        form = QFormLayout()
        # Read-only line edit: a long URL scrolls instead of stretching the window.
        self.l_url = QLineEdit(readOnly=True, frame=False)
        self.l_status = QLabel()
        self.l_size = QLabel()
        self.l_done = QLabel()
        self.l_speed = QLabel()
        self.l_eta = QLabel()
        self.l_resume = QLabel()
        form.addRow(_("Address:"), self.l_url)
        form.addRow(_("Status:"), self.l_status)
        form.addRow(_("File size:"), self.l_size)
        form.addRow(_("Downloaded:"), self.l_done)
        form.addRow(_("Speed:"), self.l_speed)
        form.addRow(_("Time left:"), self.l_eta)
        form.addRow(_("Resume capability:"), self.l_resume)
        lay.addLayout(form)

        self.bar = SegmentBar()
        lay.addWidget(self.bar)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([_("Connection"), _("Range"), _("Downloaded")])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table, 1)

        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(400)
        lay.addWidget(self.log, 1)
        self.raw_log = QCheckBox(_("Show technical details"))
        self.raw_log.toggled.connect(lambda: self.refresh())
        lay.addWidget(self.raw_log)

        row = QHBoxLayout()
        self.auto_close = QCheckBox(_("Close this window when the download completes"))
        self.auto_close.setChecked(bool(store.settings.autoCloseDetail))
        self.auto_close.toggled.connect(lambda v: setattr(store.settings, "autoCloseDetail", v))
        row.addWidget(self.auto_close)
        row.addStretch()
        self.b_pause = QPushButton()
        self.b_pause.clicked.connect(self._toggle)
        self.b_cancel = QPushButton(_("Cancel"))
        self.b_cancel.clicked.connect(lambda: store.cancel(self.id))
        self.b_open = QPushButton(_("Open"))
        self.b_open.clicked.connect(self._open)
        self.b_folder = QPushButton(_("Show in Folder"))
        self.b_folder.clicked.connect(self._reveal)
        for b in (self.b_pause, self.b_cancel, self.b_open, self.b_folder):
            row.addWidget(b)
        lay.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _item(self):
        return self.store.get(self.id)

    def _toggle(self):
        it = self._item()
        if not it:
            return
        if it.is_active or it.state == "queued":
            self.store.pause(self.id)
        else:
            self.store.resume(self.id)
        self.refresh()

    def _open(self):
        it = self._item()
        if it:
            self.store.open(it)

    def _reveal(self):
        it = self._item()
        if it:
            self.store.reveal(it)

    def refresh(self):
        it = self._item()
        if not it:
            self.close()
            return
        segs = it.segments
        pct = f"{it.progress * 100:.1f}%" if it.totalBytes > 0 else ""
        self.setWindowTitle(f"{pct} {it.fileName}".strip())
        if self.l_url.text() != it.url:
            self.l_url.setText(it.url)
            self.l_url.setCursorPosition(0)
        status = state_label(it.state, self.store.disk.paused)
        if it.state == "queued" and self.store.disk.paused:
            status += " — " + self.store.disk.notice
        if it.stage and it.is_active:
            status += " — " + it.stage
        if it.errorMessage and it.state == "failed":
            status += " — " + it.errorMessage
        self.l_status.setText(status)
        self.l_size.setText(fmt_size(it.totalBytes) if it.totalBytes > 0 else _("Unknown"))
        self.l_done.setText(f"{fmt_size(it.receivedBytes)} {('(' + pct + ')') if pct else ''}")
        self.l_speed.setText(fmt_speed(it.speed) or "—")
        self.l_eta.setText(fmt_eta(it.eta) or "—")
        if it.kind == "video":
            self.l_resume.setText(_("{0} connections").format(len(segs)) if segs else "yt-dlp")
        else:
            self.l_resume.setText(_("Yes") if it.supportsRanges else (_("No") if it.totalBytes != -1 or it.state != "probing" else "…"))
        self.bar.set_state(it.totalBytes, it.segments, it.progress, state_color(it.state))

        self.table.setVisible(bool(segs) or it.kind != "video")
        self.log.setVisible(it.kind == "video")
        self.raw_log.setVisible(it.kind == "video")
        text = it.log if self.raw_log.isChecked() else friendly_log(it.log)
        if it.kind == "video" and self.log.toPlainText() != text:
            self.log.setPlainText(text)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        if self.table.isVisible():
            added_connection = len(segs) > self.table.rowCount()
            self.table.setRowCount(len(segs))
            for r, s in enumerate(segs):
                vals = [str(r + 1), f"{fmt_size(s.start)} – {fmt_size(s.end + 1)}",
                        f"{fmt_size(s.received)} ({100 * min(1, s.received / max(1, s.length)):.0f}%)"]
                for c, v in enumerate(vals):
                    cell = self.table.item(r, c)
                    if cell is None:
                        self.table.setItem(r, c, QTableWidgetItem(v))
                    elif cell.text() != v:
                        cell.setText(v)
            if added_connection:
                self.table.scrollToBottom()

        active = it.is_active or it.state == "queued"
        self.b_pause.setText(_("Pause") if active else _("Resume"))
        self.b_pause.setEnabled(it.state != "completed")
        self.b_cancel.setEnabled(it.state not in ("completed", "cancelled"))
        self.b_open.setEnabled(it.state == "completed" and bool(it.finalPath))

    def closeEvent(self, e):
        self.manager.windows.pop(self.id, None)
        super().closeEvent(e)


class DownloadWindowManager:
    def __init__(self, store):
        self.store = store
        self.windows = {}

    def show(self, item_id):
        w = self.windows.get(item_id)
        if w is None:
            w = DownloadWindow(self.store, item_id, self)
            self.windows[item_id] = w
        w.show()
        w.raise_()
        w.activateWindow()

    def did_complete(self, item_id):
        w = self.windows.get(item_id)
        if w and w.auto_close.isChecked():
            QTimer.singleShot(1200, w.close)
