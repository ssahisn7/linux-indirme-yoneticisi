"""Downloads one file over N parallel HTTP Range requests.

A coordinator thread hands segments to worker threads, lowers the
number of open connections on 429/503, retries failed segments and falls back to a single stream when
the server ignores Range. Callbacks (on_probe, on_progress, on_finish) run on background threads.
"""
import errno
import re
import threading
import time
from email.utils import parsedate_to_datetime
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin, urlsplit, unquote

import requests

from .i18n import _
from .models import Segment
from .system import is_windows

CREDENTIAL_HEADERS = {"cookie", "authorization", "proxy-authorization"}
RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 12
RECOVERY_ATTEMPTS = 2
RECOVERY_BLOCK_SIZE = 1024 * 1024
CHUNK = 256 * 1024
TIMEOUT = (20, 30)          # connect, read
RATE_LIMIT_BACKOFF = 30


def retry_after(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 0


class DownloadError(Exception):
    pass


class HTTPStatusError(DownloadError):
    def __init__(self, status):
        super().__init__(_("Server returned HTTP {0}").format(status))
        self.status = status


@dataclass
class ProbeResult:
    total: int
    supports_ranges: bool
    suggested_name: Optional[str]
    content_type: Optional[str]
    final_url: str


class _Stop(Exception):
    pass


class RateLimiter:
    """Global speed limit shared by every connection of every download (bytes per second, 0 = unlimited).
    Each chunk reserves the next free time slot, so the total rate stays at the limit however many
    connections are open; a change applies to running downloads immediately."""
    PER_CONNECTION = 64 * 1024     # with a limit, open at most one connection per 64 KB/s

    def __init__(self):
        self.rate = 0
        self._lock = threading.Lock()
        self._next = 0.0
        self._gen = 0              # bumped by set_rate: waiting chunks re-reserve at the new rate

    def set_rate(self, bytes_per_second):
        with self._lock:
            self.rate = max(0, int(bytes_per_second or 0))
            self._next = 0.0
            self._gen += 1

    def max_connections(self, wanted):
        rate = self.rate
        return wanted if rate <= 0 else max(1, min(wanted, rate // self.PER_CONNECTION))

    def chunk_size(self):
        rate = self.rate
        return CHUNK if rate <= 0 else max(16 * 1024, min(CHUNK, rate // 4))

    def wait(self, n, halted):
        """Blocks until n bytes may be written; returns early when halted() turns true."""
        while True:
            with self._lock:
                rate = self.rate
                if rate <= 0:
                    return
                gen = self._gen
                now = time.monotonic()
                # Unused time does not pile up into a burst longer than half a second.
                start = max(now - 0.5, self._next) if self._next else now
                self._next = start + n / rate
                until = self._next
            while not halted():
                if self._gen != gen:
                    break               # limit changed while waiting: reserve again at the new rate
                left = until - time.monotonic()
                if left <= 0:
                    return
                time.sleep(min(0.1, left))
            else:
                return


limiter = RateLimiter()


class SegmentedDownloader:
    def __init__(self, url, headers, part_path, segment_count, resume_segments=None, resume_total=-1,
                 min_segment_size=512 * 1024):
        self.url = url
        self.headers = dict(headers or {})
        self.part_path = part_path
        self.segment_count = max(1, int(segment_count))
        self.min_segment_size = min_segment_size
        self.resume_segments = [Segment(s.start, s.end, s.received) for s in (resume_segments or [])]
        self.resume_total = resume_total

        self.on_probe = None
        self.on_progress = None      # (received, segments)
        self.on_finish = None        # (error or None)
        self.on_status = None        # human-readable retry/backoff status

        self._lock = threading.RLock()
        self._session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=48)
        self._session.mount("http://", adapter)
        self._session.mount("https://", adapter)
        self._request_url = url
        self._segments = []
        self._mode = "idle"          # probing | multi | single
        self._stopped = False
        self._finished = False
        self._responses = set()
        self._single_received = 0
        self._fallback = threading.Event()
        self._last_report = 0.0
        self._backoff_until = 0.0

    # ---------- Control ----------

    def start(self):
        threading.Thread(target=self._run, name="mcdm-download", daemon=True).start()

    def stop(self):
        """Pause or cancel. The last segment state is reported through on_progress."""
        with self._lock:
            if self._finished or self._stopped:
                return
            self._stopped = True
            responses = list(self._responses)
        self._report(force=True)
        # Response.close() can wait on a blocking read; never block the Qt thread while pausing.
        def close_responses():
            for r in responses:
                try:
                    r.close()
                except Exception:
                    pass
        threading.Thread(target=close_responses, daemon=True).start()

    # ---------- Helpers ----------

    def _received(self):
        with self._lock:
            if self._mode == "single":
                return self._single_received
            return sum(s.received for s in self._segments)

    def _snapshot(self):
        with self._lock:
            return [Segment(s.start, s.end, s.received) for s in self._segments]

    def _report(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_report < 0.2:
            return
        self._last_report = now
        if self.on_progress:
            self.on_progress(self._received(), self._snapshot())

    def _same_origin(self, url):
        a, b = urlsplit(url), urlsplit(self.url)
        return (a.hostname or "").lower() == (b.hostname or "").lower() and a.scheme.lower() == b.scheme.lower()

    def _headers_for(self, url, range_value):
        allow_credentials = self._same_origin(url)
        h = {k: v for k, v in self.headers.items() if allow_credentials or k.lower() not in CREDENTIAL_HEADERS}
        h["Accept-Encoding"] = "identity"
        h["Cache-Control"] = "no-cache"
        if range_value:
            h["Range"] = range_value
        return h

    def _get(self, range_value, session=None):
        session = session or self._session
        for attempt in range(MAX_ATTEMPTS):
            while not self._halted:
                left = self._backoff_until - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(.1, left))
            if self._halted:
                raise _Stop()
            r = self._request(range_value, session)
            if r.status_code not in (429, 503):
                return r
            status = r.status_code
            delay = max(retry_after(r.headers.get("Retry-After")), min(300, RATE_LIMIT_BACKOFF * 2**attempt))
            r.close()
            session.close()
            with self._lock:
                self._backoff_until = max(self._backoff_until, time.monotonic() + delay)
            if self.on_status:
                self.on_status(f"HTTP {status}: sunucu bekletiyor; {delay:.0f} saniye bekleniyor. İnen parçalar korunuyor.")
        raise HTTPStatusError(status)

    def _request(self, range_value, session):
        """GET with manual redirects so credentials never reach a host reached through a redirect."""
        url = self._request_url
        for _i in range(15):
            r = (session or self._session).get(url, headers=self._headers_for(url, range_value), stream=True,
                                  allow_redirects=False, timeout=TIMEOUT)
            if r.status_code in (301, 302, 303, 307, 308) and "location" in r.headers:
                url = urljoin(url, r.headers["location"])
                r.close()
                continue
            r.final_url = url
            return r
        raise DownloadError(_("Too many redirects"))

    def _track(self, r):
        with self._lock:
            if self._stopped or self._finished:
                r.close()
                raise _Stop()
            self._responses.add(r)

    def _untrack(self, r):
        with self._lock:
            self._responses.discard(r)
        r.close()

    @property
    def _halted(self):
        return self._stopped or self._finished

    # ---------- Flow ----------

    def _run(self):
        try:
            import os
            can_resume = self.resume_total > 0 and self.resume_segments and os.path.exists(self.part_path)
            if can_resume:
                with self._lock:
                    self._segments = self.resume_segments
                    self._mode = "multi"
                self._run_multi(create=False, total=self.resume_total)
            else:
                self._probe()
        except _Stop:
            pass
        except Exception as e:  # network errors, disk errors
            self._fail(e)

    def _is_page(self, r):
        """A web page where a file was asked for (".exe", ".zip"…). Only its first bytes prove it: some servers label
        real files text/html."""
        from .captypes import _TABLE
        ext = urlsplit(self.url).path.rpartition(".")[2].lower()
        if (ext not in set().union(*_TABLE.values()) or r.headers.get("content-disposition")
                or "text/html" not in (r.headers.get("content-type") or "").lower() or not 200 <= r.status_code <= 299):
            return False
        body = self._get(None)
        try:
            head = next(body.iter_content(1024), b"").lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        finally:
            body.close()
        return head.startswith((b"<!doctype html", b"<html", b"<!--"))

    def _probe(self):
        self._mode = "probing"
        r = self._get("bytes=0-0")
        if self._is_page(r):
            # get.videolan.org shows browsers a "your download starts" page at the file's own address and sends
            # everything else to the file: a 29 KB page was saved as vlc-….exe (user, 2026-12-28).
            r.close()
            self.headers = {k: v for k, v in self.headers.items() if k.lower() != "user-agent"} | {"User-Agent": "mcdm"}
            r = self._get("bytes=0-0")
            if self._is_page(r):
                r.close()
                raise DownloadError(_("The server sent a web page instead of the file. Open the link in the browser and start the download there."))
        try:
            status = r.status_code
            if not 200 <= status <= 299:
                raise HTTPStatusError(status)
            total, ranges = -1, False
            cr = r.headers.get("content-range", "")
            if status == 206 and "/" in cr and cr.rsplit("/", 1)[1].strip().isdigit():
                total, ranges = int(cr.rsplit("/", 1)[1].strip()), True
            else:
                cl = r.headers.get("content-length", "")
                if cl.isdigit():
                    total = int(cl)
                ranges = total > 0 and "bytes" in r.headers.get("accept-ranges", "").lower()
            self._request_url = r.final_url
            name = filename_from_content_disposition(r.headers.get("content-disposition"))
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip() or None
        finally:
            r.close()
        if self._halted:
            return
        if self.on_probe:
            self.on_probe(ProbeResult(total, ranges, name, ctype, self._request_url))

        count = max(1, min(self.segment_count, total // self.min_segment_size)) if ranges else 1
        if ranges and total > 0:
            with self._lock:
                self._segments = make_segments(total, count)
                self._mode = "multi"
            self._run_multi(create=True, total=total)
        else:
            self._run_single()

    def _open_part(self, create, size=None):
        import os
        os.makedirs(os.path.dirname(self.part_path) or ".", exist_ok=True)
        if create or not os.path.exists(self.part_path):
            # A hidden file cannot be reopened with CREATE_ALWAYS ("wb"); remove it first.
            if os.path.exists(self.part_path):
                os.remove(self.part_path)
            with open(self.part_path, "wb") as f:
                if size and size > 0 and hasattr(os, "posix_fallocate"):
                    # Linux: real blocks up front, so parallel ranges land in one contiguous file and a full disk
                    # fails here (ENOSPC, nothing downloaded) instead of in the middle.
                    os.posix_fallocate(f.fileno(), 0, size)
                elif size and size > 0 and is_windows():
                    set_size_without_writing(f, size)
                elif size and size > 0:
                    f.truncate(size)
            hide_file(self.part_path)

    # ----- multi -----

    def _run_multi(self, create, total, again=False):
        if self._halted:
            return   # paused before the part file was opened: a resumed downloader may already own it
        self._open_part(create, total if create else None)
        with self._lock:
            pending = [i for i, s in enumerate(self._segments) if not s.done]
        if not pending:
            self._finish_multi(total, again)
            return
        state = {
            "pending": pending,
            "active": {},                    # index -> thread
            "limit": limiter.max_connections(self.segment_count),
            "throttled_until": 0.0,
            "retries": {},
            "recovery": {},                  # index -> 1: replacement connection, 2: small blocks
            "error": None,
        }
        cond = threading.Condition(self._lock)

        def worker(i):
            outcome, status, err = "done", 0, None
            before = self._segments[i].received
            try:
                outcome, status = self._download_segment(i, RECOVERY_BLOCK_SIZE if state["recovery"].get(i) == 2 else None)
            except _Stop:
                outcome = "stop"
            except HTTPStatusError as e:
                outcome, status = "fatal", e.status
            except OSError as e:
                # Disk errors (full, access denied) are fatal; network errors are retried. Linux has no winerror: ENOSPC.
                is_disk = not isinstance(e, requests.RequestException) and (
                    getattr(e, "winerror", None) is not None or e.errno == errno.ENOSPC)
                outcome, err = ("disk" if is_disk else "retry"), e
            except Exception as e:
                outcome, err = "retry", e
            with cond:
                state["active"].pop(i, None)
                if self._segments[i].received > before:
                    state["retries"][i] = 0  # Retry budget counts consecutive failures without progress.
                elif outcome == "retry" and isinstance(err, requests.Timeout) and state["active"]:
                    outcome = "throttle"   # a host that stalls extra connections (Tau Video): open fewer
                if outcome == "done":
                    if self._segments[i].done:
                        state["limit"] = min(limiter.max_connections(self.segment_count), state["limit"] + 1)
                    else:
                        outcome = "retry"
                if outcome == "fallback":
                    self._fallback.set()
                elif outcome == "continue":
                    state["pending"].append(i)
                elif outcome in ("retry", "throttle"):
                    if outcome == "throttle":
                        state["limit"] = max(1, min(state["limit"], len(state["active"]) + 1) - 1)
                    n = state["retries"].get(i, 0) + 1
                    state["retries"][i] = n
                    mode = state["recovery"].get(i, 0)
                    reason = f"HTTP {status}" if status else str(err or "bağlantı kesildi/zaman aşımı")
                    message = f"{i + 1}. bağlantı: {reason}; yeniden deneme {n}/{MAX_ATTEMPTS}. İnen parçalar korunuyor."
                    if n > MAX_ATTEMPTS:
                        state["error"] = err or (HTTPStatusError(status) if status else DownloadError(reason))
                    elif n >= RECOVERY_ATTEMPTS and mode == 2:
                        state["error"] = DownloadError(f"{i + 1}. kurtarma bağlantısı ve küçük blok denemesi başarısız: {reason}. Parçalar korundu; kullanıcı işlemi bekleniyor.")
                        message = str(state["error"])
                    else:
                        target = i
                        if n >= RECOVERY_ATTEMPTS:
                            state["retries"][i] = 0
                            if mode == 0:
                                seg = self._segments[i]
                                start, end = seg.start + seg.received, seg.end
                                # Transfer ownership of only the missing bytes; never count or write them twice.
                                seg.end = start - 1
                                target = len(self._segments)
                                self._segments.append(Segment(start, end))
                                state["recovery"][target] = 1
                                message = f"{target + 1}. kurtarma bağlantısı açılıyor; {i + 1}. parçanın eksik aralığı: bytes={start}-{end}."
                            else:
                                state["recovery"][i] = 2
                                message = f"{i + 1}. kurtarma bağlantısı ilerlemedi; {RECOVERY_BLOCK_SIZE // 1024} KiB küçük bloklarla deneniyor. Son hata: {reason}"
                        state["pending"].insert(0, target)
                        delay = min(15.0, 1.5 * n) if outcome == "throttle" else min(10.0, n)
                        state["throttled_until"] = max(state["throttled_until"], time.monotonic() + delay)
                    if self.on_status:
                        self.on_status(message)
                elif outcome == "disk":
                    state["error"] = err
                elif outcome == "fatal":
                    state["error"] = HTTPStatusError(status)
                cond.notify_all()
            self._report(force=True)

        with cond:
            while True:
                if self._halted:
                    return
                if state["error"] is not None:
                    break
                if self._fallback.is_set():
                    break
                if not state["active"] and not state["pending"]:
                    break
                now = time.monotonic()
                if now >= state["throttled_until"]:
                    limit = min(state["limit"], limiter.max_connections(self.segment_count))
                    while len(state["active"]) < limit and state["pending"]:
                        i = state["pending"].pop(0)
                        if self._segments[i].done:
                            continue
                        t = threading.Thread(target=worker, args=(i,), daemon=True)
                        state["active"][i] = t
                        t.start()
                    wait = 0.25
                else:
                    wait = min(0.25, state["throttled_until"] - now + 0.05)
                cond.wait(wait)
                cond.release()
                try:
                    self._report()
                finally:
                    cond.acquire()

        if state["error"] is not None:
            self._fail(state["error"])
            return
        if self._fallback.is_set():
            # Server ignored Range and returned 200: close the other connections and use one stream.
            for r in list(self._responses):
                try:
                    r.close()
                except Exception:
                    pass
            deadline = time.monotonic() + 5
            while state["active"] and time.monotonic() < deadline:
                time.sleep(0.05)
            if self._received() > 0:
                self._fail(DownloadError("Sunucu devam isteğini kabul etmedi (HTTP 200). Kısmi dosya korunuyor; baştan indirmek isterseniz İptal edip ardından Sürdür kullanın."))
                return
            with self._lock:
                self._segments = []
            self._run_single()
            return
        self._finish_multi(total, again)

    def _finish_multi(self, total, again):
        """Completes only when the integrity check passes; missing segments are downloaded once more first."""
        if self._halted:
            return
        problem = self._integrity_problem(total)
        if problem is None:
            self._success()
            return
        with self._lock:
            missing = any(not s.done for s in self._segments)
        if missing and not again:
            if self.on_status:
                self.on_status(f"Bütünlük kontrolü: {problem}. Eksik parça yeniden indiriliyor.")
            self._run_multi(create=False, total=total, again=True)
            return
        self._fail(DownloadError(f"Bütünlük kontrolü başarısız: {problem}. Dosya korunuyor; Sürdür ile eksikler indirilebilir."))

    def _integrity_problem(self, total):
        """None when the segments cover 0..total-1 exactly once, each has written its whole length, and the
        part file has that size; otherwise what is wrong."""
        import os
        with self._lock:
            segs = sorted((Segment(s.start, s.end, s.received) for s in self._segments), key=lambda s: s.start)
        pos = 0
        for s in segs:
            if s.length <= 0:
                continue      # a segment whose missing bytes moved to a recovery connection
            if s.start != pos:
                return f"bytes={pos}-{s.start - 1} aralığı hiçbir parçaya ait değil" if s.start > pos \
                    else f"bytes={s.start}-{pos - 1} iki parçaya birden ait"
            if s.received != s.length:
                return f"bytes={s.start}-{s.end} parçasında {s.received}/{s.length} bayt yazıldı"
            pos = s.end + 1
        if pos != total:
            return f"parçalar {pos} baytta bitiyor, dosya {total} bayt olmalı"
        size = os.path.getsize(self.part_path)
        if size != total:
            return f"diskteki dosya {size} bayt, {total} bayt olmalı"
        return None

    def _download_segment(self, i, block_size=None):
        with self._lock:
            seg = self._segments[i]
            start = seg.start + seg.received
            end = min(seg.end, start + block_size - 1) if block_size else seg.end
            total = sum(s.length for s in self._segments)
        if self._fallback.is_set():
            return "stop", 0
        # Each attempt gets its own connection pool, so retries cannot reuse a stalled connection.
        session = requests.Session()
        r = None
        try:
            r = self._get(f"bytes={start}-{end}", session=session)
            self._track(r)
            if r.status_code == 200:
                return "fallback", 200
            if r.status_code in RETRY_STATUSES:
                return "throttle", r.status_code
            if r.status_code != 206:
                return "fatal", r.status_code
            cr = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", ""))
            if not cr or int(cr[1]) != start or not start <= int(cr[2]) <= end or int(cr[3]) != total:
                raise DownloadError("Sunucunun Content-Range yanıtı istenen aralıkla eşleşmiyor; veri yazılmadı.")
            with open(self.part_path, "r+b") as f:
                f.seek(start)
                for chunk in r.iter_content(limiter.chunk_size()):
                    if self._halted or self._fallback.is_set():
                        raise _Stop()
                    if not chunk:
                        continue
                    with self._lock:
                        remaining = end - (seg.start + seg.received) + 1
                        if remaining <= 0:
                            break
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                    # Before the write, so no connection runs a chunk ahead of the limit.
                    limiter.wait(len(chunk), lambda: self._halted or self._fallback.is_set())
                    if self._halted or self._fallback.is_set():
                        raise _Stop()
                    f.write(chunk)
                    with self._lock:
                        seg.received += len(chunk)
                    if seg.start + seg.received > end:
                        break
            return ("continue" if not seg.done and seg.start + seg.received > end else "done"), 206
        except (requests.RequestException, AttributeError, ValueError) as e:
            if self._halted or self._fallback.is_set():
                raise _Stop()
            raise DownloadError(str(e)) from e
        finally:
            try:
                if r is not None:
                    self._untrack(r)
            finally:
                session.close()

    # ----- single -----

    def _run_single(self):
        with self._lock:
            self._mode = "single"
            self._single_received = 0
        self._open_part(create=True)
        r = self._get(None)
        self._track(r)
        try:
            if not 200 <= r.status_code <= 299:
                raise HTTPStatusError(r.status_code)
            # The real GET may differ from the probe (dynamic responses); trust its Content-Length.
            cl = r.headers.get("content-length", "")
            total = int(cl) if cl.isdigit() and not r.headers.get("content-encoding") else -1
            with self._lock:
                self._segments = [Segment(0, total - 1)] if total > 0 else []
            if self.on_probe:
                self.on_probe(ProbeResult(total, False, None, r.headers.get("content-type"), r.final_url))
            with open(self.part_path, "r+b") as f:
                for chunk in r.iter_content(limiter.chunk_size()):
                    if self._halted:
                        raise _Stop()
                    if chunk:
                        limiter.wait(len(chunk), lambda: self._halted)
                        if self._halted:
                            raise _Stop()
                        f.write(chunk)
                        with self._lock:
                            self._single_received += len(chunk)
                            if self._segments:
                                self._segments[0].received = self._single_received
                        self._report()
        except (requests.RequestException, AttributeError, ValueError) as e:
            if self._halted:
                raise _Stop()
            raise DownloadError(str(e))
        finally:
            self._untrack(r)
        if self._halted:
            return
        if total > 0 and self._single_received < total:
            raise DownloadError(_("Connection closed early ({0}/{1} bytes)").format(self._single_received, total))
        self._success()

    # ----- end -----

    def _success(self):
        with self._lock:
            if self._finished or self._stopped:
                return
            self._finished = True
        self._session.close()
        self._report(force=True)
        if self.on_finish:
            self.on_finish(None)

    def _fail(self, error):
        with self._lock:
            if self._finished or self._stopped:
                return
            self._finished = True
            responses = list(self._responses)
        for r in responses:
            try:
                r.close()
            except Exception:
                pass
        self._session.close()
        self._report(force=True)
        if self.on_finish:
            self.on_finish(error if isinstance(error, Exception) else DownloadError(str(error)))


def make_segments(total, count):
    size = total // count
    out = []
    for i in range(count):
        start = i * size
        end = total - 1 if i == count - 1 else start + size - 1
        out.append(Segment(start, end, 0))
    return out


def _header_text(value):
    """Header bytes arrive decoded as Latin-1; many servers send the plain filename= in UTF-8 ("TÃ¼rkÃ§e.pdf").
    Real Latin-1 text is practically never valid UTF-8, so it stays as it is."""
    try:
        return value.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return value


def filename_from_content_disposition(header):
    if not header:
        return None
    # RFC 5987: filename*=UTF-8''name%20with%20spaces.zip
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", header, re.I)
    if m:
        enc = (m.group(1) or "utf-8").strip() or "utf-8"
        try:
            v = unquote(m.group(2).strip(), encoding=enc).strip('"')
        except LookupError:
            v = unquote(m.group(2).strip()).strip('"')
        if v:
            return v
    m = re.search(r'filename\s*=\s*"([^"]*)"', header, re.I)
    if m:
        return _header_text(m.group(1)) or None
    m = re.search(r"filename\s*=\s*([^;]+)", header, re.I)
    if m:
        v = _header_text(m.group(1).strip())
        return v or None
    return None


def set_size_without_writing(f, size):
    """Windows: Python's truncate() grows a file by writing zeros (~3 min for 25 GB on a hard disk) and stop()
    cannot interrupt it; a download paused and resumed in that time had the start of its later segments
    overwritten by those zeros. A sparse file with its end set takes no time and writes nothing."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(f.fileno()))
    ret = wintypes.DWORD()
    # FSCTL_SET_SPARSE; FAT/exFAT refuse it and still grow without writing, with the kernel tracking valid data.
    k32.DeviceIoControl(handle, 0x900C4, None, 0, None, 0, ctypes.byref(ret), None)
    f.flush()
    f.seek(size)
    if not k32.SetEndOfFile(handle):
        raise ctypes.WinError(ctypes.get_last_error())
    f.seek(0)


def unhide_file(path):
    if not is_windows():
        return
    try:
        import ctypes
        FILE_ATTRIBUTE_NORMAL = 0x80
        ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_NORMAL)
    except Exception:
        pass


def hide_file(path):
    """Windows has no dot-files: mark the .part file hidden instead (Linux: the name already starts with a dot)."""
    if not is_windows():
        return
    try:
        import ctypes
        FILE_ATTRIBUTE_HIDDEN = 0x02
        ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass
