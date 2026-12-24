import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from mcdm import animelist as al
from mcdm.seasons import SPACE_RESERVE, SeasonQueue
from tests.test_season_limits import FakeStore

MD = """| # | Anime Adı | TV / Ana Bölümler | OVA / OAD | Film / Yan Hikaye | Detay ve Notlar |
|---|---|:---:|:---:|:---:|---|
| 1 | **Noragami** | 25 | 4 | - | S1 (12) + S2 Aragoto (13) + 4 OVA. |
| 2 | **Enen no Shouboutai (Fire Force)** | 48 | - | - | S1 (24) + S2 (24). |
| 3 | **Koe no Katachi** | - | - | 1 Film | Tek parça sinema filmi. |
"""


def series(id_, name, seasons, quality="hd"):
    return dict(id=id_, name=name, type="series", seasons=[
        dict(number=n, episodes=[dict(number=e, quality=quality) for e in range(1, count + 1)]) for n, count in seasons])


NORAGAMI = series("1", "Noragami", [(1, 12), (0, 2)])
ARAGOTO = series("2", "Noragami Aragoto", [(1, 13)], quality="4k")
FILM = dict(id="3", name="Koe no Katachi", type="movie", seasons=[])


CLASS = series("5", "Assassination Classroom", [(1, 22)])
CLASS_FILM = dict(id="6", name="Assassination Classroom: 365 Days' Time", type="movie", quality="hd", seasons=[])
OTHER_FILM = dict(id="7", name="Something Else", type="movie", seasons=[])
KOE = dict(id="8", name="A Silent Voice", type="movie", quality="4k", tmdb_id="378064", seasons=[])


ARISTOCRAT = series("10", "As a Reincarnated Aristocrat, I'll Use My Appraisal Skill", [(1, 12)])


# Naruto's "Sıra" list (Anizium page, user 2026-11-28): 1 the series, 2 an OVA, 3 a film (both side stories),
# 4 Shippuden (main story, own seasons), 5 a main-story film; only 1 and 4 come back from the search
NARUTO = dict(series("20", "Naruto", [(1, 220)]), order=[dict(n=1, id="20", independent=False),
              dict(n=2, id="21", independent=True), dict(n=3, id="22", independent=True),
              dict(n=4, id="23", independent=False), dict(n=5, id="24", independent=False)])
NARUTO_OVA = series("21", "Naruto: Mission: Protect the Waterfall Village!", [(1, 1)])
NARUTO_FILM = dict(id="22", name="Naruto the Movie: Ninja Clash in the Land of Snow", type="movie", seasons=[])
SHIPPUDEN = series("23", "Naruto Shippuden", [(1, 500)])
THE_LAST = dict(id="24", name="The Last: Naruto the Movie", type="movie", seasons=[])


class FakeLookup:
    def __init__(self, answers):
        self.answers, self.asked, self.paged = answers, [], []
        self.pages_of = {c["id"]: c for c in (NARUTO_OVA, NARUTO_FILM, SHIPPUDEN, THE_LAST)}

    def pages(self, ids, wait=None):
        self.paged.append(list(ids))
        return [self.pages_of[i] for i in ids if i in self.pages_of], "client"

    def search(self, query, wait=0):
        self.asked.append(query)
        a = self.answers.get(query, [])
        if isinstance(a, Exception):
            raise a
        return a, "client"


class FakeSites:
    """The AnimeciX queue as the anime list uses it."""
    def __init__(self):
        self.added, self.jobs, self.actions = [], [], []
        self.store = SimpleNamespace(items=[])

    def enqueue(self, id_, title, picked, height, folder, site=None, names=None):
        self.added.append((id_, title, picked, site))
        self.names = getattr(self, "names", []) + [names]
        self.jobs += [dict(title=title, season=s, episode=e, state="waiting") for s, eps in picked for e in eps]
        return sum(len(eps) for _s, eps in picked)

    def snapshot(self):
        return [dict(j) for j in self.jobs]

    def season_action(self, title, season, action):
        self.actions.append((title, season, action))


class ParseTests(unittest.TestCase):
    def test_table_rows_and_queries(self):
        rows = al.parse_markdown(MD)
        self.assertEqual([r["name"] for r in rows], ["Noragami", "Enen no Shouboutai (Fire Force)", "Koe no Katachi"])
        self.assertEqual((rows[0]["tv"], rows[0]["ova"]), (25, 4))
        self.assertEqual(al.queries("Enen no Shouboutai (Fire Force)"), ["Enen no Shouboutai", "Fire Force"])
        self.assertEqual(al.queries("High School DxD (Eklenen)"), ["High School DxD"])
        self.assertEqual(al.queries("Naruto (Klasik + Shippuden)"), ["Naruto"])

    def test_match_and_plan(self):
        exact, others = al.match([FILM, ARAGOTO, NORAGAMI], ["Noragami"])
        self.assertEqual([c["id"] for c in exact], ["1"])
        self.assertEqual([c["id"] for c in others], ["2"])   # the film is not a series
        self.assertEqual(al.plan(NORAGAMI), [(1, list(range(1, 13)), 1080), (0, [1, 2], 1080)])
        self.assertEqual(al.plan(ARAGOTO)[0][2], 2160)


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.disk = patch("mcdm.seasons.shutil.disk_usage", return_value=SimpleNamespace(free=10 * SPACE_RESERVE))
        self.disk.start()
        self.seasons = SeasonQueue(FakeStore())
        self.lookup = FakeLookup({"Noragami": [ARAGOTO, NORAGAMI, ARISTOCRAT], "Enen no Shouboutai": [], "Fire Force": []})
        self.list = al.AnimeList(self.seasons, self.lookup, SimpleNamespace(downloadDirectory=str(self.root)),
                                 file=self.root / "animelist.json")
        self.list.timer.stop()
        self.list.cix = self.cix
        self.list.import_text(MD)
        self.list.set_folder(self.root)

    @staticmethod
    def cix(name):
        if name == "Enen no Shouboutai":
            return dict(name="Enen no Shouboutai", name_english="Fire Force", tmdb_id="88046")
        raise ValueError("yok")

    def test_english_name_and_tmdb_from_animecix(self):
        self.lookup.answers["Fire Force"] = [dict(series("9", "Fire Force Season 1", [(1, 24)]), tmdb_id="88046")]
        self.list.items[:] = self.list.items[1:2]
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.assertEqual(self.lookup.asked, ["Fire Force"])   # English first; TMDB id matched, so no more searching
        self.assertEqual(it["state"], "active")

    def test_films_come_after_every_series(self):
        self.lookup.answers.update({"Noragami": [CLASS_FILM, CLASS, OTHER_FILM], "Assassination Classroom": [CLASS_FILM, CLASS, OTHER_FILM]})
        self.list.items[0]["name"] = "Assassination Classroom"
        self.list.cix = lambda n: (dict(name="Koe no Katachi", name_english="A Silent Voice", tmdb_id="378064")
                                   if n == "Koe no Katachi" else self.cix(n))
        self.lookup.answers["A Silent Voice"] = [KOE]
        self.list.set_running(True)
        self.step()
        cls = self.list.items[0]
        self.assertEqual(cls["state"], "active")
        self.assertEqual([f["name"] for f in cls["films"]], ["Assassination Classroom: 365 Days' Time"])
        self.assertEqual(cls["others"], [])   # "Something Else": unrelated search noise is not offered
        self.assertEqual({j["title"] for j in self.seasons.jobs}, {"Assassination Classroom"})   # no film yet
        self.seasons.jobs.clear()
        self.step()   # series done -> Fire Force (not found)
        self.step()   # -> Koe no Katachi is a film: it waits; no series left, so the films start, one entry at a time
        koe = self.list.items[2]
        self.assertEqual(koe["state"], "films")
        films = list(self.seasons.jobs)
        self.assertEqual(len(films), 1)
        self.assertIn("365 Days", films[0]["title"])
        self.assertEqual((films[0]["season"], films[0]["height"]), (1, 1080))
        self.seasons.jobs.clear()
        self.step()
        self.assertEqual(cls["state"], "done")
        self.assertEqual(self.seasons.jobs[0]["title"], "A Silent Voice")
        self.assertEqual(self.seasons.jobs[0]["height"], 2160)

    def tearDown(self):
        self.seasons.shutdown()
        self.disk.stop()
        self.paths.stop()
        self.temp.cleanup()

    def step(self):
        """One tick with the search run in place of the thread."""
        with patch("mcdm.animelist.threading.Thread") as thread:
            self.list.tick()
            for call in thread.call_args_list:
                call.kwargs["target"](*call.kwargs["args"])
        self.list.tick()

    def test_series_after_series(self):
        self.list.set_running(True)
        self.step()
        noragami = self.list.items[0]
        self.assertEqual(noragami["state"], "active")
        self.assertEqual({(j["title"], j["season"]) for j in self.seasons.jobs}, {("Noragami", 1), ("Noragami", 0)})   # season 0: specials
        self.assertFalse(any(j["autoSoftsub"] for j in self.seasons.jobs))   # MP4 + SRT, like the user's own seasons
        self.assertEqual([o["name"] for o in noragami["others"]], ["Noragami Aragoto"])   # not the Aristocrat
        self.assertEqual(self.list.items[1]["state"], "waiting")   # one series at a time
        # the user adds the sequel that has its own Anizium page
        self.list.choose(noragami["id"], ["2"])
        self.assertEqual(len(noragami["jobs"]), 3)
        self.assertEqual(next(j for j in self.seasons.jobs if j["title"] == "Noragami Aragoto")["height"], 2160)
        for j in list(self.seasons.jobs):   # the seasons finish and leave the queue
            self.seasons.completed.emit(dict(id=j["id"], bytes=2 * 1024**3))
        self.seasons.jobs.clear()
        self.step()
        self.assertEqual(noragami["state"], "done")
        self.assertEqual(noragami["bytes"], 6 * 1024**3)
        self.assertEqual(self.list.items[1]["state"], "notfound")   # both names searched, nothing
        self.assertEqual(self.lookup.asked[1:3], ["Fire Force", "Enen no Shouboutai"])   # English (AnimeciX) first

    def test_sira_list_films_last_series_to_pick(self):
        self.lookup.answers["Naruto"] = [NARUTO, SHIPPUDEN]
        self.list.items[0]["name"] = "Naruto"
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.assertEqual(self.lookup.paged, [["21", "22", "24"]])   # only the Sıra pages the search did not return
        self.assertEqual(it["state"], "active")
        self.assertEqual({j["title"] for j in self.seasons.jobs}, {"Naruto"})
        self.assertEqual([f["id"] for f in it["films"]], ["21", "22", "24"])   # Sıra order, after every series
        self.assertEqual([o["id"] for o in it["others"]], ["23"])   # Shippuden: the user's pick (Seç…)

    def test_reread_adds_the_sira_entries_to_a_running_series(self):
        self.lookup.answers["Naruto"] = [dict(NARUTO, order=[]), SHIPPUDEN]   # searched before Sıra was read
        self.list.items[0]["name"] = "Naruto"
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.list.choose(it["id"], ["23"])
        jobs = len(self.seasons.jobs)
        self.lookup.answers["Naruto"] = [NARUTO, SHIPPUDEN]
        with patch("mcdm.animelist.threading.Thread") as thread:
            self.list.reread([it["id"]])
            for call in thread.call_args_list:
                call.kwargs["target"](*call.kwargs["args"])
        self.list.tick()
        self.assertEqual(it["state"], "active")   # nothing running is touched
        self.assertEqual(len(self.seasons.jobs), jobs)
        self.assertEqual([f["id"] for f in it["films"]], ["21", "22", "24"])
        self.assertEqual(it["others"], [])   # Shippuden is already picked
        self.assertNotIn("rereading", it)

    def test_unpick_a_mistaken_series(self):
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.list.choose(it["id"], ["2"])   # Aragoto picked by mistake
        self.list.unpick(it["id"], ["2"])
        self.assertEqual({j["title"] for j in self.seasons.jobs}, {"Noragami"})
        self.assertEqual(len(it["jobs"]), 2)
        self.assertEqual([o["id"] for o in it["others"]], ["2"])   # back in the Seç… list, can be picked again
        self.assertEqual(it["state"], "active")
        self.list.unpick(it["id"], ["1"])   # nothing left: waits for a pick, the list goes on
        self.assertFalse(self.seasons.jobs)
        self.assertEqual(it["state"], "choose")
        self.assertEqual({o["id"] for o in it["others"]}, {"1", "2"})

    def test_unpick_keeps_a_started_series(self):
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.seasons.jobs[0]["episodes"] = [dict(ids=dict(video="x"))]
        with self.assertRaises(ValueError):
            self.list.unpick(it["id"], ["1"])
        self.assertEqual(len(self.seasons.jobs), 2)

    def test_pause_stops_the_running_seasons(self):
        self.list.set_running(True)
        self.step()
        self.list.choose(self.list.items[0]["id"], ["2"])   # Noragami S1 + S0 + Aragoto: three seasons
        jobs = list(self.seasons.jobs)
        self.assertEqual(len(jobs), 3)
        self.seasons.action(jobs[0]["id"], "pause")   # paused by the user in the Sezonlar window: stays paused
        with patch.object(self.seasons, "action", wraps=self.seasons.action) as act:
            self.list.set_running(False)
            self.assertEqual([c.args for c in act.call_args_list], [(j["id"], "pause") for j in jobs[1:]])
            act.reset_mock()
            self.list.set_running(True)
            self.assertEqual([c.args for c in act.call_args_list], [(j["id"], "resume") for j in jobs[1:]])

    def test_sort_fewest_episodes_first(self):
        self.list.items[0]["state"] = "active"   # Noragami (29) stays where it is
        self.list.import_text("| 4 | **Short** | 12 | 1 | - | x |\n| 5 | **Shorter** | 3 | - | - | x |")
        self.list.sort_by_episodes()
        self.assertEqual([it["name"] for it in self.list.items],
                         ["Noragami", "Shorter", "Short", "Enen no Shouboutai (Fire Force)", "Koe no Katachi"])

    def test_no_exact_name_waits_for_the_pick(self):
        self.lookup.answers["Noragami"] = [ARAGOTO]
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.assertEqual(it["state"], "choose")
        self.assertFalse(self.seasons.jobs)
        self.list.choose(it["id"], ["2"])
        self.assertEqual(it["state"], "active")

    def test_unrelated_hits_of_a_short_search_name_are_not_offered(self):
        it = self.list.items[0]
        it["name"] = "Servant x Service"
        self.lookup.answers["Servant"] = [series("30", "You are Ms. Servant", [(1, 12)]),
                                          series("31", "Servant x Service Specials", [(1, 3)])]
        self.list.reset([it["id"]], "Servant")
        self.list.set_running(True)
        self.step()
        self.assertEqual(it["state"], "choose")
        self.assertEqual([c["id"] for c in it["candidates"]], ["31"])   # carries the anime's own name
        self.lookup.answers["Servant"] = self.lookup.answers["Servant"][:1]
        self.list.reset([it["id"]], "Servant")
        self.step()
        self.assertEqual((it["state"], it["error"]), ("notfound", "Anizium'da bulunamadı"))

    def test_site_search_goes_on_after_a_restart(self):
        it = self.list.items[0]
        it.update(state="searching", site="animecix")
        self.list.save()
        again = al.AnimeList(self.seasons, self.lookup, SimpleNamespace(downloadDirectory=""), file=self.root / "animelist.json")
        again.timer.stop()
        again.sites = FakeSites()
        again.cix = lambda n: dict(id=5, name="Noragami")
        with patch("mcdm.animelist.threading.Thread") as thread, patch("mcdm.animelist.animecix.seasons", return_value=[(1, [1])]):
            again.tick()
            for call in thread.call_args_list:
                call.kwargs["target"](*call.kwargs["args"])
            again.tick()
        self.assertEqual(again.items[0]["state"], "active")

    def test_closed_browser_is_tried_later(self):
        self.lookup.answers["Noragami"] = ValueError("tarayıcıdaki eklenti yanıt vermedi (tarayıcı kapalı olabilir)")
        self.list.set_running(True)
        self.step()
        it = self.list.items[0]
        self.assertEqual(it["state"], "waiting")
        self.assertGreater(it["retryAt"], 0)

    def test_saved_and_restored(self):
        self.list.set_running(True)
        self.step()
        again = al.AnimeList(self.seasons, self.lookup, SimpleNamespace(downloadDirectory=""), file=self.root / "animelist.json")
        again.timer.stop()
        self.assertEqual(again.items[0]["state"], "active")
        self.assertEqual(len(again.items), 3)
        self.assertEqual(again.import_text(MD), 0)   # nothing twice

    def test_search_name_keeps_the_list_name(self):
        it = self.list.items[1]
        self.list.reset([it["id"]], "Fire Force")
        self.assertEqual(al.search_names(it), ["Fire Force", "Enen no Shouboutai"])
        self.assertEqual(al.search_names(self.list.items[0]), ["Noragami"])

    def run_site(self, ids, site):
        with patch("mcdm.animelist.threading.Thread") as thread:
            self.list.search_site(ids, site)
            for call in thread.call_args_list:
                call.kwargs["target"](*call.kwargs["args"])
        self.list.tick()

    def test_animecix_search_queues_every_season_and_finishes(self):
        sites = FakeSites()
        self.list.sites = sites
        it = self.list.items[0]
        it["state"] = "notfound"
        self.list.cix = lambda n: dict(id=192, name="Noragami", name_english="Noragami", tmdb_id="1")
        with patch("mcdm.animelist.animecix.seasons", return_value=[(1, [1, 2, 3]), (2, [1, 2])]):
            self.run_site([it["id"]], "animecix")
        self.assertEqual(it["state"], "active")
        self.assertEqual(sites.added, [(192, "Noragami", [(1, [1, 2, 3]), (2, [1, 2])], None)])
        self.assertEqual(it["siteJobs"], [["Noragami", 1], ["Noragami", 2]])
        self.assertEqual(al.site_status(it), "İniyor")
        self.list.tick()
        self.assertEqual(it["state"], "active")   # its episodes still wait in the AnimeciX queue
        sites.jobs = [dict(title="Noragami", season=2, episode=2, state="skipped")]
        sites.store.items = [SimpleNamespace(fileName="Noragami - S01E01.mp4", headers={"Referer": al.animecix.TAU_REFERER},
                                             state="completed", totalBytes=3 * 1024**3, receivedBytes=3 * 1024**3, finalPath="")]
        with patch("mcdm.animelist.item_bytes", return_value=3 * 1024**3):
            self.list.tick()
        self.assertEqual(it["state"], "done")
        self.assertEqual(it["bytes"], 3 * 1024**3)
        self.assertIn("1 bölüm atlandı", it["error"])

    def test_turkanime_search_takes_the_series_its_seasons_and_ova(self):
        sites = FakeSites()
        self.list.sites = sites
        it = self.list.items[0]
        it.update(state="notfound", name="Hataraku Maou-sama!")
        index = [["hataraku-maou-sama", "Hataraku Maou-sama!", 13], ["hataraku-maou-sama-r", "Hataraku Maou-sama!! 2nd Season", 12],
                 ["hataraku-maou-sama-ova", "Hataraku Maou-sama! OVA", 1], ["hataraku-maou-sama-movie", "Hataraku Maou-sama! Movie", 1],
                 ["hataraku-saibou", "Hataraku Saibou", 13]]
        page = 'x/*INDEX_START*/' + al.json.dumps(index) + '/*INDEX_END*/'
        def fetch(url):
            if url.endswith("search.html"):
                return url, page.encode()
            slug = url.rsplit("/", 1)[1][:-3]
            n = next(r[2] for r in index if r[0] == slug)
            return url, ('window.__TKA__["%s"]=' % slug + al.json.dumps([dict(no=e, ad=f"x {e}. Bölüm") for e in range(1, n + 1)])).encode()
        self.list.fetch, self.list.tka_bases = fetch, ("http://arsiv/",)
        al._INDEX.clear()
        self.run_site([it["id"]], "turkanime")
        self.assertEqual(it["state"], "active")
        self.assertEqual([(a[0], a[1], a[2][0][0], len(a[2][0][1]), a[3]["slug"]) for a in sites.added],
                         [("hataraku-maou-sama", "Hataraku Maou-sama!", 1, 13, "hataraku-maou-sama"),
                          ("hataraku-maou-sama-r", "Hataraku Maou-sama!", 2, 12, "hataraku-maou-sama-r"),
                          ("hataraku-maou-sama-ova", "Hataraku Maou-sama! OVA", 1, 1, "hataraku-maou-sama-ova")])
        self.assertEqual([o["id"] for o in it["others"]], ["tka:hataraku-maou-sama-movie"])   # not Hataraku Saibou
        self.assertEqual([bool(n) for n in sites.names], [True, True, False])   # the series' seasons carry its names
        index.append(["hataraku-maou-sama-2nd-season", "x", 1])
        self.assertEqual([p[2] for p in al.tka_pages(index, ["Hataraku Maou-sama!"])[0]], [1, 2, 1, 2])
        with self.assertRaises(ValueError):
            self.list.unpick(it["id"], ["tka:hataraku-maou-sama"])

    def test_site_search_not_found(self):
        self.list.sites = FakeSites()
        it = self.list.items[0]
        it["state"] = "notfound"
        self.list.fetch = lambda url: (url, b'{"results": []}')
        self.run_site([it["id"]], "animecix")
        self.assertEqual((it["state"], it["error"]), ("notfound", "AnimeciX'te bulunamadı"))
        with self.assertRaises(ValueError):   # an active one is not searched again
            it["state"] = "active"
            self.list.search_site([it["id"]], "turkanime")


if __name__ == "__main__":
    unittest.main()
