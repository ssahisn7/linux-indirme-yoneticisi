"""Multi-connection video downloads: yt-dlp only resolves the stream URLs (-J), the app's SegmentedDownloader
fetches video and audio in parallel over N Range connections each, and ffmpeg merges them.

yt-dlp downloads plain https formats (e.g. YouTube's) over a single connection, which is several times slower.
Anything this path cannot handle (HLS/DASH fragments, audio extraction, a failed step) is reported through
on_fallback so the caller runs the normal yt-dlp download instead."""
import json
import os
import subprocess
import threading
import time

from .i18n import _
from .models import Segment
from .segmented import SegmentedDownloader, unhide_file
from . import securedns, video as vd

DIRECT_PROTOCOLS = {"http", "https"}


class Fallback(Exception):
    pass


class TransferError(Exception):
    """A transfer failed after resolving: preserve its segments rather than restart with another engine."""


class FastVideoJob:
    """Callbacks run on background threads:
    on_stage(text), on_progress(received, total, segments, resume_state), on_line(text),
    on_finish(path) on success, on_fallback(reason) when the normal yt-dlp path should take over.

    resume: the resume_state reported before a pause. The stream URLs expire, so they are resolved again;
    when yt-dlp picks the same formats, each stream continues from its saved segments in the kept .part files."""

    def __init__(self, ytdlp, url, output_dir, format_args, headers, cookie_file, segments, item_id,
                 container, on_stage, on_progress, on_line, on_finish, on_fallback, resume=None, output_name="",
                 audio_url="", on_failure=None):
        self.ytdlp, self.url, self.output_dir = ytdlp, url, output_dir
        self.format_args, self.headers, self.cookie_file = format_args, headers, cookie_file
        self.segments, self.item_id, self.container = segments, item_id, container
        self.on_stage, self.on_progress, self.on_line = on_stage, on_progress, on_line
        self.on_finish, self.on_fallback = on_finish, on_fallback
        self.on_failure = on_failure or on_fallback
        self.resume = resume if isinstance(resume, dict) else None
        self.output_name = output_name
        self.audio_url = audio_url
        self._stopped = False
        self._keep_parts = False
        self._proc = None
        self._downloaders = []
        self._lock = threading.Lock()
        threading.Thread(target=self._run, name="mcdm-fastvideo", daemon=True).start()

    def terminate(self, keep_parts=False):
        """keep_parts: a pause; the .part files stay for resume_state. Otherwise (cancel) they are deleted."""
        with self._lock:
            self._stopped = True
            self._keep_parts = keep_parts
            proc, dls = self._proc, list(self._downloaders)
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        for d in dls:
            d.stop()

    # ---------- steps ----------

    def _run(self):
        parts = []
        try:
            info = self._direct_pair() if self.audio_url else self._resolve()
            formats = info.get("requested_formats") or [info]
            if any(f.get("protocol") not in DIRECT_PROTOCOLS or not f.get("url") for f in formats):
                raise Fallback("stream is not a plain https file (" + ", ".join(str(f.get("protocol")) for f in formats) + ")")
            dest = info.get("filename") or info.get("_filename")
            if not dest:
                raise Fallback("no output file name")
            dest = os.path.join(self.output_dir, os.path.basename(dest))
            if os.path.exists(dest):
                self.on_line(f"[download] {dest} has already been downloaded")
                self.on_finish(dest)
                return
            self.on_line("[download] Destination: " + dest)
            parts = [os.path.join(self.output_dir, f".dm-{self.item_id}-{i}.part") for i in range(len(formats))]
            self._download_all(formats, parts)
            if self._stopped:
                return
            if len(parts) == 1:
                os.replace(parts[0], dest)
                unhide_file(dest)
            else:
                self.on_stage(_("Merging video and audio (ffmpeg)…"))
                self._merge(parts, dest)
            self.on_finish(dest)
        except TransferError as e:
            self._keep_parts = True
            if not self._stopped:
                self.on_line(f"→ {e}; kısmi dosyalar diskte tutuldu.")
                self.on_failure(str(e))
        except Fallback as e:
            if not self._stopped:
                self.on_line(f"→ {e}")
                self.on_fallback(str(e))
        except Exception as e:
            if not self._stopped:
                self.on_line(f"→ {e}")
                self.on_fallback(str(e))
        finally:
            if self._keep_parts:
                return
            # After a cancel the segment threads may still hold the files for a moment (Windows refuses
            # to delete open files), so retry for a few seconds instead of leaving GBs of .part behind.
            for _attempt in range(20):
                left = []
                for p in parts:
                    try:
                        if os.path.exists(p):
                            os.remove(p)
                    except OSError:
                        left.append(p)
                if not left:
                    break
                parts = left
                time.sleep(0.5)

    def _direct_pair(self):
        """Video and audio URLs captured by the browser (Instagram): nothing to resolve, always merged into mp4."""
        name = vd.short_name(self.output_name or "instagram")
        headers = {k: v for k, v in self.headers.items() if k in ("User-Agent", "Referer")}
        return {"filename": f"{name} [{self.item_id}].mp4", "requested_formats": [
            {"format_id": "video", "url": self.url, "protocol": "https", "http_headers": headers},
            {"format_id": "audio", "url": self.audio_url, "protocol": "https", "http_headers": headers}]}

    def _resolve(self):
        # Two lines: the output file name (from -o) and the info dict as JSON.
        args = [self.ytdlp, "--print", "filename", "--print", "%()j", "--no-playlist", "--no-colors", "--encoding", "utf-8", "--windows-filenames",
                "-o", vd.output_template(self.output_dir, self.output_name, self.item_id)]
        args += self.format_args
        if ua := self.headers.get("User-Agent"):
            args += ["--user-agent", ua]
        if ref := self.headers.get("Referer"):
            args += ["--referer", ref]
        if self.cookie_file and os.path.isfile(self.cookie_file):
            args += ["--cookies", self.cookie_file]
        if deno := vd.locate_deno():
            args += ["--js-runtimes", "deno:" + deno]
        args += securedns.proxy_arguments()
        args.append(self.url)
        with self._lock:
            if self._stopped:
                raise Fallback("stopped")
            self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, env=vd.environment(),
                                          creationflags=vd.CREATE_NO_WINDOW)
        out, err = self._proc.communicate()
        for line in err.decode("utf-8", errors="replace").splitlines():
            if line.strip():
                self.on_line(line.strip())
        if self._proc.returncode != 0:
            raise Fallback("yt-dlp could not resolve the video")
        info, filename = None, None
        for line in out.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("{"):
                info = json.loads(line)
            elif line:
                filename = line
        if not info:
            raise Fallback("yt-dlp returned no video information")
        info["filename"] = filename or info.get("filename")
        fmts = info.get("requested_formats") or [info]
        desc = " + ".join(f"{f.get('format_id')} {f.get('ext')} {f.get('resolution') or ''}".strip() for f in fmts)
        size = sum((f.get("filesize") or f.get("filesize_approx") or 0) for f in fmts)
        self.on_line(f"MCFMT|{info.get('resolution') or 'NA'}|{info.get('ext') or 'NA'}|{info.get('vcodec') or 'NA'}|"
                     f"{info.get('acodec') or 'NA'}|{size or 'NA'}|{info.get('format_id')}|{info.get('duration')}")
        self.on_line(f"[info] {desc}")
        return info

    def _download_all(self, formats, parts):
        n = len(formats)
        state = [{"received": 0, "total": -1, "segments": []} for _ in range(n)]
        format_ids = [str(f.get("format_id")) for f in formats]
        saved = self.resume if self.resume and self.resume.get("formats") == format_ids else None
        resumed = 0
        done = threading.Event()
        errors = []
        remaining = [n]
        lock = threading.Lock()

        def report():
            with lock:
                totals = [s["total"] for s in state]
                received = sum(s["received"] for s in state)
                total = sum(totals) if all(t > 0 for t in totals) else -1
                # One bar for all streams: shift each stream's segments by the sizes before it.
                segs, offset = [], 0
                for s in state:
                    for g in s["segments"]:
                        segs.append(type(g)(g.start + offset, g.end + offset, g.received))
                    offset += max(0, s["total"])
                resume_state = {"formats": format_ids, "streams": [
                    {"total": s["total"], "segments": [[g.start, g.end, g.received] for g in s["segments"]]}
                    for s in state]}
            self.on_progress(received, total, segs, resume_state)

        for i, (f, part) in enumerate(zip(formats, parts)):
            headers = dict(f.get("http_headers") or {})
            if f.get("cookies"):
                headers["Cookie"] = "; ".join(c.split(";")[0].strip() for c in f["cookies"].split("; ") if "=" in c and not c.lower().startswith(("domain=", "path=", "expires=", "secure", "httponly")))
            dl = None
            st = saved["streams"][i] if saved and i < len(saved.get("streams") or []) else None
            size = f.get("filesize")
            # Older single-stream jobs saved no segments; their short, non-preallocated file is a contiguous prefix.
            if (st and not st.get("segments") and self.segments == 1 and os.path.exists(part)
                    and 0 < os.path.getsize(part) < st.get("total", -1)):
                st = {**st, "segments": [[0, st["total"] - 1, os.path.getsize(part)]]}
            if (st and st.get("total", -1) > 0 and st.get("segments") and os.path.exists(part)
                    and (not size or size == st["total"])):
                try:
                    segs = [Segment(int(a), int(b), int(c)) for a, b, c in st["segments"]]
                except (TypeError, ValueError):
                    segs = None
                if segs:
                    dl = SegmentedDownloader(f["url"], headers, part, self.segments,
                                             resume_segments=segs, resume_total=st["total"])
                    state[i] = {"received": sum(g.received for g in segs), "total": st["total"], "segments": segs}
                    resumed += 1
            if dl is None:
                if os.path.exists(part) and os.path.getsize(part) > 0:
                    raise TransferError("Kısmi dosya var ancak güvenli devam bilgisi eşleşmiyor. Üzerine yazılmadı; baştan indirmek için İptal edip ardından Sürdür kullanın.")
                dl = SegmentedDownloader(f["url"], headers, part, self.segments)

            def on_probe(p, i=i):
                with lock:
                    state[i]["total"] = p.total

            def on_progress(received, segs, i=i):
                with lock:
                    state[i]["received"] = received
                    state[i]["segments"] = segs
                report()

            def on_finish(err, i=i):
                with lock:
                    if err:
                        errors.append(err)
                    remaining[0] -= 1
                    last = remaining[0] == 0
                if err:
                    for d in self._downloaders:
                        d.stop()
                    done.set()
                elif last:
                    done.set()

            dl.on_probe, dl.on_progress, dl.on_finish = on_probe, on_progress, on_finish
            def on_status(text):
                self.on_stage(text)
                self.on_line("→ " + text)
            dl.on_status = on_status
            with self._lock:
                if self._stopped:
                    return
                self._downloaders.append(dl)
        if resumed:
            self.on_line(_("→ Continuing from {0}").format(f"{sum(s['received'] for s in state) / 1048576:.1f} MB"))
        self.on_stage(_("Downloading video and audio ({0} connections each)…").format(self.segments) if n > 1
                      else _("Downloading ({0} connections)…").format(self.segments))
        for d in self._downloaders:
            d.start()
        while not done.wait(0.5):
            if self._stopped:
                return
        if errors and not self._stopped:
            report()
            raise TransferError(f"Aktarım durdu: {errors[0]}")

    def _merge(self, parts, dest):
        ffmpeg = vd.locate_ffmpeg()
        if not ffmpeg:
            raise Fallback("ffmpeg not found")
        tmp = dest + ".merging" + os.path.splitext(dest)[1]
        args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        for p in parts:
            args += ["-i", p]
        for i in range(len(parts)):
            args += ["-map", f"{i}"]
        args += ["-c", "copy"]
        if dest.lower().endswith((".mp4", ".m4a", ".mov")):
            args += ["-movflags", "+faststart"]
        args.append(tmp)
        with self._lock:
            if self._stopped:
                return
            self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.PIPE, creationflags=vd.CREATE_NO_WINDOW)
        _o, err = self._proc.communicate()
        if self._proc.returncode != 0:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise Fallback("ffmpeg merge failed: " + err.decode("utf-8", errors="replace").strip()[-300:])
        os.replace(tmp, dest)
        self.on_line(f'[Merger] Merging formats into "{dest}"')
