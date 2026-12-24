"""Site grabber window: lists the file links of a page, filtered by type, and adds the chosen ones."""
import threading
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .. import grabber
from ..captypes import CATEGORIES, GROUPS
from ..i18n import _, category_label
from ..store import DEFAULT_USER_AGENT, NewDownloadRequest


class GrabberDialog(QDialog):
    fetched = Signal(object)        # (final_url, title, links) or an Exception

    def __init__(self, store, parent=None, page_url="", title="", links=None, user_agent=None, cookie_header=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(_("Site Grabber"))
        self.resize(900, 560)
        self.user_agent = user_agent or DEFAULT_USER_AGENT
        self.cookie_header = cookie_header
        self.page_url = page_url
        self.links = []
        self.checked = {}           # url -> bool, kept while filters change
        lay = QVBoxLayout(self)
        about = QLabel(_("Lists the file links of a web page (archives, documents, music, video…) so you can download "
                         "the ones you pick in one go. For pages behind a login or a bot check, open the page in the "
                         "browser, right-click it and choose “Download all files on this page…”."))
        about.setWordWrap(True)
        lay.addWidget(about)

        row = QHBoxLayout()
        self.url_edit = QLineEdit(page_url)
        self.url_edit.setPlaceholderText(_("Web page address, e.g. https://example.com/files/"))
        self.url_edit.returnPressed.connect(self._fetch)
        self.fetch_btn = QPushButton(_("Scan Page"))
        self.fetch_btn.clicked.connect(self._fetch)
        row.addWidget(self.url_edit, 1)
        row.addWidget(self.fetch_btn)
        lay.addLayout(row)
        irow = QHBoxLayout()
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.browser_btn = QPushButton(_("Open in Browser"))   # shown when only the browser can read the page
        self.browser_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.url_edit.text().strip())))
        self.browser_btn.hide()
        irow.addWidget(self.info, 1)
        irow.addWidget(self.browser_btn, 0, Qt.AlignTop)
        lay.addLayout(irow)
        self.head = ""

        # Type filter: categories the app captures are on by default; pages and images are usually noise.
        captured = {cat for gid, cat, _e in GROUPS if gid in set(store.settings.captureGroupIDs)}
        frow = QHBoxLayout()
        frow.addWidget(QLabel(_("Show:")))
        self.cat_boxes = {}
        for cat in CATEGORIES:
            cb = QCheckBox(category_label(cat) if cat != "other" else _("Other links"))
            cb.setChecked(cat in captured)
            cb.toggled.connect(self._refill)
            self.cat_boxes[cat] = cb
            frow.addWidget(cb)
        frow.addStretch()
        lay.addLayout(frow)
        frow2 = QHBoxLayout()
        self.text_filter = QLineEdit()
        self.text_filter.setPlaceholderText(_("Filter by name or address (e.g. .zip, 1080p)"))
        self.text_filter.setClearButtonEnabled(True)
        self.text_filter.textChanged.connect(self._refill)
        all_btn = QPushButton(_("Select All"))
        all_btn.clicked.connect(lambda: self._check_all(True))
        none_btn = QPushButton(_("Select None"))
        none_btn.clicked.connect(lambda: self._check_all(False))
        frow2.addWidget(self.text_filter, 1)
        frow2.addWidget(all_btn)
        frow2.addWidget(none_btn)
        lay.addLayout(frow2)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_("File name"), _("Type"), _("Category"), _("Address")])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Interactive)
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 300)
        self.table.setColumnWidth(1, 60)
        self.table.setColumnWidth(2, 100)
        self.table.itemChanged.connect(self._item_changed)
        lay.addWidget(self.table, 1)

        brow = QHBoxLayout()
        self.later = QCheckBox(_("Don't start now (start with Resume or the scheduler)"))
        brow.addWidget(self.later)
        brow.addStretch()
        self.ok_btn = QPushButton()
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self.accept)
        cancel = QPushButton(_("Cancel"))
        cancel.clicked.connect(self.reject)
        brow.addWidget(self.ok_btn)
        brow.addWidget(cancel)
        lay.addLayout(brow)

        self.fetched.connect(self._on_fetched)
        if links is not None:
            self._set_links(page_url, title, grabber.normalize(links))
        else:
            self._update_button()
            if page_url:
                self._fetch()

    # ---------- loading ----------

    def _fetch(self):
        url = self.url_edit.text().strip()
        if not url:
            return
        if "://" not in url:
            url = "https://" + url
            self.url_edit.setText(url)
        self.fetch_btn.setEnabled(False)
        self.browser_btn.hide()
        self.info.setText(_("Scanning page…"))
        ua = self.user_agent

        def work():
            try:
                self.fetched.emit(grabber.fetch_page(url, ua))
            except Exception as e:
                self.fetched.emit(e)
        threading.Thread(target=work, daemon=True).start()

    def _on_fetched(self, result):
        self.fetch_btn.setEnabled(True)
        if isinstance(result, grabber.Blocked):
            self.info.setText(_("The site did not let the app read this page ({0}{1}). Open it in the browser, "
                                "right-click the page and choose “Download all files on this page…”: the extension "
                                "scans it as you see it.").format(result.status, ", Cloudflare" if result.challenge else ""))
            self.browser_btn.show()
            return
        if isinstance(result, Exception):
            self.info.setText(_("The page could not be read: {0}").format(result))
            return
        final_url, title, links = result
        self.cookie_header = None        # cookies sent by the extension belong to the page it scanned
        self._set_links(final_url, title, links)

    def _set_links(self, page_url, title, links):
        self.page_url = page_url
        if page_url and not self.url_edit.text().strip():
            self.url_edit.setText(page_url)
        self.links = []
        for l in links:
            name, ext, cat = grabber.link_info(l["url"])
            self.links.append({"url": l["url"], "name": name, "ext": ext, "cat": cat, "text": l.get("text", "")})
        self.checked = {l["url"]: True for l in self.links}
        self.head = title or page_url
        self._refill()

    # ---------- table ----------

    def _visible(self):
        cats = {c for c, cb in self.cat_boxes.items() if cb.isChecked()}
        q = self.text_filter.text().strip().lower()
        return [l for l in self.links if l["cat"] in cats
                and (not q or q in l["url"].lower() or q in l["name"].lower() or q in l["text"].lower())]

    def _refill(self):
        rows = self._visible()
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, l in enumerate(rows):
            name = QTableWidgetItem(l["name"])
            name.setFlags(name.flags() | Qt.ItemIsUserCheckable)
            name.setCheckState(Qt.Checked if self.checked.get(l["url"]) else Qt.Unchecked)
            name.setData(Qt.UserRole, l["url"])
            name.setToolTip(l["text"] or l["url"])
            self.table.setItem(r, 0, name)
            self.table.setItem(r, 1, QTableWidgetItem(l["ext"]))
            self.table.setItem(r, 2, QTableWidgetItem(category_label(l["cat"]) if l["cat"] != "other" else _("Other")))
            self.table.setItem(r, 3, QTableWidgetItem(l["url"]))
        self.table.blockSignals(False)
        self._update_button()
        if self.head:   # set once a page was scanned
            text = _("{0} links found on {1}").format(len(self.links), self.head)
            hidden = len(self.links) - len(rows)
            if hidden:
                text += " — " + _("{0} hidden by the filters above").format(hidden)
            self.info.setText(text)

    def _item_changed(self, item):
        if item.column() == 0:
            self.checked[item.data(Qt.UserRole)] = item.checkState() == Qt.Checked
            self._update_button()

    def _check_all(self, on):
        for l in self._visible():
            self.checked[l["url"]] = on
        self._refill()

    def selected_urls(self):
        return [l["url"] for l in self._visible() if self.checked.get(l["url"])]

    def _update_button(self):
        n = len(self.selected_urls())
        self.ok_btn.setText(_("Download {0} files").format(n))
        self.ok_btn.setEnabled(n > 0)

    def accept(self):
        urls = self.selected_urls()
        if not urls:
            return
        if len(urls) > 50 and QMessageBox.question(
                self, _("Site Grabber"), _("Add {0} downloads?").format(len(urls))) != QMessageBox.Yes:
            return
        page_host = (urlsplit(self.page_url).hostname or "").lower()
        start = False if self.later.isChecked() else None
        for u in urls:
            same_site = (urlsplit(u).hostname or "").lower() == page_host
            # The page's cookies only go to the page's own host, never to other sites it links to.
            self.store.add(NewDownloadRequest(url=u, referer=self.page_url or None, userAgent=self.user_agent,
                                              cookieHeader=self.cookie_header if same_site else None),
                           start=start, announce=False)
        super().accept()
