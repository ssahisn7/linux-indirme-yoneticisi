"""TürkAnime archive on this PC, the archive README's steps (git clone + python -m http.server 8140) done by the app:
the repo's zip goes to the data folder and the app itself serves it on 127.0.0.1:8140. No git or Python needed."""
import functools
import http.server
import shutil
import threading
import urllib.error
import urllib.request
import zipfile

from . import paths
from .store import DEFAULT_USER_AGENT

# The original (GenesisAnime/TurkAnimeTV__Arsiv) is gone: the account was deleted and "Kur" answered 404 (2026-11-17).
# Same-format copies, tried in order: spiritkiller's is kept up (dead links pruned into kaldirilan.js), emi-ran's
# is a frozen snapshot of the original, kept as the fallback for when one copy disappears too.
ZIPS = ("https://codeload.github.com/spiritkiller/TurkAnimeTV_Arsiv/zip/refs/heads/main",
        "https://codeload.github.com/emi-ran/TurkAnimeTV_Arsiv/zip/refs/heads/main")
# The user's own private copy of the original (taken from the server's 2026-11-04 install, user 2026-11-17): tried
# first when Ayarlar has a GitHub token that can read it; without one, or when it is refused, the copies above.
OWN = "https://api.github.com/repos/ssahisn7/turkanime-arsiv/zipball/main"
SOURCE_NAMES = {OWN: "kendi özel arşivin", ZIPS[0]: "spiritkiller kopyası", ZIPS[1]: "emi-ran kopyası"}
PORT = 8140
_server = None


def folder():
    return paths.data_dir() / "turkanime-arsiv"


def installed(root=None):
    return ((root or folder()) / "search.html").is_file()


def running(port=PORT, opener=urllib.request.urlopen):
    """An archive already answers on this PC (the user's own `python -m http.server 8140`, or ours)."""
    try:
        with opener(f"http://127.0.0.1:{port}/search.html", timeout=0.5) as r:
            return r.status == 200
    except OSError:
        return False


def _download(url, part, progress, opener, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_USER_AGENT, **(headers or {})})
    with opener(req, timeout=60) as r, open(part, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0   # codeload sends no length: 0 = unknown
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            progress(done, total)


def install(progress=lambda done, total: None, root=None, opener=urllib.request.urlopen, token=""):
    """Downloads and unpacks the archive; the old copy is replaced only once the new one is complete.
    -> the source's name (SOURCE_NAMES), shown in Ayarlar."""
    root = root or folder()
    part, new, old = (root.with_name(root.name + s) for s in (".zip.part", ".new", ".old"))
    token = str(token or "").strip()
    sources = ([(OWN, {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})] if token else [])
    sources += [(url, {}) for url in ZIPS]
    for i, (url, headers) in enumerate(sources):
        try:
            _download(url, part, progress, opener, headers)
            break
        except urllib.error.HTTPError as e:   # 404: that copy is gone too; 401/403: the token can't read ours
            if e.code not in (401, 403, 404) or i == len(sources) - 1:
                raise
    shutil.rmtree(new, ignore_errors=True)
    with zipfile.ZipFile(part) as z:
        for m in z.infolist():
            rel = m.filename.split("/", 1)[1] if "/" in m.filename else ""   # drops 'TurkAnimeTV_Arsiv-main/'
            if not rel or m.is_dir():
                continue
            dest = (new / rel).resolve()
            if new.resolve() not in dest.parents:   # a name like '../x' must not write outside the folder
                raise ValueError("Arşiv dosyasında klasör dışına çıkan bir yol var.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    if not installed(new):
        raise ValueError("İndirilen arşivde search.html yok.")
    shutil.rmtree(old, ignore_errors=True)
    if root.exists():
        root.rename(old)
    new.rename(root)
    shutil.rmtree(old, ignore_errors=True)
    part.unlink()
    return SOURCE_NAMES[url]


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_a):   # no console in the frozen app
        pass


def serve(root=None, port=PORT):
    """Starts serving the local copy -> its search.html address. An archive already answering on the port (the
    user's own `python -m http.server 8140`) is used as it is: that one listens on [::], so binding 127.0.0.1 would
    still succeed and hide it behind our server (seen 2026-11-04: 404 for search.html)."""
    global _server
    if _server is None:
        if not installed(root) or running(port):
            return f"http://127.0.0.1:{port}/search.html"
        try:
            _server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(_Quiet, directory=str(root or folder())))
        except OSError:
            return f"http://127.0.0.1:{port}/search.html"
        threading.Thread(target=_server.serve_forever, name="turkanime-site", daemon=True).start()
    return f"http://127.0.0.1:{_server.server_address[1]}/search.html"


def stop():
    global _server
    if _server is not None:
        _server.shutdown()
        _server.server_close()
        _server = None
