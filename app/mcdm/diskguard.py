"""Free-space guard for downloads (standard library only, no Qt).

A new download starts only if the download folder's filesystem keeps diskStopGB free after it (its known size and the
bytes running downloads still write are counted). Once stopped, nothing new starts until more than diskResumeGB is
free, so the queue does not flap at the edge; while waiting, free space is checked every diskCheckSeconds. Running
downloads go back in line below diskCriticalGB and keep their partial files. Levels come from settings.json.
On Linux the messages go to the journal: journalctl -t linux-download-manager -f
"""
import os
import shutil
import sys
import time

from .settings import DEFAULTS

try:
    import syslog
except ImportError:      # Windows: no journal, messages go to stderr
    syslog = None

GB = 1024**3
SUMMARY_EVERY = 30 * 60
IDENT = "linux-download-manager"
KEYS = ("diskStopGB", "diskResumeGB", "diskCriticalGB", "diskCheckSeconds")


def log(text):
    if syslog:
        syslog.openlog(IDENT)
        syslog.syslog(syslog.LOG_NOTICE, text)
    else:
        print(text, file=sys.stderr, flush=True)


def free_bytes(path):
    """Free bytes on the filesystem that holds path (its nearest existing folder)."""
    path = os.path.abspath(path)
    while not os.path.isdir(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return shutil.disk_usage(path).free


def limits(settings):
    """(stop, resume, critical bytes, check seconds); a bad value falls back to its default with a warning."""
    v = {}
    for key in KEYS:
        raw = getattr(settings, key, DEFAULTS[key])
        ok = type(raw) in (int, float) and raw > 0
        if not ok:
            log(f"DISK AYAR: {key}={raw!r} geçersiz; varsayılan {DEFAULTS[key]} kullanılıyor.")
        v[key] = raw if ok else DEFAULTS[key]
    if v["diskResumeGB"] <= v["diskStopGB"]:
        log(f"DISK AYAR: devam eşiği ({v['diskResumeGB']:g} GB) durdurma eşiğinden ({v['diskStopGB']:g} GB) büyük olmalı; "
            f"varsayılanlar kullanılıyor ({DEFAULTS['diskStopGB']} / {DEFAULTS['diskResumeGB']} GB).")
        v["diskStopGB"], v["diskResumeGB"] = DEFAULTS["diskStopGB"], DEFAULTS["diskResumeGB"]
    return v["diskStopGB"] * GB, v["diskResumeGB"] * GB, v["diskCriticalGB"] * GB, v["diskCheckSeconds"]


def held(reserved):
    return f" (süren indirmelerin kalan {reserved / GB:.1f} GB'ı düşüldü)" if reserved else ""


class DiskGuard:
    def __init__(self, settings, on_change=None):
        self.stop, self.resume, self.critical_level, self.every = limits(settings)
        self.on_change = on_change or (lambda: None)   # called when paused flips; the UI warns the user
        self.paused = False
        self.notice = ""          # short text for the status bar while paused
        self.path = None          # folder whose filesystem stopped the queue; checked again while waiting
        self.need = 0             # size of the download that did not fit; the wait ends only once it fits too
        self.checked = self.reported = 0.0

    def reload(self, settings):
        """New levels from the settings window apply at once; a waiting queue checks the disk on the next tick."""
        self.stop, self.resume, self.critical_level, self.every = limits(settings)
        self.checked = 0.0

    def allows(self, path, need=0, reserved=0):
        """Whether a download that still writes `need` bytes may start in path; `reserved` = bytes running ones still
        write. While stopped this is False without a disk check: recheck() decides when the wait ends."""
        if self.paused:
            return False
        free = free_bytes(path) - reserved
        if free - need >= self.stop:
            return True
        size = f", sıradaki dosya {need / GB:.1f} GB" if need else ""
        self._pause(path, f"DISK DURAKLAT: {free / GB:.1f} GB boş{size}{held(reserved)} (eşik {self.stop / GB:g} GB). "
                          "Yeni indirmeler bekletiliyor.", need)
        return False

    def critical(self, path):
        return free_bytes(path) < self.critical_level

    def halt(self, path, running):
        self._pause(path, f"DISK KRİTİK: {free_bytes(path) / GB:.1f} GB boş (kritik eşik {self.critical_level / GB:g} GB). "
                          f"Süren {running} indirme duraklatıldı; yarım dosyalar korunuyor, yer açılınca kaldığı yerden sürer.")

    def full(self, path, name):
        self._pause(path, f"DISK DOLU: {name} yazılamadı (Errno 28, {free_bytes(path) / GB:.1f} GB boş). İndirme yarım "
                          "dosyasıyla duraklatıldı; boş alan devam eşiğini geçince kaldığı yerden sürer.")

    def recheck(self, reserved=0, waiting=0, now=None):
        """While stopped: checks free space every `every` seconds; True once new downloads may start again."""
        if not self.paused:
            return False
        now = time.monotonic() if now is None else now
        if now - self.checked < self.every:
            return False
        self.checked = now
        free = free_bytes(self.path) - reserved
        if free > self.resume and free - self.need >= self.stop:
            self.paused, self.notice = False, ""
            self.on_change()
            log(f"DISK DEVAM: {free / GB:.1f} GB boş (eşik {self.resume / GB:g} GB). İndirmeler sürüyor.")
            return True
        self.notice = self._notice(free)
        if now - self.reported >= SUMMARY_EVERY:
            self.reported = now
            log(f"DISK BEKLE: {free / GB:.1f} GB boş{held(reserved)}; devam için {self.resume / GB:g} GB'ın üstü gerekli. "
                f"{waiting} indirme sırada.")
        return False

    def _notice(self, free):
        where = os.path.splitdrive(os.path.abspath(self.path))[0] or self.path
        return (f"Diskte yer yok ({where}): {max(free, 0) / GB:.1f} GB boş, en az {self.resume / GB:g} GB gerekli. "
                "İndirmeler yer açılınca kendiliğinden başlar.")

    def _pause(self, path, message, need=0):
        was = self.paused
        self.paused, self.path, self.need = True, path, need
        self.checked = self.reported = time.monotonic()
        self.notice = self._notice(free_bytes(path))
        log(message)
        if not was:
            self.on_change()
