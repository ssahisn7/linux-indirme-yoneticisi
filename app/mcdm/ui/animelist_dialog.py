"""Anime listesi: the series of Anime_Listesi.md downloaded from Anizium one after another (animelist.py).
Closing the window loses nothing; the app keeps the list going."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QFileDialog,
    QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView, QMessageBox, QInputDialog, QListWidget,
    QListWidgetItem, QDialogButtonBox)

from ..animelist import SITE_IN, site_status

DEFAULT_FILE = Path.home() / "İndirilenler" / "animetakip" / "Anime_Listesi.md"


class ChooseDialog(QDialog):
    """Ticks the Anizium series that belong to one list entry."""

    def __init__(self, item, parent=None, undo=False):
        super().__init__(parent)
        where = SITE_IN.get(item.get("site"), "Anizium'da")
        self.setWindowTitle(f"{item['name']} — " + ("seçimi geri al" if undo else f"{where} seç"))
        self.resize(520, 360)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Yanlışlıkla seçilen serileri işaretleyin: kuyruktan çıkar, Seç… listesine geri döner "
                                "(inmeye başlamış olan Sezonlar penceresinden iptal edilir):" if undo else
                                "Bu anime için indirilecek serileri işaretleyin (her sezonu iner):"))
        self.list = QListWidget()
        done = {p["id"] for p in item.get("picked", [])}
        rows = item.get("picked", []) if undo else [c for c in item.get("candidates", []) + item.get("others", [])
                                                     + item.get("films", []) if c["id"] not in done]
        for c in rows:
            row = QListWidgetItem(c.get("label") or c["name"])
            row.setData(Qt.UserRole, c["id"])
            row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Unchecked)
            self.list.addItem(row)
        layout.addWidget(self.list)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def picked(self):
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


class AnimeListDialog(QDialog):
    COLUMNS = ("Anime", "TV", "OVA", "Durum", "Kaynak", "Boyut", "Not")

    def __init__(self, animelist, settings, parent=None):
        super().__init__(parent)
        self.al = animelist
        self.setWindowTitle("Anime listesi — Linux Download Manager")
        self.resize(1000, 620)
        layout = QVBoxLayout(self)
        info = QLabel("Listedeki animeler Anizium'dan sırayla iner: her animenin tüm sezonları (TV + OVA) Sezonlar "
                      "kuyruğuna eklenir, bitince sıradakine geçilir; filmler bütün dizilerden sonra iner. Tarayıcı açık ve Anizium'da giriş yapılmış olmalı. "
                      "Anizium'da bulunamayan dizi sırayla AnimeciX, TürkAnime ve Migurdex'te kendiliğinden aranır; "
                      "\"… ara\" düğmeleri tek bir sitede elle aratır.")
        info.setWordWrap(True)
        layout.addWidget(info)
        if animelist.load_error:
            layout.addWidget(QLabel(animelist.load_error))
        row = QHBoxLayout()
        self.folder = QLineEdit(animelist.data.get("folder") or settings.downloadDirectory)
        self.folder.editingFinished.connect(self._save_folder)
        browse = QPushButton("Klasör…")
        browse.clicked.connect(self._browse)
        row.addWidget(QLabel("Kayıt kökü:")); row.addWidget(self.folder, 1); row.addWidget(browse)
        layout.addLayout(row)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.doubleClicked.connect(lambda *_: self._safe(self._choose))   # its warning shows, not swallowed
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        layout.addWidget(self.status)
        # two rows: searching (Anizium, AnimeciX, TürkAnime) on top, the list itself below
        search = [("Seç…", self._choose), ("Seçimi geri al…", self._unpick), ("Arama adı…", self._rename),
                  ("Yeniden dene", lambda: self.al.reset(self._selected())), ("Sırayı oku", self._reread),
                  ("AnimeciX'te ara", lambda: self.al.search_site(self._selected(), "animecix")),
                  ("TürkAnime'de ara", lambda: self.al.search_site(self._selected(), "turkanime")),
                  ("Migurdex'te ara", lambda: self.al.search_site(self._selected(), "migurdex"))]
        manage = [("Listeyi içe aktar…", self._import), ("Atla", lambda: self.al.skip(self._selected())),
                  ("Az bölümlü önce", lambda: self.al.sort_by_episodes()), ("Yukarı", lambda: self._move(-1)),
                  ("Aşağı", lambda: self._move(1)), ("Sil", self._remove)]
        for buttons in (search, manage):
            row = QHBoxLayout()
            for text, slot in buttons:
                b = QPushButton(text)
                b.clicked.connect(lambda *_a, s=slot: self._safe(s))
                row.addWidget(b)
            row.addStretch()
            if buttons is search:
                layout.addLayout(row)
        self.run = QPushButton()
        self.run.clicked.connect(lambda: self._safe(lambda: self.al.set_running(not self.al.data.get("running"))))
        row.addWidget(self.run)
        layout.addLayout(row)
        animelist.changed.connect(self.refresh)
        self.refresh()

    def _safe(self, fn):
        try:
            self._save_folder()
            fn()
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Anime listesi", str(e))

    def _save_folder(self):
        text = self.folder.text().strip()
        if text and text != self.al.data.get("folder"):
            self.al.set_folder(text)

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Kayıt kökü", self.folder.text())
        if folder:
            self.folder.setText(folder)
            self._save_folder()

    def _import(self):
        start = str(DEFAULT_FILE if DEFAULT_FILE.exists() else Path.home())
        name, _ = QFileDialog.getOpenFileName(self, "Anime listesi (Markdown tablo)", start, "Markdown (*.md);;Tüm dosyalar (*)")
        if name:
            added = self.al.import_text(Path(name).read_text(encoding="utf-8"))
            QMessageBox.information(self, "Anime listesi", f"{added} anime eklendi." if added else "Yeni anime yok.")

    def _selected(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        return [self.table.item(r, 0).data(Qt.UserRole) for r in sorted(rows)]

    def _choose(self):
        ids = self._selected()
        it = self.al.get(ids[0]) if ids else None
        if not it or not (it.get("candidates") or it.get("others") or it.get("films")):
            raise ValueError("Seçilecek aday yok. Önce aranmalı ya da 'Arama adı…' ile başka ad deneyin.")
        d = ChooseDialog(it, self)
        if d.exec():
            self.al.choose(it["id"], d.picked())

    def _unpick(self):
        ids = self._selected()
        it = self.al.get(ids[0]) if ids else None
        if not it or not it.get("picked"):
            raise ValueError("Bu animede seçilmiş bir seri yok.")
        d = ChooseDialog(it, self, undo=True)
        if d.exec():
            self.al.unpick(it["id"], d.picked())

    def _reread(self):
        ids = self._selected()
        if not any((self.al.get(i) or {}).get("state") in ("active", "done", "films") for i in ids):
            raise ValueError("Sırayı oku, Anizium'da bulunmuş (iniyor ya da bitti) bir anime içindir; "
                             "aranmamış olanlarda Sıra listesi aramayla birlikte zaten okunur.")
        self.al.reread(ids)

    def _rename(self):
        ids = self._selected()
        it = self.al.get(ids[0]) if ids else None
        if not it:
            return
        text, ok = QInputDialog.getText(self, "Arama adı", f"{it['name']} için Anizium'da aranacak ad:",
                                        text=it.get("query") or it["name"])
        if ok:
            self.al.reset([it["id"]], text)

    def _move(self, step):
        ids = self._selected()
        if ids:
            self.al.move(ids[0], step)

    def _remove(self):
        ids = self._selected()
        if ids and QMessageBox.question(self, "Anime listesi", f"{len(ids)} anime listeden silinsin mi? "
                                        "(İnmekte olanlar silinmez; inen dosyalara dokunulmaz.)") == QMessageBox.Yes:
            self.al.remove(ids)

    @staticmethod
    def _note(it):
        parts = []
        films = [f for f in it.get("films", []) if f["id"] not in {p["id"] for p in it.get("picked", [])}]
        if films:
            parts.append(f"{len(films)} film en sonda inecek")
        if it.get("others"):
            parts.append(f"{len(it['others'])} başka seri/film de var (Seç…)")
        return " · ".join(parts)

    def refresh(self):
        keep = set(self._selected())
        items = self.al.items
        self.table.setRowCount(len(items))
        for r, it in enumerate(items):
            size = f"{it['bytes'] / 1024**3:.1f} GB" if it.get("bytes") else ""
            values = (it["name"], str(it.get("tv") or "-"), str(it.get("ova") or "-"), site_status(it),
                      ", ".join((f"{SITE_IN[p['site']][:-3]}: " if p.get("site") in SITE_IN else "") + p["name"]
                                for p in it.get("picked", [])), size,
                      it.get("error") or self._note(it))
            for c, v in enumerate(values):
                cell = QTableWidgetItem(v)
                if c == 0:
                    cell.setData(Qt.UserRole, it["id"])
                self.table.setItem(r, c, cell)
            if it["id"] in keep:
                self.table.selectRow(r)
        done = [it for it in items if it["state"] == "done"]
        total = sum(it.get("bytes", 0) for it in done) / 1024**3
        self.status.setText(f"{len(done)}/{len(items)} bitti · {total:.1f} GB indirildi · "
                            f"{sum(it['state'] == 'choose' for it in items)} seçim bekliyor")
        running = self.al.data.get("running")
        self.run.setText("Duraklat" if running else "Başlat")
        # an entry started by hand (Seç…) downloads while the list itself is paused: say which one is the case
        self.status.setText(self.status.text() + (" · Liste çalışıyor" if running else
                            " · LİSTE DURAKLATILDI: bitince sıradakine geçmez, devam için Başlat"))
