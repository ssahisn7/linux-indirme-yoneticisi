"""TürkAnime fallback on Anizium (user, 2026-11-04): Anizium's search needs the signed-in browser session, so the
extension runs it (background.js aniziumLookup) and reports the candidates' own data; the app picks the series and
hands the one episode to the Anizium season queue (seasons.py) like a one-episode season."""
import re
import threading
import time
import uuid

from . import video

WAIT = 150        # the extension asks once a minute (season-queue alarm), then opens up to five pages
MAX_PAGES = 40    # "Sıra" pages (pages()) of a long franchise; a search sends at most five
QUIET = 600       # no answer: Anizium is skipped for this long, so a closed browser does not slow every episode


def _key(name):
    """'Frieren: Beyond Journey's End' / 'frieren-beyond-journeys-end' -> 'frierenbeyondjourneysend'"""
    return re.sub(r"[^a-z0-9]+", "", str(name or "").casefold())


def pick(candidates, season, episode, tmdb=None, names=()):
    """The series among the extension's candidates: same TMDB id when both sides know it, else the same name.
    -> (anime id, 2160 for a 4K episode else 1080, the season's episode numbers)"""
    want = {_key(n) for n in names if _key(n)}
    for c in candidates:
        if not isinstance(c, dict) or c.get("type") not in (None, "series"):
            continue
        theirs = str(c.get("tmdb_id") or "")
        same = theirs == str(tmdb) if tmdb and theirs else bool(want & {_key(c.get(k)) for k in ("name", "name_tr", "name_jp", "sef")})
        if not same:
            continue
        s = next((s for s in c.get("seasons") or [] if s.get("number") == season), None)
        numbers = sorted(int(e["number"]) for e in (s or {}).get("episodes") or [] if str(e.get("number", "")).isdigit())
        ep = next((e for e in (s or {}).get("episodes") or [] if e.get("number") == episode), None)
        if ep is None:
            raise ValueError(f"Anizium'da dizi var ama {season}. sezon {episode}. bölüm yok")
        return str(c["id"]), 2160 if str(ep.get("quality") or "").casefold() == "4k" else 1080, numbers
    raise ValueError("Anizium'da bulunamadı")


class AniziumLookup:
    """One lookup at a time, asked by the AnimeciX queue's worker thread and answered by the extension."""

    def __init__(self, seasons):
        self.seasons = seasons
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.task = self.result = None
        self.quiet_until = 0.0
        self.serial = threading.Lock()   # the AnimeciX worker and the anime list (animelist.py) may both search

    def next(self, client):
        with self.lock:
            if self.task and not self.task.get("client"):
                self.task["client"] = client
                return {k: self.task[k] for k in ("id", "query", "ids") if k in self.task}
        return None

    def finish(self, obj):
        with self.lock:
            if not self.task or obj.get("id") != self.task["id"] or obj.get("client") != self.task.get("client"):
                raise ValueError("unknown Anizium lookup")
            found = obj.get("candidates")
            if not isinstance(found, list) or len(found) > MAX_PAGES:
                raise ValueError("invalid Anizium candidates")
            self.result = dict(candidates=found, error=str(obj.get("error") or "")[:200], client=self.task["client"])
        self.done.set()

    def search(self, query, wait=WAIT):
        """Worker thread -> (candidates, browser client id); raises ValueError when there is no answer."""
        with self.serial:
            return self._search(query, wait)

    def pages(self, ids, wait=None):
        """Worker thread: the anime pages of these Anizium ids (a series' "Sıra" list, user 2026-11-28), read like a
        search's candidates but without the search -> (candidates, browser client id)."""
        ids = [str(i) for i in ids if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(i))][:MAX_PAGES]
        if not ids:
            return [], ""
        with self.serial:
            return self._search("", WAIT + 20 * len(ids) if wait is None else wait, ids)

    def _search(self, query, wait, ids=None):
        if time.time() < self.quiet_until:
            raise ValueError("tarayıcıdaki eklenti az önce yanıt vermedi")
        with self.lock:
            self.task, self.result = dict(id=uuid.uuid4().hex, query=str(query)[:100]), None
            if ids:
                self.task["ids"] = ids
            self.done.clear()
        answered = self.done.wait(wait)
        with self.lock:
            result, self.task = self.result, None
        if not answered or result is None:
            self.quiet_until = time.time() + QUIET
            raise ValueError("tarayıcıdaki eklenti yanıt vermedi (tarayıcı kapalı olabilir)")
        if result["error"] and not result["candidates"]:
            raise ValueError(result["error"])
        return result["candidates"], result["client"]

    def enqueue(self, anime_id, title, season, episode, episodes, height, folder, client, count=1):
        """GUI thread: episodes episode..episode+count-1 become an Anizium season job in the same <folder>/<title>/Sezon N."""
        watch = f"https://anizium.co/watch/{anime_id}"
        descriptor = dict(url=f"{watch}?season={season}&episode={episode}", title=title, season=season, seasons=[season],
                          client=client, sampleSize=0,
                          episodes=[f"{watch}?season={season}&episode={n}" for n in episodes or [episode]])
        self.seasons.create(descriptor, [season], folder, height, "tur",
                            auto_softsub=bool(video.locate_ffmpeg() and video.locate_ffprobe()),
                            episode_limit=count, start_episode=episode)
