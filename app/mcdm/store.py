"""State of all downloads, the queue and persistence.
Only used on the Qt main thread; background work reports back through `main()`."""
import errno
import json
import mimetypes
import os
import posixpath
import re
import shutil
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit, unquote

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from . import paths
from .i18n import _, category_label
from .logview import failure_hint
from .models import DownloadItem
from .segmented import SegmentedDownloader, unhide_file
from .diskguard import DiskGuard
from .handoff import hand_off, handoff_root
from . import video as vd
from .fastvideo import FastVideoJob
from .system import is_windows, open_path, reveal_path

DEFAULT_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")


class _Invoker(QObject):
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run)

    @Slot(object)
    def _run(self, fn):
        fn()


_invoker = None


def main(fn):
    """Runs fn on the Qt main thread (DispatchQueue.main.async)."""
    _invoker.call.emit(fn)


def init_main_invoker():
    global _invoker
    _invoker = _Invoker()


@dataclass
class NewDownloadRequest:
    url: str
    fileName: Optional[str] = None
    referer: Optional[str] = None
    userAgent: Optional[str] = None
    cookieHeader: Optional[str] = None
    cookies: Optional[list] = None
    kind: str = "file"
    extraHeaders: dict = field(default_factory=dict)
    segments: Optional[int] = None
    subdir: str = ""
    audioLanguage: str = ""
    subtitleLanguages: str = ""
    videoMaxHeight: Optional[int] = None
    videoContainer: str = ""
    audioUrl: str = ""
    directory: str = ""                # internal season queue; never accepted from /download
    seasonKey: str = ""


class DownloadStore(QObject):
    changed = Signal()                  # list or item state changed
    item_added = Signal(str)            # id
    item_completed = Signal(str)        # id
    deno_prompt = Signal()              # UI asks whether to install deno; answer via deno_answer()
    grab_requested = Signal(object)     # browser extension sent a page's links: {"pageUrl", "title", "links", ...}
    handoff_failed = Signal(str, str)   # name, message: a finished file could not be moved to the handoff folder
    disk_changed = Signal()             # the free-space guard stopped or restarted the queue (see diskguard.py)

    def __init__(self, settings, installer):
        super().__init__()
        self.settings = settings
        self.installer = installer
        self.items = []
        self._downloaders = {}
        self._video_jobs = {}
        self._video_phase = {}          # id -> [base, last_downloaded, approx_total]
        self._deno_waiters = []
        self._deno_prompting = False
        self._deno_declined = False
        self._cookieless = set()
        self._no_fast = set()           # videos that fell back to the plain yt-dlp download
        self._fast = set()              # videos currently downloading through FastVideoJob
        self._samples = {}
        self._tick_count = 0
        # Why the last download stopped: "completed" / "failed" (the queue ran out by itself) or "user"
        # (paused, cancelled). The "when done" action only runs after the former.
        self.last_finish_reason = None
        self.disk = DiskGuard(settings, on_change=self.disk_changed.emit)
        self._root = settings.downloadDirectory
        settings.on_change(lambda key, value: key == "downloadDirectory" and self._move_root(value))
        self._store_file = paths.data_dir() / "downloads.json"
        self.load_notice = ""           # what happened to an unreadable downloads.json; app.py shows it once
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.save)
        self._load()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ---------- Queries ----------

    def destination_directory(self, item):
        from .animecix import is_episode   # lazy: animecix imports this module
        # AnimeciX episodes already sit in <Title>/Sezon N (user, 2026-11-01): no Video folder under it
        if not self.settings.organizeByCategory or is_episode(item):
            return item.directory
        return os.path.join(item.directory, category_label(item.category))

    def get(self, id_):
        for it in self.items:
            if it.id == id_:
                return it
        return None

    @property
    def active_count(self):
        return sum(1 for i in self.items if i.is_active)

    @property
    def total_speed(self):
        return sum(i.speed for i in self.items if i.state == "downloading")

    @property
    def overall_progress(self):
        m = [i for i in self.items if i.is_active and i.totalBytes > 0]
        if not m:
            return None
        total = sum(i.totalBytes for i in m)
        got = sum(min(i.receivedBytes, i.totalBytes) for i in m)
        return got / total if total else None

    def _emit(self):
        self.changed.emit()

    # ---------- Adding ----------

    def add(self, req: NewDownloadRequest, start=None, announce=True):
        """start: None = the "Start downloads immediately" setting, False = add paused (e.g. for the scheduler).
        announce: False for batches (site grabber), so no download window opens per file."""
        headers = dict(req.extraHeaders or {})
        if req.referer:
            headers["Referer"] = req.referer
        if (urlsplit(req.url).hostname or "").endswith("mp4upload.com") and "mp4upload.com" not in headers.get("Referer", ""):
            headers["Referer"] = "https://www.mp4upload.com/"   # 403 otherwise, e.g. from the archive page (user, 2026-11-05)
        if req.userAgent:
            headers["User-Agent"] = req.userAgent
        if req.cookieHeader:
            headers["Cookie"] = req.cookieHeader
        headers.setdefault("User-Agent", DEFAULT_USER_AGENT)

        name = req.fileName or file_name_from_url(req.url)
        if req.kind == "video":
            name = vd.host_of(req.url) or "video"
        name = sanitize(name)

        directory = os.path.join(self.settings.downloadDirectory, *req.subdir.split("/")) if req.subdir else self.settings.downloadDirectory
        item = DownloadItem(url=req.url, fileName=name, directory=req.directory or directory, kind=req.kind,
                            seasonKey=req.seasonKey)
        if req.kind == "video":
            video_name = re.sub(r"\.(?:mp4|mkv|webm|mov|m3u8|mpd)$", "", req.fileName or "", flags=re.I)
            item.videoOutputName = sanitize(video_name) if video_name else ""
            item.audioLanguage = req.audioLanguage
            item.subtitleLanguages = req.subtitleLanguages
            item.videoMaxHeight = req.videoMaxHeight
            item.videoContainer = req.videoContainer
            item.audioUrl = req.audioUrl
        item.headers = headers
        item.requestedSegments = req.segments or 0
        if req.kind == "video" and req.cookies:
            item.cookieFile = self._write_cookie_file(req.cookies, item.id)
        os.makedirs(item.directory, exist_ok=True)
        if start is False:
            item.state = "paused"
        self.items.insert(0, item)
        self._schedule_save()
        if start is not False and (start or self.settings.autoStart):
            self.pump_queue()
        self._emit()
        if announce:
            self.item_added.emit(item.id)
        return item

    def add_urls(self, text, kind="file", segments=None):
        for line in text.splitlines():
            s = line.strip()
            if re.match(r"^https?://", s, re.I):
                self.add(NewDownloadRequest(url=s, kind=kind, segments=segments))

    # ---------- Queue ----------

    def pump_queue(self):
        slots = max(0, int(self.settings.maxConcurrent) - self.active_count)
        for item in reversed(list(self.items)):
            if slots <= 0:
                break
            if item.state == "queued":
                if not self.can_start_in(item.directory, remaining(item)):
                    break   # keeps the order: nothing behind it starts while space is short
                self._start_item(item)
                if item.is_active:   # a start that failed at once (no yt-dlp) must not hold up the ones behind it
                    slots -= 1
        self._emit()

    # ---------- Disk space (diskguard.py) ----------

    def can_start_in(self, directory, need=0):
        """Whether a new download that still writes `need` bytes may start in directory now."""
        return self.disk.allows(directory, need, self._reserved())

    def _reserved(self, exclude=None):
        """Bytes the running downloads still write (only those with a known size)."""
        return sum(remaining(i) for i in self.items if i.is_active and i is not exclude)

    def _check_disk(self):
        """Every 5 s: below the critical level running downloads go back in line; a stopped queue starts again
        once enough space is back."""
        running = [i for i in self.items if i.is_active]
        low = next((i for i in running if self.disk.critical(i.directory)), None)
        if low:
            self.disk.halt(low.directory, len(running))   # first, so pausing them starts nothing that is queued
            for it in running:
                self._wait_for_disk(it)
        elif self.disk.recheck(self._reserved(), sum(i.state == "queued" for i in self.items)):
            self.pump_queue()

    def _move_root(self, new):
        """Download folder changed: waiting downloads that wrote nothing yet move to it (subfolders kept), and a
        queue stopped for space checks the new folder's disk at once. Started or season downloads stay put."""
        old, self._root = self._root, new
        if not new or not old:
            return
        for it in self.items:
            if it.state not in ("queued", "paused") or it.receivedBytes or it.videoResume or it.seasonKey:
                continue
            try:
                rel = os.path.relpath(it.directory, old)
            except ValueError:   # another drive
                continue
            if rel != ".." and not rel.startswith(".." + os.sep):
                it.directory = os.path.normpath(os.path.join(new, rel))
        if self.disk.paused:
            self.disk.path, self.disk.need, self.disk.checked = new, 0, 0.0
        self._schedule_save()
        self._emit()

    def _wait_for_disk(self, it):
        """Stops a download and puts it back in line; its partial files stay, so it continues where it stopped."""
        self.pause(it.id)
        it.state = "queued"

    def _wait_for_full_disk(self, it):
        """A write hit ENOSPC: the queue stops first (nothing queued starts into the full disk), then the download
        waits in line with its partial files instead of failing."""
        self.disk.full(it.directory, it.fileName)
        self._wait_for_disk(it)

    def _start_item(self, item):
        item.url = vd.full_video_url(item.url)
        item.audioUrl = vd.full_video_url(item.audioUrl)
        if item.kind == "video":
            self._start_video(item)
        else:
            self._start_file(item)

    def _start_file(self, item):
        resumable = (item.supportsRanges and item.totalBytes > 0 and item.segments
                     and os.path.exists(item.part_path))
        dl = SegmentedDownloader(
            item.url, item.headers, item.part_path,
            item.requestedSegments if item.requestedSegments > 0 else self.settings.segmentCount,
            resume_segments=item.segments if resumable else None,
            resume_total=item.totalBytes if resumable else -1)
        id_ = item.id

        def current():
            return self._downloaders.get(id_) is dl

        def on_probe(p):
            main(lambda: current() and self._handle_probe(id_, p))

        def on_progress(received, segs):
            def apply():
                if not current():
                    return
                it = self.get(id_)
                if it:
                    if received > it.receivedBytes:
                        it.stage = ""   # data arrives again: the wait / retry message is over
                    it.receivedBytes = received
                    it.segments = segs
                    if it.state == "probing":
                        it.state = "downloading"
            main(apply)

        def on_finish(err):
            main(lambda: current() and self._handle_finish(id_, err))

        def on_status(text):   # HTTP 429/503 waits and retries: without it the row looked stuck for minutes
            def apply():
                it = self.get(id_)
                if it and current():
                    it.stage = text
            main(apply)

        dl.on_probe, dl.on_progress, dl.on_finish, dl.on_status = on_probe, on_progress, on_finish, on_status
        self._downloaders[id_] = dl
        item.stage = ""
        item.state = "downloading" if resumable else "probing"
        item.errorMessage = None
        item.speed = 0
        if not resumable:
            item.receivedBytes = 0
            item.segments = []
        dl.start()

    def _handle_probe(self, id_, p):
        item = self.get(id_)
        if not item:
            return
        item.totalBytes = p.total
        item.supportsRanges = p.supports_ranges
        item.state = "downloading"
        from .animecix import is_episode
        if is_episode(item):
            pass   # keep "<Title> - S01E02.mp4": OK.ru sends a bare number as its file name
        elif p.suggested_name:
            item.fileName = sanitize(p.suggested_name)
        elif p.final_url and p.final_url != item.url and item.fileName == sanitize(file_name_from_url(item.url)):
            candidate = file_name_from_url(p.final_url)
            if posixpath.splitext(candidate)[1]:
                item.fileName = sanitize(candidate)
        if not os.path.splitext(item.fileName)[1] and p.content_type:
            ext = mimetypes.guess_extension(p.content_type)
            if ext and ext != ".bin":
                item.fileName += ext
        if not self.disk.allows(item.directory, remaining(item), self._reserved(exclude=item)):
            self._wait_for_disk(item)   # its size is known now and does not fit: back in line, keeping what is on disk
        self._emit()

    def _handle_finish(self, id_, err):
        self._downloaders.pop(id_, None)
        item = self.get(id_)
        if item:
            if err is None:
                dest_dir = self.destination_directory(item)
                try:
                    os.makedirs(dest_dir, exist_ok=True)
                    # sanitize again: a content-type extension was added, or an older version saved a longer name
                    dest = unique_destination(os.path.join(dest_dir, sanitize(item.fileName)))
                    shutil.move(item.part_path, dest)
                    unhide_file(dest)
                    dest = _normalize_subtitle_file(dest)
                    apply_mark_of_the_web(dest, item.url)
                    item.fileName = os.path.basename(dest)
                    item.finalPath = dest
                    item.state = "completed"
                    item.completedAt = time.time()
                    item.speed = 0
                    self.last_finish_reason = "completed"
                    if item.totalBytes <= 0:
                        item.totalBytes = item.receivedBytes
                    self.hand_off_item(item)
                    self.item_completed.emit(id_)
                except OSError as e:
                    item.state = "failed"
                    item.errorMessage = str(e)
            elif item.state not in ("paused", "cancelled") and disk_full(err):
                self._wait_for_full_disk(item)
            elif item.state not in ("paused", "cancelled"):
                item.state = "failed"
                item.errorMessage = str(err)
                item.speed = 0
                self.last_finish_reason = "failed"
        self._schedule_save()
        self.pump_queue()

    # ---------- Video (yt-dlp) ----------

    def _start_video(self, item):
        id_ = item.id
        out_dir = self.destination_directory(item)
        plain_part = os.path.join(out_dir, os.path.basename(item.fileName) + ".part")
        if os.path.isfile(plain_part) and os.path.getsize(plain_part) > 0:
            # Older releases may already have fallen back; keep continuing their contiguous .part.
            self._no_fast.add(id_)
        exe = vd.locate_ytdlp(self.settings.ytdlpPath)
        if not exe:
            item.state = "failed"
            item.errorMessage = _("yt-dlp not found. Use “Install yt-dlp” in Settings ▸ Video.")
            return
        if (vd.is_youtube(item.url) and not vd.locate_deno()
                and not self.settings.denoPromptSuppressed and not self._deno_declined):
            item.state = "downloading"
            item.errorMessage = None
            item.speed = 0
            item.stage = _("Waiting for the JavaScript runtime (deno)…")
            if id_ not in self._deno_waiters:
                self._deno_waiters.append(id_)
            if not self._deno_prompting:
                self._deno_prompting = True
                main(self.deno_prompt.emit)
            return
        height = self.settings.videoMaxHeight if item.videoMaxHeight is None else item.videoMaxHeight
        if item.audioUrl and height < 0:
            item.url, item.audioUrl = item.audioUrl, ""     # audio only: yt-dlp extracts it from the audio track
        if item.audioUrl or (height >= 0 and not item.subtitleLanguages and id_ not in self._no_fast
                             and not vd.is_instagram_cdn(item.url)):
            self._start_fast_video(item, exe)
            return
        use_cookies = id_ not in self._cookieless
        item.state = "downloading"
        item.errorMessage = None
        item.receivedBytes = 0
        item.speed = 0
        item.totalBytes = -1
        item.stage = _("Fetching video information…")
        if use_cookies:
            item.log = ""   # keep the failed attempt's output visible above the retry
        out_dir = self.destination_directory(item)
        os.makedirs(out_dir, exist_ok=True)
        self._video_phase[id_] = [0, 0, -1]

        def on_progress(p):
            def apply():
                it = self.get(id_)
                ph = self._video_phase.get(id_)
                if not it or ph is None:
                    return
                if p.downloaded < ph[1]:
                    ph[0] += ph[1]           # new file started
                ph[1] = p.downloaded
                received = ph[0] + p.downloaded
                it.receivedBytes = received
                phase_total = ph[0] + p.total if p.total > 0 else -1
                it.totalBytes = max(ph[2], phase_total, received)
                it.speed = p.speed
            main(apply)

        def on_line(line):
            def apply():
                it = self.get(id_)
                if not it:
                    return
                it.log = (it.log + line + "\n")[-6000:]
                st = vd.stage_for(line, fmt_size)
                if st:
                    it.stage = st
                if line.startswith("MCFMT|"):
                    parts = line.split("|")
                    try:
                        n = float(parts[5])
                    except (IndexError, ValueError):
                        n = 0
                    if n > 0:
                        ph = self._video_phase.get(id_)
                        if ph is not None:
                            ph[2] = int(n)
                        if it.totalBytes < n:
                            it.totalBytes = int(n)
                if "Destination: " in line:
                    # Show the final title; strip yt-dlp's intermediate ".f137" format suffix.
                    name = os.path.basename(line.split("Destination: ", 1)[1])
                    it.fileName = re.sub(r"\.f[0-9]+[-a-z0-9]*(?=\.[a-z0-9]+$)", "", name)
                if line.startswith('[Merger] Merging formats into "'):
                    q1, q2 = line.find('"'), line.rfind('"')
                    if q1 < q2:
                        it.fileName = os.path.basename(line[q1 + 1:q2])
            main(apply)

        def on_finish(err, path):
            # only the current job: a killed one reporting after a quick pause + resume failed the new download
            main(lambda: self._video_jobs.get(id_) is job and self._handle_video_finish(id_, err, path))

        try:
            format_args = self.settings.ytdlp_format_arguments(item.audioLanguage, item.videoMaxHeight, item.videoContainer)
            if item.subtitleLanguages:
                format_args += ["--write-subs", "--sub-langs", item.subtitleLanguages]
            job = vd.VideoJob(exe, item.url, out_dir, format_args, item.headers,
                              item.cookieFile, use_cookies, on_progress, on_line, on_finish,
                              output_name=item.videoOutputName, item_id=id_, fragment_connections=item.requestedSegments or 4)
        except OSError as e:
            item.state = "failed"
            item.errorMessage = str(e)
            return
        self._video_jobs[id_] = job

    def _start_fast_video(self, item, exe):
        """Video and audio over N connections each (see fastvideo.py); falls back to plain yt-dlp."""
        id_ = item.id
        item.state = "downloading"
        item.errorMessage = None
        item.receivedBytes = 0
        item.speed = 0
        item.totalBytes = -1
        item.segments = []
        item.log = ""
        resume = item.videoResume
        item.stage = _("Fetching video information…")
        out_dir = self.destination_directory(item)
        os.makedirs(out_dir, exist_ok=True)
        segments = item.requestedSegments if item.requestedSegments > 0 else self.settings.segmentCount

        def current():
            return self._video_jobs.get(id_) is job

        def on_stage(text):
            def apply():
                it = self.get(id_)
                if it and current():
                    it.stage = text
            main(apply)

        def on_progress(received, total, segs, resume_state):
            def apply():
                it = self.get(id_)
                if it and current():
                    it.receivedBytes, it.totalBytes, it.segments = received, total, segs
                    it.videoResume = resume_state
            main(apply)

        def on_line(line):
            def apply():
                it = self.get(id_)
                if not it or not current():
                    return
                it.log = (it.log + line + "\n")[-6000:]
                if line.startswith("MCFMT|"):
                    st = vd.stage_for(line, fmt_size)
                    if st:
                        it.log += st + "\n"
                if "Destination: " in line:
                    it.fileName = os.path.basename(line.split("Destination: ", 1)[1])
            main(apply)

        def on_finish(path):
            def apply():
                if current():
                    self._fast.discard(id_)
                    self._handle_video_finish(id_, None, path)
            main(apply)

        def on_fallback(reason):
            def apply():
                it = self.get(id_)
                if not current() or not it or it.state != "downloading":
                    return
                if it.audioUrl:
                    # yt-dlp would only fetch the silent video track; a fresh capture gives new signed URLs.
                    self._fast.discard(id_)
                    self._handle_video_finish(id_, Exception(reason), None)
                    return
                self._video_jobs.pop(id_, None)
                self._fast.discard(id_)
                self._no_fast.add(id_)
                it.videoResume = None
                it.log += _("→ Multi-connection download not possible; using yt-dlp directly…") + "\n"
                saved = it.log
                self._start_video(it)
                it.log = saved + it.log
                self._emit()
            main(apply)

        def on_failure(reason):
            def apply():
                it = self.get(id_)
                if current() and it and it.state == "downloading":
                    it.log += "→ Kısmi dosyalar diskte tutuldu. Sürdür, sunucu destekliyorsa kalan baytları ister; sunucu reddederse dosyanın üzerine yazılmaz.\n"
                    self._fast.discard(id_)
                    self._handle_video_finish(id_, Exception(reason), None)
                    self.save()
            main(apply)

        job = FastVideoJob(exe, item.url, out_dir,
                           self.settings.ytdlp_format_arguments(item.audioLanguage, item.videoMaxHeight, item.videoContainer),
                           item.headers,
                           vd.merged_cookie_file(item.cookieFile) if id_ not in self._cookieless else None,
                           segments, id_, item.videoContainer or self.settings.videoContainer,
                           on_stage, on_progress, on_line, on_finish, on_fallback, resume=resume,
                           output_name=item.videoOutputName, audio_url=item.audioUrl, on_failure=on_failure)
        self._video_jobs[id_] = job
        self._fast.add(id_)

    def _handle_video_finish(self, id_, err, path):
        self._video_jobs.pop(id_, None)
        self._video_phase.pop(id_, None)
        item = self.get(id_)
        if not item or item.state != "downloading":   # user paused / cancelled
            return
        if err is None:
            item.state = "completed"
            item.completedAt = time.time()
            item.speed = 0
            item.videoResume = None
            self.last_finish_reason = "completed"
            if path:
                # Downloaded under a per-item name so same-titled videos never share a file; now take the clean name.
                tag = f" [{id_}]"
                base = vd.name_with_media_extension(path)
                from .animecix import _OWN   # lazy: animecix imports this module
                if id_ in _OWN and item.videoOutputName:
                    # an anime-site episode (Migurdex m3u8): "<Dizi> - S01E01.mp4" like the others; yt-dlp's
                    # " [master.m3u8?t=…]" id would break the season layout and the Drive names
                    want = vd.short_name(item.videoOutputName) + os.path.splitext(base)[1]
                    if base != want:
                        base, tag = want, None
                if tag is None or tag in base:
                    clean = unique_destination(os.path.join(os.path.dirname(path), base.replace(tag, "") if tag else base))
                    try:
                        os.replace(path, clean)
                        path = clean
                    except OSError:
                        pass
                item.finalPath = path
                item.fileName = os.path.basename(path)
                apply_mark_of_the_web(path, item.url)
                try:
                    size = os.path.getsize(path)
                    item.totalBytes = item.receivedBytes = size
                except OSError:
                    pass
            elif item.totalBytes > 0:
                item.receivedBytes = item.totalBytes
            self.hand_off_item(item)
            self.item_completed.emit(id_)
        else:
            msg = str(err)
            if path:
                item.finalPath = path
            if disk_full(err):
                self._wait_for_full_disk(item)
                return
            if (id_ not in self._cookieless and vd.needs_cookieless_retry(item.url, msg)
                    and item.cookieFile and os.path.isfile(item.cookieFile)):
                self._cookieless.add(id_)
                item.log += _("→ The site rejected the signed-in request; retrying without cookies…") + "\n"
                self._start_video(item)
                self._emit()
                return
            item.state = "failed"
            hint = failure_hint(item.log)
            item.errorMessage = f"{hint} ({msg})" if hint else msg
            item.speed = 0
            self.last_finish_reason = "failed"
        self._schedule_save()
        self.pump_queue()

    def deno_answer(self, install: bool, suppress: bool):
        """Called by the UI after the deno prompt."""
        if suppress:
            self.settings.denoPromptSuppressed = True
        if not install:
            self._deno_declined = True
            self._resume_deno_waiters()
            return
        for id_ in self._deno_waiters:
            it = self.get(id_)
            if it:
                it.stage = _("Installing deno…")

        def done(err, _version):
            def apply():
                if err:
                    self._deno_declined = True   # don't loop on a failing install; Settings ▸ Video can retry
                    for id_ in self._deno_waiters:
                        it = self.get(id_)
                        if it:
                            it.log += _("deno could not be installed: {0}").format(err) + "\n"
                self._resume_deno_waiters()
            main(apply)
        self.installer.install("deno", done)

    def _resume_deno_waiters(self):
        self._deno_prompting = False
        waiting, self._deno_waiters = self._deno_waiters, []
        for id_ in waiting:
            it = self.get(id_)
            if it and it.state == "downloading":
                self._start_video(it)
        self._emit()

    # ---------- Optional handoff of finished videos ----------

    def handoff_pending(self, item):
        """A finished standalone video not yet in the handoff folder. Season files are moved by SeasonQueue."""
        folder = self.settings.completedHandoffDirectory
        return bool(folder and not item.seasonKey and item.state == "completed" and item.category == "video"
                    and item.finalPath and os.path.isfile(item.finalPath)
                    and not _inside(os.path.dirname(item.finalPath), folder))

    def _handoff_target(self, item):
        """An AnimeciX / TürkAnime episode keeps the season layout: <folder>/<Dizi>/Sezon N, like an Anizium season
        (user, 2026-11-30: Amagi Brilliant Park episodes landed loose in the Drive folder); any other video goes to
        the folder itself."""
        from . import animecix   # lazy: animecix imports this module
        root = handoff_root(self.settings.completedHandoffDirectory)
        ep = animecix.episodes([item])
        return os.path.join(root, ep[0][0], f"Sezon {ep[0][1]}") if ep else root

    def hand_off_item(self, item):
        """Moves a finished video to the handoff folder. A failure keeps the file where it is and is reported."""
        if not self.handoff_pending(item):
            return

        def commit(new):
            old = item.finalPath, item.fileName
            item.finalPath, item.fileName = new[0], os.path.basename(new[0])
            try:
                if self.save() is False:
                    raise OSError("İndirme kaydı diske yazılamadı.")
            except Exception:
                item.finalPath, item.fileName = old
                raise

        try:
            leftovers = hand_off([item.finalPath], self._handoff_target(item), commit)
        except Exception as e:
            self.handoff_failed.emit(item.fileName, str(e))
            return
        if leftovers:
            self.handoff_failed.emit(item.fileName, f"Taşındı, ama eski kopya silinemedi: {leftovers[0]}")

    # ---------- User actions ----------

    def pause(self, id_):
        it = self.get(id_)
        if not it or not (it.is_active or it.state == "queued"):
            return
        it.state = "paused"
        it.speed = 0
        self.last_finish_reason = "user"
        # Keep the downloader registered so its final segment report (sent by stop()) is applied.
        if dl := self._downloaders.get(id_):
            dl.stop()
        if job := self._video_jobs.pop(id_, None):
            if isinstance(job, FastVideoJob):
                job.terminate(keep_parts=True)   # it.videoResume points into these .part files
            else:
                job.terminate()
        self._fast.discard(id_)
        self._schedule_save()
        self.pump_queue()

    def resume(self, id_):
        it = self.get(id_)
        if not it or it.state not in ("paused", "failed", "cancelled"):
            return
        it.state = "queued"
        it.errorMessage = None
        self._cookieless.discard(id_)
        self._no_fast.discard(id_)
        self.pump_queue()

    def cancel(self, id_):
        it = self.get(id_)
        if not it:
            return
        if dl := self._downloaders.pop(id_, None):
            dl.stop()
        if job := self._video_jobs.pop(id_, None):
            job.terminate()
        self._fast.discard(id_)
        self._remove_parts(it)
        it.state = "cancelled"
        it.speed = 0
        it.receivedBytes = 0
        it.segments = []
        it.videoResume = None
        self.last_finish_reason = "user"
        self._schedule_save()
        self.pump_queue()

    def remove(self, id_, delete_file=False):
        """Returns an error message when the file could not be moved to the Recycle Bin (it stays listed)."""
        it = self.get(id_)
        if not it:
            return None
        if delete_file and it.finalPath and os.path.exists(it.finalPath):
            err = move_to_recycle_bin(it.finalPath)   # recoverable
            if err:
                return f"{it.fileName}: {err}"
        if dl := self._downloaders.pop(id_, None):
            dl.stop()
        if job := self._video_jobs.pop(id_, None):
            job.terminate()
        self._fast.discard(id_)
        self._remove_parts(it)
        if it.cookieFile:
            _remove_later(it.cookieFile)
        self.items.remove(it)
        self._samples.pop(id_, None)
        self._schedule_save()
        self.pump_queue()
        return None

    def pause_all(self):
        queue = getattr(self, "animecix_queue", None)
        if queue:
            queue.pause_all()   # first: else its next episodes start while the downloads below pause
        self._pause_downloads()

    def _pause_downloads(self):
        seasons = getattr(self, "season_queue", None)
        if seasons and not seasons.closing:
            for j in seasons.jobs:
                if j["state"] not in ("completed", "paused"):
                    seasons.action(j["id"], "pause")
        # queued ones first, or every paused download would start the next one in line
        for it in [i for i in self.items if i.state == "queued"] + [i for i in self.items if i.is_active]:
            self.pause(it.id)

    def resume_all(self):
        queue = getattr(self, "animecix_queue", None)
        if queue:
            queue.resume_all()
        seasons = getattr(self, "season_queue", None)
        if seasons:
            for j in seasons.jobs:
                if j["state"] in ("paused", "failed"):
                    seasons.action(j["id"], "resume")
        for it in [i for i in self.items if i.state in ("paused", "failed") and not (seasons and i.seasonKey)]:
            self.resume(it.id)

    def clear_finished(self):
        for it in [i for i in self.items if i.state in ("completed", "cancelled")]:
            self.remove(it.id)

    def reveal(self, item):
        if item.finalPath and os.path.exists(item.finalPath):
            reveal_path(item.finalPath)
        else:
            d = self.destination_directory(item)
            os.makedirs(d, exist_ok=True)
            open_path(d)

    def open(self, item):
        if item.finalPath and os.path.exists(item.finalPath):
            open_path(item.finalPath)

    def shutdown(self):
        self._pause_downloads()   # not pause_all(): the AnimeciX queue goes on by itself at the next start
        self.save()

    # ---------- Speed ----------

    def _tick(self):
        now = time.monotonic()
        active = set()
        for it in self.items:
            if it.state != "downloading" or (it.kind == "video" and it.id not in self._fast):
                continue
            active.add(it.id)
            s = self._samples.get(it.id)
            if s:
                dt = now - s[1]
                if dt > 0:
                    inst = max(0.0, (it.receivedBytes - s[0]) / dt)
                    it.speed = inst if it.speed == 0 else it.speed * 0.6 + inst * 0.4
            self._samples[it.id] = (it.receivedBytes, now)
        self._samples = {k: v for k, v in self._samples.items() if k in active}
        self._tick_count += 1
        if active and self._tick_count % 30 == 0:
            # Segment state every 15 s: the whole list is rewritten each time (season records carry cookie headers),
            # and after a crash a resume only fetches again what arrived since, into the same bytes.
            self.save()
        if self._tick_count % 10 == 0:
            self._check_disk()
        self._emit()

    # ---------- Persistence ----------

    def _load(self):
        backup = self._store_file.with_suffix(".bak")   # the list as it was at the last good start
        try:
            text = self._store_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            text = ""
        items, whole = _parse_items(text)
        if whole:
            try:
                paths.write_private(backup, text)
            except OSError:
                pass
        else:
            # Never go on with an empty list silently: the next save would overwrite the file.
            kept = paths.set_aside(self._store_file)
            source = f"{len(items)} kayıt kurtarıldı."
            if not items:
                try:
                    items = _parse_items(backup.read_text(encoding="utf-8"))[0]
                    source = f"Son açılıştaki yedekten {len(items)} kayıt geri yüklendi."
                except (OSError, ValueError):
                    source = "Yedek yok; liste boş açıldı."
            self.load_notice = (f"İndirme listesi (downloads.json) bozuk. {source} Yarım dosyalar silinmedi."
                                + (f" Bozuk dosya: {kept.name}" if kept else ""))
        for it in items:
            if it.is_active or it.state == "queued":
                it.state = "paused"
            it.speed = 0
        self.items = items
        self._cleanup_orphan_parts()

    def _remove_parts(self, it):
        """Deletes the item's .dm-<id>.part file, the fast-video stream parts (.dm-<id>-<n>.part) and yt-dlp's
        temporary files for it (.part, .part-FragN, .ytdl, …), both in its directory and in its category folder."""
        prefix = f".dm-{it.id}"
        for d in {it.directory, self.destination_directory(it)}:
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for n in names:
                if n.startswith(prefix) and n.endswith(".part"):
                    _remove_later(os.path.join(d, n))
            for p in vd.item_temp_files(d, it.id):
                _remove_later(p)

    def _cleanup_orphan_parts(self):
        """Deletes .dm-<id>[-<n>].part files left by downloads that are no longer in the list,
        in the download directory and its category folders. Not while a damaged list is kept (downloads.bozuk-*.json):
        its downloads are not in the list, but their partial files may still be wanted."""
        if self.load_notice or any(self._store_file.parent.glob("downloads.bozuk-*.json")):
            return
        root = self.settings.downloadDirectory
        dirs = {root} | {i.directory for i in self.items}
        try:
            dirs |= {e.path for e in os.scandir(root) if e.is_dir()}
        except OSError:
            pass
        known = {str(i.id) for i in self.items}
        for d in dirs:
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for n in names:
                if n.startswith(".dm-") and n.endswith(".part") and n[4:40] not in known:
                    try:
                        os.remove(os.path.join(d, n))
                    except OSError:
                        pass

    def save(self):
        try:
            paths.write_private(self._store_file, json.dumps([i.to_json() for i in self.items], ensure_ascii=False))
            return True
        except Exception as e:
            # Never lose this silently: the list (and resume state) would be gone after a restart.
            try:
                with open(paths.data_dir() / "error.log", "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} could not save downloads.json: {e!r}\n")
            except OSError:
                pass
            return False

    def _schedule_save(self):
        self._save_timer.start()

    def _write_cookie_file(self, cookies, id_):
        lines = ["# Netscape HTTP Cookie File"]
        for c in cookies:
            name, value, domain = c.get("name"), c.get("value"), c.get("domain")
            if not isinstance(name, str) or not isinstance(value, str) or not isinstance(domain, str):
                continue
            path = c.get("path") or "/"
            secure = "TRUE" if c.get("secure") else "FALSE"
            exp = int(c.get("expirationDate") or 0)
            flag = "TRUE" if domain.startswith(".") else "FALSE"
            lines.append("\t".join([domain, flag, path, secure, str(exp), name, value]))
        d = paths.data_dir() / "cookies"
        d.mkdir(exist_ok=True)
        f = d / f"{id_}.txt"
        try:
            os.chmod(d, 0o700)   # also covers cookie files older versions wrote readable for everyone
            paths.write_private(f, "\n".join(lines) + "\n")
            return str(f)
        except OSError:
            return None


# ---------- Helpers ----------

def _parse_items(text):
    """downloads.json's text -> (readable items, whether all of it was readable)"""
    try:
        data = json.loads(text)
    except ValueError:
        return [], False
    if not isinstance(data, list):
        return [], False
    items = []
    for d in data:
        try:
            items.append(DownloadItem.from_json(d))
        except (TypeError, AttributeError, ValueError):
            pass
    return items, len(items) == len(data)


def remaining(item):
    """Bytes a download still has to take on disk; 0 while its size is unknown. A preallocated part file
    (posix_fallocate on Linux) already holds its blocks, so only what is not allocated yet counts."""
    if item.totalBytes <= 0:
        return 0
    try:
        held = os.stat(item.part_path).st_blocks * 512
    except (OSError, AttributeError):   # no part file yet (videos use other parts), or Windows: no st_blocks
        held = 0
    return max(0, item.totalBytes - max(item.receivedBytes, held))


def disk_full(err):
    """ENOSPC from a write, also when it only arrives as text (yt-dlp output, wrapped errors)."""
    return getattr(err, "errno", None) == errno.ENOSPC or any(s in str(err) for s in ("No space left", "Errno 28"))


def _remove_later(path):
    """The downloader may still hold the file for a moment after stop(); retry the delete briefly."""
    def attempt(n=0):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            if n < 10:
                QTimer.singleShot(300, lambda: attempt(n + 1))
    attempt()


def _inside(path, folder):
    """path is folder or somewhere under it: a file already in the handoff folder's tree is not moved again."""
    path, folder = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def item_bytes(item):
    """Bytes a finished download wrote, from its record: the file itself may already be gone (Drive outbox, handoff)."""
    if item is None:
        return 0
    n = max(item.totalBytes or 0, item.receivedBytes or 0, 0)
    if n <= 0 and item.finalPath:
        try:
            n = os.path.getsize(item.finalPath)
        except OSError:
            n = 0
    return n


def fmt_size(n):
    if n is None or n < 0:
        return "—"
    units = ["B", "KB", "MB", "GB", "TB"]
    v = float(n)
    i = 0
    while v >= 1024 and i < len(units) - 1:
        v /= 1024
        i += 1
    return f"{v:.0f} {units[i]}" if i == 0 else f"{v:.1f} {units[i]}"


def file_name_from_url(url):
    try:
        u = urlsplit(url)
    except ValueError:
        return "download"
    name = unquote(posixpath.basename(u.path))
    if not name or name == "/":
        name = u.hostname or "download"
    return name


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


MAX_NAME_BYTES = 240   # Linux allows 255 bytes per name (Windows 255 characters); the rest is for " (2)" and an extension


def sanitize(s):
    """Windows-safe file name, short enough for Linux too (Turkish letters take 2 bytes, Japanese ones 3)."""
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s or "").strip().rstrip(". ")
    if n.startswith("."):
        n = "_" + n
    if n.split(".")[0].upper() in _RESERVED:
        n = "_" + n
    if len(n) > 200:
        base, ext = os.path.splitext(n)
        n = base[:180] + ext[:20]
    if len(n.encode("utf-8", "replace")) > MAX_NAME_BYTES:
        base, ext = os.path.splitext(n)
        if len(ext.encode("utf-8", "replace")) > 20:   # a dot in the title, not an extension
            base, ext = n, ""
        n = vd.cut_bytes(base, MAX_NAME_BYTES - len(ext.encode("utf-8", "replace"))).rstrip(". ") + ext
    return n or "download"


def unique_destination(path):
    if not os.path.exists(path):
        return path
    d, name = os.path.split(path)
    base, ext = os.path.splitext(name)
    n = 2
    while True:
        cand = os.path.join(d, f"{base} ({n}){ext}")
        if not os.path.exists(cand):
            return cand
        n += 1


def apply_mark_of_the_web(path, source_url):
    """Tags a downloaded file like a browser download would (Zone.Identifier), so SmartScreen checks it.
    Windows only: on Linux the same name would create a stray file called "<name>:Zone.Identifier"."""
    if not is_windows():
        return
    try:
        with open(path + ":Zone.Identifier", "w", encoding="utf-8") as f:
            f.write(f"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl={source_url}\r\n")
    except OSError:
        pass


def _normalize_subtitle_file(path):
    """Converts pseudo-VTT (JSON) or WebVTT files into standard universal SRT format."""
    if not (path.lower().endswith(".vtt") or path.lower().endswith(".srt")):
        return path
    try:
        if os.path.getsize(path) > 5_000_000:
            return path
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()

        head = content[:1024].strip()
        data = None
        if head.startswith("[") and ('"start"' in head or "'start'" in head):
            try:
                data = json.loads(content)
            except Exception:
                pass

        def _norm_ts(ts):
            if isinstance(ts, (int, float)):
                total_ms = max(0, int(round(float(ts) * 1000)))
                total_s, ms = divmod(total_ms, 1000)
                m, s = divmod(total_s, 60)
                h, m = divmod(m, 60)
                return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
            ts_str = str(ts).strip()
            if ":" not in ts_str:
                try:
                    val = float(ts_str)
                    total_ms = max(0, int(round(val * 1000)))
                    total_s, ms = divmod(total_ms, 1000)
                    m, s = divmod(total_s, 60)
                    h, m = divmod(m, 60)
                    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
                except (ValueError, TypeError):
                    pass
            ts_str = ts_str.replace(".", ",")
            if "," in ts_str:
                time_part, ms_part = ts_str.split(",", 1)
                ms_part = re.sub(r"\D", "", ms_part).ljust(3, "0")[:3]
            else:
                time_part, ms_part = ts_str, "000"
            parts = [p.zfill(2) for p in time_part.split(":")]
            if len(parts) == 1:
                parts = ["00", "00", parts[0]]
            elif len(parts) == 2:
                parts = ["00", parts[0], parts[1]]
            return f"{parts[0]}:{parts[1]}:{parts[2]},{ms_part}"

        def _ts_to_ms(ts):
            norm = _norm_ts(ts)
            h, m, s_ms = norm.split(":")
            s, ms = s_ms.split(",")
            return (int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms)

        def _clean_cue_text(txt):
            txt = re.sub(r"</?(?:c(?:\.[^>]*)?|v(?:\s+[^>]*)?|lang(?:\s+[^>]*)?|ruby|rt)[^>]*>", "", txt, flags=re.I)
            return txt.strip()

        srt_cues = []
        if isinstance(data, list) and data:
            valid_cues = [
                c for c in data
                if isinstance(c, dict) and c.get("start") is not None and c.get("end") is not None and c.get("text") is not None
            ]
            if valid_cues:
                valid_cues.sort(key=lambda x: _ts_to_ms(x["start"]))
                for idx, cue in enumerate(valid_cues, 1):
                    start = _norm_ts(cue["start"])
                    end = _norm_ts(cue["end"])
                    text = _clean_cue_text(str(cue["text"]))
                    srt_cues.append(f"{idx}\n{start} --> {end}\n{text}")
        elif path.lower().endswith(".vtt"):
            lines = content.splitlines()
            idx = 1
            i = 0
            while i < len(lines):
                line = lines[i].strip()
                if "-->" in line:
                    m = re.search(r"((?:\d+:)?\d{2}:\d{2}[\.,]\d{3})\s*-->\s*((?:\d+:)?\d{2}:\d{2}[\.,]\d{3})", line)
                    if m:
                        st = _norm_ts(m.group(1))
                        et = _norm_ts(m.group(2))
                        i += 1
                        cue_txt = []
                        while i < len(lines) and lines[i].strip() != "":
                            cue_txt.append(lines[i])
                            i += 1
                        if cue_txt:
                            cleaned = _clean_cue_text("\n".join(cue_txt))
                            srt_cues.append(f"{idx}\n{st} --> {et}\n{cleaned}")
                            idx += 1
                i += 1

        if srt_cues:
            if path.lower().endswith(".srt"):
                srt_path = path
            else:
                target_srt = os.path.splitext(path)[0] + ".srt"
                srt_path = unique_destination(target_srt)
            with open(srt_path, "w", encoding="utf-8-sig") as f:
                f.write("\n\n".join(srt_cues) + "\n")
            if path.lower().endswith(".vtt") and os.path.normcase(path) != os.path.normcase(srt_path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            return srt_path
    except Exception:
        pass
    return path


def move_to_recycle_bin(path):
    """Moves a file to the Recycle Bin. Returns None on success, otherwise the reason."""
    try:
        from PySide6.QtCore import QFile
        if QFile.moveToTrash(path) and not os.path.exists(path):
            return None
    except Exception:
        pass
    if not is_windows():
        return _("could not be moved to the Trash")
    # Fallback: the shell's own delete with undo (= Recycle Bin), no confirmation or error dialogs.
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(path) + "\0", None,
                         FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    try:
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except Exception as e:
        return str(e)
    if rc == 0 and not op.fAnyOperationsAborted and not os.path.exists(path):
        return None
    if rc in (32, 33):        # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
        return _("the file is open in another program")
    try:
        with open(path, "r+b"):
            pass
    except PermissionError:
        return _("the file is open in another program")
    except OSError as e:
        return e.strerror or str(e)
    return _("could not be moved to the Recycle Bin (error {0})").format(rc)
