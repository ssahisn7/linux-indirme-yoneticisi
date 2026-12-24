"""Main window: categories sidebar, searchable downloads table, toolbar, status bar."""
import os
import re

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QSplitter, QStyle, QTableView, QToolBar, QVBoxLayout, QWidget,
)

from ..captypes import CATEGORIES
from ..i18n import _, category_label
from ..store import fmt_size
from ..scheduler import AFTER_DONE_LABELS
from ..system import is_windows
from .dialogs import AddDownloadDialog
from .widgets import ProgressDelegate, bring_to_front, fmt_date, fmt_eta, fmt_speed, state_label

CAT_EMOJI = {"image": "🖼", "music": "🎵", "video": "🎬", "apps": "📦", "document": "📄", "compressed": "🗜", "other": "📁"}

COLS = ["name", "size", "status", "speed", "eta", "added"]


class DownloadsModel(QAbstractTableModel):
    def __init__(self, store, visible=lambda: True):
        super().__init__()
        self.store = store
        self.visible = visible       # False while the window sits in the tray: nothing is painted then
        self.ids, self.by_id, self.shown = [], {}, {}
        store.changed.connect(self.sync)
        self.sync()

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return [_("File name"), _("Size"), _("Status"), _("Speed"), _("Time left"), _("Added")][section]
        return None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.ids)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def item(self, row):
        # Dict lookup: a season adds hundreds of rows, and every painted cell or filter check asks for its item.
        return self.by_id.get(self.ids[row]) if 0 <= row < len(self.ids) else None

    def sync(self):
        """Runs every 500 ms: repaints only the rows whose shown values changed, and nothing while hidden."""
        items = self.store.items
        ids = [i.id for i in items]
        if ids != self.ids:
            self.beginResetModel()
            self.ids, self.by_id, self.shown = ids, {i.id: i for i in items}, {}
            self.endResetModel()
            return
        if not self.visible():
            return   # the first tick after the window shows again repaints whatever changed meanwhile
        for row, it in enumerate(items):
            look = (it.state, self.store.disk.paused, it.receivedBytes, it.totalBytes, it.speed, it.fileName, it.stage, it.errorMessage, it.url)
            if self.shown.get(it.id) != look:
                self.shown[it.id] = look
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLS) - 1))

    def data(self, index, role=Qt.DisplayRole):
        it = self.item(index.row())
        if it is None:
            return None
        col = COLS[index.column()]
        if role == Qt.DisplayRole:
            if col == "name":
                return f"{CAT_EMOJI.get(it.category, '')}  {it.fileName}"
            if col == "size":
                return fmt_size(it.totalBytes) if it.totalBytes > 0 else ""
            if col == "status":
                return ""
            if col == "speed":
                return fmt_speed(it.speed) if it.state == "downloading" else ""
            if col == "eta":
                return fmt_eta(it.eta) if it.state == "downloading" else ""
            if col == "added":
                return fmt_date(it.createdAt)
        if role == Qt.UserRole:
            if col == "status":
                if it.kind == "file" and it.is_active and it.stage:   # the server makes it wait, or a retry
                    text = it.stage
                elif it.state == "downloading" and it.totalBytes > 0:
                    text = f"{it.progress * 100:.1f}%"
                elif it.state == "downloading" and it.kind == "video" and it.stage:
                    text = it.stage
                elif it.state == "downloading" and it.receivedBytes > 0:
                    text = fmt_size(it.receivedBytes)
                else:
                    text = state_label(it.state, self.store.disk.paused)
                prog = 1.0 if it.state == "completed" else it.progress
                return (prog, text, it.state)
            return None
        if role == Qt.ToolTipRole:
            if it.errorMessage and it.state == "failed":
                return it.errorMessage
            if it.kind == "file" and it.is_active and it.stage:
                return it.stage
            return it.url
        if role == Qt.UserRole + 1:      # sort keys
            return {"name": it.fileName.lower(), "size": it.totalBytes, "status": it.progress,
                    "speed": it.speed, "eta": it.eta or 0, "added": it.createdAt}[col]
        if role == Qt.UserRole + 2:      # filter
            return it
        return None


class FilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.section = "all"
        self.text = ""
        self.setSortRole(Qt.UserRole + 1)
        self.setDynamicSortFilter(False)

    def set_filter(self, section=None, text=None):
        if section is not None:
            self.section = section
        if text is not None:
            self.text = text.lower().strip()
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        it = self.sourceModel().item(row)
        if it is None:
            return False
        s = self.section
        if s == "active" and not (it.is_active or it.state in ("queued", "paused", "failed")):
            return False
        if s == "completed" and it.state != "completed":
            return False
        if s.startswith("cat:") and it.category != s[4:]:
            return False
        if self.text and self.text not in it.fileName.lower() and self.text not in it.url.lower():
            return False
        return True


class MainWindow(QMainWindow):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.store = ctx.store
        self.setWindowTitle("Linux Download Manager")
        self.setWindowIcon(ctx.icon)
        self.resize(1000, 600)

        self.model = DownloadsModel(self.store, visible=self.isVisible)
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)
        self.store.changed.connect(self._after_change)

        # Sidebar
        self.sidebar = QListWidget()
        self.sidebar.setMaximumWidth(210)
        self._sections = [("all", "⬇  " + _("All Downloads")), ("active", "⏳  " + _("Unfinished")),
                          ("completed", "✅  " + _("Completed"))]
        self._sections += [(f"cat:{c}", f"{CAT_EMOJI[c]}  {category_label(c)}") for c in CATEGORIES]
        for key, label in self._sections:
            li = QListWidgetItem(label)
            li.setData(Qt.UserRole, key)
            self.sidebar.addItem(li)
        self.sidebar.setCurrentRow(0)
        self.sidebar.currentItemChanged.connect(lambda cur, _p: cur and self.proxy.set_filter(section=cur.data(Qt.UserRole)))

        # Table
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(5, Qt.DescendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegateForColumn(2, ProgressDelegate(self.table))
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, wdt in ((1, 90), (2, 170), (3, 90), (4, 80), (5, 120)):
            h.setSectionResizeMode(c, QHeaderView.Interactive)
            self.table.setColumnWidth(c, wdt)
        self.table.doubleClicked.connect(self._double_click)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())

        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda t: self.proxy.set_filter(text=t))

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.search)
        rl.addWidget(self.table)
        split = QSplitter()
        split.addWidget(self.sidebar)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([190, 810])
        self.setCentralWidget(split)

        self._build_toolbar()
        self.status_label = QLabel()
        self.bridge_label = QLabel()
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().addPermanentWidget(self.bridge_label)
        ctx.server.status_changed.connect(self._update_status)
        ctx.store.disk_changed.connect(self._update_status)
        self._update_status()
        self._update_actions()

    # ---------- toolbar ----------

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not hasattr(self, "_toolbars"):   # resize before _build_toolbar ran
            return
        tb, tb2 = self._toolbars
        wrap = tb.sizeHint().width() + tb2.sizeHint().width() > self.width()
        if wrap != self.toolBarBreak(tb2):
            (self.insertToolBarBreak if wrap else self.removeToolBarBreak)(tb2)

    def _act(self, icon, text, slot, shortcut=None):
        a = QAction(self.style().standardIcon(icon) if isinstance(icon, QStyle.StandardPixmap) else icon, text, self)
        a.triggered.connect(slot)
        if shortcut:
            a.setShortcut(shortcut)
        return a

    def _build_toolbar(self):
        tb = QToolBar(_("Toolbar"))
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        SP = QStyle.StandardPixmap
        self.a_add = self._act(SP.SP_FileDialogNewFolder, _("Add URL"), lambda: self.add_dialog(), QKeySequence.New)
        self.a_video = self._act(SP.SP_MediaVolume, _("Add Video"), lambda: self.add_dialog(kind="video"))
        self.a_grab = self._act(SP.SP_DirLinkIcon, _("Site Grabber"), lambda: self.ctx.show_grabber())
        self.a_seasons = self._act(SP.SP_DirLinkIcon, "Sezonlar / Softsub", lambda: self.ctx.show_seasons())
        self.a_animelist = self._act(SP.SP_FileDialogListView, "Anime listesi", lambda: self.ctx.show_animelist())
        self.a_resume = self._act(SP.SP_MediaPlay, _("Resume"), lambda: self._each(self.store.resume))
        self.a_pause = self._act(SP.SP_MediaPause, _("Pause"), lambda: self._each(self.store.pause))
        self.a_cancel = self._act(SP.SP_DialogCancelButton, _("Cancel"), lambda: self._each(self.store.cancel))
        self.a_delete = self._act(SP.SP_TrashIcon, _("Remove"), lambda: self._remove_selected(None), QKeySequence.Delete)
        self.a_resume_all = self._act(SP.SP_MediaSeekForward, _("Resume All"), self.store.resume_all)
        self.a_pause_all = self._act(SP.SP_MediaStop, _("Pause All"), self.store.pause_all)
        self.a_clear = self._act(SP.SP_DialogResetButton, _("Clear Finished"), self.store.clear_finished)
        self.a_schedule = self._act(SP.SP_BrowserReload, _("Scheduler"), lambda: self.ctx.show_settings(tab=1))
        self.a_settings = self._act(SP.SP_FileDialogDetailedView, _("Settings"), lambda: self.ctx.show_settings())
        # in-app update (ui/update_dialog.py): only there while a newer release is out
        self.a_update = self._act(SP.SP_ArrowUp, "Güncelleme var", lambda: self.ctx.updates.show_dialog())
        self.a_update.setVisible(False)
        self._show_anime(self.ctx.settings.animeFeatures)   # Ayarlar ▸ Genel ▸ Anime özellikleri
        self.ctx.settings.on_change(lambda k, v: k == "animeFeatures" and self._show_anime(v))
        for a in (self.a_add, self.a_video, self.a_grab, self.a_seasons, self.a_animelist, None, self.a_resume, self.a_pause, self.a_cancel,
                  self.a_delete, None, self.a_resume_all, self.a_pause_all):
            tb.addSeparator() if a is None else tb.addAction(a)
        self.addToolBar(tb)
        # Second bar instead of QToolBar's » overflow menu: it drops to a new row when both do not fit (resizeEvent).
        tb2 = QToolBar(_("Toolbar"))
        tb2.setMovable(False)
        tb2.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        for a in (self.a_clear, None, self.a_schedule, self.a_settings, self.a_update):
            tb2.addSeparator() if a is None else tb2.addAction(a)
        self.addToolBar(tb2)
        self._toolbars = (tb, tb2)
        paste = QAction(self)
        paste.setShortcut(QKeySequence.Paste)
        paste.setShortcutContext(Qt.WindowShortcut)
        paste.triggered.connect(self._paste)
        self.addAction(paste)

    def show_update(self, release):
        self.a_update.setVisible(bool(release))
        if release:
            self.a_update.setText(f"Güncelleme var ({release.version})")
            self.a_update.setToolTip(f"Yeni sürüm {release.version}: kurmak için tıklayın")
            btn = self._toolbars[1].widgetForAction(self.a_update)
            if btn:
                btn.setStyleSheet("color: #2e7d32; font-weight: 600;")

    def add_dialog(self, text="", kind="file"):
        self.show_window()
        AddDownloadDialog(self.store, text, kind, self).exec()

    def _paste(self):
        if self.search.hasFocus():
            self.search.paste()
            return
        text = QGuiApplication.clipboard().text()
        urls = [l.strip() for l in text.splitlines() if re.match(r"^https?://\S+$", l.strip(), re.I)]
        if urls:
            self.add_dialog("\n".join(urls))

    # ---------- selection ----------

    def selected_items(self):
        rows = {self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()}
        return [it for it in (self.model.item(r) for r in sorted(rows)) if it]

    def _each(self, fn):
        for it in self.selected_items():
            fn(it.id)

    def _remove_selected(self, delete_files=False):
        """delete_files: None = ask (toolbar / Delete key), with a remembered "also delete the files" box."""
        items = self.selected_items()
        if not items:
            return
        with_files = [i for i in items if i.finalPath and os.path.exists(i.finalPath)]
        if delete_files is None:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle(_("Remove"))
            box.setText(_("Remove {0} download(s) from the list?").format(len(items)))
            cb = None
            if with_files:
                cb = QCheckBox(_("Also move the downloaded files to the Recycle Bin ({0})" if is_windows()
                                 else "Also move the downloaded files to the Trash ({0})").format(len(with_files)))
                cb.setChecked(bool(self.ctx.settings.deleteFilesOnRemove))
                box.setCheckBox(cb)
            yes = box.addButton(_("Remove"), QMessageBox.AcceptRole)
            box.addButton(_("Cancel"), QMessageBox.RejectRole)
            box.setDefaultButton(yes)
            box.exec()
            if box.clickedButton() is not yes:
                return
            delete_files = bool(cb and cb.isChecked())
            if cb:
                self.ctx.settings.deleteFilesOnRemove = delete_files
        elif delete_files:
            q = _("Remove {0} download(s) and move the files to the Recycle Bin?" if is_windows()
                  else "Remove {0} download(s) and move the files to the Trash?").format(len(items))
            if QMessageBox.question(self, _("Remove"), q) != QMessageBox.Yes:
                return
        errors = [e for e in (self.store.remove(it.id, delete_file=delete_files) for it in items) if e]
        if errors:
            QMessageBox.warning(self, _("Remove"), _("These files could not be deleted and stay in the list:") +
                                "\n\n" + "\n".join(errors[:10]))

    def _update_actions(self):
        items = self.selected_items()
        self.a_resume.setEnabled(any(i.state in ("paused", "failed", "cancelled") for i in items))
        self.a_pause.setEnabled(any(i.is_active or i.state == "queued" for i in items))
        self.a_cancel.setEnabled(any(i.state not in ("completed", "cancelled") for i in items))
        self.a_delete.setEnabled(bool(items))

    def _after_change(self):
        if not self.isVisible():
            return   # in the tray: the signature below is still old, so showing the window re-filters at once
        # Re-filter / re-sort only when something the filter or name sort depends on changed.
        sig = tuple((i.id, i.state, i.fileName) for i in self.store.items)
        if sig != getattr(self, "_sig", None):
            self._sig = sig
            self.proxy.invalidate()
        self._update_actions()
        self._update_status()

    def _update_status(self):
        st = self.store
        n = st.active_count
        txt = _("{0} active").format(n) if n else _("No active downloads")
        if st.total_speed > 0:
            txt += " · " + fmt_speed(st.total_speed)
        txt += " · " + _("{0} items").format(len(st.items))
        if int(self.ctx.settings.speedLimitKB or 0) > 0:
            txt += " · " + _("Limit: {0}").format(fmt_speed(int(self.ctx.settings.speedLimitKB) * 1024))
        if self.ctx.settings.afterDone != "none":
            txt += " · " + _("When done: {0}").format(_(dict(AFTER_DONE_LABELS)[self.ctx.settings.afterDone]))
        if st.disk.paused:
            txt = st.disk.notice + "  ·  " + txt
        self.status_label.setText(txt)
        self.status_label.setStyleSheet("color: #ff6b6b; font-weight: 600;" if st.disk.paused else "")
        srv = self.ctx.server
        self.bridge_label.setText(("🟢 " if srv.running else "🔴 ") + srv.status_text)

    def _double_click(self, index):
        it = self.model.item(self.proxy.mapToSource(index).row())
        if not it:
            return
        if it.state == "completed":
            self.store.open(it)
        else:
            self.ctx.windows.show(it.id)

    def _show_anime(self, on):
        self.a_seasons.setVisible(bool(on))
        self.a_animelist.setVisible(bool(on))

    def _context_menu(self, pos):
        items = self.selected_items()
        if not items:
            return
        it = items[0]
        m = QMenu(self)
        if it.state == "completed":
            m.addAction(_("Open"), lambda: self.store.open(it))
        m.addAction(_("Show in Folder"), lambda: self.store.reveal(it))
        if self.store.handoff_pending(it):
            m.addAction(_("Move to handoff folder"), lambda: self.store.hand_off_item(it))
        m.addAction(_("Details…"), lambda: self.ctx.windows.show(it.id))
        m.addSeparator()
        m.addAction(self.a_resume)
        m.addAction(self.a_pause)
        m.addAction(self.a_cancel)
        m.addSeparator()
        m.addAction(_("Copy Address"), lambda: QGuiApplication.clipboard().setText("\n".join(i.url for i in items)))
        m.addSeparator()
        m.addAction(_("Remove from List"), lambda: self._remove_selected(False))
        m.addAction(_("Remove and Delete File"), lambda: self._remove_selected(True))
        m.exec(self.table.viewport().mapToGlobal(pos))

    # ---------- window ----------

    def show_window(self):
        self.showNormal()
        bring_to_front(QApplication.activeModalWidget() or self)

    def closeEvent(self, e):
        # Closing the window keeps the app running in the notification area.
        if self.ctx.quitting:
            e.accept()
            return
        e.ignore()
        self.hide()
        self.ctx.tray_hint_once()
