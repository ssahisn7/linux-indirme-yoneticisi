"""AnimeciX: pick seasons, quality and folder. The app's AnimecixQueue resolves and queues the episodes,
so closing this dialog loses nothing; progress is in the Sezonlar window."""
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QFileDialog,
    QComboBox, QListWidget, QListWidgetItem, QPlainTextEdit)

from .. import animecix, turkanime


class AnimecixDialog(QDialog):
    loaded = Signal(object)    # [(season, [episodes])] or Exception
    queued = Signal()          # episodes were handed to the queue: app.py opens the Sezonlar window

    def __init__(self, queue, settings, url, title="", parent=None):
        super().__init__(parent)
        self.queue = queue
        self._identify(url, title)
        self.setWindowTitle(f"{self.SITE} sezon indir — Linux Download Manager")
        self.resize(560, 520)
        layout = QVBoxLayout(self)
        self.title = QLabel(f"{self.name}\nBölüm listesi alınıyor…")
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        self.seasons = QListWidget()
        layout.addWidget(self.seasons)
        row = QHBoxLayout()
        row.addWidget(QLabel("Kalite:"))
        self.quality = QComboBox()
        self.quality.addItem("En iyi mevcut", animecix.BEST)
        for h in (1080, 720, 480):
            self.quality.addItem(f"En fazla {h}p", h)
        row.addWidget(self.quality)
        row.addStretch()
        layout.addLayout(row)
        row = QHBoxLayout()
        self.folder = QLineEdit(settings.downloadDirectory)
        browse = QPushButton("Klasör…")
        browse.clicked.connect(self._browse)
        row.addWidget(self.folder)
        row.addWidget(browse)
        layout.addLayout(row)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(140)
        layout.addWidget(self.log)
        row = QHBoxLayout()
        row.addStretch()
        self.start = QPushButton("İndirmeye ekle")
        self.start.setEnabled(False)
        self.start.clicked.connect(self._start)
        close = QPushButton("Kapat")
        close.clicked.connect(self.close)
        row.addWidget(self.start)
        row.addWidget(close)
        layout.addLayout(row)
        self.loaded.connect(self._on_loaded)
        queue.notice.connect(self._notice)
        threading.Thread(target=self._load, daemon=True).start()

    SITE = "AnimeciX"

    def _identify(self, url, title):
        self.id = animecix.title_id(url)
        self.name = animecix.title_name(title, url)

    def _seasons(self):
        return animecix.seasons(self.id)

    def _site(self):
        return None

    def _load(self):
        try:
            self.loaded.emit(self._seasons())
        except Exception as e:   # network/JSON errors are shown in the dialog
            self.loaded.emit(e)

    def _on_loaded(self, result):
        if isinstance(result, Exception):
            self.title.setText(f"{self.name}\nBölüm listesi alınamadı: {result}")
            return
        self.title.setText(f"{self.name}\nKayıt: <klasör>/{animecix.sanitize(self.name)}/Sezon N")
        for n, eps in result:
            item = QListWidgetItem(f"Sezon {n} — {len(eps)} bölüm")
            item.setData(Qt.UserRole, (n, eps))
            item.setCheckState(Qt.Checked if len(result) == 1 else Qt.Unchecked)
            self.seasons.addItem(item)
        self.start.setEnabled(bool(result))
        if not result:
            self.log.appendPlainText("Bu dizide izlenebilir bölüm bulunamadı.")

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "İndirme klasörü", self.folder.text())
        if d:
            self.folder.setText(d)

    def _start(self):
        picked = [self.seasons.item(i).data(Qt.UserRole) for i in range(self.seasons.count())
                  if self.seasons.item(i).checkState() == Qt.Checked]
        if not picked or not self.folder.text().strip():
            self.log.appendPlainText("En az bir sezon ve bir klasör seçin.")
            return
        count = self.queue.enqueue(self.id, self.name, picked, self.quality.currentData(), self.folder.text().strip(),
                                   site=self._site())
        self.log.appendPlainText(f"{count} bölüm kuyruğa eklendi (zaten listede olanlar atlandı). "
                                 "Bu pencereyi kapatabilirsiniz; ilerleme Sezonlar penceresinde görünür.")
        self.queued.emit()

    def _notice(self, text):
        if self.name and animecix.sanitize(self.name) in text:
            self.log.appendPlainText(text)

    def closeEvent(self, e):
        self.queue.notice.disconnect(self._notice)
        super().closeEvent(e)


class TurkanimeDialog(AnimecixDialog):
    """Same dialog for a TürkAnime archive page: one season per page, links tried per episode in turkanime.py."""
    SITE = "TürkAnime arşivi"

    def _identify(self, url, title):
        self.base, self.id = turkanime.parse_page(url)
        self.name = self.id.replace("-", " ").title()   # replaced by the archive's own name once loaded

    def _seasons(self):
        self.name, found = turkanime.seasons(self.base, self.id)
        return found

    def _site(self):
        return {"site": "turkanime", "base": self.base, "slug": self.id}
