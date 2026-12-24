"""Local HTTP bridge on 127.0.0.1 for the browser extensions.

Only browser extensions may talk to it: requests need an extension Origin (chrome-extension://, moz-extension://,
safari-web-extension://) or — when Chrome omits Origin on GETs covered by host permissions — no Origin plus the
X-MCDM-Extension header, which a web page cannot send without a CORS preflight that is rejected here.
"""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from PySide6.QtCore import QObject, Signal

from . import VERSION, i18n
from . import nativehost
from .i18n import _
from .store import NewDownloadRequest, main
from . import video as vd
from .system import is_windows

EXTENSION_ORIGINS = ("chrome-extension://", "safari-web-extension://", "moz-extension://")


def origin_allowed(origin):
    if not origin or origin == "null":
        return False
    return origin.startswith(EXTENSION_ORIGINS)


def extension_request(headers):
    origin = headers.get("origin")
    if origin_allowed(origin):
        return True
    return origin is None and bool(headers.get("x-mcdm-extension"))


# Season / anime-site endpoints: refused while Ayarlar ▸ Genel ▸ "Anime özellikleri" is off
ANIME_PATHS = ("/animecix/", "/turkanime/", "/anizium/", "/seasons/")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    @property
    def allow_reuse_address(self):   # Windows: SO_REUSEADDR lets a second app take the port; Linux: TIME_WAIT blocks a restart
        return not is_windows()


class ServerController(QObject):
    status_changed = Signal()
    animecix_requested = Signal(object)   # {url, title}; app.py opens the AnimeciX season dialog

    def __init__(self, store, settings):
        super().__init__()
        self.store = store
        self.settings = settings
        self.status_text = _("Not started")
        self.running = False
        self.extension_connections = {}   # browser -> time.time()
        self._server = None
        self._thread = None
        self.start()
        settings.on_change(lambda k, v: k == "serverPort" and main(self.start))

    def port(self):
        return max(1024, min(65535, int(self.settings.serverPort)))

    def is_extension_connected(self, browser, within=120):
        t = self.extension_connections.get(browser)
        return t is not None and time.time() - t < within

    def start(self):
        self.stop()
        port = self.port()
        controller = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "MCDownloadManager"

            def log_message(self, *args):   # no console under pythonw
                pass

            def _respond(self, status, obj, origin):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(status, "OK" if status == 200 else "Error")
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                # CORS headers only for allowed extension origins; ordinary web pages get none.
                if origin_allowed(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type, X-MCDM-Extension, X-MCDM-Extension-Id")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                    self.send_header("Access-Control-Allow-Local-Network", "true")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def _handle(self):
                headers = {k.lower(): v for k, v in self.headers.items()}
                length = int(headers.get("content-length") or 0)
                if length > 16_000_000:
                    self._respond(413, {"ok": False, "error": "too large"}, headers.get("origin"))
                    return
                body = self.rfile.read(length) if length > 0 else b""
                done = threading.Event()
                result = {}

                def run():
                    try:
                        result["r"] = controller.handle(self.command, self.path, headers, body)
                    except Exception as e:
                        result["r"] = (500, {"ok": False, "error": str(e)})
                    done.set()
                main(run)
                if not done.wait(15):
                    result["r"] = (503, {"ok": False, "error": "busy"})
                status, obj = result["r"]
                self._respond(status, obj, headers.get("origin"))

            do_GET = do_POST = do_OPTIONS = _handle

        try:
            srv = _Server(("127.0.0.1", port), Handler)
        except OSError as e:
            self.running = False
            self.status_text = _("Error: {0} (port {1} may be in use)").format(e.strerror or e, port)
            self.status_changed.emit()
            return
        self._server = srv
        self._thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="mcdm-bridge", daemon=True)
        self._thread.start()
        self.running = True
        self.status_text = _("Listening on 127.0.0.1:{0}").format(port)
        self.status_changed.emit()

    def stop(self):
        if self._server:
            srv, self._server = self._server, None
            threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()
            self.running = False
            self.status_text = _("Stopped")

    def _host_allowed(self, host):
        if not host:
            return False
        port = self.port()
        return host.lower() in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")

    def _note_connection(self, path, headers):
        browser = "other"
        origin = headers.get("origin") or ""
        if origin.startswith("safari-web-extension://"):
            browser = "safari"
        elif origin.startswith("chrome-extension://"):
            browser = "chrome"
        elif origin.startswith("moz-extension://"):
            browser = "firefox"
        h = (headers.get("x-mcdm-extension") or "").lower()
        if h in ("safari", "chrome", "brave", "edge", "opera", "operagx", "firefox"):
            browser = h
        q = parse_qs(urlsplit(path).query)
        if q.get("browser"):
            browser = q["browser"][0].lower()
        self.extension_connections[browser] = time.time()
        # Chromium extension ids may call the native host that launches the app.
        ext_id = headers.get("x-mcdm-extension-id")
        if origin.startswith("chrome-extension://"):
            ext_id = origin[len("chrome-extension://"):].split("/")[0]
        if ext_id and nativehost.is_valid_chromium_id(ext_id.lower()):
            nativehost.note_extension_id(self.settings, ext_id.lower())
        self.status_changed.emit()

    def handle(self, method, raw_path, headers, body):
        if not extension_request(headers) or not self._host_allowed(headers.get("host")):
            return 403, {"ok": False, "error": "forbidden"}
        if method == "OPTIONS":
            return 200, {"ok": True}
        self._note_connection(raw_path, headers)
        path = urlsplit(raw_path).path
        store = self.store

        if path.startswith(ANIME_PATHS) and not self.settings.animeFeatures:
            return 403, {"ok": False, "error": "Anime özellikleri kapalı (uygulamada Ayarlar ▸ Genel)."}

        if method == "POST" and path == "/animecix/open":
            try:
                from .animecix import title_id
                obj = json.loads(body or b"{}")
                title_id(obj.get("url") if isinstance(obj, dict) else None)
            except (ValueError, TypeError) as e:
                return 400, {"ok": False, "error": str(e)}
            self.animecix_requested.emit(dict(url=obj["url"], title=str(obj.get("title") or "")[:200]))
            return 200, {"ok": True}

        if method == "POST" and path == "/turkanime/open":
            try:
                from .turkanime import parse_page
                obj = json.loads(body or b"{}")
                parse_page(obj.get("url") if isinstance(obj, dict) else None)
            except (ValueError, TypeError) as e:
                return 400, {"ok": False, "error": str(e)}
            self.animecix_requested.emit(dict(url=obj["url"], site="turkanime"))
            return 200, {"ok": True}

        if path.startswith("/anizium/lookup/") and getattr(self, "anizium", None):
            try:   # TürkAnime fallback: the extension runs Anizium's search in the signed-in browser (anizium_lookup.py)
                import uuid
                if method == "GET" and path == "/anizium/lookup/next":
                    client = parse_qs(urlsplit(raw_path).query).get("client", [""])[0]
                    uuid.UUID(client)
                    return 200, {"ok": True, "next": self.anizium.next(client)}
                if method == "POST" and path == "/anizium/lookup/result":
                    obj = json.loads(body or b"{}")
                    if not isinstance(obj, dict):
                        raise ValueError("Invalid lookup result")
                    self.anizium.finish(obj)
                    return 200, {"ok": True}
                return 404, {"ok": False, "error": "unknown lookup endpoint"}
            except (ValueError, TypeError) as e:
                return 400, {"ok": False, "error": str(e)}

        if path.startswith("/seasons/") and hasattr(self, "seasons"):
            try:
                from .seasons import episode_url
                import uuid
                if method == "GET" and path == "/seasons/next":
                    client = parse_qs(urlsplit(raw_path).query).get("client", [""])[0]
                    uuid.UUID(client)
                    return 200, {"ok": True, "next": self.seasons.next(client)}
                obj = json.loads(body or b"{}")
                if not isinstance(obj, dict):
                    raise ValueError("Invalid season request")
                if method == "POST" and path == "/seasons/preview":
                    _, season, _ = episode_url(obj.get("url"))
                    uuid.UUID(obj.get("client", ""))
                    nums = obj.get("seasons", [])
                    if not isinstance(nums, list) or not nums or len(nums) > 30 or any(type(n) is not int or not 1 <= n <= 999 for n in nums):
                        raise ValueError("Invalid season list")
                    title = str(obj.get("title", "")).strip()[:100]
                    if not title or season not in nums:
                        raise ValueError("Invalid series title/season")
                    from .seasons import episode_numbers, media_size
                    p, _, _ = episode_url(obj["url"])
                    episodes = obj.get("episodes", [])
                    episode_numbers(episodes, p, season)
                    self.seasons.preview_requested.emit(dict(url=obj["url"], season=season, seasons=sorted(set(nums)),
                        title=title, client=obj["client"], episodes=episodes, sampleSize=media_size(obj.get("sampleSize"))))
                    return 200, {"ok": True}
                if method == "POST" and path == "/seasons/capture":
                    self.seasons.capture(obj)
                    return 200, {"ok": True}
                return 404, {"ok": False, "error": "unknown season endpoint"}
            except (ValueError, KeyError, TypeError, StopIteration, OSError) as e:
                return 400, {"ok": False, "error": str(e)}

        if method == "GET" and path == "/ping":
            return 200, {
                "ok": True,
                "app": "MCDownloadManager",
                "version": VERSION,
                "platform": "windows" if is_windows() else "linux",
                "language": i18n.language(),   # the extension shows its texts in the app's language
                "ytdlp": vd.locate_ytdlp(self.settings.ytdlpPath) is not None,
                "active": store.active_count,
                "captureExtensions": self.settings.capture_extensions,
                "animeFeatures": bool(self.settings.animeFeatures),   # the extension shows its anime panels only then
            }

        if method == "GET" and path == "/downloads":
            return 200, {"ok": True, "items": [{
                "id": i.id, "name": i.fileName, "state": i.state, "progress": i.progress,
                "speed": i.speed, "total": i.totalBytes, "received": i.receivedBytes, "stage": i.stage,
            } for i in store.items[:50]]}

        if method == "POST" and path == "/download":
            try:
                obj = json.loads(body or b"{}")
            except ValueError:
                obj = None
            url = obj.get("url") if isinstance(obj, dict) else None
            if not isinstance(url, str) or not re.match(r"^https?://", url, re.I):
                return 400, {"ok": False, "error": "invalid url"}

            def s(k):
                v = obj.get(k)
                return v if isinstance(v, str) and v else None
            subdir = s("subdir") or ""
            parts = subdir.replace("\\", "/").split("/") if subdir else []
            reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
            if (len(parts) > 3 or any(not p or p in (".", "..") or len(p) > 100 or
                p.split(".")[0].upper() in reserved or re.search(r'[<>:"|?*\x00-\x1f]', p) or
                p.endswith((" ", ".")) for p in parts)):
                return 400, {"ok": False, "error": "invalid subdirectory"}
            audio_lang = s("audioLanguage") or ""
            subtitle_langs = s("subtitleLanguages") or ""
            language = r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?"
            if (audio_lang and not re.fullmatch(language, audio_lang)) or (subtitle_langs and not re.fullmatch(
                    language + r"(?:," + language + r")*", subtitle_langs)):
                return 400, {"ok": False, "error": "invalid language"}
            height = obj.get("videoMaxHeight")
            if height is not None and (type(height) is not int or height not in (-2, -1, 0, 360, 480, 720, 1080, 1440, 2160)):
                return 400, {"ok": False, "error": "invalid video quality"}
            container = s("videoContainer") or ""
            if container and container not in ("mp4", "mkv", "webm", "original"):
                return 400, {"ok": False, "error": "invalid video container"}
            audio_url = s("audioUrl") or ""
            if audio_url and not (vd.is_instagram_cdn(url) and vd.is_instagram_cdn(audio_url)
                                  and audio_url.lower().startswith("https://")):
                return 400, {"ok": False, "error": "invalid audio url"}
            req = NewDownloadRequest(url=url, fileName=s("filename"), referer=s("referer"), audioUrl=audio_url,
                                     userAgent=s("userAgent"), cookieHeader=s("cookieHeader"),
                                     kind="video" if obj.get("kind") == "video" else "file",
                                     subdir="/".join(parts), audioLanguage=audio_lang,
                                     subtitleLanguages=subtitle_langs, videoMaxHeight=height,
                                     videoContainer=container)
            if isinstance(obj.get("cookies"), list):
                req.cookies = [c for c in obj["cookies"] if isinstance(c, dict)]
            if isinstance(obj.get("headers"), dict):
                req.extraHeaders = {str(k): str(v) for k, v in obj["headers"].items()}
            if isinstance(obj.get("segments"), int):
                req.segments = obj["segments"]
            item = store.add(req)
            return 200, {"ok": True, "id": item.id}

        if method == "POST" and path == "/grab":
            try:
                obj = json.loads(body or b"{}")
            except ValueError:
                obj = None
            if not isinstance(obj, dict) or not isinstance(obj.get("links"), list):
                return 400, {"ok": False, "error": "links required"}
            page = obj.get("pageUrl")
            data = {
                "pageUrl": page if isinstance(page, str) and re.match(r"^https?://", page, re.I) else "",
                "title": str(obj.get("title") or "")[:300],
                "links": [l for l in obj["links"] if isinstance(l, dict) and isinstance(l.get("url"), str)],
                "userAgent": obj.get("userAgent") if isinstance(obj.get("userAgent"), str) else None,
                "cookieHeader": obj.get("cookieHeader") if isinstance(obj.get("cookieHeader"), str) else None,
            }
            store.grab_requested.emit(data)
            return 200, {"ok": True, "count": len(data["links"])}

        if method == "POST" and path == "/action":
            try:
                obj = json.loads(body or b"{}")
            except ValueError:
                obj = {}
            id_, action = obj.get("id"), obj.get("action")
            if not isinstance(id_, str) or not isinstance(action, str):
                return 400, {"ok": False, "error": "id and action required"}
            fn = {"pause": store.pause, "resume": store.resume, "cancel": store.cancel, "remove": store.remove}.get(action)
            if not fn:
                return 400, {"ok": False, "error": "unknown action"}
            fn(id_.upper())
            return 200, {"ok": True}

        return 404, {"ok": False, "error": "not found"}
