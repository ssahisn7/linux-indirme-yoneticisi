"""Settings window: General, File Types, Video, Browser."""
import threading

from PySide6.QtCore import Qt, QTime, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTabWidget, QTimeEdit, QVBoxLayout,
    QWidget, QDoubleSpinBox, QScrollArea,
)

from .. import VERSION, browser, migurdex, nativehost, paths, tka_local
from .. import video as vd
from ..captypes import GROUPS
from ..i18n import _, category_label
from ..store import main
from ..system import is_windows
from ..tools import TOOLS


class SpeedLimitSpinBox(QDoubleSpinBox):
    def textFromValue(self, value):
        return self.locale().toString(value, "f", self.decimals()).rstrip("0").rstrip(self.locale().decimalPoint())


SITES_TAB = 5   # "Anime Sites": the Sezonlar window's "Anime siteleri detayları" opens it


class SettingsDialog(QDialog):
    versions_ready = Signal(dict)
    archive_progress = Signal(int, int)   # TürkAnime archive download: bytes done, total (0 = unknown)
    archive_done = Signal(str)            # "ok:<source name>" = installed, else the error
    migurdex_progress = Signal(int, int)  # Migurdex package download: bytes done, total
    migurdex_done = Signal(str)           # "ok:<tag>" = installed, else the error

    def __init__(self, app_ctx, parent=None, tab=0):
        super().__init__(parent)
        self.ctx = app_ctx
        self.s = app_ctx.settings
        self.setWindowTitle(_("Settings"))
        self.resize(780, 560)   # the size the user picked (2026-11-04): six tabs and the long labels fit
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        for page, title in ((self._general, "General"), (self._schedule, "Speed & Schedule"),
                            (self._types, "File Types"), (self._video, "Video"), (self._browser, "Browser"),
                            (self._sites, "Anime Sites")):   # index SITES_TAB
            scroll = QScrollArea(widgetResizable=True)
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setWidget(page())
            self.tabs.addTab(scroll, _(title))
        self.tabs.setTabVisible(SITES_TAB, bool(self.s.animeFeatures))
        self.tabs.setCurrentIndex(tab)
        lay.addWidget(self.tabs)
        close = QPushButton(_("Close"))
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(close)
        lay.addLayout(row)
        self.versions_ready.connect(self._show_versions)
        self._refresh_versions()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def done(self, result):
        # editingFinished does not fire when the window closes with Esc or X: a typed folder would be lost.
        for edit, key in ((self.dir_edit, "downloadDirectory"), (self.handoff_edit, "completedHandoffDirectory")):
            text = edit.text().strip()
            if text != getattr(self.s, key) and (text or key != "downloadDirectory"):
                setattr(self.s, key, text)
        super().done(result)

    # ---------- helpers ----------

    def _check(self, key, text):
        cb = QCheckBox(text)
        cb.setChecked(bool(getattr(self.s, key)))
        cb.toggled.connect(lambda v: setattr(self.s, key, v))
        return cb

    def _spin(self, key, lo, hi):
        sp = QSpinBox(minimum=lo, maximum=hi, value=int(getattr(self.s, key)))
        sp.valueChanged.connect(lambda v: setattr(self.s, key, v))
        return sp

    # ---------- General ----------

    def _general(self):
        w = QWidget()
        f = QFormLayout(w)
        row = QHBoxLayout()
        self.dir_edit = QLineEdit(self.s.downloadDirectory)
        self.dir_edit.editingFinished.connect(lambda: setattr(self.s, "downloadDirectory", self.dir_edit.text().strip()))
        pick = QPushButton(_("Choose…"))
        pick.clicked.connect(self._pick_dir)
        row.addWidget(self.dir_edit)
        row.addWidget(pick)
        f.addRow(_("Download folder:"), row)
        row = QHBoxLayout()
        self.handoff_edit = QLineEdit(self.s.completedHandoffDirectory)
        self.handoff_edit.setPlaceholderText(_("Off (leave empty)"))
        self.handoff_edit.editingFinished.connect(lambda: setattr(self.s, "completedHandoffDirectory", self.handoff_edit.text().strip()))
        pick_handoff = QPushButton(_("Choose…"))
        pick_handoff.clicked.connect(self._pick_handoff)
        row.addWidget(self.handoff_edit)
        row.addWidget(pick_handoff)
        f.addRow(_("Move completed videos to:"), row)
        f.addRow("", self._check("organizeByCategory", _("Sort into category subfolders (Video, Music, Documents…)")))
        f.addRow(_("Connections per download:"), self._spin("segmentCount", 1, 16))
        f.addRow(_("Simultaneous downloads:"), self._spin("maxConcurrent", 1, 10))
        f.addRow(_("Season on full disk, check space every (min, 0 = off):"), self._spin("seasonDiskRetryMinutes", 0, 1440))
        f.addRow("", self._check("autoStart", _("Start downloads immediately")))
        f.addRow("", self._check("showDetailOnStart", _("Show the download window when a download starts")))
        f.addRow("", self._check("autoCloseDetail", _("Close the download window when it completes")))
        f.addRow("", self._check("notifyOnComplete", _("Notify when a download completes")))
        f.addRow("", self._check("watchClipboard", _("Offer to download links copied to the clipboard")))
        dns = self._check("secureDns", _("Use encrypted DNS (for networks that restrict sites such as YouTube)"))
        dns.setToolTip(_("Site addresses are looked up at Cloudflare (1.1.1.1) instead of the network's DNS. Applies to downloads started from now on; system settings do not change."))
        f.addRow("", dns)
        login = QCheckBox(_("Start with Windows (in the notification area)") if is_windows()
                          else _("Start when I log in (in the notification area)"))
        login.setChecked(bool(self.s.launchAtLogin))
        login.toggled.connect(self._set_login)
        f.addRow("", login)
        tray = self._check("startInTray", _("When starting with Windows, stay hidden in the notification area") if is_windows()
                           else _("When starting at login, stay hidden in the notification area"))
        tray.toggled.connect(lambda v: self.s.launchAtLogin and self._set_login(True))
        f.addRow("", tray)
        lang = QComboBox()
        for code, label in (("", _("System")), ("en", "English"), ("tr", "Türkçe")):
            lang.addItem(label, code)
        lang.setCurrentIndex(max(0, lang.findData(self.s.language or "")))
        lang.currentIndexChanged.connect(lambda _i: self._set_lang(lang.currentData()))
        f.addRow(_("Language:"), lang)
        anime = self._check("animeFeatures", "Anime özellikleri (Sezonlar, Anime listesi, Anime Siteleri sekmesi ve "
                            "eklentideki “Sezon indir” düğmeleri)")
        anime.setToolTip("Kapalıyken anime sitelerine ait pencere, düğme ve istek yoktur.")
        anime.toggled.connect(lambda v: self.tabs.setTabVisible(SITES_TAB, v))
        f.addRow("", anime)
        f.addRow(self._update_box())
        return w

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, _("Download folder:"), self.s.downloadDirectory)
        if d:
            d = d.replace("/", "\\") if is_windows() else d
            self.dir_edit.setText(d)
            self.s.downloadDirectory = d

    def _pick_handoff(self):
        d = QFileDialog.getExistingDirectory(self, _("Move completed videos to:"), self.s.completedHandoffDirectory or self.s.downloadDirectory)
        if d:
            d = d.replace("/", "\\") if is_windows() else d
            self.handoff_edit.setText(d)
            self.s.completedHandoffDirectory = d

    def _set_login(self, v):
        self.s.launchAtLogin = v
        try:
            nativehost.set_launch_at_login(v, bool(self.s.startInTray))
        except OSError as e:
            QMessageBox.warning(self, _("Settings"), str(e))

    def _set_lang(self, code):
        self.s.language = code
        QMessageBox.information(self, _("Language:"), _("The language change applies after restarting the app."))

    # ---------- Speed & schedule ----------

    def _schedule(self):
        w = QWidget()
        v = QVBoxLayout(w)

        box = QGroupBox(_("Speed limit"))
        f = QFormLayout(box)
        self.speed_spin = SpeedLimitSpinBox(decimals=4, minimum=0, maximum=1_000_000 / 1024,
                                           singleStep=1, suffix=" " + _("MB/s"))
        self.speed_spin.setKeyboardTracking(False)
        self.speed_spin.setSpecialValueText(_("Unlimited"))
        self.speed_spin.setValue(int(self.s.speedLimitKB or 0) / 1024)
        self.speed_spin.valueChanged.connect(lambda val: setattr(self.s, "speedLimitKB", max(1, round(val * 1024)) if val else 0))
        f.addRow(_("All downloads together:"), self.speed_spin)
        note = QLabel(_("Enter the speed in MB/s: 10 = 10 MB/s, 0.5 = half a MB/s. 0 = unlimited. "
                        "This is the total for all downloads, not per connection. Press Enter to apply. "
                        "Running direct downloads update immediately; yt-dlp gets the limit when it starts."))
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        f.addRow(note)
        v.addWidget(box)

        box = QGroupBox(_("Scheduler (every day)"))
        g = QGridLayout(box)
        for r, (key_on, key_time, text) in enumerate((
                ("scheduleStartEnabled", "scheduleStartTime", _("Start paused and queued downloads at")),
                ("scheduleStopEnabled", "scheduleStopTime", _("Pause all downloads at")))):
            cb = self._check(key_on, text)
            te = QTimeEdit(displayFormat="HH:mm")
            te.setTime(QTime.fromString(getattr(self.s, key_time), "HH:mm"))
            te.timeChanged.connect(lambda t, k=key_time: setattr(self.s, k, t.toString("HH:mm")))
            g.addWidget(cb, r, 0)
            g.addWidget(te, r, 1)
        g.setColumnStretch(2, 1)
        note = QLabel(_("The app must be running (e.g. “Start with Windows”). Add downloads with “Don't start now” "
                        "or pause them to leave them for the scheduler. While downloads run, Windows does not go to "
                        "sleep.") if is_windows() else
                      _("The app must be running (e.g. “Start when I log in”). Add downloads with “Don't start now” "
                        "or pause them to leave them for the scheduler. While downloads run, the computer does not go to "
                        "sleep."))
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        g.addWidget(note, 2, 0, 1, 3)
        v.addWidget(box)

        box = QGroupBox(_("Disk space"))
        f = QFormLayout(box)
        stop, resume = QSpinBox(minimum=1, maximum=5000, suffix=" GB"), QSpinBox(minimum=2, maximum=5000, suffix=" GB")
        stop.setValue(int(self.s.diskStopGB))
        resume.setValue(int(self.s.diskResumeGB))

        def disk_changed():
            if resume.value() <= stop.value():   # diskguard needs resume > stop
                resume.setValue(stop.value() + 1)
            self.s.diskStopGB, self.s.diskResumeGB = stop.value(), resume.value()
            self.ctx.store.disk.reload(self.s)
        stop.valueChanged.connect(lambda _v: disk_changed())
        resume.valueChanged.connect(lambda _v: disk_changed())
        f.addRow(_("Stop new downloads below:"), stop)
        f.addRow(_("Start them again above:"), resume)
        note = QLabel(_("Free space on the download folder's disk. Below the first value new downloads wait in line "
                        "and the status bar says why; they start by themselves once free space is above the second."))
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        f.addRow(note)
        v.addWidget(box)

        box = QGroupBox(_("When downloads finish"))
        f = QFormLayout(box)
        self.after_combo = QComboBox()
        for key, label in (("none", _("Do nothing")), ("quit", _("Quit the app")), ("sleep", _("Sleep")),
                           ("shutdown", _("Shut down the computer"))):
            self.after_combo.addItem(label, key)
        self.after_combo.setCurrentIndex(max(0, self.after_combo.findData(self.s.afterDone)))
        self.after_combo.currentIndexChanged.connect(lambda _i: setattr(self.s, "afterDone", self.after_combo.currentData()))
        f.addRow(_("Then:"), self.after_combo)
        note = QLabel(_("Runs once, after the last download completes, with a countdown you can cancel; then it "
                        "switches back to “Do nothing”."))
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        f.addRow(note)
        v.addWidget(box)
        v.addStretch()
        return w

    # ---------- File types ----------

    def _types(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel(_("Downloads of these types are taken over from the browser and offered from the clipboard.")))
        grid = QGridLayout()
        ids = set(self.s.captureGroupIDs)
        for n, (gid, cat, exts) in enumerate(GROUPS):
            cb = QCheckBox(category_label(cat))
            cb.setChecked(gid in ids)
            cb.toggled.connect(lambda on, g=gid: self._toggle_group(g, on))
            lbl = QLabel(", ".join(exts))
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: gray")
            grid.addWidget(cb, n, 0, Qt.AlignTop)
            grid.addWidget(lbl, n, 1)
        grid.setColumnStretch(1, 1)
        v.addLayout(grid)
        v.addWidget(QLabel(_("Other extensions (comma separated):")))
        custom = QLineEdit(self.s.customExtensions)
        custom.setPlaceholderText("torrent, srt, ...")
        custom.editingFinished.connect(lambda: setattr(self.s, "customExtensions", custom.text()))
        v.addWidget(custom)
        v.addStretch()
        return w

    def _toggle_group(self, gid, on):
        ids = set(self.s.captureGroupIDs)
        (ids.add if on else ids.discard)(gid)
        self.s.captureGroupIDs = sorted(ids)

    # ---------- Video ----------

    def _video(self):
        w = QWidget()
        v = QVBoxLayout(w)
        f = QFormLayout()
        q = QComboBox()
        for label, val in ((_("Best available"), 0), ("2160p (4K)", 2160), ("1440p", 1440), ("1080p", 1080),
                           ("720p", 720), ("480p", 480), ("360p", 360), (_("Audio only (M4A)"), -1), (_("Audio only (MP3)"), -2)):
            q.addItem(label, val)
        q.setCurrentIndex(max(0, q.findData(int(self.s.videoMaxHeight))))
        q.currentIndexChanged.connect(lambda _i: setattr(self.s, "videoMaxHeight", q.currentData()))
        f.addRow(_("Quality:"), q)
        c = QComboBox()
        for label, val in (("MP4 (H.264)", "mp4"), ("MKV", "mkv"), ("WebM", "webm"), (_("Original"), "original")):
            c.addItem(label, val)
        c.setCurrentIndex(max(0, c.findData(self.s.videoContainer)))
        c.currentIndexChanged.connect(lambda _i: setattr(self.s, "videoContainer", c.currentData()))
        f.addRow(_("Container:"), c)
        fmt = QLineEdit(self.s.videoFormat)
        fmt.setPlaceholderText(_("optional, e.g. bv*+ba/b"))
        fmt.editingFinished.connect(lambda: setattr(self.s, "videoFormat", fmt.text().strip()))
        f.addRow(_("Custom yt-dlp format (-f):"), fmt)
        row = QHBoxLayout()
        yp = QLineEdit(self.s.ytdlpPath)
        yp.setPlaceholderText(_("automatic"))
        yp.editingFinished.connect(lambda: setattr(self.s, "ytdlpPath", yp.text().strip()))
        row.addWidget(yp)
        f.addRow(_("yt-dlp path:"), row)
        v.addLayout(f)

        box = QGroupBox(_("Tools"))
        g = QGridLayout(box)
        self.tool_labels = {}
        self.tool_buttons = {}
        for r, (tool, desc) in enumerate((
                ("yt-dlp", _("downloads videos from web pages")),
                ("ffmpeg", _("merges video and audio, converts containers")),
                ("deno", _("needed by yt-dlp for YouTube")))):
            g.addWidget(QLabel(f"<b>{tool}</b> — {desc}"), r, 0)
            lbl = QLabel("…")
            lbl.setStyleSheet("color: gray")
            g.addWidget(lbl, r, 1)
            b = QPushButton(_("Install / Update") + f" ({TOOLS[tool]})")
            b.clicked.connect(lambda _c=False, t=tool: self._install(t))
            g.addWidget(b, r, 2)
            self.tool_labels[tool] = lbl
            self.tool_buttons[tool] = b
        g.addWidget(QLabel("<b>FFmpeg/WASM</b> — " + _("processes media inside the browser extension")), 3, 0)
        self.wasm_label = QLabel()
        self.wasm_label.setStyleSheet("color: gray")
        g.addWidget(self.wasm_label, 3, 1)
        browser_button = QPushButton(_("Browser setup"))
        browser_button.clicked.connect(lambda: self.tabs.setCurrentIndex(4))
        g.addWidget(browser_button, 3, 2)
        wasm_note = QLabel(_("Choose this engine in the extension's “Download as…” menu; desktop video downloads still use yt-dlp and ffmpeg."))
        wasm_note.setWordWrap(True)
        wasm_note.setStyleSheet("color: gray")
        g.addWidget(wasm_note, 4, 0, 1, 3)
        self.tool_progress = QProgressBar(maximum=1000)
        self.tool_progress.hide()
        self.tool_msg = QLabel()
        g.addWidget(self.tool_progress, 5, 0, 1, 3)
        g.addWidget(self.tool_msg, 6, 0, 1, 3)
        v.addWidget(box)
        cb = self._check("denoPromptSuppressed", _("Don't ask to install deno for YouTube"))
        v.addWidget(cb)
        v.addStretch()
        return w

    def _sites(self):
        """The anime sites season downloads work with: what each needs, a button to the site (user, 2026-11-04)."""
        w = QWidget()
        v = QVBoxLayout(w)
        for name, url, text in (
                ("Anizium", "https://anizium.co",
                 "Kullanmak için sitede giriş ve abonelik gerekir.\n"
                 "Bölüm sayfasındaki “Sezon indir + softsub” ile sezon seçilir. İndirme sırasında tarayıcı ve eklenti "
                 "açık kalmalı; sonradan softsub için gerekmez. Kaynaklar korunur; görüntü/ses yeniden kodlanmaz. "
                 "Sezonlar ve bölümler sırayla işlenir."),
                ("AnimeciX", "https://animecix.tv",
                 "Giriş veya abonelik gerekmez. Sitede giriş yapıp abonelik alırsanız sitedeki reklamlar tamamen kapanır.\n"
                 "Dizi sayfasındaki “Sezon indir” ile sezon seçilir. Bölümler doğrudan MP4 iner, tarayıcının açık kalması "
                 "gerekmez; softsub yoktur. Sitenin seçtiği kaynak çalışmazsa Tau Video, sonra OK.ru denenir. "
                 "Bölümler normal indirme listesinden yönetilir; Sezonlar penceresinde yalnızca durumları görünür.")):
            box = QGroupBox(name)
            g = QGridLayout(box)
            label = QLabel(text)
            label.setWordWrap(True)
            g.addWidget(label, 0, 0)
            go = QPushButton("Siteye git")
            go.clicked.connect(lambda _c=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            g.addWidget(go, 0, 1, Qt.AlignTop)
            g.setColumnStretch(0, 1)
            v.addWidget(box)
        v.addWidget(self._archive_box())
        v.addWidget(self._migurdex_box())
        v.addStretch()
        return w

    def _archive_box(self):
        """TürkAnime archive on this PC: download it, the app serves it on 127.0.0.1:8140 (see tka_local.py)."""
        box = QGroupBox("TürkAnime arşivi")
        g = QGridLayout(box)
        note = QLabel("Giriş veya abonelik gerekmez. Kapanan TürkAnime sitesinin arşivi: arşivdeki bir animenin "
                      "sayfasındaki “Sezon indir” ile sezon seçilir; her bölüm için fansub'lar ve kaynaklar denenir, "
                      "istenen kaliteye ulaşan ilk kaynak indirilir. Sezonlar penceresinde atlanan bir "
                      "AnimeciX bölümüne sağ tıklayıp “TürkAnime arşivinde dene” de seçilebilir.\n"
                      "Kur: arşiv sitesini indirir ve uygulama açıkken http://127.0.0.1:8140 adresinde çalıştırır "
                      "(birkaç yüz MB). Kurmadan da internetteki kopya kullanılır.")
        note.setWordWrap(True)
        g.addWidget(note, 0, 0, 1, 3)
        self.archive_label = QLabel()
        self.archive_label.setWordWrap(True)
        g.addWidget(self.archive_label, 1, 0)
        self.archive_install = QPushButton()
        self.archive_install.clicked.connect(self._install_archive)
        g.addWidget(self.archive_install, 1, 1)
        self.archive_open = QPushButton("Arşivi aç")
        self.archive_open.clicked.connect(lambda: self._open_archive())
        g.addWidget(self.archive_open, 1, 2)
        self.archive_bar = QProgressBar()
        self.archive_bar.hide()
        g.addWidget(self.archive_bar, 2, 0, 1, 3)
        floor = QComboBox()   # user, 2026-11-04: under this the episode is looked up on AnimeciX before downloading
        for label, val in (("Kapalı (bulduğunu indir)", 0), ("1080p", 1080), ("720p", 720), ("480p", 480)):
            floor.addItem(label, val)
        floor.setCurrentIndex(max(0, floor.findData(getattr(self.s, "turkanimeMinHeight", 1080))))
        floor.currentIndexChanged.connect(lambda _i: setattr(self.s, "turkanimeMinHeight", floor.currentData()))
        g.addWidget(QLabel("Bu kalitenin altındaysa indirmeden önce alternatife bak\n"
                           "(daha iyisi yoksa TürkAnime'deki indirilir):"), 4, 0)
        g.addWidget(floor, 4, 1, 1, 2)
        alt = QComboBox()   # user, 2026-11-04: Anizium only, AnimeciX only, or both
        for label, val in (("Önce Anizium, sonra AnimeciX", "both"), ("Yalnız Anizium", "anizium"), ("Yalnız AnimeciX", "animecix")):
            alt.addItem(label, val)
        alt.setCurrentIndex(max(0, alt.findData(getattr(self.s, "turkanimeAlternatives", "both"))))
        alt.currentIndexChanged.connect(lambda _i: setattr(self.s, "turkanimeAlternatives", alt.currentData()))
        g.addWidget(QLabel("Alternatif:"), 5, 0)
        g.addWidget(alt, 5, 1, 1, 2)
        g.addWidget(self._check("turkanimePreferAnizium", "TürkAnime'den indirmeden önce Anizium'a bak; dizi oradaysa sezon "
                                "Anizium'dan iner (4K varsa 4K)"), 6, 0, 1, 3)
        g.addWidget(QLabel("Anizium için tarayıcı açık ve Anizium'da giriş yapılmış olmalı."), 7, 0, 1, 3)
        self.archive_progress.connect(self._archive_progress)
        self.archive_done.connect(self._archive_done)
        self._archive_state()
        return box

    def _update_box(self):
        """In-app update (updater.py): the version on this machine and a check right now."""
        box = QGroupBox("Uygulama güncellemesi")
        g = QGridLayout(box)
        note = QLabel(f"Kurulu sürüm: {VERSION}. Yeni sürüm çıkınca ana pencerede “Güncelleme var” görünür "
                      "(açılışta ve 6 saatte bir bakılır).")
        note.setWordWrap(True)
        g.addWidget(note, 0, 0, 1, 2)
        # user, 2026-11-17: the same read-only token lets TürkAnime arşivi ▸ Kur take the private copy (tka_local.OWN)
        token = QLineEdit(getattr(self.s, "githubToken", ""))
        token.setEchoMode(QLineEdit.Password)
        token.setPlaceholderText("github_pat_… (Contents: Read-only)")
        token.editingFinished.connect(lambda: setattr(self.s, "githubToken", token.text().strip()))
        g.addWidget(QLabel("GitHub token (isteğe bağlı):"), 2, 0)
        g.addWidget(token, 2, 1)
        self.update_label = QLabel()
        self.update_label.setWordWrap(True)
        g.addWidget(self.update_label, 1, 0)
        check = QPushButton("Güncellemeleri denetle")
        g.addWidget(check, 1, 1)
        updates = getattr(self.ctx, "updates", None)
        if updates is None:
            check.setEnabled(False)
            return box
        if updates.error:
            self.update_label.setText(updates.error)

        asked = [False]   # periodic checks report here too; only the button's own check opens the dialog

        def done(text):
            self.update_label.setText(text)
            check.setEnabled(True)
            if asked[0] and updates.release:
                updates.show_dialog()
            asked[0] = False

        def run():
            asked[0] = True
            check.setEnabled(False)
            self.update_label.setText("Bakılıyor…")
            updates.check(manual=True)
        updates.checked.connect(done)
        check.clicked.connect(run)
        return box

    def _migurdex_box(self):
        """Migurdex, the anime chain's last source (migurdex.py): installed from its GitHub release here, checked
        against the release's SHA-256 list (user, 2026-11-30: without it the app cannot use it)."""
        box = QGroupBox("Migurdex")
        g = QGridLayout(box)
        note = QLabel("AnimeciX / TürkAnime'de bölüm 1080p'nin altındaysa ya da hiç yoksa Migurdex'in sitelerine bakılır "
                      "(Anizium ve AnimeciX hariç). Kaynaklar indirilmeden önce sınanır. Migurdex ayrı bir açık kaynak "
                      "programdır (github.com/roxyrekt/Migurdex, GPL-3); “Kur” resmi sürümünü indirir (~58 MB), "
                      "SHA-256'sını denetler ve uygulama onu yalnız bu bilgisayardan erişilebilir (127.0.0.1) çalıştırır.")
        note.setWordWrap(True)
        g.addWidget(note, 0, 0, 1, 3)
        g.addWidget(self._check("migurdexEnabled", "Migurdex'i kullan"), 1, 0, 1, 3)
        self.mg_label = QLabel()
        self.mg_label.setWordWrap(True)
        g.addWidget(self.mg_label, 2, 0)
        self.mg_install = QPushButton()
        self.mg_install.clicked.connect(self._install_migurdex)
        g.addWidget(self.mg_install, 2, 1)
        g.setColumnStretch(0, 1)
        self.mg_bar = QProgressBar()
        self.mg_bar.hide()
        g.addWidget(self.mg_bar, 3, 0, 1, 3)
        self.migurdex_progress.connect(self._migurdex_progress)
        self.migurdex_done.connect(self._migurdex_done)
        self._migurdex_state()
        return box

    def _migurdex_state(self, busy=False):
        ver = migurdex.installed_version()
        self.mg_label.setText("Kurulu değil." if ver is None else
                              f"Kurulu: {ver or 'sürümü bilinmiyor'} ({migurdex.install_root()})")
        self.mg_install.setText("Kur" if ver is None else "Güncelle")
        self.mg_install.setEnabled(not busy)

    def _install_migurdex(self):
        self._migurdex_state(busy=True)
        self.mg_bar.setRange(0, 0)
        self.mg_bar.show()
        client = getattr(getattr(self.ctx, "animecix", None), "migurdex", None)

        def work():
            try:
                tag = migurdex.install(lambda done, total: self.migurdex_progress.emit(done, total),
                                       stop=client.close if client else None)
                self.migurdex_done.emit("ok:" + tag)
            except Exception as e:   # network, checksum or disk: shown in the box, the old copy stays
                self.migurdex_done.emit(str(e) or type(e).__name__)
        threading.Thread(target=work, name="migurdex-install", daemon=True).start()

    def _migurdex_progress(self, done, total):
        if total:
            self.mg_bar.setRange(0, total)
            self.mg_bar.setValue(done)
        self.mg_label.setText(f"İndiriliyor… {done / 1048576:.0f} MB" + (f" / {total / 1048576:.0f} MB" if total else ""))

    def _migurdex_done(self, result):
        self.mg_bar.hide()
        self._migurdex_state()
        self.mg_label.setText(f"Kuruldu: {result[3:]} (SHA-256 doğrulandı) — {migurdex.install_root()}"
                              if result.startswith("ok:") else f"Kurulamadı: {result}")

    def _archive_state(self, busy=False):
        ok = tka_local.installed()
        elsewhere = not ok and tka_local.running()   # e.g. the user's own python -m http.server 8140
        self.archive_label.setText(f"Kurulu: {tka_local.folder()}" if ok else
                                   "Bu bilgisayarda 127.0.0.1:8140'ta bir arşiv zaten çalışıyor (uygulamanın dışında açılmış)."
                                   if elsewhere else "Kurulu değil.")
        self.archive_install.setText("Güncelle" if ok else "Kur")
        self.archive_install.setEnabled(not busy)
        self.archive_open.setEnabled((ok or elsewhere) and not busy)

    def _install_archive(self):
        self._archive_state(busy=True)
        self.archive_bar.setRange(0, 0)
        self.archive_bar.show()

        def work():
            try:
                source = tka_local.install(lambda done, total: self.archive_progress.emit(done, total),
                                           token=getattr(self.s, "githubToken", ""))
                self.archive_done.emit("ok:" + source)
            except Exception as e:   # network, disk or a broken zip: shown in the box, the old copy stays
                self.archive_done.emit(str(e) or type(e).__name__)
        threading.Thread(target=work, name="turkanime-install", daemon=True).start()

    def _archive_progress(self, done, total):
        if total:
            self.archive_bar.setRange(0, total)
            self.archive_bar.setValue(done)
        self.archive_label.setText(f"İndiriliyor… {done / 1048576:.0f} MB" + (f" / {total / 1048576:.0f} MB" if total else ""))

    def _archive_done(self, error):
        self.archive_bar.hide()
        self._archive_state()
        if error.startswith("ok:"):
            self.archive_label.setText(f"Kuruldu ({error[3:]}): {tka_local.folder()}")
            self._open_archive()   # same last step as the README: the site opens in the browser
        else:
            self.archive_label.setText(f"Kurulamadı: {error}")

    def _open_archive(self):
        QDesktopServices.openUrl(QUrl(tka_local.serve()))

    def _refresh_versions(self):
        custom = self.s.ytdlpPath

        def work():
            out = {}
            for tool, loc in (("yt-dlp", lambda: vd.locate_ytdlp(custom)), ("ffmpeg", vd.locate_ffmpeg), ("deno", vd.locate_deno)):
                p = loc()
                out[tool] = (vd.tool_version(p) if p else None, p)
            self.versions_ready.emit(out)
        threading.Thread(target=work, daemon=True).start()

    def _show_versions(self, out):
        for tool, (ver, path) in out.items():
            lbl = self.tool_labels[tool]
            if ver:
                short = ver.replace("ffmpeg version ", "").split(" Copyright")[0]
                lbl.setText(short[:40])
                lbl.setToolTip(path)
            else:
                lbl.setText(_("Not installed"))

    def _install(self, tool):
        inst = self.ctx.installer
        if inst.busy:
            return
        for b in self.tool_buttons.values():
            b.setEnabled(False)
        self.tool_progress.show()

        def done(err, version):
            def apply():
                for b in self.tool_buttons.values():
                    b.setEnabled(True)
                self.tool_progress.hide()
                self.tool_msg.setText(inst.message)
                self._refresh_versions()
            main(apply)
        inst.install(tool, done)

    # ---------- Browser ----------

    def _browser(self):
        w = QWidget()
        v = QVBoxLayout(w)
        f = QFormLayout()
        port = QSpinBox(minimum=1024, maximum=65535, value=int(self.s.serverPort))
        port.editingFinished.connect(lambda: setattr(self.s, "serverPort", port.value()))
        f.addRow(_("Bridge port:"), port)
        self.bridge_status = QLabel()
        f.addRow(_("Bridge:"), self.bridge_status)
        v.addLayout(f)

        installed = set(browser.installed_browsers())
        self.conn_labels = {}
        for kind, info in browser.BROWSERS.items():
            box = QGroupBox(info["name"] + ("" if kind in installed else "  " + _("(not found)")))
            g = QVBoxLayout(box)
            status = QLabel()
            self.conn_labels[kind] = status
            g.addWidget(status)
            if kind == "firefox":
                steps = _("Click “Install permanent add-on” and allow it in Firefox. It stays after a restart and updates itself.\n"
                          "If Firefox only downloads the file: about:addons ▸ gear ▸ Install Add-on From File….\n"
                          "The other buttons are for a temporary test copy, which Firefox removes when it quits.")
            else:
                steps = _("1. “Prepare files” copies the extension to a folder and opens it.\n"
                          "2. “Open extensions page” opens {0}.\n"
                          "3. Turn on “Developer mode”, click “Load unpacked” and choose the opened folder.").format(info["page"])
            lbl = QLabel(steps)
            lbl.setWordWrap(True)
            g.addWidget(lbl)
            row = QHBoxLayout()
            if kind == "firefox":
                b0 = QPushButton(_("Install permanent add-on"))
                b0.clicked.connect(lambda _c=False: self._install_firefox_addon())
                b0.setEnabled(kind in installed)
                row.addWidget(b0)
            b1 = QPushButton(_("Prepare files"))
            b1.clicked.connect(lambda _c=False, k=kind: self._prepare(k))
            b2 = QPushButton(_("Open Firefox") if kind == "firefox" else _("Open extensions page"))
            b2.clicked.connect(lambda _c=False, k=kind: self._open_page(k))
            b2.setEnabled(kind in installed)
            b3 = QPushButton(_("Copy address"))
            b3.clicked.connect(lambda _c=False, k=kind: QGuiApplication.clipboard().setText(browser.BROWSERS[k]["page"]))
            for b in (b1, b2, b3):
                row.addWidget(b)
            row.addStretch()
            g.addLayout(row)
            v.addWidget(box)
        v.addStretch()
        self._tick()
        return w

    def _prepare(self, kind):
        try:
            folder = browser.prepare_files(kind)
            nativehost.register(self.s)
            browser.reveal(folder)
        except Exception as e:
            QMessageBox.warning(self, _("Browser"), str(e))

    def _install_firefox_addon(self):
        try:
            nativehost.register(self.s)
        except Exception as e:
            QMessageBox.warning(self, _("Browser"), str(e))
            return
        if not browser.open_signed_firefox_addon():
            QMessageBox.warning(self, _("Browser"), _("Firefox could not be opened."))

    def _open_page(self, kind):
        page = browser.BROWSERS[kind]["page"]
        if not browser.files_prepared(kind):
            try:
                browser.prepare_files(kind)   # no Explorer window here: it would take the focus from the browser
                nativehost.register(self.s)
            except Exception as e:
                QMessageBox.warning(self, _("Browser"), str(e))
                return
        QGuiApplication.clipboard().setText(page)
        btn = self.sender()
        if btn:
            btn.setEnabled(False)

        def work():
            ok = browser.open_extensions_page(kind)

            def done():
                if btn:
                    btn.setEnabled(True)
                if not ok:
                    QMessageBox.information(self, _("Browser"), _(
                        "The browser does not allow other programs to open {0} directly. The address is on the clipboard: "
                        "click the browser's address bar, press Ctrl+V and Enter.").format(page))
            main(done)
        threading.Thread(target=work, daemon=True).start()

    def _tick(self):
        # The tray menu can change these while the window is open.
        if hasattr(self, "after_combo") and self.after_combo.currentData() != self.s.afterDone:
            self.after_combo.setCurrentIndex(max(0, self.after_combo.findData(self.s.afterDone)))
        if hasattr(self, "speed_spin") and not self.speed_spin.hasFocus() \
                and round(self.speed_spin.value() * 1024) != int(self.s.speedLimitKB or 0):
            self.speed_spin.blockSignals(True)
            self.speed_spin.setValue(int(self.s.speedLimitKB or 0) / 1024)
            self.speed_spin.blockSignals(False)
        srv = self.ctx.server
        if hasattr(self, "bridge_status"):
            self.bridge_status.setText(srv.status_text)
        for kind, lbl in getattr(self, "conn_labels", {}).items():
            if srv.is_extension_connected(kind):
                lbl.setText("🟢 " + _("Extension connected"))
            elif browser.files_prepared(kind):
                lbl.setText("🟡 " + _("Files prepared — waiting for the extension"))
            else:
                lbl.setText("⚪ " + _("Not set up"))
        if hasattr(self, "wasm_label"):
            ready = any((browser.plugin_folder(kind) / "vendor" / "ffmpeg-core.wasm").is_file()
                        for kind in browser.BROWSERS)
            self.wasm_label.setText(_("Prepared in extension") if ready else _("Prepare the browser extension"))
        if self.ctx.installer.busy:
            self.tool_progress.setValue(int(self.ctx.installer.progress * 1000))
            self.tool_msg.setText(self.ctx.installer.message)
