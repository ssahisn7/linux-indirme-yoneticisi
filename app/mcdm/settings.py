"""App settings persisted as JSON in the app data folder."""
import json
import os
import threading

from . import paths
from .captypes import DEFAULT_GROUP_IDS, capture_extensions

DEFAULTS = {
    "segmentCount": 8,
    "maxConcurrent": 3,
    "serverPort": 48213,
    "downloadDirectory": "",          # filled with paths.default_download_dir()
    "ytdlpPath": "",
    "videoFormat": "",                # custom -f (overrides pickers when non-empty)
    "videoContainer": "mp4",          # mp4 | mkv | webm | original
    "videoMaxHeight": 1080,           # 0 = best, -1 = audio m4a, -2 = audio mp3
    "autoStart": True,
    "notifyOnComplete": True,
    "showDetailOnStart": True,
    "autoCloseDetail": False,
    "watchClipboard": True,
    "captureGroupIDs": sorted(DEFAULT_GROUP_IDS),
    "customExtensions": "",
    "onboardingDone": False,
    "organizeByCategory": True,
    "startInTray": True,
    "launchAtLogin": False,
    "denoPromptSuppressed": False,
    "chromiumExtensionIDs": [],
    "language": "",                   # "" = system, "en", "tr"
    "secureDns": False,
    "speedLimitKB": 0,                # KB/s for all downloads together, 0 = unlimited
    "scheduleStartEnabled": False,    # resume paused/queued downloads every day at scheduleStartTime
    "scheduleStartTime": "02:00",
    "scheduleStopEnabled": False,     # pause everything every day at scheduleStopTime
    "scheduleStopTime": "08:00",
    "afterDone": "none",
    "deleteFilesOnRemove": True,      # "Remove" also moves the downloaded files to the Recycle Bin              # none | quit | sleep | shutdown — one-shot, reset after it runs
    "completedHandoffDirectory": "",  # "" = off; finished videos (not Softsub jobs) are moved here, see handoff.py
    "seasonDiskRetryMinutes": 15,     # a season stopped for disk space re-checks free space this often, 0 = off
    "diskStopGB": 20,                 # no new download starts below this much free space (see diskguard.py)
    "diskResumeGB": 40,               # ... and once stopped, none starts again until more than this is free
    "diskCriticalGB": 5,              # running downloads go back in line below this, keeping their partial files
    "diskCheckSeconds": 300,          # free-space check interval while downloads wait for space
    "animeFeatures": False,           # anime sites (Sezonlar, Anime listesi, AnimeciX/TürkAnime/Anizium/Migurdex); new installs: off
    "migurdexEnabled": True,          # the chain's last stop: Migurdex's sites (migurdex.py), started on demand
    "migurdexApiPath": "",            # Migurdex.Api executable; empty: ~/.local/share/migurdex/api/Migurdex.Api
    "turkanimeMinHeight": 1080,       # TürkAnime video under this: the alternatives below first, 0 = off (animecix.py)
    "turkanimeAlternatives": "both",  # both / anizium / animecix (Anizium needs the browser open and signed in)
    "turkanimePreferAnizium": True,   # look the series up on Anizium before the archive; found -> the season goes there
    "githubToken": "",                # read-only GitHub token: the private archive copy (tka_local.OWN) and updates
}


class Settings:
    def __init__(self):
        self._file = paths.data_dir() / "settings.json"
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        saved = {}
        try:
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            self._data.update(saved)
        except Exception:
            pass
        # Before 1.7.29 the anime features were always on: an existing install keeps them, a new one starts without.
        if "animeFeatures" not in saved and self._file.exists():
            self._data["animeFeatures"] = True
        if self._data.get("turkanimeToken") and not self._data.get("githubToken"):   # 1.7.12 named it for the archive
            self._data["githubToken"] = self._data["turkanimeToken"]
        self._data.pop("turkanimeToken", None)
        if not self._data.get("downloadDirectory"):
            self._data["downloadDirectory"] = str(paths.default_download_dir())
        self._listeners = []

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return self.__dict__["_data"][name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        with self._lock:
            old = self._data.get(name)
            self._data[name] = value
            self._save()
        if old != value:
            for cb in list(self._listeners):
                cb(name, value)

    def on_change(self, cb):
        self._listeners.append(cb)

    def _save(self):
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        if os.name != "nt":   # holds the GitHub token (githubToken): owner-only, like ~/.ssh files
            os.chmod(tmp, 0o600)
        tmp.replace(self._file)

    @property
    def capture_extensions(self):
        return capture_extensions(set(self.captureGroupIDs), self.customExtensions)

    def ytdlp_format_arguments(self, audio_language="", max_height=None, video_container=None):
        """yt-dlp arguments for the chosen format/quality."""
        container = video_container or self.videoContainer
        custom = (self.videoFormat or "").strip()
        if custom and max_height is None:
            return ["-f", custom, "--merge-output-format", "mkv" if container == "original" else container]
        h = self.videoMaxHeight if max_height is None else max_height
        preferred_audio = f"ba[language^={audio_language}]" if audio_language else "ba"
        if h == -1:
            return ["-f", f"{preferred_audio}/ba/b", "-x", "--audio-format", "m4a", "--audio-quality", "0"]
        if h == -2:
            return ["-f", f"{preferred_audio}/ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
        f = f"[height<={h}]" if h > 0 else ""
        # Resolution first, codec second: YouTube has H.264 only up to 1080p, so preferring avc1 outright would
        # cap "Best" at 1080p. -S picks the highest allowed resolution and, among equal ones, the listed codecs.
        sort = "res" + (f":{h}" if h > 0 else "")
        expr = (f"bv*{f}+{preferred_audio}/" if audio_language else "") + f"bv*{f}+ba/b{f}/b"
        if container == "mp4":
            # H.264 + AAC where available (plays everywhere); higher resolutions are VP9/AV1, kept in an mp4.
            args = ["-S", sort + ",vcodec:h264,acodec:aac", "--merge-output-format", "mp4", "--remux-video", "mp4"]
        elif container == "webm":
            args = ["-S", sort + ",vcodec:vp9,acodec:opus", "--merge-output-format", "webm"]
        elif container == "mkv":
            args = ["-S", sort, "--merge-output-format", "mkv"]
        else:
            args = ["-S", sort]
        return ["-f", expr] + args
