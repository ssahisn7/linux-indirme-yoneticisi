"""Application wiring: single instance, tray icon, clipboard watcher, notifications, first-run setup."""
import re
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QCheckBox, QMenu, QMessageBox, QSystemTrayIcon

from . import APP_NAME, VERSION, captypes, nativehost, paths, securedns, updater
from .i18n import _
from .scheduler import AFTER_DONE_LABELS, Scheduler
from .segmented import limiter
from .server import ServerController
from .settings import Settings
from .store import DownloadStore, NewDownloadRequest, fmt_size, init_main_invoker
from .seasons import SeasonQueue
from .animecix import AnimecixQueue
from .migurdex import Migurdex
from .anizium_lookup import AniziumLookup
from .animelist import AnimeList
from . import tka_local
from .ui.season_dialog import SeasonDialog
from .ui.animelist_dialog import AnimeListDialog
from .ui.animecix_dialog import AnimecixDialog, TurkanimeDialog
from .tools import ToolInstaller
from .ui.dialogs import DownloadWindowManager
from .ui.grabber_dialog import GrabberDialog
from .ui.main_window import MainWindow
from .ui.settings_dialog import SITES_TAB, SettingsDialog
from .ui.update_dialog import UpdateController
from .ui.widgets import bring_to_front, fmt_speed

INSTANCE_KEY = "linux-download-manager-instance"


def receive_instance_request(connection, show_window):
    data = bytearray()
    def read():
        data.extend(bytes(connection.readAll()))
        if data in (b"show", b"bg") or not any(command.startswith(data) for command in (b"show", b"bg")):
            connection.readyRead.disconnect(read)
            if data == b"show":
                show_window()
            connection.disconnectFromServer()
    connection.readyRead.connect(read)
    connection.disconnected.connect(connection.deleteLater)
    read()  # readyRead may have fired before the pending connection was accepted.

SPEED_PRESETS_KB = [0, 256, 512, 1024, 2048, 5120, 10240]


def speed_limit_label(kb):
    if kb <= 0:
        return _("Unlimited")
    return f"{kb // 1024} MB/s" if kb % 1024 == 0 else f"{kb} KB/s"

VIDEO_HOSTS = ["youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "twitter.com", "x.com", "instagram.com",
               "tiktok.com", "twitch.tv", "facebook.com", "reddit.com", "bilibili.com"]


def icon_path():
    for p in (paths.resource_dir() / "assets" / "icon.png", paths.app_dir() / "assets" / "icon.png",
              paths.app_dir().parent / "docs" / "icon.png"):
        if p.exists():
            return str(p)
    return None


class AppContext:
    def __init__(self, app, settings, background):
        self.app = app
        self.settings = settings
        self.quitting = False
        self._tray_hinted = False
        self.icon = QIcon(icon_path()) if icon_path() else app.style().standardIcon(app.style().StandardPixmap.SP_ArrowDown)
        app.setWindowIcon(self.icon)

        securedns.set_enabled(settings.secureDns)
        settings.on_change(lambda k, v: k == "secureDns" and securedns.set_enabled(v))
        init_main_invoker()
        self.installer = ToolInstaller()
        self.store = DownloadStore(settings, self.installer)
        self.seasons = SeasonQueue(self.store)
        self.store.season_queue = self.seasons
        # Migurdex's sites: the chain's last stop, for episodes and series the others lack (or have under 1080p)
        migurdex = Migurdex(settings, paths.data_dir() / "migurdex.json")
        self.store.animecix_queue = self.animecix = AnimecixQueue(self.store, paths.data_dir() / "animecix.json",
                                                                  migurdex=migurdex)
        if settings.animeFeatures and tka_local.installed():   # the TürkAnime archive (Ayarlar ▸ Anime Siteleri) is up while the app is
            tka_local.serve()
        settings.on_change(lambda k, v: k == "animeFeatures" and v and tka_local.installed() and tka_local.serve())
        self.windows = DownloadWindowManager(self.store)
        self.server = ServerController(self.store, settings)
        self.server.seasons = self.seasons
        # TürkAnime under the quality floor: Anizium is asked first, through the extension (anizium_lookup.py)
        self.server.anizium = self.animecix.anizium = AniziumLookup(self.seasons)
        # Anime listesi (animelist.py): a list of series downloaded from Anizium one after another
        self.animelist = AnimeList(self.seasons, self.server.anizium, settings)
        self.animelist.sites = self.animecix   # AnimeciX / TürkAnime for series Anizium lacks
        self.animelist.migurdex = migurdex
        self.store.animelist = self.animelist   # scheduler.has_work(): the list goes on with its next series
        limiter.set_rate(int(settings.speedLimitKB or 0) * 1024)
        settings.on_change(lambda k, v: k == "speedLimitKB" and limiter.set_rate(int(v or 0) * 1024))
        self.scheduler = Scheduler(self.store, settings)
        self.scheduler.when_done.connect(self._when_done)
        self.seasons.changed.connect(self.scheduler._check_done)
        self.seasons.completed.connect(self._on_season_completed)
        self.animelist.notice.connect(lambda text: self.settings.notifyOnComplete and
                                      self.tray.showMessage("Anime listesi", text, QSystemTrayIcon.Information, 8000))
        self.window = MainWindow(self)
        self._settings_dialog = None
        self._grabbers = []
        self.seasons.preview_requested.connect(lambda data: QTimer.singleShot(0, lambda: self.show_seasons(data)))
        self.server.animecix_requested.connect(lambda data: QTimer.singleShot(0, lambda: self.show_animecix(data)))
        app.aboutToQuit.connect(self.seasons.shutdown)
        app.aboutToQuit.connect(self.animecix.migurdex.close)

        self.store.item_added.connect(self._on_added)
        self.store.item_completed.connect(self._on_completed)
        self.store.handoff_failed.connect(self._on_handoff_failed)
        self.store.disk_changed.connect(self._on_disk_changed)
        self.seasons.handoff_failed.connect(self._on_handoff_failed)
        self.store.deno_prompt.connect(self._deno_prompt)
        self.store.grab_requested.connect(lambda data: QTimer.singleShot(0, lambda: self.show_grabber(data)))

        self._build_tray()
        self._asked_urls = []
        self._clip_prompting = False
        QGuiApplication.clipboard().dataChanged.connect(self._clipboard_changed)

        try:
            nativehost.register(settings)
        except OSError:
            pass
        if settings.launchAtLogin:
            try:
                nativehost.set_launch_at_login(True, settings.startInTray)   # keeps the path current if the app moved
            except OSError:
                pass

        # A manual launch always shows the window; autostart and the browser's native host pass --background.
        # Without a notification-area icon (GNOME needs the AppIndicator extension) the window is the only way back.
        if not background or not settings.onboardingDone or not QSystemTrayIcon.isSystemTrayAvailable():
            self.window.show_window()
        if not settings.onboardingDone:
            QTimer.singleShot(400, self._first_run)
        if self.store.load_notice:
            QTimer.singleShot(1000, lambda: self.tray.showMessage(APP_NAME, self.store.load_notice,
                                                                  QSystemTrayIcon.Warning, 15000))
        self.updates = UpdateController(self)   # in-app update (updater.py); needs the tray and the window
        QTimer.singleShot(1500, self.updates.resume_after_update)

    # ---------- tray ----------

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self.icon)
        m = QMenu()
        m.addAction(_("Open Linux Download Manager"), self.window.show_window)
        m.addAction(_("Add URL…"), lambda: self.window.add_dialog())
        m.addAction(_("Site Grabber…"), lambda: self.show_grabber())
        m.addSeparator()
        m.addAction(_("Resume All"), self.store.resume_all)
        m.addAction(_("Pause All"), self.store.pause_all)
        m.addSeparator()
        m.addMenu(self.speed_menu())
        m.addMenu(self.after_done_menu())
        m.addSeparator()
        m.addAction(_("Settings"), lambda: self.show_settings())
        m.addSeparator()
        m.addAction(_("Quit"), self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) and self.window.show_window())
        self.tray.setToolTip(APP_NAME)
        self.tray.show()
        self.store.changed.connect(self._update_tray)

    def _update_tray(self):
        n = self.store.active_count
        tip = APP_NAME
        if n:
            p = self.store.overall_progress
            tip += "\n" + _("{0} active").format(n)
            if p is not None:
                tip += f" · {p * 100:.0f}%"
            if self.store.total_speed > 0:
                tip += " · " + fmt_speed(self.store.total_speed)
        self.tray.setToolTip(tip)

    # ---------- speed limit / when done menus (tray and main window) ----------

    def speed_menu(self, parent=None):
        menu = QMenu(_("Speed Limit"), parent)

        def fill():
            menu.clear()
            group = QActionGroup(menu)
            cur = int(self.settings.speedLimitKB or 0)
            presets = SPEED_PRESETS_KB if cur in SPEED_PRESETS_KB else SPEED_PRESETS_KB + [cur]
            for kb in presets:
                a = menu.addAction(speed_limit_label(kb))
                a.setCheckable(True)
                a.setChecked(kb == cur)
                group.addAction(a)
                a.triggered.connect(lambda _c=False, v=kb: setattr(self.settings, "speedLimitKB", v))
            menu.addSeparator()
            menu.addAction(_("Custom…"), lambda: self.show_settings(tab=1))
        menu.aboutToShow.connect(fill)
        fill()
        return menu

    def after_done_menu(self, parent=None):
        menu = QMenu(_("When Downloads Finish"), parent)

        def fill():
            menu.clear()
            group = QActionGroup(menu)
            for key, label in AFTER_DONE_LABELS:
                a = menu.addAction(_(label))
                a.setCheckable(True)
                a.setChecked(self.settings.afterDone == key)
                group.addAction(a)
                a.triggered.connect(lambda _c=False, k=key: setattr(self.settings, "afterDone", k))
        menu.aboutToShow.connect(fill)
        fill()
        return menu

    def _when_done(self, action):
        """Cancellable countdown before the one-shot action that the scheduler raised."""
        seconds = [10 if action == "quit" else 60]
        texts = {"quit": _("All downloads are finished. The app quits in {0} s."),
                 "sleep": _("All downloads are finished. The computer goes to sleep in {0} s."),
                 "shutdown": _("All downloads are finished. The computer shuts down in {0} s.")}
        box = QMessageBox(self.window)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Warning)
        box.setText(texts[action].format(seconds[0]))
        now = box.addButton(_("Now"), QMessageBox.AcceptRole)
        box.addButton(_("Cancel"), QMessageBox.RejectRole)
        timer = QTimer(box)
        timer.setInterval(1000)

        def tick():
            seconds[0] -= 1
            box.setText(texts[action].format(seconds[0]))
            if seconds[0] <= 0:
                timer.stop()
                box.setProperty("expired", True)
                box.done(0)
        timer.timeout.connect(tick)
        timer.start()
        self.window.show_window()
        box.exec()
        timer.stop()
        if not (box.clickedButton() is now or box.property("expired")):
            return
        if self.scheduler.has_work():        # a new download arrived during the countdown
            return
        self.store.save()
        if action == "quit":
            self.quit()
        else:
            Scheduler.run_action(action)

    def show_seasons(self, data=None):
        d = SeasonDialog(self.seasons, self.settings, data)
        d.sites_requested.connect(lambda: self.show_settings(SITES_TAB))
        d.setWindowIcon(self.icon)
        d.setAttribute(Qt.WA_DeleteOnClose)
        self._grabbers.append(d)
        d.destroyed.connect(lambda *_a, d=d: d in self._grabbers and self._grabbers.remove(d))
        bring_to_front(d)

    def show_animelist(self):
        d = next((w for w in self._grabbers if isinstance(w, AnimeListDialog)), None)
        if d is None:
            d = AnimeListDialog(self.animelist, self.settings)
            d.setWindowIcon(self.icon)
            d.setAttribute(Qt.WA_DeleteOnClose)
            self._grabbers.append(d)
            d.destroyed.connect(lambda *_a, d=d: d in self._grabbers and self._grabbers.remove(d))
        bring_to_front(d)

    def show_animecix(self, data):
        dialog = TurkanimeDialog if data.get("site") == "turkanime" else AnimecixDialog
        d = dialog(self.animecix, self.settings, data["url"], data.get("title", ""))
        # show progress right away (user, 2026-11-01); an already open Sezonlar window is reused
        d.queued.connect(lambda: bring_to_front(next((w for w in self._grabbers if isinstance(w, SeasonDialog)), None))
                         if any(isinstance(w, SeasonDialog) for w in self._grabbers) else self.show_seasons())
        d.setWindowIcon(self.icon)
        d.setAttribute(Qt.WA_DeleteOnClose)
        self._grabbers.append(d)
        d.destroyed.connect(lambda *_a, d=d: d in self._grabbers and self._grabbers.remove(d))
        bring_to_front(d)

    def show_grabber(self, data=None):
        data = data or {}
        d = GrabberDialog(self.store, None, page_url=data.get("pageUrl", ""), title=data.get("title", ""),
                          links=data.get("links"), user_agent=data.get("userAgent"),
                          cookie_header=data.get("cookieHeader"))
        d.setWindowIcon(self.icon)
        d.setAttribute(Qt.WA_DeleteOnClose)
        self._grabbers.append(d)
        d.destroyed.connect(lambda *_a, d=d: d in self._grabbers and self._grabbers.remove(d))
        bring_to_front(d)

    def tray_hint_once(self):
        if not self._tray_hinted:
            self._tray_hinted = True
            self.tray.showMessage(APP_NAME, _("The app keeps running in the notification area. Right-click the icon to quit."),
                                  QSystemTrayIcon.Information, 4000)

    def show_settings(self, tab=0):
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self, self.window, tab)
            self._settings_dialog.finished.connect(lambda _r: setattr(self, "_settings_dialog", None))
        else:
            self._settings_dialog.tabs.setCurrentIndex(tab)
        self.window.show_window()
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def quit(self):
        self.quitting = True
        self.seasons.shutdown()
        self.store.shutdown()
        self.server.stop()
        self.tray.hide()
        self.app.quit()

    # ---------- store events ----------

    def _on_added(self, id_):
        if self.settings.showDetailOnStart:
            self.windows.show(id_)

    def _on_completed(self, id_):
        it = self.store.get(id_)
        season = self.animecix.finished_season(it) if it else None
        if season and self.settings.notifyOnComplete:   # AnimeciX: one notice per season, none per episode (user, 2026-11-01)
            title, number, done, skipped, size = season
            self.tray.showMessage("Sezon tamamlandı", f"{title} — {number}. sezon\n{done} bölüm indirildi"
                                  + (f" · {fmt_size(size)}" if size else "") + "."
                                  + (f" {skipped} bölüm atlandı." if skipped else ""), QSystemTrayIcon.Information, 8000)
        elif season is None and it and not it.seasonKey and self.settings.notifyOnComplete:
            self.tray.showMessage(_("Download completed"), it.fileName, QSystemTrayIcon.Information, 5000)
        self.windows.did_complete(id_)

    def _on_season_completed(self, job):
        if self.settings.notifyOnComplete:
            result = "Video, altyazı ve softsub hazır." if job["softsub"] else "Video ve altyazılar hazır."
            size = f" · {fmt_size(job['bytes'])}" if job.get("bytes") else ""
            self.tray.showMessage("Sezon tamamlandı", f"{job['title']} — {job['season']}. sezon\n{job['count']} bölüm{size}. {result}",
                                  QSystemTrayIcon.Information, 8000)

    def _on_disk_changed(self):
        disk = self.store.disk
        if disk.paused:
            self.tray.showMessage(_("Not enough disk space"), disk.notice, QSystemTrayIcon.Warning, 10000)
        else:
            self.tray.showMessage(_("Disk space is back"), _("Waiting downloads are starting."),
                                  QSystemTrayIcon.Information, 5000)

    def _on_handoff_failed(self, name, message):
        self.tray.showMessage(_("Could not move to the handoff folder"),
                              f"{name}\n{message}\n" + _("The file stays where it was. Retry with “Move to handoff folder”."),
                              QSystemTrayIcon.Warning, 8000)

    def _deno_prompt(self):
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle(APP_NAME)
        box.setText(_("Install the JavaScript runtime for YouTube?"))
        box.setInformativeText(_("YouTube now requires yt-dlp to run JavaScript (deno) to unlock video streams. Without it, "
                                 "YouTube downloads may fail with errors such as “The page needs to be reloaded” or "
                                 "“n challenge solving failed”.\n\nLinux Download Manager can download deno (~45 MB) from its "
                                 "official GitHub releases and keep it in its own folder."))
        install = box.addButton(_("Install deno"), QMessageBox.AcceptRole)
        box.addButton(_("Not Now"), QMessageBox.RejectRole)
        cb = QCheckBox(_("Don’t ask again"))
        box.setCheckBox(cb)
        self.window.show_window()
        box.exec()
        self.store.deno_answer(box.clickedButton() is install, cb.isChecked())

    # ---------- clipboard ----------

    @staticmethod
    def url_only_content(text):
        lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
        if not lines or len(lines) > 50:
            return None
        urls = []
        for l in lines:
            if " " in l or not re.match(r"^https?://[^/\s]+", l, re.I):
                return None
            if l not in urls:
                urls.append(l)
        return urls

    def _clipboard_changed(self):
        if not self.settings.watchClipboard or self._clip_prompting:
            return
        urls = self.url_only_content(QGuiApplication.clipboard().text())
        if not urls:
            return
        exts = self.settings.capture_extensions
        urls = [u for u in urls if captypes.matches(u, exts) and u not in self._asked_urls]
        if not urls:
            return
        self._asked_urls = (self._asked_urls + urls)[-50:]
        self._clip_prompting = True
        try:
            box = QMessageBox()
            box.setWindowIcon(self.icon)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle(APP_NAME)
            box.setText(_("Download the copied link?") if len(urls) == 1 else _("Download {0} copied links?").format(len(urls)))
            box.setInformativeText("\n".join(urls[:5]) + ("\n…" if len(urls) > 5 else ""))
            yes = box.addButton(_("Download"), QMessageBox.AcceptRole)
            box.addButton(_("Ignore"), QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is yes:
                for u in urls:
                    self.store.add(NewDownloadRequest(url=u))
        finally:
            self._clip_prompting = False

    # ---------- first run ----------

    def _first_run(self):
        self.settings.onboardingDone = True
        box = QMessageBox(self.window)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Information)
        box.setText(_("Welcome to Linux Download Manager {0}").format(VERSION))
        box.setInformativeText(_("To capture browser downloads, add the extension to your browser. "
                                 "Settings ▸ Browser walks you through it for Chrome, Edge, Brave, Opera, Opera GX and Firefox.\n\n"
                                 "To download videos from web pages, install yt-dlp and ffmpeg in Settings ▸ Video."))
        setup = box.addButton(_("Set Up Browser"), QMessageBox.AcceptRole)
        box.addButton(_("Later"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is setup:
            self.show_settings(tab=4)


def run(argv):
    background = "--background" in argv
    updater.wait_for_previous(argv)   # started by an update: the old version still holds the instance lock
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("linux-download-manager")   # Wayland app_id: GNOME takes the dock icon from this .desktop file
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion") if "--fusion" in argv else None

    # Single instance: a second launch asks the first one to show its window (unless started in the background).
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(500):
        sock.write(b"bg" if background else b"show")
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return 0
    QLocalServer.removeServer(INSTANCE_KEY)
    instance = QLocalServer()
    instance.listen(INSTANCE_KEY)

    settings = Settings()
    ctx = AppContext(app, settings, background)

    def incoming():
        c = instance.nextPendingConnection()
        if c is None:
            return

        receive_instance_request(c, ctx.window.show_window)
    instance.newConnection.connect(incoming)
    app.aboutToQuit.connect(lambda: (not ctx.quitting) and ctx.store.shutdown())
    return app.exec()
