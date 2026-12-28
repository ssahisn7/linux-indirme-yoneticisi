"""yt-dlp wrapper. Prefers the tools the app installed or ships,
then falls back to yt-dlp / ffmpeg / deno found on PATH."""
import os
import json
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from . import paths, securedns
from .i18n import _
from .system import CREATE_NO_WINDOW, exe_name, kill_tree


def _first_existing(candidates):
    for c in candidates:
        if c and os.path.isfile(c):
            return str(c)
    return None


def locate_ytdlp(custom=""):
    found = _first_existing([
        custom,
        paths.bin_dir() / exe_name("yt-dlp"),
        paths.bundled_tools_dir() / exe_name("yt-dlp"),
    ])
    return found or shutil.which("yt-dlp")


def locate_ffmpeg():
    found = _first_existing([
        paths.bin_dir() / exe_name("ffmpeg"),
        paths.bundled_tools_dir() / exe_name("ffmpeg"),
    ])
    return found or shutil.which("ffmpeg")


def locate_ffprobe():
    found = _first_existing([
        paths.bin_dir() / exe_name("ffprobe"),
        paths.bundled_tools_dir() / exe_name("ffprobe"),
    ])
    return found or shutil.which("ffprobe")


def locate_deno():
    """deno is the JavaScript runtime yt-dlp uses to solve YouTube's n/signature challenges."""
    found = _first_existing([
        paths.bin_dir() / exe_name("deno"),
        paths.bundled_tools_dir() / exe_name("deno"),
        os.path.join(os.path.expanduser("~"), ".deno", "bin", exe_name("deno")),
    ])
    return found or shutil.which("deno")


def host_of(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_instagram_cdn(url):
    host = host_of(url)
    return (host == "fbcdn.net" or host.endswith(".fbcdn.net")) and urlsplit(url).path.lower().endswith(".mp4")


def has_audio(path):
    probe = locate_ffprobe()
    if not probe:
        return None
    try:
        result = subprocess.run([probe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                 "-of", "csv=p=0", path], capture_output=True, timeout=20,
                                creationflags=CREATE_NO_WINDOW)
        return bool(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def full_video_url(url):
    parts = urlsplit(url)
    if not is_instagram_cdn(url):
        return url
    query = "&".join(part for part in parts.query.split("&")
                     if part.split("=", 1)[0].lower() not in ("bytestart", "byteend"))
    return urlunsplit(parts._replace(query=query))


def is_youtube(url):
    host = host_of(url)
    return any(host == d or host.endswith("." + d) for d in ("youtube.com", "youtu.be", "youtube-nocookie.com"))


def is_signed_in_client_failure(message):
    """YouTube rejects the signed-in clients yt-dlp picks when cookies are passed (yt-dlp#17389)."""
    return "page needs to be reloaded" in (message or "").lower()


def is_instagram_signed_in_failure(url, message):
    """With cookies yt-dlp asks Instagram's signed-in media API, which answers 404 even for public posts that
    resolve without cookies (yt-dlp 2026.12.06, 2026-12-09)."""
    host = host_of(url)
    return ((host == "instagram.com" or host.endswith(".instagram.com"))
            and "video info extraction failed: http error 404" in (message or "").lower())


def needs_cookieless_retry(url, message):
    return (is_youtube(url) and is_signed_in_client_failure(message)) or is_instagram_signed_in_failure(url, message)


def environment():
    env = dict(os.environ)
    extra = [str(paths.bin_dir()), str(paths.bundled_tools_dir())]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def cut_bytes(text, limit):
    """text cut to at most limit UTF-8 bytes, never inside a character."""
    return text.encode("utf-8", "replace")[:limit].decode("utf-8", "ignore")


NAME_BYTES = 140   # " [<id>] [<item id>].f137.mp4.part-Frag12.part" follows: together under Linux's 255 bytes


def short_name(name, limit=80):
    """Cut a long name to limit characters but keep its " - S01E01" ending: the season queue pairs the video and
    its SRT by that (a 78-character title lost it and its episodes overwrote each other's names, 2026-11-28)."""
    if len(name) <= limit and len(name.encode("utf-8", "replace")) <= NAME_BYTES:
        return name
    m = re.search(r" - S\d{2,3}E\d{2,3}$", name)
    tail = m.group(0) if m else ""
    return cut_bytes(name[:len(name) - len(tail)][:limit - len(tail)], NAME_BYTES - len(tail)).rstrip(" .-_") + tail


def output_template(output_dir, output_name="", item_id=""):
    name = short_name(output_name).replace("%", "%%") if output_name else "%(title).80B"
    return os.path.join(output_dir, name + " [%(id).32B]" + (f" [{item_id}]" if item_id else "") + ".%(ext)s")


def discard_item_output(output_dir, item_id):
    """Deletes this item's final-named file, never its .part/.ytdl resume state. yt-dlp would report such a
    truncated file as 'already downloaded'. The item id in the name keeps other items' files out of reach."""
    if not item_id:
        return
    final = re.compile(re.escape(f" [{item_id}]") + r"\.[A-Za-z0-9]+$")
    try:
        names = os.listdir(output_dir)
    except OSError:
        return
    for name in names:
        path = os.path.join(output_dir, name)
        if final.search(name) and os.path.isfile(path):
            os.remove(path)


_FORMAT_EXT = r"(?:mp4|webm|m4a|mkv|mp3|opus|ogg|aac|ts|mov|flv)"


def item_temp_files(output_dir, item_id):
    """yt-dlp's leftovers for this item: .part, .part-FragN, .ytdl, .temp.<ext> and unmerged .f<format>.<ext>
    files. The final file and subtitles are not included; the item id in the name keeps other items out."""
    if not item_id:
        return []
    temp = re.compile(re.escape(f" [{item_id}].")
                      + r"(?:.*\.(?:part(?:-Frag\d+)?(?:\.part)?|ytdl)|f[-\w]+\." + _FORMAT_EXT + r"|temp\.\w+)$")
    try:
        names = os.listdir(output_dir)
    except OSError:
        return []
    return [os.path.join(output_dir, n) for n in names if temp.search(n)]


@dataclass
class Progress:
    downloaded: int
    total: int
    speed: float


_AUDIO_PART = re.compile(r"\.f[0-9]+[-a-z0-9]*\.(m4a|webm|opus|mp3|aac|ogg)$")
_ANY_PART = re.compile(r"\.f[0-9]+[-a-z0-9]*\.[a-z0-9]+$")


def stage_for(line, fmt_size):
    """Turns a yt-dlp log line into a user-facing phase description, if it marks a new phase."""
    if line.startswith("[download] Destination:"):
        lower = line.replace("[download] Destination: ", "").lower()
        if _AUDIO_PART.search(lower):
            return _("Downloading audio…")
        if _ANY_PART.search(lower):
            return _("Downloading video…")
        return _("Downloading…")
    if line.startswith("[Merger]"):
        return _("Merging video and audio (ffmpeg)…")
    if line.startswith("[VideoRemuxer]") or line.startswith("[VideoConvertor]"):
        return _("Converting container (ffmpeg)…")
    if line.startswith("[ExtractAudio]"):
        return _("Extracting audio (ffmpeg)…")
    if line.startswith("MCFMT|"):
        p = line.split("|")
        if len(p) < 6:
            return None
        parts = []
        if p[1] and p[1] != "NA":
            parts.append(p[1])
        if p[2] != "NA":
            parts.append(p[2].upper())
        if p[3] not in ("NA", "none"):
            parts.append(p[3].split(".")[0])
        try:
            n = float(p[5])
            if n > 0:
                parts.append("~" + fmt_size(int(n)))
        except ValueError:
            pass
        return _("Selected: {0}").format(" · ".join(parts))
    if "has already been downloaded" in line:
        return _("File already downloaded")
    return None


def merged_cookie_file(item_cookies, extra_cookie_file=None):
    a = item_cookies if item_cookies and os.path.isfile(item_cookies) else None
    b = extra_cookie_file if extra_cookie_file and os.path.isfile(extra_cookie_file) else None
    if not (a and b):
        return a or b
    body = open(b, encoding="utf-8").read() + "\n" + open(a, encoding="utf-8").read()
    tmp = os.path.join(tempfile.gettempdir(), f"mcdm-cookies-{uuid.uuid4()}.txt")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    return tmp


def name_with_media_extension(path):
    """The file's name, its extension taken from the content when the link gave a meaningless one: yt-dlp reads
    ".../clip.2.1" as a ".1" file and Windows then does not know what opens it."""
    from .captypes import _TABLE
    base = os.path.basename(path)
    stem, ext = os.path.splitext(base)
    if ext[1:].lower() in _TABLE["video"] | _TABLE["music"]:
        return base
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return base
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        real = ".webm" if b"webm" in head[:128] else ".mkv"
    elif head[4:8] == b"ftyp":
        real = ".m4a" if head[8:11] == b"M4A" else ".mov" if head[8:10] == b"qt" else ".mp4"
    elif head[:1] == b"G" and head[188:189] == b"G" and head[376:377] == b"G":
        real = ".ts"
    elif head.startswith(b"FLV\x01"):
        real = ".flv"
    else:
        return base
    return stem + real


def normalise_mp4(path, register_process=None, halted=lambda: False):
    """A TS stream named .mp4 is not a finished MP4; replace it only after validating a stream copy."""
    ffprobe, ffmpeg = locate_ffprobe(), locate_ffmpeg()
    if not ffprobe:
        raise ValueError("MP4 doğrulaması için ffprobe gerekli.")
    def inspect(name):
        p = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", name],
                           capture_output=True, check=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        return json.loads(p.stdout)
    before = inspect(path)
    scratch = os.path.splitext(path)[0] + ".temp.mp4"
    if "mp4" not in before["format"]["format_name"].split(","):
        if before["format"]["format_name"] != "mpegts" or not ffmpeg:
            raise ValueError("İndirilen dosya MP4 değil; doğrulanamayan dosya tamamlandı sayılmadı.")
        # A failed yt-dlp fixup is expendable; keep the complete TS source while making its replacement.
        if os.path.isfile(scratch):
            os.remove(scratch)
        if shutil.disk_usage(os.path.dirname(path)).free < os.path.getsize(path) * 1.05:
            raise ValueError("Gerçek MP4 hazırlamak için geçici boş alan yetersiz; kaynak korunuyor.")
        target = os.path.splitext(path)[0] + ".verify-" + uuid.uuid4().hex + ".mp4"
        try:
            if halted():
                raise ValueError("MP4 işlemi duraklatıldı.")
            p = subprocess.Popen([ffmpeg, "-n", "-hide_banner", "-loglevel", "error", "-i", path,
                "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-movflags", "+faststart", target],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
            if register_process:
                register_process(p)
            _, error = p.communicate()
            if p.returncode or halted():
                raise ValueError("MP4 hazırlanamadı: " + error.decode("utf-8", errors="replace")[-500:])
            after = inspect(target)
            def tracks(data):
                return [(s["codec_type"], s["codec_name"], s.get("width"), s.get("height"))
                        for s in data["streams"] if s["codec_type"] in ("video", "audio")]
            if ("mp4" not in after["format"]["format_name"].split(",") or tracks(before) != tracks(after)
                    or abs(float(before["format"]["duration"]) - float(after["format"]["duration"])) > 2):
                raise ValueError("MP4 doğrulanamadı; kaynak dosyanın üzerine yazılmadı.")
            os.replace(target, path)
        finally:
            if os.path.isfile(target):
                os.remove(target)
    # yt-dlp can leave a failed fixup output even when it exits successfully.
    if os.path.isfile(scratch):
        os.remove(scratch)


class VideoJob:
    """One yt-dlp process. Callbacks run on reader threads."""
    _last_error = None
    _skipped_fragment = False

    def __init__(self, executable, url, output_dir, format_args, headers, cookie_file, use_cookies,
                 on_progress, on_line, on_finish, output_name="", item_id="", fragment_connections=4):
        self.url = url
        self.on_progress, self.on_line, self.on_finish = on_progress, on_line, on_finish
        self._hls = urlsplit(url).path.lower().endswith(".m3u8")
        args = [
            executable,
            "--newline", "--no-playlist", "--no-colors", "--progress", "--no-simulate", "--no-mtime", "--no-quiet",
            "--encoding", "utf-8", "--windows-filenames",
            "-N", str(max(1, min(16, fragment_connections))), "--abort-on-unavailable-fragments",
            "-o", output_template(output_dir, output_name, item_id),
            "--progress-template",
            "download:DMP|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s",
            "--print", "after_move:filepath",
            "--print", "before_dl:MCFMT|%(resolution)s|%(ext)s|%(vcodec)s|%(acodec)s|%(filesize_approx)s|%(format_id)s|%(duration)s",
        ]
        args += format_args
        if ff := locate_ffmpeg():
            args += ["--ffmpeg-location", ff]
        if ua := headers.get("User-Agent"):
            args += ["--user-agent", ua]
        if ref := headers.get("Referer"):
            args += ["--referer", ref]
        if use_cookies and (cf := merged_cookie_file(cookie_file)):
            args += ["--cookies", cf]
        if deno := locate_deno():
            args += ["--js-runtimes", "deno:" + deno]
        args += securedns.proxy_arguments()
        from .segmented import limiter
        if limiter.rate > 0:
            # yt-dlp runs its own connections; it gets the limit when it starts (changes apply to the next video).
            args += ["--limit-rate", str(limiter.rate)]
        args.append(url)
        discard_item_output(output_dir, item_id)   # a file left by an earlier failed run must not count as done
        self._output_dir, self._item_id = output_dir, item_id
        self._final_path = None
        self._last_error = None
        self._killed = False
        self.proc = subprocess.Popen(
            args, cwd=output_dir, env=environment(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW, start_new_session=True)   # own process group: terminate() takes ffmpeg too
        self._readers = [
            threading.Thread(target=self._read, args=(self.proc.stdout, False), daemon=True),
            threading.Thread(target=self._read, args=(self.proc.stderr, True), daemon=True),
        ]
        for t in self._readers:
            t.start()
        threading.Thread(target=self._wait, daemon=True).start()

    def _read(self, stream, is_error):
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if line.startswith("DMP|"):
                p = line.split("|")
                if len(p) < 5:
                    continue

                def num(s):
                    try:
                        return int(float(s))
                    except ValueError:
                        return -1
                total = num(p[2])
                if total <= 0:
                    total = num(p[3])
                try:
                    speed = max(0.0, float(p[4]))
                except ValueError:
                    speed = 0.0
                self.on_progress(Progress(max(0, num(p[1])), total, speed))
                continue
            if os.path.isabs(line) and os.path.isfile(line):
                self._final_path = line
            if "Skipping fragment" in line:
                self._skipped_fragment = True
            if is_error and line.startswith("ERROR"):
                self._last_error = line
            self.on_line(line)

    def _wait(self):
        code = self.proc.wait()
        for t in self._readers:
            t.join(timeout=3)
        if code == 0 and not (self._skipped_fragment or self._last_error):
            if self._hls and self._final_path and self._final_path.lower().endswith(".mp4"):
                try:
                    normalise_mp4(self._final_path, lambda p: setattr(self, "proc", p), lambda: self._killed)
                except Exception as e:
                    self.on_finish(e, self._final_path)
                    return
            if self._final_path and is_instagram_cdn(self.url) and has_audio(self._final_path) is False:
                self.on_finish(Exception(_("Instagram CDN link contains video without audio. Use the Reel or post page link.")),
                               self._final_path)
            else:
                self.on_finish(None, self._final_path)
        else:
            if not self._killed:
                try:
                    discard_item_output(self._output_dir, self._item_id)
                except OSError:
                    pass   # shortcut: an undeletable file is refused again by the discard at the next start
            msg = self._last_error or (_("A video fragment was skipped; the file is not treated as complete.")
                                       if self._skipped_fragment else _("yt-dlp exited with code {0}").format(code))
            self.on_finish(Exception(msg), None)

    def terminate(self):
        """yt-dlp starts ffmpeg; kill the whole process tree."""
        self._killed = True
        try:
            kill_tree(self.proc)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=5)   # yt-dlp must be gone before the caller deletes its .part files
        except Exception:
            pass


def tool_version(path):
    try:
        is_ffmpeg = os.path.basename(path).lower().startswith("ffmpeg")
        out = subprocess.run([path, "-version"] if is_ffmpeg else [path, "--version"],
                             capture_output=True, timeout=20, env=environment(), creationflags=CREATE_NO_WINDOW)
        text = out.stdout.decode("utf-8", errors="replace").strip().splitlines()
        return text[0].strip() if text else None
    except Exception:
        return None
