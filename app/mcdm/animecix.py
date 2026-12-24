"""AnimeciX season resolver: public JSON API -> Tau Video -> direct MP4. No browser needed.
secure/titles/<id> is not used: it answers with another series (seen 2026-11-01), so names come from the page."""
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Signal

from . import paths
from .store import DEFAULT_USER_AGENT, NewDownloadRequest, item_bytes, sanitize

TAU_REFERER = "https://tau-video.xyz/"
BEST = 99999   # "En iyi mevcut": every label fits
API = "https://animecix.tv/secure"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _fetch(url, sleep=time.sleep):
    """Returns (final_url, body bytes). best-video's redirect is not followed, only read: its target may be a
    host that blocks non-browsers (Sibnet answers 403), and only the address is needed. The site answers
    bursts with 429 and flaps with 502, so back off and retry those."""
    req = urllib.request.Request(url, headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect) if "best-video" in url else urllib.request.build_opener()
    for wait in (5, 15, 30, 60, None):
        try:
            with opener.open(req, timeout=20) as r:
                return r.geturl(), r.read()
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                return e.headers["Location"], b""
            if e.code == 500 and "best-video" in url:   # 500 = no video for this episode; retrying won't help
                raise ValueError("Bu bölüm için video bulunamadı (HTTP 500).") from e
            if e.code not in (429, 502, 503) or wait is None:
                raise
            retry = e.headers.get("Retry-After", "")
            sleep(min(int(retry), 120) if retry.isdigit() else wait)


def title_id(url):
    u = urlsplit(str(url or ""))
    m = re.match(r"/titles/(\d+)(?:/|$)", u.path)
    if u.scheme != "https" or u.netloc != "animecix.tv" or not m:
        raise ValueError("Yalnız animecix.tv dizi/bölüm bağlantıları destekleniyor.")
    return int(m.group(1))


def title_name(page_title, url=""):
    """'Yeon-ae Halujeon (2018) 1. Sezon 1. Bölüm - AnimeciX' -> 'Yeon-ae Halujeon'; falls back to the URL slug."""
    name = re.sub(r"\s*-\s*AnimeciX.*$", "", str(page_title or ""), flags=re.I)
    name = re.sub(r"\s*(\(\d{4}\))?\s*(\d+\.\s*Sezon\b.*)?$", "", name).strip()
    if name:
        return name[:100]
    m = re.match(r"/titles/\d+/([a-z0-9-]+)", urlsplit(str(url)).path)
    return m.group(1).replace("-", " ").title() if m and m.group(1) != "season" else "AnimeciX"


def seasons(id_, fetch=_fetch):
    """-> [(season, [episode numbers])] from the site's own episode list, any length (One Piece: 1180)."""
    out = []
    for s in range(1, 100):   # shortcut: stops at the first missing season; specials (season 0) are not offered
        first = json.loads(fetch(f"{API}/first-video-extended?titleId={id_}&season={s}")[1]).get("firstVideo")
        if not first:
            break
        videos = json.loads(fetch(f"{API}/related-videos?episode=1&season={s}&videoId={first['id']}&titleId={id_}")[1])
        eps = sorted({int(v["episode_num"]) for v in videos.get("videos") or [] if v.get("season_num") == s and v.get("episode_num")})
        out.append((s, eps or [int(first.get("episode_num") or 1)]))
    return out


def label_height(label):
    m = re.match(r"(\d+)", str(label or ""))
    return int(m.group(1)) if m else 0


def pick_quality(urls, max_height):
    """Highest label <= max_height; the lowest one when none fits."""
    ok = sorted((x for x in urls if x.get("url")), key=lambda x: label_height(x.get("label")))
    if not ok:
        raise ValueError("Video kaynağında indirilebilir dosya yok.")
    fit = [x for x in ok if label_height(x.get("label")) <= max_height]
    return fit[-1] if fit else ok[0]


OK_REFERER = "https://ok.ru/"
TKA_REFERER = "https://spiritkiller.github.io/"   # TürkAnime archive (turkanime.py): the public copy that embeds them
# how queued episodes are recognised in the download list; the older archive addresses: TürkAnime downloads made
# by Windows 1.7.13 (nutaliaxd) and up to Linux 1.7.11 / Windows 1.7.23 (genesisanime)
REFERERS = (TAU_REFERER, OK_REFERER, TKA_REFERER, "https://genesisanime.github.io/", "https://nutaliaxd.github.io/")
SITE_LABELS = {"animecix": "AnimeciX", "turkanime": "TürkAnime", "migurdex": "Migurdex"}
GOAL = 1080   # under this the chain goes on to the next site (user, 2026-11-30: AnimeciX / TürkAnime -> Migurdex)
_OWN = set()  # download ids this queue added: Migurdex's videos carry many referers (or none), so they are known by id
OK_HEIGHTS = {"mobile": 144, "lowest": 240, "low": 360, "sd": 480, "hd": 720, "full": 1080, "quad": 1440, "ultra": 2160}
_SOURCES = {}   # title id -> {(season, episode): [embed URLs]}; shortcut: kept for the app's lifetime, restart to refresh


def _tau(url, max_height, fetch):
    u = urlsplit(url)
    m = re.fullmatch(r"/embed/([\w-]+)", u.path)
    data = json.loads(fetch(f"https://tau-video.xyz/api/video/{m.group(1)}?{u.query}")[1])
    best = pick_quality(data.get("urls") or [], max_height)
    return best["url"], int(best.get("size") or 0), str(best.get("label") or ""), TAU_REFERER


def _ok(url, max_height, fetch):
    """OK.ru embed page -> direct MP4. Its links expire and are tied to this IP, so the queue looks them up
    just before the download starts. (yt-dlp 2026.08 fails here: OK now sends metadata as an object.)"""
    vid = re.search(r"/videoembed/(\d+)", url).group(1)
    page = fetch(f"https://ok.ru/videoembed/{vid}")[1].decode("utf-8", "replace")
    m = re.search(r'data-options="([^"]+)"', page)
    if not m:
        raise ValueError("video silinmiş")
    meta = json.loads(html.unescape(m.group(1))).get("flashvars", {}).get("metadata") or {}
    meta = json.loads(meta) if isinstance(meta, str) else meta
    urls = [{"label": f"{OK_HEIGHTS[v['name']]}p", "url": v["url"]} for v in meta.get("videos") or []
            if v.get("name") in OK_HEIGHTS and v.get("url")]
    best = pick_quality(urls, max_height)
    return best["url"], 0, best["label"], OK_REFERER


def _host(url):
    """-> (name for messages, reader or None, rank: lower is tried first)"""
    host = urlsplit(url).netloc
    if host == "tau-video.xyz":
        return "Tau Video", _tau, 0
    if host in ("ok.ru", "odnoklassniki.ru", "www.ok.ru"):
        return "OK.ru", _ok, 1
    if host.endswith("sibnet.ru"):   # AnimeciX: "Sibnet kalıcı olarak kapatıldı" (seen 2026-11-01)
        return "Sibnet (kapandı)", None, 9
    return host or url, None, 9


def sources(id_, season, episode, fetch=_fetch):
    """Every embed AnimeciX lists for this episode (all translations), from secure/videos."""
    if id_ not in _SOURCES:
        found, page = {}, 1
        while True:
            p = json.loads(fetch(f"{API}/videos?titleId={id_}&perPage=200&page={page}")[1])["pagination"]
            for v in p.get("data") or []:
                url = v.get("url") or ""
                if url.startswith("http") and v.get("season_num") and v.get("episode_num"):
                    if "tau-video.xyz" in url and "vid=" not in url:
                        url += f"?vid={v['id']}"
                    found.setdefault((v["season_num"], v["episode_num"]), []).append(url)
            if page >= int(p.get("last_page") or 1):
                break
            page += 1
        _SOURCES[id_] = found
    return _SOURCES[id_].get((season, episode), [])


def _plain(name):
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").casefold()).strip()


def lookup(name, fetch=_fetch):
    """Series name -> its AnimeciX record (secure/search: id, name, name_english, tmdb_id…). Only an exact name match
    counts (punctuation and case aside): a near hit is another series, and its episode would be worse than none."""
    found = json.loads(fetch(f"{API}/search/{urllib.parse.quote(name)}?limit=8")[1]).get("results") or []
    want = _plain(name)
    hit = next((r for r in found if r.get("id") and r.get("title_type") in ("anime", None)
                and want in {_plain(r.get(k)) for k in ("name", "name_romanji", "name_english")}), None)
    if not hit:
        raise ValueError("AnimeciX'te bu adla bir dizi yok")
    return hit


def search(name, fetch=_fetch):
    return int(lookup(name, fetch)["id"])


_PART = re.compile(r"^(.+?)\s+(?:part|cour)\s*(\d{1,2})$", re.I)
_SEQUEL = re.compile(r"^(.+?)\s+(?:(\d{1,2})(?:st|nd|rd|th)?\s+season|season\s+(\d{1,2})|(\d{1,2}))$", re.I)


def split_sequel(name):
    """"X 2" / "X 2nd Season" / "X Season 2" -> ("X", 2), else (name, 0): TürkAnime lists a later season as a
    series of its own, AnimeciX as season 2 of one (user, 2026-11-04: Jibaku Shounen Hanako-kun 2)."""
    m = _SEQUEL.match(str(name).strip())
    n = int(next((g for g in m.groups()[1:] if g), 0)) if m else 0
    return (m.group(1), n) if n > 1 else (name, 0)


def resolve(id_, season, episode, max_height, fetch=_fetch):
    """Like Anizium's fallback: the site's own pick first, then the episode's other sources, Tau Video before OK.ru;
    dead or unsupported ones are skipped. -> (mp4_url, size, label, referer)"""
    tried, done = [], set()
    try:
        first = fetch(f"{API}/best-video?titleId={id_}&episode={episode}&season={season}")[0]
    except ValueError as e:   # no pick at all (HTTP 500): the episode's list may still have something
        first = ""
        tried.append(str(e))
    queue = [first] if first else []
    if not first or _host(first)[1] is None:   # the site's pick is not usable: look at the rest (one list per series)
        try:
            queue += sorted(sources(id_, season, episode, fetch), key=lambda u: _host(u)[2])
        except (ValueError, KeyError, urllib.error.URLError) as e:
            tried.append(f"kaynak listesi alınamadı: {e}")
    for url in queue:
        if url in done:
            continue
        done.add(url)
        name, reader, _rank = _host(url)
        if reader is None:
            tried.append(name)
            continue
        try:
            return reader(url, max_height, fetch)
        except (ValueError, KeyError, AttributeError, urllib.error.URLError) as e:
            tried.append(f"{name}: {e}")
    raise ValueError("Çalışan kaynak yok — denendi: " + ", ".join(dict.fromkeys(tried)))


def _ours(item):
    return getattr(item, "id", None) in _OWN or (item.headers or {}).get("Referer") in REFERERS


def _file_name(item):
    """An m3u8 episode (video download) is named by yt-dlp only when it starts; until then its output name counts."""
    out = getattr(item, "videoOutputName", "") or ""
    if getattr(item, "kind", "file") == "video" and out and not _NAME.fullmatch(item.fileName or ""):
        return out + ".mp4"
    return item.fileName or ""


def is_episode(item):
    return _ours(item) and bool(_NAME.fullmatch(_file_name(item)))


_NAME = re.compile(r"(.*) - S(\d+)E(\d+)(?: \(\d+\))?\.mp4")


def episodes(items):
    """Downloads queued by AnimecixQueue, found by source referer + file name: [(title, season, episode, item)].
    No seasonKey on purpose: that would opt them out of handoff and Resume all."""
    out = []
    for i in items:
        m = _NAME.fullmatch(_file_name(i))
        if m and _ours(i):
            out.append((m.group(1), int(m.group(2)), int(m.group(3)), i))
    return sorted(out, key=lambda r: r[:3])


class _Handoff(Exception):
    """An episode found on Anizium (payload for AniziumLookup.enqueue): it leaves this queue."""

    def __init__(self, payload):
        super().__init__("Anizium")
        self.payload = payload


class AnimecixQueue(QObject):
    """Episodes waiting for their MP4 link. Owned by the app, saved to disk, so closing the dialog
    or the app does not lose them; one worker thread resolves them in order and hands them to the store."""
    resolved = Signal(object)   # worker -> GUI thread: (job, url, label, referer) or (job, error)
    notice = Signal(str)        # lower quality / skipped episode, for an open AnimecixDialog
    changed = Signal()

    AHEAD = 2   # links (OK.ru) expire: only this many resolved episodes may wait in the download list

    def __init__(self, store, file, fetch=_fetch, pause=1.5, migurdex=None):
        super().__init__()
        self.store, self.file, self.fetch, self.pause = store, Path(file), fetch, pause
        self.lock = threading.Lock()
        self.wake = threading.Event()
        try:
            data = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else []
        except (OSError, ValueError):
            data = []
            paths.set_aside(self.file)   # kept: the next save would overwrite the unreadable queue
        if isinstance(data, list):   # 1.7.7–1.7.9 saved only the job list
            data = {"jobs": data}
        self.jobs = data.get("jobs") or []
        self.origin = data.get("added") or {}   # download id -> its job, so "Sürdür / yeniden dene" can look the link up again
        for j in self.jobs:   # a link being looked up when the app closed is looked up again
            if j["state"] == "resolving":
                j["state"] = "paused" if j.pop("hold", False) else "waiting"
        self.closed = False
        self.anizium = None   # app.py: anizium_lookup.AniziumLookup, the TürkAnime fallback's first stop
        # migurdex.Migurdex, the chain's last stop (None: left out); set here, before the worker starts: set later,
        # the first job after a restart was skipped as "Migurdex kapalı" (2026-11-30)
        self.migurdex = migurdex
        _OWN.update(self.origin)
        self.resolved.connect(self._on_resolved)
        self.worker = threading.Thread(target=self._run, name="animecix-queue", daemon=True)
        self.worker.start()
        self.wake.set()

    def close(self):
        """Stops the worker (tests; the app's lives as long as the process)."""
        self.closed = True
        self.wake.set()
        self.worker.join(5)

    def snapshot(self):
        with self.lock:
            return [dict(j) for j in self.jobs]

    def enqueue(self, id_, title, picked, height, folder, site=None, names=None):
        """picked: [(season, [episodes])]. Skips episodes already queued or in the download list. -> count added
        site: None = AnimeciX (id_ is the title id), or {"site": "turkanime", "base", "slug"} (id_ is the slug).
        names: other names of the series (anime list), for finding an archive series on AnimeciX."""
        title = sanitize(title) or "AnimeciX"
        extra = dict(site, fansub="") if site else {}
        if names:
            extra["names"] = [str(n) for n in names if n][:8]
        have = {r[:3] for r in episodes(self.store.items) if r[3].state not in ("failed", "cancelled")}
        added = 0
        with self.lock:
            queued = {(j["title"], j["season"], j["episode"]): j for j in self.jobs}
            for s, eps in picked:
                for e in eps:
                    old = queued.get((title, s, e))
                    if old:
                        if old["state"] == "skipped":   # asking again retries a skipped episode, from the site asked
                            for k in ("site", "base", "slug", "fansub"):   # now (AnimeciX had none for 7 Osake episodes)
                                old.pop(k, None)
                            old.update(key=f"{id_}:{s}:{e}", id=id_, state="waiting", error="", height=height,
                                       folder=folder, **extra)
                            added += 1
                    elif (title, s, e) not in have:
                        self.jobs.append(dict(key=f"{id_}:{s}:{e}", id=id_, title=title, season=s, episode=e,
                                              height=height, folder=folder, state="waiting", error="", **extra))
                        added += 1
        self.save()
        self.wake.set()
        return added

    def finished_season(self, item):
        """Called when a download completes. For the last AnimeciX episode of a season -> (title, season, done, skipped,
        downloaded bytes);
        for any other AnimeciX episode -> False (no per-episode notification); not AnimeciX -> None."""
        m = next((r for r in episodes([item])), None)
        if not m:
            return None
        title, season = m[:2]
        jobs = [j for j in self.snapshot() if (j["title"], j["season"]) == (title, season)]
        rows = [i for t, s, _e, i in episodes(self.store.items) if (t, s) == (title, season)]
        if any(j["state"] != "skipped" for j in jobs) or any(i.state not in ("completed", "cancelled") for i in rows):
            return False
        done = [i for i in rows if i.state == "completed"]
        return title, season, len(done), len(jobs), sum(item_bytes(i) for i in done)

    @staticmethod
    def _pause_job(j):
        if j["state"] == "waiting":
            j["state"] = "paused"
        elif j["state"] == "resolving":   # its link is being looked up right now: it arrives paused
            j["hold"] = True

    def has_work(self):
        with self.lock:
            return any(j["state"] == "waiting" or (j["state"] == "resolving" and not j.get("hold")) for j in self.jobs)

    def pause_all(self):
        """Tümünü duraklat / the scheduler's stop time: no further episode is looked up or started."""
        with self.lock:
            for j in self.jobs:
                self._pause_job(j)
        self._save_quietly()

    def resume_all(self):
        with self.lock:
            for j in self.jobs:
                j.pop("hold", None)
                if j["state"] == "paused":
                    j["state"] = "waiting"
        self._save_quietly()
        self.wake.set()

    def _save_quietly(self):
        try:
            self.save()
        except OSError:   # a full disk must not keep the downloads themselves from pausing / resuming
            self.changed.emit()

    def season_action(self, title, season, action):
        """The Sezonlar window buttons for one AnimeciX season, same meaning as for Anizium:
        pause / resume (also retries skipped and failed) / prioritize (pauses the other running season) / cancel
        (finished files stay, unfinished parts are deleted)."""
        if action not in ("pause", "resume", "prioritize", "cancel"):
            raise ValueError("Bu işlem AnimeciX sezonlarında yok.")
        key = (title, season)
        downloads = episodes(self.store.items)
        if action == "prioritize":
            busy = {(t, s) for t, s, _e, i in downloads if i.state in ("queued", "downloading", "probing")}
            busy |= {(j["title"], j["season"]) for j in self.snapshot() if j["state"] in ("waiting", "resolving")}
            for other in busy - {key}:
                self.season_action(*other, "pause")
        with self.lock:
            mine = [j for j in self.jobs if (j["title"], j["season"]) == key]
            for j in mine:
                if action == "pause":
                    self._pause_job(j)
                elif action in ("resume", "prioritize"):
                    j.pop("hold", None)
                    if j["state"] in ("paused", "skipped"):
                        j.update(state="waiting", error="")
            if action == "prioritize":
                self.jobs[:] = mine + [j for j in self.jobs if j not in mine]
            elif action == "cancel":
                self.jobs[:] = [j for j in self.jobs if j not in mine]
        for t, s, _e, i in downloads:
            if (t, s) != key:
                continue
            if action == "pause":
                self.store.pause(i.id)
            elif action in ("resume", "prioritize") and i.state == "failed" and i.id in self.origin:
                job = self.origin.pop(i.id)   # a failed link has likely expired: look it up again
                self.store.remove(i.id)
                with self.lock:
                    self.jobs.insert(0, dict(job, state="waiting", error=""))
            elif action in ("resume", "prioritize"):
                self.store.resume(i.id)
            elif i.state != "completed":
                self.store.cancel(i.id)   # deletes the .part files
                self.store.remove(i.id)   # like an Anizium season, a cancelled one leaves the list
        self.save()
        self.wake.set()

    def failed_to(self, item_id, action):
        """A failed episode download (e.g. HTTP 403) back into the queue, then job_action(action): "animecix" or
        "turkanime" tries the other site (user, 2026-11-05)."""
        with self.lock:
            job = self.origin.pop(item_id, None)
            if job is None:
                return
            self.jobs.insert(0, dict(job, state="skipped", error=""))
        self.store.remove(item_id)
        self.job_action(job["key"], action)

    def job_action(self, key, action):
        """One queued episode (Sezonlar window right click): "retry" a skipped one, "turkanime" to look it up in the
        TürkAnime archive instead of AnimeciX (the worker finds the archive page), or "remove" it from the queue."""
        with self.lock:
            job = next((j for j in self.jobs if j["key"] == key), None)
            if job is None:
                return
            if action == "retry":
                job.update(state="waiting", error="")
            elif action == "turkanime" and job.get("site") != "turkanime":
                job.pop("fallback", None)
                job.update(site="turkanime", base="", slug="", fansub="", state="waiting", error="")
            elif action == "animecix" and job.get("site") == "turkanime" and job.get("slug"):
                # the archive stays the fallback: if AnimeciX has nothing working, its video is downloaded after all
                back = dict(base=job["base"], slug=job["slug"], fansub=job.get("fansub", ""), height=0)
                for k in ("site", "base", "slug", "fansub", "allow_low"):
                    job.pop(k, None)
                job.update(fallback=back, state="waiting", error="")
            elif action == "remove":
                self.jobs.remove(job)
        self.save()
        self.wake.set()

    @staticmethod
    def page_url(job):
        if job.get("site") == "migurdex":   # no page of its own: the series on AnimeciX's search
            return f"https://animecix.tv/search?query={urllib.parse.quote(job['title'])}"
        if job.get("site") == "turkanime":
            return f"{job['base']}search.html#/anime/{job['slug']}/{job['episode']}"
        if not isinstance(job.get("id"), int):   # sent from the archive, not looked up on AnimeciX yet
            return f"https://animecix.tv/search?query={urllib.parse.quote(job['title'])}"
        return f"https://animecix.tv/titles/{job['id']}/season/{job['season']}/episode/{job['episode']}"

    def site_label(self, item=None, job=None):
        """'AnimeciX' / 'TürkAnime' for a Sezonlar row (a queued job, or a download this queue added)."""
        job = job or self.origin.get(getattr(item, "id", None)) or {}
        return job.get("via") or SITE_LABELS[job.get("site") or "animecix"]

    def save(self):
        live = {i.id for i in self.store.items}
        with self.lock:
            self.origin = {k: v for k, v in self.origin.items() if k in live}
            data = json.dumps({"jobs": self.jobs, "added": self.origin}, ensure_ascii=False, indent=1)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(self.file)
        self.changed.emit()

    def _run(self):
        while not self.closed:
            self.wake.wait()
            if self.closed:
                return
            if sum(i.state == "queued" for *_x, i in episodes(list(self.store.items))) >= self.AHEAD:
                time.sleep(2)   # look the next link up only when it is about to be downloaded
                continue
            with self.lock:
                job = next((j for j in self.jobs if j["state"] == "waiting"), None)
                if job is None:
                    self.wake.clear()
                    continue
                job["state"] = "resolving"
            try:
                url, _size, label, referer, headers, fansub, extra = self._chain(job)
                if fansub:   # the rest of the season tries this fansub first (user, 2026-11-04); set here, before
                    with self.lock:   # the next episode is looked up, not later in the GUI thread
                        for j in self.jobs:
                            if (j.get("site"), j["title"], j["season"]) == (job.get("site"), job["title"], job["season"]):
                                j["fansub"] = fansub
                self.resolved.emit((job, url, label, referer, headers, fansub, extra))
            except _Handoff as h:   # found on Anizium: the GUI thread adds it to the Anizium season queue
                moving = [job]
                if h.payload.get("whole"):   # held here, before the worker picks the next one up
                    with self.lock:
                        for j in self.jobs:
                            if (j is not job and j["state"] == "waiting" and j.get("site") == "turkanime"
                                    and (j["title"], j["season"]) == (job["title"], job["season"])):
                                j["state"] = "resolving"
                                moving.append(j)
                self.resolved.emit((job, None, dict(h.payload, moving=moving)))
            except Exception as e:   # one bad episode must not stop the season
                self.resolved.emit((job, str(e)))
            time.sleep(self.pause)   # stay under the site's rate limit

    def _chain(self, job):
        """The source chain (user, 2026-11-30): the job's own site with its fallbacks (Anizium, AnimeciX <-> the
        TürkAnime archive), then for an AnimeciX episode the archive, and when all of them have only a video under
        1080p or nothing working, Migurdex's sites. The highest verified quality wins; a tie keeps the earlier site.
        -> (url, size, label, referer, headers, fansub, {"via", "hls"})"""
        with self.lock:
            job.pop("via", None)
        goal = min(int(job.get("height") or BEST), GOAL)
        code = f"{job['title']} S{job['season']:02d}E{job['episode']:02d}"
        found, errors, origin = None, [], job.get("site")   # _turkanime() may turn the job into an AnimeciX one
        if origin != "migurdex":
            try:
                found = (self._turkanime if origin == "turkanime" else self._animecix)(job)
            except _Handoff:
                raise
            except (ValueError, KeyError, OSError, urllib.error.URLError) as e:
                errors.append(str(e))
            if origin != "turkanime" and not job.get("fallback") and (found is None or label_height(found[2]) < goal):
                try:   # an AnimeciX episode: the TürkAnime archive next
                    alt = self._archive_for(job, label_height(found[2]) if found else 0)
                    if found is None or label_height(alt[2]) > label_height(found[2]):
                        found = alt
                        self.notice.emit(f"{code}: TürkAnime arşivinde {alt[2] or 'kalitesi bilinmeyen'} bulundu.")
                except (ValueError, KeyError, OSError, urllib.error.URLError) as e:
                    errors.append(f"TürkAnime: {e}")
        if found is not None and label_height(found[2]) >= goal:
            return (*found, {})
        have = label_height(found[2]) if found else 0
        if self.migurdex is None:
            if found is not None:
                return (*found, {})
            raise ValueError("; ".join(errors) + "; Migurdex: kapalı" if errors else "Migurdex kapalı")
        try:
            mg = self.migurdex.best(job["title"], job["season"], job["episode"], names=job.get("names") or (),
                                    goal=goal, above=have)
        except (ValueError, OSError) as e:
            if found is not None:
                if have < goal:
                    self.notice.emit(f"{code}: {found[2] or 'kalitesi bilinmeyen'} indirilecek; {e}")
                return (*found, {})
            raise ValueError("; ".join([*errors, str(e)])) from None
        via = f"Migurdex ({mg.provider})"
        was = f"{found[2] or 'kalitesi bilinmeyen'} vardı" if found else "çalışan kaynak yoktu"
        self.notice.emit(f"{code}: {was}; {via} {mg[2] or 'kalitesi bilinmeyen'} indirilecek.")
        with self.lock:
            job["via"] = via
        return (*mg[:5], "", dict(via=via, hls=mg.hls))

    def _archive_for(self, job, have):
        """An AnimeciX episode's video in the TürkAnime archive (series found by name), when it is better than
        `have`. The archive's own floor and Anizium step are not used here: the chain decides."""
        from . import turkanime, video as vd   # lazy: turkanime imports this module
        names = [job["title"], *(job.get("names") or [])]
        place, miss = None, None
        for name in dict.fromkeys(names):
            try:
                place = turkanime.find(name, job["season"], self.fetch)
                break
            except (ValueError, KeyError, OSError, urllib.error.URLError) as e:
                miss = e
        if place is None:
            raise ValueError(str(miss or "arşivde yok"))
        base, slug = place
        probe = dict(job, site="turkanime", base=base, slug=slug, fansub=job.get("archiveFansub", ""), allow_low=True)
        found = turkanime.resolve(probe, vd.locate_ytdlp(self.store.settings.ytdlpPath), self.fetch)
        if label_height(found[2]) <= have:
            raise ValueError(f"daha iyisi yok ({found[2] or 'kalite bilinmiyor'})")
        with self.lock:
            job["archiveFansub"] = found[5]
        return (*found[:5], "")

    def _turkanime(self, job):
        from . import turkanime, video as vd   # lazy: turkanime imports this module
        if not job.get("slug"):   # an AnimeciX episode sent to the archive from the Sezonlar window
            base, slug = turkanime.find(job["title"], job["season"], self.fetch)
            with self.lock:   # the season's other sent episodes need not look again
                for j in [job] + self.jobs:
                    if (j.get("site"), j["title"], j["season"], j.get("slug")) == ("turkanime", job["title"], job["season"], ""):
                        j.update(base=base, slug=slug)
        alt = getattr(self.store.settings, "turkanimeAlternatives", "both")
        if (getattr(self.store.settings, "turkanimePreferAnizium", True) and alt in ("both", "anizium")
                and not job.get("aniziumChecked") and not job.get("allow_low")):
            # Anizium before the archive at all: it alone has 4K (user, 2026-11-04); the whole season moves there
            try:
                self._anizium(job, 0, whole=True)
            except (ValueError, KeyError, OSError) as x:
                with self.lock:   # not there: the season's other episodes need not search again
                    for j in [job] + self.jobs:
                        if (j.get("site"), j["title"], j["season"]) == ("turkanime", job["title"], job["season"]):
                            j["aniziumChecked"] = True
                self.notice.emit(f"{job['title']} Sezon {job['season']}: Anizium: {x}; TürkAnime'den iniyor.")
        floor = int(getattr(self.store.settings, "turkanimeMinHeight", 1080) or 0)
        try:
            return turkanime.resolve(job, vd.locate_ytdlp(self.store.settings.ytdlpPath), self.fetch, min_height=floor)
        except turkanime.LowQuality as e:
            # under the setting's floor: not downloaded yet; Anizium, then AnimeciX are tried, and the archive's video is
            # kept as the fallback for when neither has anything working or better (user, 2026-11-04)
            code = f"{job['title']} S{job['season']:02d}E{job['episode']:02d}"
            with self.lock:
                job.update(fallback=dict(base=job["base"], slug=job["slug"], fansub=e.fansub, height=e.height))
                for k in ("site", "base", "slug", "fansub", "allow_low"):
                    job.pop(k, None)
            where = {"both": "önce Anizium'a, sonra AnimeciX'e", "anizium": "Anizium'a", "animecix": "AnimeciX'e"}[alt]
            self.notice.emit(f"{code}: TürkAnime'de {e.label or 'kalitesi bilinmeyen'} video var ({floor}p altı), "
                             f"{where} bakılıyor.")
            if alt != "animecix" and not job.get("aniziumChecked"):
                try:
                    self._anizium(job, e.height)
                except (ValueError, KeyError, OSError) as x:
                    self.notice.emit(f"{code}: Anizium: {x}")
            if alt == "anizium":
                back = job.pop("fallback")
                return self._back_to_archive(job, back.get("fansub", ""), back)
            return self._animecix(job)
        except ValueError as e:
            # no working source at all (only Sibnet / Uqload; user, 2026-11-30: Xian Wang, Mahoutsukai): AnimeciX is
            # tried instead of skipping the episode; the archive's lower-quality pick (allow_low) is never sent back
            if alt not in ("both", "animecix") or job.get("allow_low"):
                raise
            return self._archive_dead(job, e)

    def _archive_dead(self, job, error):
        """An archive episode with no working source -> AnimeciX's. When AnimeciX has nothing either, the job stays an
        archive job (a "retry" in the Sezonlar window starts from the archive) and both reasons are given."""
        code = f"{job['title']} S{job['season']:02d}E{job['episode']:02d}"
        back = {k: job[k] for k in ("site", "base", "slug", "fansub") if k in job}
        self.notice.emit(f"{code}: TürkAnime'de çalışan kaynak yok, AnimeciX'e bakılıyor.")
        with self.lock:
            for k in back:
                job.pop(k)
            job["archive"] = dict(base=back.get("base", ""), slug=back.get("slug", ""))   # for part_offset
        try:
            return self._animecix(job)
        except (ValueError, KeyError, urllib.error.URLError) as e:
            with self.lock:
                job.update(back)
                job.pop("archive", None)
            raise ValueError(f"TürkAnime: {error}; AnimeciX: {e}") from None

    def _back_to_archive(self, job, fansub, back):
        """The archive's lower-quality video after all."""
        with self.lock:
            job.update(site="turkanime", base=back["base"], slug=back["slug"], fansub=fansub, allow_low=True)
        return self._turkanime(job)

    def _anizium(self, job, low, whole=False):
        """Anizium (user, 2026-11-04). Its search runs in the signed-in browser (anizium_lookup.py); the series
        is matched by AnimeciX's TMDB id when AnimeciX knows it, else by name, and only a better episode (4K, else
        1080p) is taken: raises _Handoff with it, or ValueError to move on. whole: the season's waiting TürkAnime
        episodes go along with it."""
        if self.anizium is None or getattr(self.store.settings, "turkanimeAlternatives", "both") not in ("both", "anizium"):
            raise ValueError("kapalı")
        from . import anizium_lookup as az
        names, tmdb, queries = [job["title"]], None, [job["title"]]
        try:
            rec = lookup(job["title"], self.fetch)
            with self.lock:
                job["id"] = int(rec["id"])   # AnimeciX, tried next, need not search again
            names += [rec.get(k) for k in ("name", "name_romanji", "name_english")]
            tmdb = rec.get("tmdb_id")
            if rec.get("name_english") and _plain(rec["name_english"]) != _plain(job["title"]):
                queries.insert(0, rec["name_english"])   # Anizium lists series under their English name
        except (ValueError, KeyError, urllib.error.URLError):
            pass
        miss = None
        for query in queries:
            candidates, client = self.anizium.search(query)
            try:
                anime_id, height, numbers = az.pick(candidates, job["season"], job["episode"], tmdb, names)
            except ValueError as e:
                miss = e
                continue
            if height <= low:
                raise ValueError("daha iyi kalite yok")
            raise _Handoff(dict(anime_id=anime_id, height=height, episodes=numbers, client=client, whole=whole))
        raise miss

    def _animecix(self, job):
        """AnimeciX, or for an archive episode sent here with "AnimeciX'te dene" (job["fallback"]) the archive's
        lower-quality video when AnimeciX has nothing working or nothing better (user, 2026-11-04)."""
        try:
            if not isinstance(job.get("id"), int):   # it came from the archive: find the series on AnimeciX
                try:
                    id_ = search(job["title"], self.fetch)
                except ValueError:
                    id_ = None
                    for name in job.get("names") or []:   # the anime list's other names (English, search name)
                        try:
                            id_ = search(name, self.fetch)
                            break
                        except ValueError:
                            continue
                if id_ is None:
                    m = _PART.match(job["title"].strip())   # "X 2 Part 2": AnimeciX runs the parts on in one season
                    title, part = (m.group(1), int(m.group(2))) if m else (job["title"], 0)
                    base, n = split_sequel(title)   # "X 2" season 1 is AnimeciX's "X" season 2
                    if not n and not part:
                        raise ValueError("AnimeciX'te bu adla bir dizi yok")
                    id_ = search(base if n else title, self.fetch)
                    offset = 0
                    page = job.get("fallback") or job.get("archive")   # the archive page this episode came from
                    if part > 1 and page:
                        from . import turkanime
                        offset = turkanime.part_offset(page["base"], page["slug"], part, self.fetch)
                    with self.lock:
                        job["cixSeason"] = n + job["season"] - 1 if n else job["season"]
                        job["cixOffset"] = offset
                with self.lock:
                    job["id"] = id_
            url, size, label, referer = resolve(job["id"], job.get("cixSeason", job["season"]),
                                                job["episode"] + job.get("cixOffset", 0), job["height"], self.fetch)
            back = job.get("fallback")
            if back and label_height(label) <= back.get("height", 0):
                raise ValueError(f"AnimeciX'te daha iyisi yok ({label})")
            return url, size, label, referer, {}, ""
        except (ValueError, KeyError, urllib.error.URLError) as e:
            back = job.get("fallback")
            if not back:
                raise
            with self.lock:   # back to the archive, and this time its lower quality is taken
                job.pop("fallback", None)
                job.update(site="turkanime", base=back["base"], slug=back["slug"], fansub=back.get("fansub", ""),
                           allow_low=True)
            try:
                return self._turkanime(job)
            except ValueError as e2:   # both failed: say why AnimeciX did too
                raise ValueError(f"AnimeciX: {e}; TürkAnime: {e2}") from None

    def _on_resolved(self, result):
        if self.closed:
            return
        job = result[0]
        code = f"{job['title']} S{job['season']:02d}E{job['episode']:02d}"
        with self.lock:
            if job not in self.jobs:   # the season was cancelled while its link was being looked up
                return
            held = job.pop("hold", False)
            paused = held or any(j["state"] == "paused" for j in self.jobs if (j["title"], j["season"]) == (job["title"], job["season"]))
        if len(result) == 3 and result[1] is None:   # _Handoff: an Anizium season job in the same folder
            p = result[2]
            moving = p["moving"]   # whole: the season's waiting archive episodes go with it, as one range
            with self.lock:
                if [j for j in moving if j.pop("hold", False)] or paused:   # paused meanwhile: looked up again on resume
                    for j in moving:
                        j["state"] = "paused"
                    moving = None
            if moving is None:
                self.save()
                return
            first = min(j["episode"] for j in moving)
            count = max(j["episode"] for j in moving) - first + 1   # shortcut: a gap in the picked episodes is filled in
            try:
                self.anizium.enqueue(p["anime_id"], job["title"], job["season"], first, p["episodes"],
                                     p["height"], job["folder"], p["client"], count)
            except (ValueError, OSError) as e:   # e.g. disk space: AnimeciX / the archive's video, as if not found
                with self.lock:
                    for j in moving:
                        j.update(aniziumChecked=True, state="waiting", error="")
                self.notice.emit(f"{code}: Anizium'a eklenemedi ({e}); TürkAnime'den devam ediliyor.")
                self.save()
                self.wake.set()
                return
            with self.lock:
                self.jobs[:] = [j for j in self.jobs if not any(j is m for m in moving)]
            what = f"Sezon {job['season']}" if len(moving) > 1 else code
            self.notice.emit(f"{job['title']} {what}: Anizium'da {'4K' if p['height'] == 2160 else '1080p'} bulundu; "
                             "Sezonlar penceresinde Anizium işi olarak iner (tarayıcı açık kalmalı).")
        elif len(result) == 2:
            with self.lock:
                job.update(state="skipped", error=result[1])
            self.notice.emit(f"{code} atlandı: {result[1]}")
        else:
            _, url, label, referer, *rest = result
            headers = rest[0] if rest else {}
            extra = rest[2] if len(rest) > 2 else {}
            directory, name = target(job["folder"], job["title"], job["season"], job["episode"])
            hls = bool(extra.get("hls"))   # an m3u8 (Migurdex): yt-dlp downloads it into one MP4
            req = NewDownloadRequest(url=url, fileName=name, directory=directory, referer=referer or None,
                                     userAgent=headers.get("User-Agent") or None,
                                     cookieHeader=headers.get("Cookie") or None,
                                     extraHeaders={k: v for k, v in headers.items() if k == "Origin"},
                                     kind="video" if hls else "file", videoContainer="mp4" if hls else "")
            item = self.store.add(req, start=False if paused else None, announce=False)   # paused season: arrives paused
            with self.lock:
                self.jobs.remove(job)
                if item is not None:
                    _OWN.add(item.id)
                    self.origin[item.id] = {k: v for k, v in job.items() if k not in ("state", "error")}
            if job["height"] < BEST and label_height(label) < job["height"]:
                self.notice.emit(f"{code}: istenen {job['height']}p yok, {label} indirilecek.")
        self.save()


def target(folder, title, season, episode):
    """<folder>/<Title>/Sezon 1; no Kaynak/Video folders since there is no softsub step (user, 2026-11-01)."""
    name = sanitize(title) or "AnimeciX"
    width = 3 if episode > 99 else 2
    return str(Path(folder, name, f"Sezon {season}")), f"{name} - S{season:02d}E{episode:0{width}d}.mp4"
