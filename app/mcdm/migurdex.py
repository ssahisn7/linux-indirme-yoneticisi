"""Migurdex (github.com/roxyrekt/Migurdex) as the last source of the anime chain (user, 2026-11-30):
Anizium -> AnimeciX -> TürkAnime; when those have only a video under 1080p, or nothing, Migurdex's sites are tried.

Migurdex runs as a local service (its own API, bound to 127.0.0.1 only: it has no authentication) and lists, per
episode, the videos its 15 site plugins find. Many of them are listed but do not download (measured 2026-11-30:
every VK MP4 answers 400, most Google Drive MP4 copies 403, AnizmPlayer m3u8 answers 200 with an HTML page), so a
source counts only after verify() has read the start of the real video. Anizium and AnimeciX are left out: the app
reads both itself, and Migurdex's Anizium plugin skips the subscription (user's decision: not used)."""
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import animecix

API = "http://127.0.0.1:7045/api/v1"
SKIP_PROVIDERS = {"anizium", "animecix"}
# tried first (measured 2026-11-30: 1080p MP4 / m3u8 that downloads); the rest follow in the API's order
PREFERRED = ("OpenAnime", "TurkAnime", "Anizm", "TrAnimeIzle", "TRAnimeci", "AniHub", "Animim", "SonAnime")
GOAL = 1080
MAX_TRIES = 12          # verified downloads per episode, so a site listing 40 dead copies does not take minutes
SICK_AFTER, SICK_FOR = 3, 30 * 60   # a site failing this often in a row is left out for this long
SEARCH_TTL = 24 * 3600
DEFAULT_EXE = Path.home() / ".local/share/migurdex/api/Migurdex.Api"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0 Safari/537.36"


class Found(tuple):
    """(url, size, label, referer, headers, group) like the other sites' resolve(), plus where it came from."""

    def __new__(cls, url, size, label, referer, headers, group, provider="", hls=False):
        self = super().__new__(cls, (url, size, label, referer, headers, group))
        self.provider, self.hls, self.height = provider, hls, animecix.label_height(label)
        return self


def _plain(name):
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").casefold().replace("ı", "i")).strip()


_SEQUEL = re.compile(r"^(.+?)\s*(?:(\d{1,2})\s*\.\s*sezon|(\d{1,2})(?:st|nd|rd|th)?\s+season|season\s+(\d{1,2}))$", re.I)


def sequel(title):
    """"X 2. Sezon" / "X 2.Sezon" / "X Season 2" / "X 2nd Season" -> ("X", 2); anything else -> (title, 0).
    A bare trailing number is not a season here ("Mob Psycho 100"); a "Part 2" title only matches by its full name."""
    m = _SEQUEL.match(str(title or "").strip())
    if not m:
        return title, 0
    n = int(next(g for g in m.groups()[1:] if g))
    return m.group(1).strip(" :-"), n


def titles(rec):
    return [t for t in [rec.get("title"), rec.get("englishTitle"), rec.get("romajiTitle"),
                        *(rec.get("alternativeTitles") or [])] if t]


def matches(rec, names, season):
    """-> "series" (the name itself: its season `season` is read from the episode list), "sequel" (a series of
    its own for that season, "X 2. Sezon"), or "". Only exact names count, like AnimeciX's lookup: a near hit is
    another series."""
    want = {_plain(n) for n in names if _plain(n)}
    for t in titles(rec):
        if _plain(t) in want:
            base, n = sequel(t)
            if n > 1:   # the matched name already carries a season ("Mahoutsukai no Yome 2. Sezon" in the list)
                return "sequel" if n == season else ""
            return "series"
        base, n = sequel(t)
        if n and _plain(base) in want and n == season:
            return "sequel"
    return ""


def episode_map(details, kind, season):
    """Episode list of a matched series -> {episode number: Migurdex episode id} for `season`."""
    eps = [e for e in details.get("episodes") or [] if e.get("id") and e.get("number") is not None]
    if kind == "series":
        seasons = {e.get("season") for e in eps if e.get("season")}
        if len(seasons) > 1 or (seasons and season not in seasons and season != 1):
            eps = [e for e in eps if e.get("season") == season]
        elif season != 1:   # one-season list: it is season 1, unless the list says otherwise
            eps = [e for e in eps if e.get("season") == season]
    out = {}
    for e in eps:
        try:
            n = int(float(e["number"]))
        except (TypeError, ValueError):
            continue
        out.setdefault(n, str(e["id"]))
    return out


def rank(sources, group=""):
    """Downloadable candidates, best first: height, then MP4 before m3u8, then the season's fansub.
    Embeds (not resolved by Migurdex) and videos with separate subtitle files (softsub: the video alone would be
    without Turkish subtitles; OpenAnime's are decoded by a third-party site, user: keep off) are left out."""
    seen, out = set(), []
    for s in sources or []:
        url, kind = s.get("url") or "", str(s.get("type") or "").lower()
        if not url.startswith("http") or kind not in ("mp4", "m3u8") or s.get("subtitles") or url in seen:
            continue
        seen.add(url)
        height = int(s.get("height") or 0) or animecix.label_height(s.get("quality"))
        out.append((height, kind, s))
    out.sort(key=lambda r: (-r[0], r[1] != "mp4", (r[2].get("group") or "") != group))
    return [(h, s) for h, _k, s in out]


def _open(url, headers, timeout=20, opener=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {}), "Range": "bytes=0-2047"})
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
        return r.status, r.headers, r.read(4096), r.geturl()


def verify(src, opener=None):
    """Reads the start of the video itself; raises ValueError saying why it does not download. -> size (0: unknown)
    MP4: 200/206 and an MP4 header ('ftyp'), not an HTML page. m3u8: a real playlist ('#EXTM3U'); a master
    playlist's first variant, then the first segment must answer with data that is not HTML."""
    headers = src.get("headers") or {}
    try:
        status, h, body, final = _open(src["url"], headers, opener=opener)
        if str(src.get("type")).lower() == "mp4":
            ctype = (h.get("Content-Type") or "").lower()
            if "html" in ctype or body.lstrip()[:1] == b"<":
                raise ValueError("video yerine sayfa geliyor")
            if body[4:8] != b"ftyp" and not ctype.startswith("video/"):
                raise ValueError(f"MP4 değil ({ctype or 'tür yok'})")
            total = re.search(r"/(\d+)$", h.get("Content-Range") or "")
            return int(total.group(1)) if total else int(h.get("Content-Length") or 0) if status == 200 else 0
        for _hop in range(3):   # master -> media playlist -> first segment
            text = body.decode("utf-8", "replace")
            if not text.lstrip().startswith("#EXTM3U"):
                raise ValueError("m3u8 yerine sayfa geliyor" if "<" in text[:200] else "m3u8 değil")
            nxt = next((ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")), None)
            if not nxt:
                raise ValueError("m3u8 boş")
            url = urllib.parse.urljoin(final, nxt)
            status, h, body, final = _open(url, headers, opener=opener)
            if "#EXT-X-STREAM-INF" in text:
                continue
            if "html" in (h.get("Content-Type") or "").lower() or not body:
                raise ValueError("ilk parça inmiyor")
            return 0
        raise ValueError("m3u8 çözülemedi")
    except urllib.error.HTTPError as e:
        raise ValueError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        raise ValueError(f"bağlanılamadı ({getattr(e, 'reason', e)})") from None


class Migurdex:
    """Client of the local Migurdex API. Thread safe; one instance per app (the AnimeciX queue's worker uses it)."""

    def __init__(self, settings=None, cache_file=None, get=None, opener=None, start=True):
        self.settings, self.cache_file = settings, Path(cache_file) if cache_file else None
        self._get, self.opener, self.may_start = get, opener, start
        self.lock = threading.Lock()
        self.proc = None
        # the API outlives the app when the app is killed: its pid is kept, so the next app run (or Kur / Güncelle)
        # can stop it; else an API left from before an update ran on deleted files and listed no site (2026-11-30)
        self.pid_file = self.cache_file.with_name("migurdex-api.pid") if self.cache_file else None
        self.sick = {}        # provider -> [failures in a row, left out until]
        self.details = {}     # (provider, id) -> details
        self.picked = {}      # (title, season) -> (provider, group) that worked: tried first for the next episode
        self.searches = {}    # plain name -> (time, results)
        self.blocked = {}     # provider -> its search error ("HTTP 403": Cloudflare), for the skip message
        if self.cache_file and self.cache_file.exists():
            try:
                self.searches = {k: tuple(v) for k, v in json.loads(self.cache_file.read_text(encoding="utf-8")).items()}
            except (OSError, ValueError):
                self.searches = {}

    # ---------- the service ----------
    @property
    def enabled(self):
        return bool(getattr(self.settings, "migurdexEnabled", True)) if self.settings is not None else True

    def exe(self):
        custom = getattr(self.settings, "migurdexApiPath", "") if self.settings is not None else ""
        return Path(custom).expanduser() if custom else DEFAULT_EXE

    def get(self, path, timeout=120):
        if self._get:
            return self._get(path)
        try:
            with urllib.request.urlopen(API + path, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}").get("detail") or ""
            except ValueError:
                detail = ""
            raise ValueError(detail or f"Migurdex HTTP {e.code}") from None

    def ensure(self):
        """The API answering, started here when installed and not running. Raises ValueError otherwise."""
        if not self.enabled:
            raise ValueError("Migurdex kapalı (Ayarlar)")
        if self._get:
            return
        try:
            if self.get("/providers", timeout=3):
                return
            self._stop_orphan()   # answers but lists no site: its files were replaced under it
        except (ValueError, OSError):
            pass
        exe = self.exe()
        if not self.may_start or not exe.exists():
            raise ValueError(f"Migurdex kurulu değil (Ayarlar ▸ Anime Siteleri ▸ Migurdex ▸ Kur): {exe}")
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                env = dict(os.environ, ASPNETCORE_URLS="http://127.0.0.1:7045")   # no login on the API: local only
                self.proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), env=env, stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if self.pid_file:
                    try:
                        self.pid_file.write_text(str(self.proc.pid), encoding="ascii")
                    except OSError:
                        pass
        for _ in range(30):
            time.sleep(1)
            try:
                self.get("/providers", timeout=3)
                return
            except (ValueError, OSError):
                continue
        raise ValueError("Migurdex başlatılamadı")

    def close(self):
        """Stops the API this app started, now or in an earlier run."""
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._stop_orphan()

    def _stop_orphan(self):
        """The API an earlier app run started (pid file), if that pid is still a Migurdex API."""
        if not self.pid_file:
            return
        try:
            pid = int(self.pid_file.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            return
        if is_api_process(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            for _ in range(20):
                if not is_api_process(pid):
                    break
                time.sleep(0.5)
        try:
            self.pid_file.unlink()
        except OSError:
            pass

    # ---------- sites ----------
    def _healthy(self, provider):
        n, until = self.sick.get(provider, (0, 0))
        return n < SICK_AFTER or until <= time.time()

    def _result(self, provider, ok):
        if ok:
            self.sick.pop(provider, None)
            return
        n, _ = self.sick.get(provider, (0, 0))
        self.sick[provider] = [n + 1, time.time() + SICK_FOR]

    def search(self, name):
        """-> [(provider, record)] of every site but the skipped ones (cached for a day)."""
        key = _plain(name)
        hit = self.searches.get(key)
        if hit and hit[0] > time.time() - SEARCH_TTL:
            return hit[1]
        found, failed = [], False
        for p in self.get("/anime/search?q=" + urllib.parse.quote(str(name)[:200])) or []:
            prov = p.get("provider") or ""
            if prov.casefold() in SKIP_PROVIDERS:
                continue
            if p.get("error"):
                failed = True
                self.blocked[prov] = re.sub(r"^Upstream arama hatası\.\s*", "", str(p["error"])).strip("() ")
            else:
                self.blocked.pop(prov, None)
            found += [[prov, r] for r in p.get("data") or [] if r.get("id")]
        # a site that failed (Cloudflare 403, timeout) is asked again within the hour, not only after a day
        self.searches[key] = (time.time() - (SEARCH_TTL - 3600 if failed else 0), found)
        if self.cache_file:
            try:
                self.cache_file.write_text(json.dumps(self.searches, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return found

    def _details(self, provider, id_):
        key = (provider, id_)
        if key not in self.details:
            self.details[key] = self.get(f"/anime/{urllib.parse.quote(provider)}/{urllib.parse.quote(str(id_), safe='/')}")
        return self.details[key]

    def series(self, names, season):
        """-> [(provider, {episode: episode id})] of the sites that have season `season` under one of `names`."""
        names = [n for n in dict.fromkeys(names) if n]
        out, seen = [], set()
        for name in names:
            try:
                found = self.search(name)
            except (ValueError, OSError):
                continue
            for prov, rec in found:
                kind = matches(rec, names, season)
                if not kind or (prov, rec["id"]) in seen or not self._healthy(prov):
                    continue
                seen.add((prov, rec["id"]))
                try:
                    eps = episode_map(self._details(prov, rec["id"]), kind, season)
                except (ValueError, OSError):
                    self._result(prov, False)
                    continue
                if eps:
                    out.append((prov, eps, kind))
            if out:
                break
        # a season's own series ("X 2. Sezon") before the base series' numbering, then the preferred sites
        order = {p: i for i, p in enumerate(PREFERRED)}
        out.sort(key=lambda r: (r[2] != "sequel", order.get(r[0], len(order))))
        return [(p, eps) for p, eps, _k in out]

    def seasons(self, names, most=12):
        """-> [[season, [episodes]]] Migurdex's sites have under one of `names` (every site's episodes together)."""
        self.ensure()
        out = []
        for s in range(1, most + 1):
            eps = sorted({n for _p, m in self.series(names, s) for n in m})
            if not eps:
                break
            out.append([s, eps])
        return out

    def best(self, title, season, episode, names=(), goal=GOAL, above=0):
        """The best verified video of the episode on Migurdex's sites: stops at the first that reaches `goal`;
        else the highest one found. above: only something better than this height is worth it.
        -> Found; ValueError with what was tried."""
        self.ensure()
        sites = self.series([title, *names], season)
        if not sites:
            down = ", ".join(f"{p} {e}" for p, e in sorted(self.blocked.items()))
            raise ValueError("Migurdex sitelerinde bu ad ve sezonla dizi yok"
                             + (f" (erişilemeyen siteler: {down})" if down else ""))
        pref = self.picked.get((title, season))
        if pref:
            sites.sort(key=lambda r: r[0] != pref[0])
        tried, best, tries = [], None, 0
        for prov, eps in sites:
            ep_id = eps.get(episode)
            if not ep_id:
                tried.append(f"{prov}: bölüm yok")
                continue
            if not self._healthy(prov):
                tried.append(f"{prov}: geçici olarak atlandı")
                continue
            try:
                data = self.get(f"/anime/{urllib.parse.quote(prov)}/sources?episodeId={urllib.parse.quote(ep_id)}")
            except (ValueError, OSError) as e:
                self._result(prov, False)
                tried.append(f"{prov}: {e}")
                continue
            sources = data.get("sources") if isinstance(data, dict) else data
            ranked = rank(sources, pref[1] if pref and pref[0] == prov else "")
            if not ranked:
                tried.append(f"{prov}: indirilebilir kaynak yok")
                continue
            worked = False
            for height, src in ranked:
                if height <= max(above, best.height if best else 0) or tries >= MAX_TRIES:
                    break
                tries += 1
                name = f"{prov}/{src.get('hoster') or '?'} {height or '?'}p"
                try:
                    size = verify(src, self.opener) or int(src.get("sizeBytes") or 0)
                except ValueError as e:
                    tried.append(f"{name}: {e}")
                    continue
                worked = True
                headers = {k: v for k, v in (src.get("headers") or {}).items() if k in ("User-Agent", "Cookie", "Origin")}
                best = Found(src["url"], size, f"{height}p" if height else "", (src.get("headers") or {}).get("Referer", ""),
                             headers, src.get("group") or "", prov, str(src.get("type")).lower() == "m3u8")
                break   # ranked: the first that works is this site's best
            self._result(prov, worked or not ranked)
            if best and best.height >= goal:
                break
        if best and best.height > above:
            self.picked[(title, season)] = (best.provider, best[5])
            return best
        why = ", ".join(dict.fromkeys(tried)) or "kaynak yok"
        raise ValueError(f"Migurdex'te daha iyisi yok — denendi: {why}" if above else f"Migurdex: çalışan kaynak yok — denendi: {why}")


def is_api_process(pid):
    """Whether pid is a running Migurdex API (so a reused pid is never stopped)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return "migurdex.api" in out.casefold()
    try:
        return "Migurdex.Api" in Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return False


# ---------- installing (Ayarlar ▸ Anime Siteleri ▸ Migurdex: user, 2026-11-30 "without it the app cannot use it") ----------
REPO = "roxyrekt/Migurdex"
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
VERSION_FILE = ".mcdm-version"   # the release tag this app installed


def install_root(exe=None):
    """<root>/api/Migurdex.Api[.exe] -> <root>"""
    return Path(exe or DEFAULT_EXE).parent.parent


def asset_name(system=None, machine=None):
    """The release package for this computer: the same .tar.gz layout on every platform (api/, cli/)."""
    system, machine = (system or platform.system()).lower(), (machine or platform.machine()).lower()
    arch = "arm64" if machine in ("aarch64", "arm64") else "x64"
    if system == "windows":
        return "migurdex-win-x64.tar.gz"
    if system == "linux":
        return f"migurdex-linux-{arch}.tar.gz"
    raise ValueError(f"Migurdex bu sistem için paket yayınlamıyor ({system})")


def installed_version(root=None):
    """-> the tag ("v1.19.6"), "" when installed some other way, None when not installed."""
    root = install_root() if root is None else Path(root)
    if not (root / "api" / DEFAULT_EXE.name).exists():
        return None
    try:
        return (root / VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _download(url, opener=None, timeout=60):
    if not url.startswith("https://github.com/") and not url.startswith("https://api.github.com/"):
        raise ValueError(f"beklenmeyen indirme adresi: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "mcdm", "Accept": "application/octet-stream"})
    return (opener or urllib.request.urlopen)(req, timeout=timeout)


def latest_release(opener=None):
    """-> (tag, {asset name: download url}) of the newest Migurdex release (built by its GitHub Actions)."""
    req = urllib.request.Request(RELEASE_API, headers={"User-Agent": "mcdm", "Accept": "application/vnd.github+json"})
    with (opener or urllib.request.urlopen)(req, timeout=30) as r:
        data = json.load(r)
    return data["tag_name"], {a["name"]: a["browser_download_url"] for a in data.get("assets") or []}


def install(progress=lambda done, total: None, stop=None, root=None, opener=None):
    """Downloads the newest release package, checks it against the release's sha256sums.txt and puts it in
    place of the old one (Migurdex keeps its own data elsewhere, under the user's config folder). The running
    API is stopped first (stop()); the app starts it again when it next needs it. -> the installed tag.
    Nothing changes when the download or the check fails."""
    root = install_root() if root is None else Path(root)
    tag, assets = latest_release(opener)
    name = asset_name()
    if name not in assets or "sha256sums.txt" not in assets:
        raise ValueError(f"{tag} sürümünde {name} ya da sha256sums.txt yok")
    with _download(assets["sha256sums.txt"], opener) as r:
        sums = r.read().decode("utf-8", "replace")
    want = next((ln.split()[0].lower() for ln in sums.splitlines()
                 if len(ln.split()) == 2 and ln.split()[1].lstrip("*") == name), None)
    if not want or not re.fullmatch(r"[0-9a-f]{64}", want):
        raise ValueError(f"sha256sums.txt içinde {name} yok")
    root.parent.mkdir(parents=True, exist_ok=True)
    part = root.parent / f".{root.name}-indirme.tar.gz"
    fresh = root.parent / f".{root.name}-yeni"
    digest = hashlib.sha256()
    try:
        with _download(assets[name], opener, timeout=120) as r, open(part, "wb") as out:
            total, done = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1 << 20):
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, total)
        if digest.hexdigest() != want:
            raise ValueError("indirilen paketin SHA-256'sı sürümdeki sha256sums.txt ile tutmuyor; kurulmadı")
        shutil.rmtree(fresh, ignore_errors=True)
        with tarfile.open(part) as tar:
            tar.extractall(fresh, filter="data")   # no absolute paths, no links out of the folder
        if not (fresh / "api" / DEFAULT_EXE.name).exists():
            raise ValueError("paketin içinde api/" + DEFAULT_EXE.name + " yok")
        (fresh / VERSION_FILE).write_text(tag, encoding="utf-8")
        if stop:
            stop()
        old = root.parent / f".{root.name}-eski"
        shutil.rmtree(old, ignore_errors=True)
        if root.exists():
            for _ in range(10):   # Windows: the API's files stay locked for a moment after it stops
                try:
                    root.rename(old)
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise ValueError(f"eski kurulum değiştirilemedi (kullanımda olabilir): {root}")
        fresh.rename(root)
        shutil.rmtree(old, ignore_errors=True)
        return tag
    finally:
        part.unlink(missing_ok=True)
        shutil.rmtree(fresh, ignore_errors=True)
