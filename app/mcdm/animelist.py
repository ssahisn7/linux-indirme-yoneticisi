"""Anime list (user, 2026-11-27): a list of series (Anime_Listesi.md) is downloaded from Anizium one after another.

The series is searched in the signed-in browser (anizium_lookup.py) and every season Anizium lists (TV and its
OVA/special seasons; films are not series) becomes an Anizium season job (seasons.py). The next series starts when
the jobs of the current one are gone from the queue; the size each season reports (SeasonQueue.completed) is kept.
A name that does not match a candidate exactly waits for the user's pick in the Anime listesi window, and the list
goes on with the next series meanwhile.

A series Anizium does not have can be searched on AnimeciX or in the TürkAnime archive instead (user, 2026-11-30): its
seasons then go to the AnimeciX queue (animecix.py), same <folder>/<series>/Sezon N layout."""
import json
import re
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from . import animecix, paths, turkanime
from .anizium_lookup import _key
from .store import item_bytes, sanitize

RETRY = 600   # the browser did not answer: the series is tried again after this many seconds
SITE_IN = {"animecix": "AnimeciX'te", "turkanime": "TürkAnime'de", "migurdex": "Migurdex'te"}
# a series Anizium lacks is looked for on these, one after another (user, 2026-11-30)
CHAIN = ("animecix", "turkanime", "migurdex")
CIX_OTHERS = 5   # AnimeciX search hits offered in Seç… when none has the exact name (each costs a season lookup)
# archive pages of the same series that download with it: OVAs and specials ("himouto-umaru-chan-ova")
_NEXT = {"2": 2, "3": 3, "4": 4, "ii": 2, "iii": 3, "r": 2, "s": 2}   # archive slug endings of a later season
_EXTRA = re.compile(r"(?:ova|oad|ona|specials?)(?:-\d+)?")

STATES = {"waiting": "Sırada", "searching": "Anizium'da aranıyor", "choose": "Seçim bekliyor", "films": "Film sırasında",
          "active": "İniyor", "done": "Bitti", "notfound": "Bulunamadı", "failed": "Hata", "skipped": "Atlandı"}


def parse_markdown(text):
    """'| 1 | **A day before us** | 10 | - | 45 (ONA) | …' rows -> [dict(name, tv, ova, note)]"""
    items = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].isdigit():
            continue
        name = re.sub(r"\*+", "", cells[1]).strip()
        if not name:
            continue
        num = lambda c: int(c) if c.isdigit() else 0
        items.append(dict(name=name, tv=num(cells[2]), ova=num(cells[3]), note=cells[-1] if len(cells) > 5 else ""))
    return items


def search_names(it):
    """The names an item is searched with: its own search name (Arama adı…) first, then the list name's own
    (user, 2026-11-30: a short search name alone could not be matched to the series)."""
    base = queries(it["name"])
    return ([it["query"]] + [n for n in base if _key(n) != _key(it["query"])]) if it.get("query") else base


def queries(name):
    """'Enen no Shouboutai (Fire Force)' -> ['Enen no Shouboutai', 'Fire Force']; '(Eklenen)' / '(Klasik + …)' dropped."""
    base = re.sub(r"\s*\([^)]*\)", "", name).strip()
    out = [base or name]
    for inner in re.findall(r"\(([^)]*)\)", name):
        if inner.strip() and not re.search(r"eklenen|klasik|\+", inner, re.I):
            out.append(inner.strip())
    return out


def summary(c):
    """A candidate as the window lists it: name, seasons and episode count."""
    seasons = [s for s in c.get("seasons") or [] if s.get("episodes")]
    count = sum(len(s["episodes"]) for s in seasons)
    return f"{c.get('name') or c.get('name_tr') or c.get('id')} · {len(seasons)} sezon · {count} bölüm"


def is_film(c):
    return isinstance(c, dict) and c.get("type") == "movie" and bool(c.get("id"))


def match(candidates, names, tmdb=None, films=False):
    """-> (exact, others) among the series (films=True: among the films): exact when the TMDB id is the same, or a
    candidate's own name, Turkish/Japanese name or slug is one of the names; the others are the remaining ones
    (sequels with their own page)."""
    want = {_key(n) for n in names if _key(n)}
    if films:
        series = [c for c in candidates if is_film(c)]
    else:
        series = [c for c in candidates if isinstance(c, dict) and c.get("type") in (None, "series") and c.get("id")
                  and any(s.get("episodes") for s in c.get("seasons") or [])]
    exact = [c for c in series if (tmdb and str(c.get("tmdb_id") or "") == str(tmdb))
             or want & {_key(c.get(k)) for k in ("name", "name_tr", "name_jp", "sef")}]
    return exact, [c for c in series if c not in exact]


def plan(candidate):
    """-> [(season, sorted episode numbers, height)] for every season with episodes. A film opens as season 1
    episode 1 on Anizium (/watch/<id>?season=1&episode=1, user 2026-11-27), so it is a one-episode season."""
    if is_film(candidate):
        return [(1, [1], 2160 if str(candidate.get("quality") or "").casefold() == "4k" else 1080)]
    out = []
    for s in candidate.get("seasons") or []:
        eps = [e for e in s.get("episodes") or [] if str(e.get("number", "")).isdigit()]
        if not eps or not isinstance(s.get("number"), int):
            continue
        height = 2160 if any(str(e.get("quality") or "").casefold() == "4k" for e in eps) else 1080
        out.append((s["number"], sorted(int(e["number"]) for e in eps), height))
    return out


def order_of(c):
    """The candidate's "Sıra" list as the extension read it -> [dict(n, id, independent)] in order."""
    out = []
    for o in (c.get("order") or []) if isinstance(c, dict) else []:
        if isinstance(o, dict) and str(o.get("id") or "") and isinstance(o.get("n"), int):
            out.append(dict(n=o["n"], id=str(o["id"]), independent=bool(o.get("independent"))))
    return sorted(out, key=lambda o: o["n"])


def by_order(exact, found):
    """The exact match's Sıra entries among the candidates -> (films, series) in Sıra order. Films and side stories
    ("Ana Hikayeden Bağımsız", OVAs) come after every series of the list (user, 2026-11-28); a main-story series
    (Shippuden, Boruto) has its own seasons and waits for the user's pick (Seç…)."""
    by_id = {str(c.get("id")): c for c in found if isinstance(c, dict) and c.get("id")}
    own = {str(c["id"]) for c in exact}
    films, series = [], []
    for o in (order_of(exact[0]) if exact else []):
        c = by_id.get(o["id"])
        if not c or o["id"] in own or c in films or c in series or not (is_film(c) or plan(c)):
            continue
        (films if is_film(c) or o["independent"] else series).append(c)
    return films, series


def slim(cs):
    """Candidates as the item keeps them: id, name, a label for the Seç… window and the seasons to queue."""
    return [dict(id=c["id"], name=c.get("name") or c.get("name_tr") or c["id"],
                 label=f"Film · {c.get('name') or c['id']}" if is_film(c) else summary(c),
                 seasons=plan(c)) for c in cs]


def site_status(it):
    """'Sırada' … with the site an item is searched on: 'AnimeciX'te aranıyor'."""
    if it["state"] == "searching" and it.get("site") in SITE_IN:
        return f"{SITE_IN[it['site']]} aranıyor"
    return STATES.get(it["state"], it["state"])


_INDEX = {}   # archive base -> its series list; shortcut: kept for the app's lifetime, restart to refresh


def tka_index(base, fetch=animecix._fetch):
    """The archive's own series list (search.html window.INDEX) -> [[slug, name, episodes, …]]"""
    if base not in _INDEX:
        text = fetch(base + "search.html")[1].decode("utf-8")
        start = text.index("[", text.index("/*INDEX_START*/"))
        _INDEX[base] = [r for r in json.JSONDecoder().raw_decode(text, start)[0]
                        if isinstance(r, list) and len(r) > 1 and isinstance(r[0], str)]
    return _INDEX[base]


def tka_pages(index, names):
    """Archive pages of a series -> (auto, others) as [(slug, archive name, season, title)]. auto: the page with one of
    the names and its numbered seasons (title of the first page, Sezon N), plus its OVAs/specials (own title, Sezon 1);
    others: the remaining pages that start with its slug (parts, spin-offs, films) for the user's pick."""
    keys = {_key(n) for n in names if _key(n)}
    slugs = {turkanime.slugify(n) for n in names} - {""}
    roots = [r for r in index if r[0] in slugs or _key(r[1]) in keys]
    auto, others, seen = [], [], set()
    for root in roots:
        if root[0] in seen:
            continue
        seen.add(root[0])
        auto.append((root[0], root[1], turkanime.season_of(root[0]), root[1]))
        for r in index:
            rest = r[0][len(root[0]) + 1:] if r[0].startswith(root[0] + "-") else ""
            if not rest or r[0] in seen:
                continue
            seen.add(r[0])
            if re.fullmatch(r"\d+(?:st|nd|rd|th)-season|season-\d+|\d+-sezon", rest):
                auto.append((r[0], r[1], turkanime.season_of(r[0]), root[1]))
            elif rest in _NEXT:   # "-2", "-r" (Umaru-chan R), "-s" (Maid Dragon S): the next season
                auto.append((r[0], r[1], _NEXT[rest], root[1]))
            elif _EXTRA.fullmatch(rest):
                auto.append((r[0], r[1], 1, r[1]))
            else:
                others.append((r[0], r[1], turkanime.season_of(r[0]), r[1]))
    return auto, others


def tka_candidates(base, pages, fetch=animecix._fetch):
    """Archive pages -> candidates like slim()'s, each one season of the AnimeciX queue."""
    out = []
    for slug, name, season, title in pages:
        try:
            eps = turkanime.seasons(base, slug, fetch)[1][0][1]
        except (OSError, ValueError, KeyError, IndexError):
            continue
        if eps:
            out.append(dict(id=f"tka:{slug}", name=title, label=f"TürkAnime · {name} · {len(eps)} bölüm",
                            seasons=[[season, eps]], site=dict(site="turkanime", base=base, slug=slug)))
    return out


def cix_candidate(rec, fetch=animecix._fetch):
    """An AnimeciX record -> a candidate with every season the site lists (specials are not offered)."""
    seasons = [[s, eps] for s, eps in animecix.seasons(int(rec["id"]), fetch) if eps]
    if not seasons:
        return None
    name = rec.get("name_english") or rec.get("name") or str(rec["id"])
    count = sum(len(eps) for _s, eps in seasons)
    return dict(id=f"cix:{rec['id']}", name=name, label=f"AnimeciX · {name} · {len(seasons)} sezon · {count} bölüm",
                seasons=seasons, site=dict(site="animecix", id=int(rec["id"])))


class AnimeList(QObject):
    changed = Signal()
    notice = Signal(str)

    def __init__(self, seasons, lookup, settings, file=None):
        super().__init__()
        self.seasons, self.lookup, self.settings = seasons, lookup, settings
        self.cix = animecix.lookup   # English name and TMDB id: Anizium lists series under their English name
        self.sites = None   # app.py: the AnimeciX queue (animecix.AnimecixQueue), for search_site()
        self.migurdex = None   # app.py: migurdex.Migurdex, the chain's last site
        self.fetch = animecix._fetch
        self.tka_bases = (turkanime.LOCAL, turkanime.PUBLIC)
        self.file = Path(file) if file else paths.data_dir() / "animelist.json"
        self.lock = threading.Lock()
        self.data = dict(folder="", running=False, items=[])
        self.load_error = ""
        if self.file.exists():
            try:
                self.data.update(json.loads(self.file.read_text(encoding="utf-8")))
                for it in self.data["items"]:
                    if it["state"] == "searching" and it.get("site") in SITE_IN:
                        it["resumeSite"] = True   # an AnimeciX / TürkAnime search goes on after the restart
                    elif it["state"] == "searching":   # the search thread did not survive the restart
                        it["state"] = "waiting"
                    it.pop("rereading", None)
            except Exception as e:
                self.load_error = f"Anime listesi okunamadı; dosya korunuyor: {e}"
                self.data = dict(folder="", running=False, items=[])
        self.results = []   # (item id, candidates, client, error) from the search thread
        self.site_results = []   # (item id, site, exact, others, error) from search_site()'s thread
        seasons.completed.connect(self.on_completed)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    # ---------- storage ----------
    @property
    def items(self):
        return self.data["items"]

    def save(self):
        if self.load_error:
            raise ValueError(self.load_error)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.file)
        self.changed.emit()

    def get(self, id_):
        return next((it for it in self.items if it["id"] == id_), None)

    def import_text(self, text):
        """Adds the file's series that are not in the list yet -> number added."""
        known = {_key(it["name"]) for it in self.items}
        added = 0
        for row in parse_markdown(text):
            if _key(row["name"]) in known:
                continue
            known.add(_key(row["name"]))
            self.items.append(dict(id=uuid.uuid4().hex, name=row["name"], query="", tv=row["tv"], ova=row["ova"],
                                   note=row["note"], state="waiting", error="", picked=[], others=[], candidates=[],
                                   jobs=[], bytes=0, seasonsDone=0, retryAt=0))
            added += 1
        if added:
            self.save()
        return added

    # ---------- user actions ----------
    def set_folder(self, folder):
        self.data["folder"] = str(folder)
        self.save()

    def set_running(self, on):
        if on:
            root = Path(self.data.get("folder") or "")
            if not root.is_absolute() or not root.is_dir():
                raise ValueError("Önce mevcut bir kayıt klasörü seçin.")
        self.data["running"] = bool(on)
        # Duraklat stops the list's own seasons too, not only the next series (user, 2026-11-27); Başlat resumes
        # just the ones it paused, so a season the user paused in the Sezonlar window stays paused.
        by_id = {j["id"]: j for j in self.seasons.jobs}
        for it in self.items:
            if it["state"] != "active":
                continue
            if not on:
                for i in it["jobs"]:
                    j = by_id.get(i)
                    if j and j["state"] not in ("completed", "paused", "failed"):
                        self.seasons.action(i, "pause")
                        it.setdefault("pausedJobs", []).append(i)
                if self.sites and it.get("siteJobs") and not it.get("pausedSites"):
                    for t, s in it["siteJobs"]:
                        self.sites.season_action(t, s, "pause")
                    it["pausedSites"] = True
            else:
                for i in it.pop("pausedJobs", []):
                    if i in by_id and by_id[i]["state"] == "paused":
                        self.seasons.action(i, "resume")
                if self.sites and it.pop("pausedSites", False):
                    for t, s in it.get("siteJobs", []):
                        self.sites.season_action(t, s, "resume")
        self.save()
        if on:
            self.tick()

    def skip(self, ids):
        for it in self.items:
            if it["id"] in ids and it["state"] in ("waiting", "choose", "notfound", "failed"):
                it.update(state="skipped", error="")
        self.save()

    def reset(self, ids, query=None):
        """Back to the queue (again searched); query: another search name."""
        for it in self.items:
            if it["id"] in ids and it["state"] not in ("active", "searching"):
                it.update(state="waiting", error="", candidates=[], retryAt=0)
                it.pop("site", None)   # Yeniden dene / Arama adı… search Anizium again
                if query is not None:
                    it["query"] = query.strip()
        self.save()
        self.tick()

    def reread(self, ids):
        """A series already started or done: its Anizium "Sıra" list is read again (user, 2026-11-28, Naruto) and the
        films/OVAs and series found there are added; nothing running is touched."""
        for it in self.items:
            if it["id"] in ids and it["state"] in ("active", "done", "films") and not it.get("rereading"):
                it["rereading"] = True
                threading.Thread(target=self._search, args=(it["id"], search_names(it)), daemon=True).start()
        self.save()

    def search_site(self, ids, site):
        """AnimeciX / TürkAnime archive instead of Anizium (user, 2026-11-30) for series not found or not started."""
        if site not in SITE_IN or self.sites is None or (site == "migurdex" and self.migurdex is None):
            raise ValueError("Bu site kullanılamıyor.")
        started = 0
        for it in self.items:
            if it["id"] in ids and it["state"] in ("waiting", "choose", "notfound", "failed", "skipped"):
                it.update(state="searching", site=site, error="", candidates=[], others=[], retryAt=0)
                threading.Thread(target=self._search_site, args=(it["id"], site, search_names(it)), daemon=True).start()
                started += 1
        if not started:
            raise ValueError("Aranacak anime yok: bulunamayan, seçim bekleyen ya da sırada olan bir anime seçin.")
        self.save()

    def remove(self, ids):
        self.data["items"] = [it for it in self.items if it["id"] not in ids or it["state"] in ("active", "searching")]
        self.save()

    def move(self, id_, step):
        i = next((n for n, it in enumerate(self.items) if it["id"] == id_), None)
        if i is None or not 0 <= i + step < len(self.items):
            return
        self.items[i], self.items[i + step] = self.items[i + step], self.items[i]
        self.save()

    def sort_by_episodes(self):
        """Fewest episodes (TV + OVA) first (user, 2026-11-27); films (no episodes) last. Only the series still to be
        searched move: running and finished ones keep their place at the top."""
        size = lambda it: (it.get("tv", 0) + it.get("ova", 0)) or 10**6
        fixed = [it for it in self.items if it["state"] != "waiting"]
        waiting = sorted((it for it in self.items if it["state"] == "waiting"), key=size)   # stable: ties keep the file order
        self.data["items"] = fixed + waiting
        self.save()

    def choose(self, id_, candidate_ids):
        """The user's pick among the stored candidates (state 'choose', or more series for a running one)."""
        it = self.get(id_)
        if not it:
            return
        picked = [c for c in it.get("candidates", []) + it.get("others", []) + it.get("films", [])
                  if c["id"] in candidate_ids]
        if not picked:
            raise ValueError("En az bir seri seçin.")
        self.start(it, picked, it.get("client", ""))

    def unpick(self, id_, candidate_ids):
        """Undoes a pick made by mistake (user, 2026-11-29: Fire Force + Soul Eater): the series' season jobs leave
        the queue and it goes back to the Seç… list (not to the films, which would download by themselves). A series
        that already downloaded something stays: it is cancelled in the Sezonlar window."""
        it = self.get(id_)
        if not it:
            return
        drop = [p for p in it.get("picked", []) if p["id"] in candidate_ids]
        if any(p.get("site") for p in drop):
            raise ValueError("AnimeciX / TürkAnime sezonları Sezonlar penceresinden iptal edilir.")
        if not drop:
            raise ValueError("Geri alınacak bir seri seçin.")
        by_id = {j["id"]: j for j in self.seasons.jobs}
        plan_ = {}
        for p in drop:   # older picks did not record their jobs: the queue's title is the series name
            jobs = [by_id[i] for i in it["jobs"] if i in by_id and (i in p["jobs"] if "jobs" in p else by_id[i]["title"] == p["name"])]
            if any(j["state"] == "completed" or any(ep.get("ids") for ep in j.get("episodes") or []) for j in jobs):
                raise ValueError(f"{p['name']} inmeye başlamış; onu Sezonlar penceresinden iptal edin.")
            plan_[p["id"]] = jobs
        for p in drop:
            for j in plan_[p["id"]]:
                self.seasons.action(j["id"], "cancel")
            gone = {j["id"] for j in plan_[p["id"]]} | set(p.get("jobs", []))
            it["jobs"] = [i for i in it["jobs"] if i not in gone]
            it["pausedJobs"] = [i for i in it.get("pausedJobs", []) if i not in gone]
            film = next((f for f in it.get("films", []) if f["id"] == p["id"]), None)
            back = film or (dict(id=p["id"], name=p["name"], label=p["label"], seasons=p["seasons"]) if p.get("seasons") else None)
            it["films"] = [f for f in it.get("films", []) if f["id"] != p["id"]]
            if back and all(o["id"] != p["id"] for o in it.get("others", [])):
                it.setdefault("others", []).append(back)
        it["picked"] = [p for p in it["picked"] if p["id"] not in candidate_ids]
        if not it["jobs"] and it["state"] == "active":
            it.update(state="choose" if it.get("others") or it.get("films") else "waiting", error="", retryAt=0)
        self.save()

    # ---------- the queue ----------
    def busy(self):
        return any(it["state"] in ("active", "searching") for it in self.items)

    def has_work(self):
        """Whether the list itself still goes on (scheduler: "when done", staying awake). Its running seasons count in
        their own queues; a series behind a paused or failed season does not start, and one put off because the
        browser did not answer (retryAt) may never: neither keeps the computer on."""
        if self.load_error:
            return False
        if any(it["state"] == "searching" for it in self.items):
            return True
        now = time.time()
        if not self.data.get("running") or not any(
                (it["state"] == "waiting" and it.get("retryAt", 0) <= now)
                or (it["state"] in ("active", "done", "films") and self.pending_films(it)) for it in self.items):
            return False
        open_jobs = {j["id"] for j in self.seasons.jobs if j["state"] != "completed"}
        return not any(it["state"] == "active" and (open_jobs & set(it["jobs"]) or self._site_left(it)[0]) for it in self.items)

    def tick(self):
        if self.load_error:
            return
        dirty = self._take_results()
        dirty = self._check_active() or dirty
        for it in self.items:
            if it.pop("resumeSite", False) and it["state"] == "searching":
                threading.Thread(target=self._search_site, args=(it["id"], it["site"], search_names(it)), daemon=True).start()
        if self.data.get("running") and not self.busy():
            now = time.time()
            nxt = next((it for it in self.items if it["state"] == "waiting" and it.get("retryAt", 0) <= now), None)
            film = None if nxt or any(it["state"] == "waiting" for it in self.items) else next(
                (it for it in self.items if it["state"] in ("done", "films") and self.pending_films(it)), None)
            if film:   # films come last (user, 2026-11-27): after every series of the list
                self.start(film, self.pending_films(film), film.get("client", ""), save=False)
                dirty = True
            if nxt:
                nxt.update(state="searching", error="")
                dirty = True
                threading.Thread(target=self._search, args=(nxt["id"], search_names(nxt)), daemon=True).start()
        if dirty:
            self.save()

    @staticmethod
    def pending_films(it):
        done = {p["id"] for p in it.get("picked", [])}
        return [f for f in it.get("films", []) if f["id"] not in done]

    def names(self, names):
        """List names + AnimeciX's names of the series -> (search names, English first; TMDB id or None)."""
        out, tmdb = list(names), None
        for n in names:
            try:
                rec = self.cix(n)
            except Exception:   # no AnimeciX record or no network: the list names alone
                continue
            tmdb = rec.get("tmdb_id")
            out = [rec.get("name_english"), *out, rec.get("name"), rec.get("name_romanji")]
            break
        seen, uniq = set(), []
        for n in out:
            if n and _key(n) and _key(n) not in seen:
                seen.add(_key(n))
                uniq.append(str(n))
        return uniq, tmdb

    def _search(self, id_, names):
        """Thread: every name is searched; the candidates of all of them go back to tick()."""
        found, client, error = [], "", ""
        names, tmdb = self.names(names)
        for name in names:
            try:
                cands, client = self.lookup.search(name)
                found += [c for c in cands if c.get("id") not in {f.get("id") for f in found}]
                if match(cands, names, tmdb)[0]:
                    break
            except ValueError as e:
                error = str(e)
                if "yanıt vermedi" in error:   # browser closed: the other names would wait just as long
                    break
        # the matched series' "Sıra" list (franchise order on its page): the entries the search did not return
        exact = match(found, names, tmdb)[0]
        have = {c.get("id") for c in found}
        missing = [o["id"] for c in exact[:1] for o in order_of(c) if o["id"] not in have]
        if missing:
            try:
                cands, _ = self.lookup.pages(missing)
                found += [c for c in cands if isinstance(c, dict) and c.get("id") not in have]
            except ValueError:   # the series itself is enough; its Sıra entries are offered when read later
                pass
        with self.lock:
            self.results.append((id_, found, client, error if not found else "", names, tmdb))

    def _search_site(self, id_, site, names):
        """Thread: the series on AnimeciX (exact name, like the queue's own lookup) or in the archive's series list."""
        exact, others, error = [], [], ""
        try:
            names, _tmdb = self.names(names)
            if site == "animecix":
                hits = []
                for n in names:
                    try:
                        rec = self.cix(n)
                    except ValueError:
                        continue
                    c = cix_candidate(rec, self.fetch)
                    if c:
                        exact = [c]
                    break
                if not exact:   # no exact name: the site's own search hits, for the user's pick
                    found = json.loads(self.fetch(f"{animecix.API}/search/{urllib.parse.quote(names[0])}?limit=8")[1])
                    hits = [r for r in found.get("results") or [] if r.get("id") and r.get("title_type") in ("anime", None)]
                    others = [c for c in (cix_candidate(r, self.fetch) for r in hits[:CIX_OTHERS]) if c]
                if not exact and not others:
                    error = "AnimeciX'te bulunamadı"
            elif site == "migurdex":
                seasons = self.migurdex.seasons(names) if self.migurdex is not None else []
                if seasons:
                    count = sum(len(e) for _s, e in seasons)
                    exact = [dict(id=f"mg:{_key(names[0])}", name=names[0], names=names, seasons=seasons,
                                  label=f"Migurdex · {names[0]} · {len(seasons)} sezon · {count} bölüm",
                                  site=dict(site="migurdex"))]
                else:
                    error = "Migurdex sitelerinde bulunamadı"
            else:
                error = "TürkAnime arşivi okunamadı"
                for base in self.tka_bases:
                    try:
                        index = tka_index(base, self.fetch)
                    except (OSError, ValueError) as e:
                        error = f"TürkAnime arşivi okunamadı: {e}"
                        continue
                    auto, rest = tka_pages(index, names)
                    exact, others = tka_candidates(base, auto, self.fetch), tka_candidates(base, rest, self.fetch)
                    for c in exact:   # the series' own seasons carry its names, for AnimeciX when the archive fails
                        if exact and c["name"] == exact[0]["name"]:
                            c["names"] = names
                    error = "" if exact or others else "TürkAnime arşivinde bulunamadı"
                    break
        except (OSError, ValueError, KeyError) as e:
            error = f"{SITE_IN[site]} aranamadı: {e}"
        with self.lock:
            self.site_results.append((id_, site, exact, others, error))

    def _take_site_results(self):
        with self.lock:
            results, self.site_results = self.site_results, []
        for id_, site, exact, others, error in results:
            it = self.get(id_)
            if not it or it["state"] != "searching" or it.get("site") != site:
                continue
            nxt = self._next_site(it, site)
            if exact:
                it["others"] = it.pop("chainOthers", []) + others
                it.pop("chain", None)
                self.start(it, exact, "", save=False)
            elif nxt:   # not on this site: the next one of the chain; its hits stay for Seç… if none has it
                it["chainOthers"] = it.get("chainOthers", []) + others
                it.setdefault("chainErrors", []).append(error or f"{SITE_IN[site]} tam eşleşme yok")
                self._begin_site(it, nxt)
            elif it.get("chain") and (others or it.get("chainOthers")):
                it.update(state="choose", candidates=it.pop("chainOthers", []) + others, others=[], films=[],
                          error="Hiçbir sitede tam eşleşme yok; Anime listesi penceresinden seçin.")
                it.pop("chain", None)
            elif it.get("chain"):
                errs = it.pop("chainErrors", []) + [error]
                it.pop("chain", None)
                it.update(state="notfound", error="; ".join(e for e in errs if e))
            elif others:
                it.update(state="choose", candidates=others, others=[], films=[],
                          error=f"{SITE_IN[site]} tam eşleşme yok; Anime listesi penceresinden seçin.")
            else:
                it.update(state="notfound", error=error)
        return bool(results)

    def _next_site(self, it, site):
        """The chain's site after `site` (None at its end, or when the user asked for one site only)."""
        if not it.get("chain"):
            return None
        rest = list(CHAIN[CHAIN.index(site) + 1:]) if site in CHAIN else []
        return next((s for s in rest if s != "migurdex" or (self.migurdex is not None and self.migurdex.enabled)), None)

    def _begin_site(self, it, site):
        it.update(state="searching", site=site, error="", candidates=[], retryAt=0)
        threading.Thread(target=self._search_site, args=(it["id"], site, search_names(it)), daemon=True).start()

    def _take_results(self):
        dirty = self._take_site_results()
        with self.lock:
            results, self.results = self.results, []
        for id_, found, client, error, names, tmdb in results:
            it = self.get(id_)
            if it and it.pop("rereading", False):
                self._merge_order(it, found, client, names, tmdb, error)
                continue
            if not it or it["state"] != "searching":
                continue
            if error and not found:
                if "yanıt vermedi" in error or "giriş" in error:   # browser closed / signed out: later again
                    it.update(state="waiting", error=error, retryAt=time.time() + RETRY)
                    self.notice.emit(f"Anime listesi: {it['name']}: {error}")
                else:
                    it.update(state="notfound", error=error)
                continue
            exact, others = match(found, names, tmdb)
            film_exact, film_others = match(found, names, tmdb, films=True)
            # the series' own films: their name starts with the series' name ("Assassination Classroom: 365 Days")
            roots = {_key(c.get(k)) for c in exact for k in ("name", "name_tr", "sef") if _key(c.get(k))}
            related = [c for c in film_others if any(_key(c.get("name")).startswith(r) for r in roots)]
            sira_films, sira_series = by_order(exact, found)
            films = film_exact + [c for c in sira_films if c not in film_exact]
            films += [c for c in related if c not in films]
            # Anizium's search also returns unrelated series ("Charlotte" -> "As a Reincarnated Aristocrat…", user
            # 2026-11-28): next to an exact match only the ones carrying the series' name, or in its Sıra list, are offered
            kin = lambda c: any(r and r in _key(c.get(k)) for r in roots for k in ("name", "name_tr", "sef"))
            rest = sira_series + [c for c in others + film_others if c not in films and c not in sira_series and kin(c)]
            if not exact:   # no exact match: only series sharing the anime's own names (user, 2026-11-30: a short
                # search name like "Servant" brought "You are Ms. Servant"); the search name itself does not count
                own = {_key(n) for n in names if len(_key(n)) >= 4} - {_key(it.get("query"))}
                near = lambda c: any(o in k or k in o for o in own for k in {_key(c.get(x)) for x in ("name", "name_tr", "sef")} if len(k) >= 4)
                rest = [c for c in others + film_others if c not in films and near(c)]
            it.update(client=client, films=slim(films), others=slim(rest))
            if not exact:
                if films:   # the entry is a film (Koe no Katachi): it waits for the films at the end
                    it.update(state="films", candidates=[], error="")
                    continue
                if self.sites is not None:   # Anizium lacks it: AnimeciX, TürkAnime, Migurdex (user, 2026-11-30)
                    it.update(chain=True, chainOthers=it["others"], chainErrors=["Anizium'da bulunamadı"], others=[])
                    self._begin_site(it, CHAIN[0])
                    continue
                it.update(state="choose" if it["others"] else "notfound", candidates=it["others"], others=[],
                          error="Tam eşleşme yok; Anime listesi penceresinden seçin." if it["others"] else "Anizium'da bulunamadı")
                continue
            self.start(it, slim(exact), client, save=False)
        return bool(results) or dirty

    def _merge_order(self, it, found, client, names, tmdb, error):
        """reread(): the Sıra entries not offered yet join the item's films (they come last) and others (Seç…)."""
        exact = match(found, names, tmdb)[0]
        if not exact:
            self.notice.emit(f"Anime listesi: {it['name']}: Sıra okunamadı ({error or 'eşleşen seri yok'})")
            return
        films, series = by_order(exact, found)
        known = {c["id"] for c in it.get("films", []) + it.get("others", []) + it.get("picked", [])} | {c["id"] for c in exact}
        new_films, new_series = slim([c for c in films if c["id"] not in known]), slim([c for c in series if c["id"] not in known])
        it["films"] = it.get("films", []) + new_films
        it["others"] = it.get("others", []) + new_series
        it["client"] = client or it.get("client", "")
        self.notice.emit(f"Anime listesi: {it['name']}: Sıra okundu; {len(new_films)} film/OVA en sona, "
                         f"{len(new_series)} seri Seç… listesine eklendi.")

    def start(self, it, picked, client, save=True):
        """Every season of the picked series -> Anizium season jobs in <folder>/<series>/Sezon N."""
        folder = self.data.get("folder") or self.settings.downloadDirectory
        softsub = False   # like the user's own seasons: MP4 + SRT, handed off to the delivery folder (no MKV copy)
        errors = []
        for c in picked:
            if any(p["id"] == c["id"] for p in it.get("picked", [])):
                continue
            if c.get("site"):
                try:
                    self._start_site(it, c, folder)
                except (ValueError, OSError) as e:
                    errors.append(f"{c['name']}: {e}")
                continue
            watch = f"https://anizium.co/watch/{c['id']}"
            mine = []
            for season, numbers, height in c["seasons"]:
                first = max(1, numbers[0])
                # the queue takes a listed season only as 0/1..N; any other numbering is read from the page itself
                whole = numbers[0] in (0, 1) and numbers == list(range(numbers[0], numbers[-1] + 1)) and len(numbers) <= 999
                descriptor = dict(url=f"{watch}?season={season}&episode={first}", title=c["name"], season=season,
                                  seasons=[season], client=client, sampleSize=0,
                                  episodes=[f"{watch}?season={season}&episode={n}" for n in numbers] if whole else [])
                before = {j["id"] for j in self.seasons.jobs}
                try:
                    self.seasons.create(descriptor, [season], folder, height, "tur", auto_softsub=softsub,
                                        start_episode=first)
                except (ValueError, OSError) as e:
                    errors.append(f"{c['name']} Sezon {season}: {e}")
                    continue
                made = [j["id"] for j in self.seasons.jobs if j["id"] not in before]
                it["jobs"] += made
                mine.extend(made)
            # the whole candidate is kept, so a pick made by mistake can go back to the Seç… list (unpick)
            it.setdefault("picked", []).append(dict(id=c["id"], name=c["name"], label=c.get("label") or c["name"],
                                                    seasons=c["seasons"], jobs=mine))
        it["others"] = [o for o in it.get("others", []) if o["id"] not in {p["id"] for p in it["picked"]}]
        it.update(state="active" if it["jobs"] or it.get("siteJobs") else "failed", error="; ".join(errors), candidates=[])
        if save:
            self.save()

    def _start_site(self, it, c, folder):
        """An AnimeciX / TürkAnime candidate -> its seasons in the AnimeciX queue (best quality the site has)."""
        if self.sites is None:
            raise ValueError("AnimeciX kuyruğu yok")
        site, title = c["site"], sanitize(c["name"]) or "AnimeciX"
        picked = [(int(s), [int(e) for e in eps]) for s, eps in c["seasons"]]
        if site["site"] == "animecix":
            self.sites.enqueue(site["id"], c["name"], picked, animecix.BEST, folder)
        elif site["site"] == "migurdex":
            self.sites.enqueue(f"mg:{_key(c['name'])}", c["name"], picked, animecix.BEST, folder,
                               site=dict(site="migurdex"), names=c.get("names"))
        else:
            self.sites.enqueue(site["slug"], c["name"], picked, animecix.BEST, folder,
                               site=dict(site="turkanime", base=site["base"], slug=site["slug"]), names=c.get("names"))
        keys = it.setdefault("siteJobs", [])
        for s, _eps in picked:
            if [title, s] not in keys:
                keys.append([title, s])
        it.setdefault("picked", []).append(dict(id=c["id"], name=c["name"], label=c.get("label") or c["name"],
                                                seasons=c["seasons"], site=site["site"], jobs=[]))

    def _site_left(self, it):
        """-> (still to download, skipped episodes, failed downloads, finished bytes) of the item's AnimeciX queue seasons"""
        keys = {tuple(k) for k in it.get("siteJobs", [])}
        if not keys or self.sites is None:
            return 0, 0, 0, 0
        jobs = [j for j in self.sites.snapshot() if (j["title"], j["season"]) in keys]
        rows = [i for t, s, _e, i in animecix.episodes(list(self.sites.store.items)) if (t, s) in keys]
        # an archive season Anizium has after all moves to the Anizium season queue under the same title
        moved = [j for j in self.seasons.jobs if (sanitize(j.get("title")), j.get("season")) in keys and j["state"] != "completed"]
        left = sum(j["state"] != "skipped" for j in jobs) + sum(i.state not in ("completed", "cancelled", "failed") for i in rows)
        return (left + len(moved), sum(j["state"] == "skipped" for j in jobs), sum(i.state == "failed" for i in rows),
                sum(item_bytes(i) for i in rows if i.state == "completed"))

    def on_completed(self, job):
        """SeasonQueue.completed: the season's size counts for its series."""
        for it in self.items:
            if job["id"] in it.get("jobs", []):
                it["bytes"] = it.get("bytes", 0) + int(job.get("bytes") or 0)
                it["seasonsDone"] = it.get("seasonsDone", 0) + 1
                it.setdefault("doneJobs", []).append(job["id"])
                self.save()
                return

    def _check_active(self):
        """A series is done when none of its season jobs waits in the queue any more."""
        dirty = False
        by_id = {j["id"]: j for j in self.seasons.jobs}
        for it in self.items:
            if it["state"] != "active":
                continue
            left = [by_id[i] for i in it["jobs"] if i in by_id and by_id[i]["state"] != "completed"]
            failed = [j for j in left if j["state"] == "failed"]
            if failed:
                msg = "; ".join(f"Sezon {j['season']}: {j.get('error') or 'hata'}" for j in failed)
                if it.get("error") != msg:
                    it["error"] = msg
                    dirty = True
            site_left, skipped, broken, site_bytes = self._site_left(it)
            if left or site_left:
                continue
            for i in it["jobs"]:   # completed but still listed (no softsub output) -> its size from the queue
                j = by_id.get(i)
                if j and i not in it.get("doneJobs", []):
                    it["bytes"] = it.get("bytes", 0) + self.seasons.season_bytes(j)
                    it["seasonsDone"] = it.get("seasonsDone", 0) + 1
                    it.setdefault("doneJobs", []).append(i)
            gone = len(it["jobs"]) - len(it.get("doneJobs", []))
            if it.get("siteJobs"):
                it["bytes"] = it.get("bytes", 0) - it.get("siteBytes", 0) + site_bytes
                it["siteBytes"] = site_bytes
                it["seasonsDone"] = len(it.get("doneJobs", [])) + len(it["siteJobs"])
            notes = [f"{gone} sezon kuyruktan kaldırıldı"] if gone > 0 else []
            notes += [f"{skipped} bölüm atlandı (Sezonlar)"] if skipped else []
            notes += [f"{broken} bölüm inemedi (Sezonlar)"] if broken else []
            it.update(state="done", error="; ".join(notes))
            self.notice.emit(f"Anime listesi: {it['name']} bitti ({it['bytes'] / 1024**3:.1f} GB).")
            dirty = True
        return dirty
