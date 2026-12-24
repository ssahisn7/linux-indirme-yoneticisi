"""In-app update: periodic check, the "Güncelleme var" dialog, install and restart (see updater.py)."""
import json
import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton,
                               QSystemTrayIcon, QVBoxLayout)

from .. import APP_NAME, VERSION, browser, updater

FIRST_CHECK_MS = 30_000
EVERY_MS = 6 * 3600_000
IDLE_POLL_MS = 30_000


def refresh_extension_folders():
    """The browser-plugin folders the user prepared (Ayarlar ▸ Tarayıcı) still hold an older extension after an
    update: rewrite them so the extension's own reload (background.js followAppVersion) gets the new files."""
    for kind in browser.BROWSERS:
        manifest = browser.plugin_folder(kind) / "manifest.json"
        try:
            if json.loads(manifest.read_text(encoding="utf-8")).get("version") != VERSION:
                browser.prepare_files(kind)
        except (OSError, ValueError):
            continue


class UpdateController(QObject):
    found = Signal(object)          # Release or None
    failed = Signal(str)
    progress = Signal(int, int)
    installed = Signal(str)         # "" = ready to restart, else the error
    checked = Signal(str)           # result of a check, for Ayarlar ("Güncel sürüm…", "Yeni sürüm var…", the error)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.release = None
        self.error = ""
        self.busy = False
        self.waiting = False        # "İndirmeler bitince kur"
        self.prepared = None        # what updater.apply() returned, handed to updater.relaunch()
        self.dialog = None
        self.found.connect(self._found)
        self.failed.connect(self._failed)
        self.installed.connect(self._installed)
        self.timer = QTimer(self)
        self.timer.setInterval(EVERY_MS)
        self.timer.timeout.connect(lambda: self.check())
        self.timer.start()
        self.idle = QTimer(self)
        self.idle.setInterval(IDLE_POLL_MS)
        self.idle.timeout.connect(self._install_if_idle)
        QTimer.singleShot(FIRST_CHECK_MS, lambda: self.check())
        try:
            refresh_extension_folders()
        except Exception:   # never in the way of starting the app
            pass

    def token(self):
        return str(getattr(self.ctx.settings, "githubToken", "") or "").strip()

    # ---------- check ----------

    def check(self, manual=False):
        """Background check; every result also goes out as checked(text) for Ayarlar' button."""
        if self.busy:
            return

        def work():
            try:
                rel = updater.check(self.token())
                self.found.emit(rel)
                msg = (f"Yeni sürüm var: {rel.version}" if rel else f"Güncel sürüm kullanılıyor ({VERSION}).")
            except updater.UpdateError as e:
                self.failed.emit(str(e))
                msg = str(e)
            self.checked.emit(msg)
        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _found(self, rel):
        self.error = ""
        new = rel and (not self.release or rel.version != self.release.version)
        self.release = rel
        self.ctx.window.show_update(rel)
        if new and self.ctx.tray.isVisible():
            self.ctx.tray.showMessage(APP_NAME, f"Güncelleme var: {rel.version}", QSystemTrayIcon.Information, 8000)

    def _failed(self, text):
        self.error = text

    # ---------- install ----------

    def show_dialog(self):
        if not self.release:
            return
        if self.dialog is None:
            self.dialog = UpdateDialog(self, self.ctx.window)
        self.dialog.fill()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def install_when_idle(self):
        self.waiting = True
        self.idle.start()
        self._install_if_idle()

    def _install_if_idle(self):
        if self.waiting and not self.busy and not self.ctx.scheduler.has_work():
            self.install()

    def install(self):
        if self.busy or not self.release:
            return
        self.busy, self.waiting = True, False
        self.idle.stop()
        rel, token = self.release, self.token()

        def work():
            try:
                zip_path = updater.download(rel, token, lambda d, t: self.progress.emit(d, t))
                self.prepared = updater.apply(zip_path, rel)
                self.installed.emit("")
            except updater.UpdateError as e:
                self.installed.emit(str(e))
            except Exception as e:   # unexpected: still shown, the running version stays
                self.installed.emit(f"{type(e).__name__}: {e}")
        threading.Thread(target=work, name="update-install", daemon=True).start()

    def _installed(self, error):
        self.busy = False
        if error:
            self.error = error
            if self.dialog:
                self.dialog.show_error(error)
            return
        self.restart()

    def restart(self):
        store = self.ctx.store
        updater.save_resume(i.id for i in store.items if (i.is_active or i.state == "queued") and not i.seasonKey)
        updater.relaunch(self.prepared, background=not self.ctx.window.isVisible())
        self.ctx.quit()

    def resume_after_update(self):
        for id_ in updater.take_resume():
            self.ctx.store.resume(id_)


class UpdateDialog(QDialog):
    def __init__(self, ctl, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setWindowTitle("Güncelleme")
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        self.title = QLabel()
        self.title.setStyleSheet("font-size: 15px; font-weight: 600;")
        v.addWidget(self.title)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMinimumHeight(160)
        v.addWidget(self.notes)
        self.info = QLabel()
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        self.bar = QProgressBar()
        self.bar.hide()
        v.addWidget(self.bar)
        row = QHBoxLayout()
        self.now = QPushButton("Şimdi kur")
        self.later_idle = QPushButton("İndirmeler bitince kur")
        self.later = QPushButton("Sonra")
        for b in (self.now, self.later_idle, self.later):
            row.addWidget(b)
        v.addLayout(row)
        self.now.clicked.connect(self._now)
        self.later_idle.clicked.connect(self._when_idle)
        self.later.clicked.connect(self.hide)
        ctl.progress.connect(self._progress)

    def fill(self):
        rel = self.ctl.release
        self.title.setText(f"Yeni sürüm {rel.version} (şu an {VERSION})")
        self.notes.setPlainText(rel.notes or "Sürüm notu yok.")
        busy = self.ctl.ctx.scheduler.has_work()
        if self.ctl.waiting:
            self.info.setText("İndirmeler bitince kurulacak.")
        else:
            self.info.setText(("Süren indirmeler duraklatılır, uygulama yeniden açılınca kaldığı yerden devam eder. "
                               if busy else "") + "Kurulum birkaç saniye sürer; uygulama kendiliğinden yeniden açılır.")
        self.later_idle.setEnabled(busy and not self.ctl.waiting)
        self.now.setEnabled(not self.ctl.busy)
        self.bar.setVisible(self.ctl.busy)

    def _now(self):
        self._busy()
        self.ctl.install()

    def _when_idle(self):
        self.ctl.install_when_idle()
        if self.ctl.busy:
            self._busy()
        else:
            self.fill()
            self.hide()

    def _busy(self):
        self.now.setEnabled(False)
        self.later_idle.setEnabled(False)
        self.bar.setRange(0, 0)
        self.bar.show()
        self.info.setText("İndiriliyor ve kuruluyor…")

    def _progress(self, done, total):
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        self.info.setText(f"İndiriliyor… {done / 1048576:.1f} MB" + (f" / {total / 1048576:.1f} MB" if total else ""))

    def show_error(self, text):
        self.bar.hide()
        self.info.setText(f"Kurulamadı: {text}\nÇalışan sürüm değişmedi.")
        self.now.setEnabled(True)
        self.later_idle.setEnabled(self.ctl.ctx.scheduler.has_work())
        self.show()
        self.raise_()
