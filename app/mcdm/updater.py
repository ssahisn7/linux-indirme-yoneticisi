"""In-app update (user, 2026-11-17: "each time I carry the new version from one machine to the other").
A newer GitHub Release of this repo -> "Güncelleme var" in the main window -> on the user's OK the tag's
source zip replaces the app's files and the app starts again. Releases only (a tag the user tried, never a half-done
push). No token is needed for a public repo; the optional Ayarlar GitHub token is for a private copy."""
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import VERSION, paths
from .store import DEFAULT_USER_AGENT

REPO = "ssahisn7/linux-indirme-yoneticisi"
ROOT = Path(__file__).resolve().parents[2]   # app/mcdm/updater.py -> the folder holding app/ and linux/
# What an update replaces; everything else under ROOT (.git of a clone, old yedek folders) stays as it is.
PARTS = ("app", "linux", "Extension", "firefox", "tests", "README.md", "LICENSE", "THIRD-PARTY-NOTICES.md", ".gitignore", ".gitattributes")
RESUME_FILE = "resume-after-update.json"


class UpdateError(Exception):
    """Shown to the user as it is (Turkish)."""


@dataclass
class Release:
    version: str        # "1.7.13"
    tag: str            # "v1.7.13"
    notes: str
    url: str            # what download() fetches: the tag's source zip


def api():
    return os.environ.get("MCDM_UPDATE_API", "https://api.github.com").rstrip("/")   # tests: a local fake GitHub


def parse_version(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def _request(url, token, accept="application/vnd.github+json"):
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def _open(url, token, opener, timeout, accept="application/vnd.github+json"):
    token = str(token or "").strip()
    try:
        return opener(_request(url, token, accept), timeout=timeout)
    except urllib.error.HTTPError as e:
        if not token or e.code not in (401, 403, 404):
            raise
        try:
            return opener(_request(url, "", accept), timeout=timeout)
        except OSError:
            raise e from None


def check(token, opener=urllib.request.urlopen, current=VERSION):
    """-> the latest Release when it is newer than current, else None."""
    try:
        with _open(f"{api()}/repos/{REPO}/releases/latest", token, opener, 20) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise UpdateError("GitHub token geçersiz ya da süresi dolmuş.") from e
        if e.code in (403, 429):
            raise UpdateError("GitHub istek sınırı doldu ya da erişim reddedildi; daha sonra yeniden denenecek.") from e
        if e.code == 404:
            raise UpdateError(f"Sürüm bilgisi okunamadı: {REPO} deposu okunamıyor "
                              "ya da henüz yayınlanmış sürüm yok.") from e
        raise UpdateError(f"GitHub yanıt vermedi (HTTP {e.code}).") from e
    except OSError as e:
        raise UpdateError(f"GitHub'a ulaşılamadı: {e}") from e
    found, have = parse_version(data.get("tag_name")), parse_version(current)
    if not found or not have or found <= have:
        return None
    return release_from(data)


def release_from(data):
    return Release(version=".".join(map(str, parse_version(data["tag_name"]))), tag=data["tag_name"],
                   notes=str(data.get("body") or "").strip(), url=data["zipball_url"])


def work_dir():
    d = paths.data_dir() / "update"
    d.mkdir(parents=True, exist_ok=True)
    return d


class _KeepAlive:
    def putheader(self, header, *values):
        super().putheader(header, *(("keep-alive",) if header.lower() == "connection" else values))


class _KeepAliveHTTP(_KeepAlive, http.client.HTTPConnection):
    pass


class _KeepAliveHTTPS(_KeepAlive, http.client.HTTPSConnection):
    pass


class _KeepAliveHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_KeepAliveHTTP, req)


class _KeepAliveHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_KeepAliveHTTPS, req)


def _download_open(request, timeout):
    return urllib.request.build_opener(_KeepAliveHTTPHandler, _KeepAliveHTTPSHandler).open(request, timeout=timeout)


DOWNLOAD_TRIES = 4


def download(release, token, progress=lambda done, total: None, opener=_download_open, dest=None, sleep=time.sleep):
    """-> the downloaded zip (dest/<version>.zip); written as .part first."""
    dest = Path(dest or work_dir())
    part, final = dest / f"{release.version}.zip.part", dest / f"{release.version}.zip"
    # a release asset wants octet-stream; the tag's source zip answers 415 to it (seen 2026-11-17)
    accept = "application/octet-stream" if "/releases/assets/" in release.url else "application/vnd.github+json"
    for attempt in range(1, DOWNLOAD_TRIES + 1):
        try:
            with _open(release.url, token, opener, 60, accept) as r, open(part, "wb") as f:
                total, done = int(r.headers.get("Content-Length") or 0), 0
                while chunk := r.read(1 << 16):
                    f.write(chunk)
                    done += len(chunk)
                    progress(done, total)
            if (not total or done == total) and zipfile.is_zipfile(part):
                break
        except urllib.error.HTTPError as e:
            raise UpdateError(f"Güncelleme indirilemedi (HTTP {e.code}).") from e
        except http.client.HTTPException:
            pass
        except OSError as e:
            if attempt == DOWNLOAD_TRIES:
                raise UpdateError(f"Güncelleme indirilemedi: {e}") from e
        if attempt == DOWNLOAD_TRIES:
            raise UpdateError("Güncelleme eksik indi: bağlantı her denemede yarıda kesildi. "
                              "Başka bir internet bağlantısıyla yeniden deneyin.")
        sleep(attempt)
    part.replace(final)
    return final


def extract(zip_path, dest):
    """Unpacks under dest without the zip's top folder ('ssahisn7-linux-indirme-yoneticisi-<sha>/'), keeping the
    files' unix modes (run.sh must stay executable); a name leaving dest is refused."""
    dest = Path(dest)
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            rel = m.filename.split("/", 1)[1] if "/" in m.filename else ""
            if not rel or m.is_dir():
                continue
            target = (dest / rel).resolve()
            if dest.resolve() not in target.parents:
                raise UpdateError("Güncelleme dosyasında klasör dışına çıkan bir yol var.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            mode = (m.external_attr >> 16) & 0o777
            if mode:
                os.chmod(target, mode)
    for sh in (dest / "linux").glob("*.sh"):   # whatever the zip says about modes
        os.chmod(sh, os.stat(sh).st_mode | 0o111)


def staged_version(folder):
    init = Path(folder) / "app" / "mcdm" / "__init__.py"
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"), re.M) if init.is_file() else None
    return m.group(1) if m else None


def venv_python():
    return Path(sys.executable)   # run.sh starts the app with the venv made by linux/setup.sh


def apply(zip_path, release, root=ROOT, python=None, run=subprocess.run):
    """Unpacks the release next to root, checks it, installs changed requirements into the venv, then swaps the
    PARTS (the old ones go to <root>-yedek-<old version>, only the latest backup is kept). Any failure before the
    swap leaves the running version untouched; a failure during the swap puts the old files back."""
    root = Path(root)
    staging = root.parent / f".{root.name}-update-{release.version}"
    extract(zip_path, staging)
    if not (staging / "app" / "main.py").is_file() or staged_version(staging) != release.version:
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError(f"İndirilen dosya {release.tag} sürümü değil; kurulmadı.")
    new_req, old_req = staging / "app" / "requirements.txt", root / "app" / "requirements.txt"
    # by lines: a Windows-edited copy (autocrlf) has CRLF, GitHub's zip LF -> pip ran on every update
    if new_req.is_file() and (not old_req.is_file()
                              or new_req.read_bytes().splitlines() != old_req.read_bytes().splitlines()):
        r = run([str(python or venv_python()), "-m", "pip", "install", "--quiet", "-r", str(new_req)],
                capture_output=True, text=True, timeout=900)
        if r.returncode:
            shutil.rmtree(staging, ignore_errors=True)
            last = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
            raise UpdateError("Gerekli Python paketleri kurulamadı; güncelleme yapılmadı. " + last[0][:200])
    for old in root.parent.glob(f"{root.name}-yedek-*"):
        if old.is_dir() and (old / "app").is_dir():   # our earlier backups only (not the user's own copies)
            shutil.rmtree(old, ignore_errors=True)
    backup = root.parent / f"{root.name}-yedek-{VERSION}"
    backup.mkdir(exist_ok=True)
    moved = []
    try:
        for name in PARTS:
            if (root / name).exists():
                shutil.move(str(root / name), str(backup / name))
                moved.append(name)
            if (staging / name).exists():
                shutil.move(str(staging / name), str(root / name))
    except OSError as e:
        for name in PARTS:   # back to the running version
            if name in moved:
                if (root / name).exists():
                    shutil.rmtree(root / name) if (root / name).is_dir() else (root / name).unlink()
                shutil.move(str(backup / name), str(root / name))
        raise UpdateError(f"Dosyalar değiştirilemedi, eski sürüm geri kondu: {e}") from e
    shutil.rmtree(staging, ignore_errors=True)
    Path(zip_path).unlink(missing_ok=True)
    return backup


def save_resume(ids, folder=None):
    """Downloads that were running: started again after the restart (store.shutdown leaves them paused)."""
    (Path(folder or paths.data_dir()) / RESUME_FILE).write_text(json.dumps(list(ids)), encoding="utf-8")


def take_resume(folder=None):
    f = Path(folder or paths.data_dir()) / RESUME_FILE
    try:
        ids = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    f.unlink(missing_ok=True)
    return [str(i) for i in ids] if isinstance(ids, list) else []


def relaunch_command(root=ROOT, pid=None, background=False):
    cmd = [str(Path(root) / "linux" / "run.sh"), "--after-update", str(pid or os.getpid())]
    return cmd + (["--background"] if background else [])


def relaunch(prepared=None, background=False, root=ROOT, popen=subprocess.Popen):
    """The new version, started before this one quits; it waits for this process (wait_for_previous).
    prepared: what apply() returned (the Windows exe build needs it; here the files are already in place)."""
    popen(relaunch_command(root, os.getpid(), background), start_new_session=True, stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def wait_for_previous(argv, timeout=30.0, sleep=None, alive=None):
    """--after-update <pid>: the old version still holds the single-instance lock until it exits."""
    if "--after-update" not in argv:
        return
    try:
        pid = int(argv[argv.index("--after-update") + 1])
    except (IndexError, ValueError):
        return
    sleep = sleep or time.sleep

    def _alive(p):
        try:
            os.kill(p, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
    alive = alive or _alive
    waited = 0.0
    while alive(pid) and waited < timeout:
        sleep(0.2)
        waited += 0.2
