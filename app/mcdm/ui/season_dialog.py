"""User-reviewed season creation and durable episode progress."""
from pathlib import Path
import shutil
from ..seasons import LONG_SEASON, SPACE_RESERVE, active_episode, bounded, episode_numbers, episode_url, estimated_space, media_size, start_error
from .widgets import fmt_speed
from .. import animecix
from ..store import fmt_size, item_bytes
from PySide6.QtCore import Qt, QTimer, QUrl, QItemSelectionModel, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QFileDialog, QComboBox, QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem,
    QMessageBox, QHeaderView, QCheckBox, QSpinBox, QMenu)


LABELS = {"awaiting_browser": "Tarayıcı / medya bekleniyor", "waiting": "Bekliyor",
          "downloading": "İndiriliyor", "muxing": "Softsub hazırlanıyor", "completed": "Tamamlandı",
          "paused": "Duraklatıldı", "failed": "Hata", "queued": "Sırada", "downloaded": "İndirildi", "softsub_queued": "Softsub bekliyor",
          "skipped": "Atlandı (en sonda tekrar denenecek)"}
CIX_ID = "animecix"   # row id prefix of AnimeciX seasons in this table
CIX_LABELS = {"paused": "Duraklatıldı","waiting": "Bekliyor", "resolving": "Video adresi aranıyor", "skipped": "Atlandı (sezonu yeniden ekleyince denenir)",
              "probing": "Başlatılıyor", "cancelled": "İptal edildi"}   # AnimeciX rows: queue + plain download states
ROLE_LABELS = {"video": "video", "subtitle": "altyazı"}   # episode role -> text shown in the Ayrıntı column


def size_details(episode, season, finished):
    """Sezonlar list, finished episode: its size and the season's, read from the records (files may be on Drive)."""
    parts = [fmt_size(episode)] if episode else []
    if season:
        parts.append(("Sezon toplamı: " if finished in (True, None) else "Sezonda şimdiye kadar: ") + fmt_size(season))
    return " · ".join(parts)


class SeasonDialog(QDialog):
    sites_requested = Signal()   # "Anime siteleri detayları": app.py opens Settings on the Anime Sites tab
    def __init__(self, queue, settings, descriptor=None, parent=None):
        super().__init__(parent)
        self.queue = queue
        self.descriptor = descriptor
        self.setWindowTitle("Sezonlar / Softsub — Linux Download Manager")
        self.resize(980, 620)
        layout = QVBoxLayout(self)
        # site details live in Settings ▸ Anime Siteleri (user, 2026-11-04); this label only shows load errors
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.hide()
        layout.addWidget(self.notice)
        if descriptor:
            self.title = QLineEdit(descriptor["title"])
            layout.addWidget(QLabel("Dizi adı:"))
            layout.addWidget(self.title)
            self.seasons = QListWidget()
            self.seasons.setMaximumHeight(110)
            for n in descriptor["seasons"]:
                item = QListWidgetItem(f"Sezon {n}")
                item.setData(Qt.UserRole, n)
                item.setCheckState(Qt.Checked if n == descriptor["season"] else Qt.Unchecked)
                self.seasons.addItem(item)
            layout.addWidget(self.seasons)
            row = QHBoxLayout()
            self.folder = QLineEdit(settings.downloadDirectory)
            choose = QPushButton("Klasör seç…")
            choose.clicked.connect(self.choose_folder)
            row.addWidget(QLabel("Kayıt kökü:")); row.addWidget(self.folder, 1); row.addWidget(choose)
            layout.addLayout(row)
            row = QHBoxLayout()
            self.quality, self.language = QComboBox(), QComboBox()
            for text, n in (("En iyi mevcut kalite", 0), ("En fazla 2160p", 2160), ("En fazla 1080p", 1080)):
                self.quality.addItem(text, n)
            self.language.addItem("Türkçe", "tur"); self.language.addItem("English", "eng")
            start = QPushButton("Seçilen sezonları indir")
            start.clicked.connect(lambda: self.create(descriptor, start))
            row.addWidget(self.quality); row.addWidget(self.language); row.addWidget(start)
            layout.addLayout(row)
            self.auto_softsub = QCheckBox("İndirdikten sonra otomatik softsub yap (seçilebilir altyazılı MKV)")
            self.auto_softsub.setChecked(False)
            self.auto_softsub.toggled.connect(lambda checked: start.setText("Seçilen sezonları indir + softsub yap" if checked else "Seçilen sezonları indir"))
            layout.addWidget(self.auto_softsub)
            self.start_first = QCheckBox("Önce bunu indir (devam eden sezon duraklatılır)")
            layout.addWidget(self.start_first)
            self.connections = QComboBox()
            self.connections.addItem(f"{LONG_SEASON}+ bölümde tek bağlantı kullan (önerilen)", "auto")
            self.connections.addItem("Uygulamanın mevcut bağlantı ayarını kullan", "current")
            self.connections.setToolTip("Sezona özel seçimdir; genel ayar değişmez. Tek bağlantı sunucuya göre hızı azaltabilir; engellenmeme garantisi değildir.")
            layout.addWidget(self.connections)
            row = QHBoxLayout()
            self.start_episode = QSpinBox()
            self.start_episode.setRange(1, 999)
            self.start_episode.setToolTip("Her seçili sezon bu bölümden başlar. Bölüm numarası değişmez: 16. bölüm S01E16 olarak kaydedilir.")
            self.episode_limit = QSpinBox()
            self.episode_limit.setRange(0, 999)
            self.episode_limit.setSpecialValueText("Hepsi")
            self.episode_limit.setToolTip("Başlangıç bölümü dahil, her seçili sezon için ayrı uygulanır; sezon sonunu aşarsa kırpılır. Hepsi: başlangıçtan sona kadar.")
            row.addWidget(QLabel("Başlangıç bölümü:")); row.addWidget(self.start_episode); row.addSpacing(16)
            row.addWidget(QLabel("Her seçili sezonda bölüm sayısı (başlangıç dahil):")); row.addWidget(self.episode_limit); row.addStretch()
            layout.addLayout(row)
            self.low_space = QCheckBox("Disk alanı yetmese de devam et (tahmin yanlış olabilir)")
            self.low_space.setToolTip("Tahmin boş alanı aşsa da başlatır. Disk dolarsa indirme durur; tamamlanan bölümler ve kısmi dosyalar korunur, hiçbir dosya silinmez.")
            layout.addWidget(self.low_space)
            self.capacity = QLabel()
            self.capacity.setWordWrap(True)
            layout.addWidget(self.capacity)
            self.seasons.itemChanged.connect(self.update_capacity)
            self.folder.textChanged.connect(self.update_capacity)
            self.auto_softsub.toggled.connect(self.update_capacity)
            self.quality.currentIndexChanged.connect(self.update_capacity)
            self.episode_limit.valueChanged.connect(self.update_capacity)
            self.start_episode.valueChanged.connect(self.update_capacity)
            self.update_capacity()
            layout.addWidget(QLabel("Kaynak: <kök>/<dizi>/Sezon N/Kaynak/Video · Çıktı: <kök>/<dizi>/Sezon N/Softsub\n"
                                    "Bölüm sayısı canlı sezon listesinden alınır; mevcut sezon kaydı tekrar eklenmez."))
        row = QHBoxLayout()
        self.summary = QLabel()
        self.show_completed = QCheckBox("Tamamlananları göster")
        self.show_completed.toggled.connect(self.refresh)
        sites = QPushButton("Anime siteleri detayları")   # on the summary line: no empty row above it (user)
        sites.clicked.connect(self.sites_requested)
        row.addWidget(self.summary); row.addStretch(); row.addWidget(sites); row.addWidget(self.show_completed)
        layout.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Dizi / Bölüm", "Durum", "Ayrıntı", "Çıktı"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setColumnHidden(3, True)  # The selected season's folder is shown below the list.
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        layout.addWidget(self.table, 1)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty, 1)
        row = QHBoxLayout()
        self.source_path = QLineEdit(readOnly=True)
        self.source_path.setAccessibleName("Seçilen sezonun indirildiği klasör")
        self.table.itemSelectionChanged.connect(self.show_source)
        self.open_folder = QPushButton("Klasörü aç")
        self.open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.source_path.text())) if self.source_path.text() else None)
        self.relocate_folder = QPushButton("Konumu güncelle…")
        self.relocate_folder.clicked.connect(self.relocate)
        self.relocate_folder.setToolTip("Taşınan video ve SRT dosyalarının yeni klasörünü seçin. Dosya adları aynı kalmalı.")
        self.source_label = QLabel("İndirme klasörü:")
        row.addWidget(self.source_label); row.addWidget(self.source_path, 1); row.addWidget(self.open_folder); row.addWidget(self.relocate_folder)
        layout.addLayout(row)
        self.softsub = QPushButton("Seçilenlere softsub yap")
        self.softsub.clicked.connect(lambda: self.action("softsub"))
        layout.addWidget(self.softsub)
        self.handoff = QPushButton("Hedef klasöre taşı")
        self.handoff.setToolTip("Tamamlanan bölümleri Ayarlar > Genel'deki hedef klasöre taşır; başarısız olanları yeniden dener.")
        self.handoff.clicked.connect(lambda: self.action("handoff"))
        layout.addWidget(self.handoff)
        row = QHBoxLayout()
        self.action_buttons = []
        for text, action in (("Duraklat", "pause"), ("Sürdür / yeniden dene", "resume"),
                             ("Öne al / şimdi başlat", "prioritize"), ("Sezonu iptal et", "cancel")):
            btn = QPushButton(text)
            btn.clicked.connect(lambda _, a=action: self.action(a))
            self.action_buttons.append(btn)
            btn.setToolTip({"pause": "Sezonu kaldığı yerde bekletir; sıradaki sezon devam eder.",
                            "resume": "Sezonu sıraya geri alır. Hemen başlatmak için Öne al kullanın.",
                            "prioritize": "Devam eden sezonu duraklatır ve seçilen sezonu başlatır.",
                            "cancel": "Sezonu kuyruktan kaldırır. İndirilmiş dosyalar korunur; tamamlanmamış parçalar silinir."}[action])
            row.addWidget(btn)
        close = QPushButton("Kapat")
        close.setToolTip("Devam eden işlem arka planda sürer.")
        close.clicked.connect(self.close); row.addWidget(close)
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Kaynak ve softsub klasörlerinin kökü", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def create(self, descriptor, button):
        try:
            selected = [self.seasons.item(i).data(Qt.UserRole) for i in range(self.seasons.count())
                        if self.seasons.item(i).checkState() == Qt.Checked]
            count, required, free = self.update_capacity()
            if self.range_error:
                raise ValueError(self.range_error)
            if free is None:
                raise ValueError("Mevcut bir klasör seçin.")
            low = free < max(SPACE_RESERVE, required + SPACE_RESERVE)
            if low and not self.low_space.isChecked():
                raise ValueError("Seçilen diskte tahmini alan + 2 GiB pay kadar boş yer yok. Bölüm limitini düşürün, yer açın veya “Disk alanı yetmese de devam et” seçeneğini işaretleyin.")
            if low and QMessageBox.question(self, "Disk alanı yetersiz", "Seçilen diskte tahmini boyut kadar boş alan görünmüyor.\n\nYine de başlatılsın mı? Disk dolarsa indirme durur; tamamlanan bölümler ve kısmi dosyalar korunur, hiçbir dosya silinmez. Yer açtıktan sonra Sürdür / yeniden dene ile devam edilebilir.\n\n" + self.capacity.text(), QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if count >= LONG_SEASON:
                mode = "Tek bağlantı kullanılacak." if self.connections.currentData() == "auto" else "Mevcut çoklu bağlantı ayarı kullanılacak."
                if QMessageBox.question(self, "Uzun sezon", f"{count} bölüm seçildi. Çok sayıda istek sunucunun geçici kısıtlama uygulamasına yol açabilir.\n{mode}\nTek bağlantı sunucuya göre daha yavaş olabilir; engellenmeme garantisi yoktur.\n\n{self.capacity.text()}\n\nBaşlatılsın mı?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            previous = {j["id"] for j in self.queue.jobs}
            self.queue.create({**descriptor, "title": self.title.text()}, selected, self.folder.text(),
                              self.quality.currentData(), self.language.currentData(), self.auto_softsub.isChecked(),
                              connection_mode=self.connections.currentData(), episode_limit=self.episode_limit.value(),
                              allow_low_space=self.low_space.isChecked(), start_episode=self.start_episode.value())
            if self.start_first.isChecked():
                first = next((j for j in self.queue.jobs if j["id"] not in previous), None)
                if first:
                    self.queue.action(first["id"], "prioritize")
            button.setEnabled(False)
            self.refresh()
        except Exception as e:
            QMessageBox.warning(self, "Sezon eklenemedi", str(e))

    def update_capacity(self, *_):
        d = self.descriptor
        selected = [self.seasons.item(i).data(Qt.UserRole) for i in range(self.seasons.count())
                    if self.seasons.item(i).checkState() == Qt.Checked]
        path, season, _ = episode_url(d["url"])
        numbers = episode_numbers(d.get("episodes", []), path, season) if season in selected else []
        start, limit = self.start_episode.value(), self.episode_limit.value()
        count = len(bounded(numbers, limit, start))
        self.range_error = start_error(numbers, start)
        size = media_size(d.get("sampleSize"))
        required = estimated_space(count, size, self.auto_softsub.isChecked())
        try:
            folder = Path(self.folder.text())
            free = shutil.disk_usage(folder).free if folder.is_absolute() and folder.is_dir() else None
        except OSError:
            free = None
        if self.range_error:
            self.capacity.setText(self.range_error)
            return count, required, free
        if numbers:
            text = f"Sezonda {len(numbers)} bölüm var; {start}. bölümden itibaren ilk {count} bölüm indirilecek. "
        else:
            text = "Bölüm sayısı: henüz bilinmiyor. "
        text += f"Tahmini alan: {required / 1024**3:.1f} GiB + 2 GiB pay. " if required else "Tahmini boyut henüz bilinmiyor; videoyu oynatıp paneli yeniden açabilirsiniz. "
        text += f"Seçilen diskte boş: {free / 1024**3:.1f} GiB." if free is not None else "Mevcut bir kayıt klasörü seçin."
        if free is not None and free < max(SPACE_RESERVE, required + SPACE_RESERVE):
            text += "\nDisk yetersiz görünüyor; başlatmak için “Disk alanı yetmese de devam et” seçeneğini işaretleyin."
        if required:
            text += "\nBir video örneğine göre yaklaşık hesap; bölüm süresi ve kaliteye göre değişir."
        if self.auto_softsub.isChecked():
            text += " Kaynaklar + softsub kopyaları birlikte hesaba katıldı."
        if any(n != season for n in selected):
            text += "\nDiğer sezonların bölüm sayıları ve boyutları henüz bilinmiyor; bu hesaba dahil değil. Başlangıç ve bölüm sayısı her seçili sezon için ayrı uygulanır."
        if count >= LONG_SEASON:
            text += f"\nUzun sezon: {LONG_SEASON}+ bölümde tek bağlantı önerilir; bu eşik siteye ait kesin bir sınır değildir."
        self.capacity.setText(text)
        return count, required, free

    def row_target(self, row):
        """-> (download-list items behind the row, video first; the AnimeciX queue job or None)."""
        key = str(self.table.item(row, 0).data(Qt.UserRole + 1) or "")
        store = self.queue.store
        cq = getattr(store, "animecix_queue", None)
        if key.startswith("cixq:"):   # waiting for / failed to find its link: no file yet
            return [], next((j for j in cq.snapshot() if j["key"] == key[5:]), None) if cq else None
        if key.startswith("cix:"):
            ids = [key[4:]]
        else:   # Anizium: "<job id>:<episode number>"
            job_id, _, number = key.rpartition(":")
            job = next((j for j in self.queue.jobs if j["id"] == job_id), None)
            ep = next((e for e in (job or {}).get("episodes", []) if str(e["number"]) == number), None)
            ids = list((ep or {}).get("ids", {}).values())
        return [i for i in map(store.get, ids) if i], None

    def context_menu(self, pos):
        """Right click: the main window's per-file actions that make sense here, actions for an AnimeciX episode
        that never got a file (it is not in the main list), then the season buttons. Remove/delete files stay in
        the main window on purpose."""
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        if not self.table.item(row, 0).isSelected():
            self.table.selectRow(row)
            self.show_source()
        items, job = self.row_target(row)
        cq = getattr(self.queue.store, "animecix_queue", None)
        m = QMenu(self)
        if items:
            it = items[0]
            if it.state == "completed":
                m.addAction("Aç", lambda: self.queue.store.open(it))
            m.addAction("Klasörde Göster", lambda: self.queue.store.reveal(it))
            m.addAction("Adresi Kopyala", lambda: QGuiApplication.clipboard().setText("\n".join(i.url for i in items)))
            origin = (getattr(cq, "origin", None) or {}).get(it.id)
            if origin and it.state == "failed":   # e.g. HTTP 403: the episode from the other site instead
                def other(action):
                    cq.failed_to(it.id, action)
                    self.refresh()
                if origin.get("site") == "turkanime" and origin.get("slug"):
                    m.addAction("AnimeciX'te dene", lambda: other("animecix"))
                elif origin.get("site") != "turkanime":
                    m.addAction("TürkAnime arşivinde dene", lambda: other("turkanime"))
            m.addSeparator()
        elif job:
            def run(action):
                cq.job_action(job["key"], action)
                self.refresh()
            m.addAction("Bu bölümü yeniden dene", lambda: run("retry")).setEnabled(job["state"] in ("skipped", "paused"))
            if job.get("site") != "turkanime":
                def archive():   # every selected AnimeciX episode that is waiting for a source, not only this row
                    keys = {job["key"]} | {str(self.table.item(i.row(), 0).data(Qt.UserRole + 1) or "")[5:]
                                           for i in self.table.selectionModel().selectedRows()}
                    for j in cq.snapshot():
                        if j["key"] in keys and j["state"] in ("skipped", "paused"):
                            cq.job_action(j["key"], "turkanime")
                    self.refresh()
                m.addAction("TürkAnime arşivinde dene", archive).setEnabled(job["state"] in ("skipped", "paused"))
            elif job.get("slug"):
                def animecix_try():   # archive episode: AnimeciX instead, the archive stays the fallback
                    keys = {job["key"]} | {str(self.table.item(i.row(), 0).data(Qt.UserRole + 1) or "")[5:]
                                           for i in self.table.selectionModel().selectedRows()}
                    for j in cq.snapshot():
                        if j["key"] in keys and j["state"] in ("skipped", "paused"):
                            cq.job_action(j["key"], "animecix")
                    self.refresh()
                m.addAction("AnimeciX'te dene", animecix_try).setEnabled(job["state"] in ("skipped", "paused"))
            m.addAction("Bölüm sayfasını tarayıcıda aç", lambda: QDesktopServices.openUrl(QUrl(cq.page_url(job))))
            if job.get("error"):
                m.addAction("Hatayı kopyala", lambda: QGuiApplication.clipboard().setText(job["error"]))
            m.addAction("Kuyruktan kaldır", lambda: run("remove"))
            m.addSeparator()
        for button in self.action_buttons:
            m.addAction(button.text(), button.click).setEnabled(button.isEnabled())
        m.exec(self.table.viewport().mapToGlobal(pos))

    def action(self, action):
        ids = [i for i in dict.fromkeys(item.data(Qt.UserRole) for item in self.table.selectedItems()) if i]
        if not ids:
            QMessageBox.information(self, "Sezon seçin", "Önce listeden işlem yapılacak sezonu seçin.")
            return
        if action == "prioritize" and len(ids) != 1:
            QMessageBox.information(self, "Tek sezon seçin", "Öne almak için tek sezonun bir bölümünü seçin.")
            return
        if action == "cancel" and QMessageBox.question(self, "Sezonu iptal et",
                "Seçilen sezonlar kuyruktan kaldırılsın mı?\nİndirilmiş video, altyazı ve softsub dosyaları korunur. Tamamlanmamış indirme parçaları silinir.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        for id_ in ids:
            try:
                if id_.startswith(CIX_ID):   # AnimeciX season: "<prefix>\t<title>\t<season>"
                    _, title, season = id_.split("\t")
                    self.queue.store.animecix_queue.season_action(title, int(season), action)
                    self.refresh()
                    continue
                count = self.queue.action(id_, action)
                self.refresh()
                if action == "softsub" and count == 0:
                    QMessageBox.information(self, "Softsub", "Bu sezonun softsub dosyaları zaten mevcut.")
            except Exception as e:
                QMessageBox.warning(self, "İşlem yapılamadı", str(e))

    def relocate(self):
        ids = set(item.data(Qt.UserRole) for item in self.table.selectedItems()) - {None}
        if len(ids) != 1:
            QMessageBox.information(self, "Sezon seçin", "Konumu güncellemek için listeden tek sezon seçin.")
            return
        id_ = next(iter(ids))
        folder = QFileDialog.getExistingDirectory(self, "Taşınan sezonun video ve SRT klasörünü seçin", self.source_path.text())
        if not folder:
            return
        try:
            count = self.queue.relocate_sources(id_, folder)
            job = next(j for j in self.queue.jobs if j["id"] == id_)
            self.refresh()
            QMessageBox.information(self, "Konum güncellendi", f"{count} bölümün kaynak yolları güncellendi.\nSoftsub çıktı klasörü: {Path(job['root']) / 'Softsub'}")
        except Exception as e:
            QMessageBox.warning(self, "Konum güncellenemedi", str(e))

    def show_source(self):
        item = self.table.item(self.table.currentRow(), 0)
        job = next((j for j in self.queue.jobs if item and j["id"] == item.data(Qt.UserRole)), None)
        folder = ""
        if job:
            paths = [e.get("sources", {}).get("video") for e in job["episodes"]]
            folder = next((str(Path(p).parent) for p in paths if p), "")
            if not folder:
                items = [self.queue.store.get(e["ids"].get("video")) for e in job["episodes"]]
                folder = next((str(Path(i.finalPath).parent) for i in items if i and i.finalPath), str(Path(job["root"]) / "Kaynak"))
        self.source_path.setText(folder)
        self.source_path.setToolTip(folder)
        for widget in (self.source_label, self.source_path, self.open_folder, self.relocate_folder):
            widget.setVisible(bool(job))
        self.relocate_folder.setEnabled(bool(job and job["state"] in ("completed", "paused", "failed")))
        self.softsub.setVisible(bool(job and job["state"] == "completed"))
        self.handoff.setVisible(bool(job and job["state"] == "completed" and self.queue.store.settings.completedHandoffDirectory
                                     and not (job.get("autoSoftsub", True) or job.get("softsubOnly"))))
        cix = item.data(Qt.UserRole) if item and str(item.data(Qt.UserRole) or "").startswith(CIX_ID) else None
        if cix:   # AnimeciX season: folder + the four season buttons; no relocate/softsub/handoff
            out = Path(self.table.item(self.table.currentRow(), 3).text())   # a finished file or the season folder
            self.source_path.setText(str(out.parent if out.suffix == ".mp4" else out))
            for widget in (self.source_label, self.source_path, self.open_folder):
                widget.setVisible(True)
        for button in self.action_buttons:
            button.setEnabled(bool(cix or (job and job["state"] != "completed")))

    def animecix_rows(self):
        """(title, season, episode, state, details, output, key): episodes still waiting for a link, then downloads."""
        out = []
        q = getattr(self.queue.store, "animecix_queue", None)
        for j in q.snapshot() if q else []:
            out.append((j["title"], j["season"], j["episode"], j["state"], j.get("error", ""),
                        animecix.target(j["folder"], j["title"], j["season"], j["episode"])[0], f"cixq:{j['key']}",
                        q.site_label(job=j)))
        found = list(animecix.episodes(self.queue.store.items))
        totals = {}
        for title, season, _number, i in found:
            if i.state == "completed":
                totals[(title, season)] = totals.get((title, season), 0) + item_bytes(i)
        for title, season, number, i in found:
            details = i.errorMessage if i.state == "failed" else ""
            if i.state == "completed":
                details = size_details(item_bytes(i), totals[(title, season)], None)
            if i.state == "downloading":
                details = f"{i.progress:.0%}" + (f" · {fmt_speed(i.speed)}" if i.speed else "")
            out.append((title, season, number, i.state, details, i.finalPath or i.directory, f"cix:{i.id}",
                        q.site_label(item=i) if q else "AnimeciX"))
        return sorted(out, key=lambda r: r[:3])

    def refresh(self):
        if self.queue.load_error:
            self.notice.setText(self.queue.load_error)
            self.notice.show()
        selected = {self.table.item(index.row(), 0).data(Qt.UserRole + 1) for index in self.table.selectionModel().selectedRows()}
        self.table.blockSignals(True)
        self.table.clearSelection()
        all_rows = [(j, e) for j in self.queue.jobs for e in (j["episodes"] or [None])]
        all_cix = self.animecix_rows()
        completed = sum((e["state"] if e else j["state"]) == "completed" for j, e in all_rows)
        completed += sum(r[3] == "completed" for r in all_cix)
        self.summary.setText(f"Devam eden: {len(all_rows) + len(all_cix) - completed} · Tamamlanan: {completed}")
        rows = [(j, e) for j, e in all_rows if self.show_completed.isChecked() or (e["state"] if e else j["state"]) != "completed"]
        cix = [r for r in all_cix if self.show_completed.isChecked() or r[3] != "completed"]
        self.table.setRowCount(len(rows) + len(cix))
        self.table.setVisible(bool(rows or cix))
        self.empty.setVisible(not (rows or cix))
        self.empty.setText("Devam eden iş yok.\nGeçmiş için “Tamamlananları göster” seçeneğini açın." if completed else "Henüz sezon eklenmedi.")
        restored = []
        for r, (j, ep) in enumerate(rows):
            state = ep["state"] if ep else j["state"]
            if ep and state != "completed" and ep is active_episode(j):
                state = j["state"]
            code = f"S{j['season']:02d}E{ep['number']:02d}" if ep else f"Sezon {j['season']}"
            details = j["error"] if state in ("failed", "awaiting_browser") else ""
            if ep and ep["state"] in ("skipped", "failed"):
                details = ep.get("skipReason", details)
            if ep and state == "downloading":
                parts = []
                for role, id_ in ep["ids"].items():
                    i = self.queue.store.get(id_)
                    if not i:
                        continue
                    percent = 1.0 if i.state == "completed" else i.progress   # byte counts may be unknown once finished
                    speed = fmt_speed(i.speed) if i.state == "downloading" else ""   # cached speed is stale otherwise
                    parts.append(f"{ROLE_LABELS.get(role, i.kind)}: {percent:.0%}" + (f" · {speed}" if speed else ""))
                details = " | ".join(parts)
            if ep and ep["state"] == "completed" and not details:
                details = size_details(self.queue.episode_bytes(ep), self.queue.season_bytes(j), j["state"] == "completed")
            label = "İndirildi (softsub yapılmadı)" if ep and state == "completed" and not ep.get("output") else LABELS.get(state, state)
            output = (ep.get("output") or ep.get("sources", {}).get("video", "")) if ep else j["root"]
            for c, text in enumerate((j["title"] + " — " + code, label, details, output)):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.UserRole, j["id"])
                key = f"{j['id']}:{ep['number'] if ep else 0}"
                cell.setData(Qt.UserRole + 1, key)
                cell.setToolTip(text + ("\n" + output if c == 0 and output else ""))
                self.table.setItem(r, c, cell)
            if key in selected:
                restored.append(r)
        # AnimeciX episodes are plain downloads: no job id, so the season action buttons stay disabled for them
        for r, (title, season, number, state, details, output, key, site) in enumerate(cix, len(rows)):
            for c, text in enumerate((f"{title} — S{season:02d}E{number:02d} ({site})",
                                      CIX_LABELS.get(state) or LABELS.get(state, state), details, output)):
                cell = QTableWidgetItem(text)
                cell.setData(Qt.UserRole, f"{CIX_ID}\t{title}\t{season}")
                cell.setData(Qt.UserRole + 1, key)
                cell.setToolTip(text + ("\n" + output if c == 0 else ""))
                self.table.setItem(r, c, cell)
            if key in selected:
                restored.append(r)
        if not restored and rows:
            restored = [next((r for r, (j, e) in enumerate(rows) if (e["state"] if e else j["state"]) != "completed"), 0)]
        for r in restored:
            self.table.selectionModel().select(self.table.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        if restored:
            self.table.setCurrentCell(restored[0], 0, QItemSelectionModel.NoUpdate)
        self.table.blockSignals(False)
        self.show_source()
