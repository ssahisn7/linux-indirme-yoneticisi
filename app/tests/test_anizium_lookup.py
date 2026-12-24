import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest import mock

from mcdm import anizium_lookup as az, animecix, turkanime as t

FRIEREN = {"id": "826513953", "name": "Frieren: Beyond Journey's End", "sef": "frieren-beyond-journeys-end",
           "type": "series", "quality": "4k", "tmdb_id": "209867",
           "seasons": [{"number": 1, "episodes": [{"number": 1, "quality": "4k"}, {"number": 2, "quality": "hd"}]}]}
FILM = {"id": "1127047068674740", "name": "The Anthem of the Heart", "type": "movie", "tmdb_id": "1", "seasons": []}


class PickTests(unittest.TestCase):
    def test_tmdb_first_then_name(self):
        self.assertEqual(az.pick([FILM, FRIEREN], 1, 1, tmdb="209867"), ("826513953", 2160, [1, 2]))
        self.assertEqual(az.pick([FRIEREN], 1, 2, names=["frieren beyond journeys end"])[1], 1080)   # hd -> 1080p
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            az.pick([FRIEREN], 1, 1, tmdb="999", names=["Frieren: Beyond Journey's End"])   # TMDB says another series
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            az.pick([FILM], 1, 1, names=["The Anthem of the Heart"])   # a film is not a season
        with self.assertRaisesRegex(ValueError, "5. bölüm yok"):
            az.pick([FRIEREN], 1, 5, tmdb="209867")


class LookupTests(unittest.TestCase):
    def test_the_extension_takes_the_task_and_answers(self):
        lk = az.AniziumLookup(seasons=None)
        out = {}
        worker = threading.Thread(target=lambda: out.update(r=lk.search("Frieren", wait=5)))
        worker.start()
        task = None
        for _ in range(100):
            task = lk.next("client-1")
            if task:
                break
            time.sleep(0.01)
        self.assertEqual(task["query"], "Frieren")
        self.assertIsNone(lk.next("client-2"))   # handed out once
        with self.assertRaises(ValueError):
            lk.finish({"id": task["id"], "client": "client-2", "candidates": []})   # not the browser that took it
        lk.finish({"id": task["id"], "client": "client-1", "candidates": [FRIEREN]})
        worker.join(5)
        self.assertEqual(out["r"], ([FRIEREN], "client-1"))

    def test_pages_by_id_skip_the_search(self):
        lk = az.AniziumLookup(seasons=None)
        out = {}
        worker = threading.Thread(target=lambda: out.update(r=lk.pages(["21", "bad/id", "22"], wait=5)))
        worker.start()
        task = None
        for _ in range(100):
            task = lk.next("client-1")
            if task:
                break
            time.sleep(0.01)
        self.assertEqual((task["query"], task["ids"]), ("", ["21", "22"]))
        lk.finish({"id": task["id"], "client": "client-1", "candidates": [FRIEREN]})
        worker.join(5)
        self.assertEqual(out["r"], ([FRIEREN], "client-1"))
        self.assertEqual(lk.pages([]), ([], ""))

    def test_no_answer_skips_anizium_for_a_while(self):
        lk = az.AniziumLookup(seasons=None)
        with self.assertRaisesRegex(ValueError, "yanıt vermedi"):
            lk.search("Frieren", wait=0.05)
        with self.assertRaisesRegex(ValueError, "az önce"):
            lk.search("Frieren", wait=5)   # returns at once, no second wait

    def test_enqueue_is_a_one_episode_season_in_the_same_folder(self):
        made = []
        lk = az.AniziumLookup(seasons=N(create=lambda *a, **k: made.append((a, k))))
        with mock.patch.object(az.video, "locate_ffmpeg", return_value="ffmpeg"), \
                mock.patch.object(az.video, "locate_ffprobe", return_value="ffprobe"):
            lk.enqueue("826513953", "Sousou no Frieren", 1, 2, [1, 2], 1080, "D:\\", "client-1")
        (descriptor, seasons, folder, height, language), kw = made[0]
        self.assertEqual(descriptor["url"], "https://anizium.co/watch/826513953?season=1&episode=2")
        self.assertEqual((descriptor["title"], descriptor["client"], seasons, folder, height), ("Sousou no Frieren", "client-1", [1], "D:\\", 1080))
        self.assertEqual((kw["episode_limit"], kw["start_episode"], kw["auto_softsub"]), (1, 2, True))


class SeasonQueueTests(unittest.TestCase):
    def test_one_episode_jobs_of_one_season_may_coexist(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from tests.test_seasons import Store
        from mcdm.seasons import SeasonQueue
        with tempfile.TemporaryDirectory() as tmp, mock.patch("mcdm.seasons.paths.data_dir", return_value=Path(tmp)):
            q = SeasonQueue(Store())
            d = dict(url="https://anizium.co/watch/123?season=1&episode=2", title="T", seasons=[1], client="c",
                     episodes=[f"https://anizium.co/watch/123?season=1&episode={n}" for n in (1, 2, 3)])
            q.create(d, [1], tmp, 1080, "tur", episode_limit=1, start_episode=2)
            q.create(dict(d, url=d["url"].replace("episode=2", "episode=3")), [1], tmp, 1080, "tur", episode_limit=1, start_episode=3)
            with self.assertRaisesRegex(ValueError, "zaten listede"):
                q.create(d, [1], tmp, 1080, "tur", episode_limit=1, start_episode=2)   # the same episode twice
            with self.assertRaisesRegex(ValueError, "zaten listede"):
                q.create(d, [1], tmp, 1080, "tur")   # a whole season next to them still is a duplicate
            self.assertEqual([(j["startEpisode"], j["episodeLimit"]) for j in q.jobs], [(2, 1), (3, 1)])
            q.shutdown()   # before the folder goes: it saves on the way out


class ChainTests(unittest.TestCase):
    """TürkAnime under the floor: Anizium first, then AnimeciX, then the archive's own video."""

    def _run(self, anizium_candidates, animecix_answer=None, picked=((1, [1]),), **settings):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        added, items, made, notes, archive = [], [], [], [], []
        self.archive = archive
        store = N(items=items, settings=N(**dict(dict(ytdlpPath="", turkanimeMinHeight=1080, turkanimeAlternatives="both",
                                             turkanimePreferAnizium=False), **settings)),
                  add=lambda req, start=None, announce=True: added.append(req) or items.append(
                      N(id=f"d{len(added)}", fileName=req.fileName, headers={"Referer": req.referer}, state="queued")) or items[-1])
        low = ("https://arsiv/720.mp4", 0, "720p", t.TKA_REFERER, {}, "House")

        def fake_tka(job, _y, _f, min_height=0):
            archive.append(job["episode"])
            if job.get("allow_low"):
                return low
            raise t.LowQuality(low)

        def fake_cix(*_a):
            if isinstance(animecix_answer, Exception) or animecix_answer is None:
                raise animecix_answer or ValueError("Çalışan kaynak yok")
            return animecix_answer
        record = {"id": 11130, "name": "Sousou no Frieren", "name_english": "Frieren: Beyond Journey's End", "tmdb_id": "209867"}
        for p in (mock.patch.object(t, "resolve", fake_tka), mock.patch.object(animecix, "resolve", fake_cix),
                  mock.patch.object(animecix, "lookup", lambda name, fetch: record)):
            p.start()
            self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        q = animecix.AnimecixQueue(store, Path(tmp.name, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
        self.addCleanup(q.close)
        queries = []

        def search(query, wait=0):
            queries.append(query)
            return anizium_candidates, "client-1"
        q.anizium = N(search=search, enqueue=lambda *a: made.append(a))
        q.notice.connect(notes.append)
        q.enqueue("sousou-no-frieren", "Sousou no Frieren", list(picked), animecix.BEST, tmp.name,
                  site={"site": "turkanime", "base": "http://127.0.0.1:8140/", "slug": "sousou-no-frieren"})
        end = time.time() + 5
        while not (added or made) and time.time() < end:
            app.processEvents(); time.sleep(0.01)
        app.processEvents()
        return added, made, q, queries, notes

    def test_found_on_anizium_it_leaves_this_queue(self):
        added, made, q, queries, notes = self._run([FRIEREN])
        self.assertEqual(added, [])
        self.assertEqual(made[0][:6], ("826513953", "Sousou no Frieren", 1, 1, [1, 2], 2160))   # 4K episode
        self.assertEqual(queries, ["Frieren: Beyond Journey's End"])   # searched under its English name
        self.assertEqual(q.snapshot(), [])
        self.assertTrue(any("Anizium'da 4K bulundu" in n for n in notes))

    def test_not_on_anizium_then_animecix_then_the_archive(self):
        added, made, _q, queries, _n = self._run([FILM], ("https://cix/1080.mp4", 0, "1080p", animecix.TAU_REFERER))
        self.assertEqual((made, added[0].url), ([], "https://cix/1080.mp4"))
        self.assertEqual(queries, ["Frieren: Beyond Journey's End", "Sousou no Frieren"])   # English name, then its own
        added, made, _q, _qs, _n = self._run([], ValueError("Çalışan kaynak yok"))
        self.assertEqual((made, added[0].url), ([], "https://arsiv/720.mp4"))

    def test_prefer_anizium_moves_the_whole_season_before_the_archive(self):
        added, made, q, queries, notes = self._run([FRIEREN], picked=((1, [1, 2]),), turkanimePreferAnizium=True)
        self.assertEqual((added, self.archive), ([], []))   # the archive was never asked
        self.assertEqual(made[0][2:4] + made[0][8:], (1, 1, 2))   # season 1 from episode 1, two episodes, one job
        self.assertEqual((len(made), q.snapshot()), (1, []))
        self.assertTrue(any("Sezon 1: Anizium'da 4K bulundu" in n for n in notes))

    def test_animecix_only_never_asks_anizium(self):
        added, made, _q, queries, _n = self._run([FRIEREN], ("https://cix/1080.mp4", 0, "1080p", animecix.TAU_REFERER),
                                                 turkanimeAlternatives="animecix", turkanimePreferAnizium=True)
        self.assertEqual((queries, made, added[0].url), ([], [], "https://cix/1080.mp4"))

    def test_anizium_only_falls_back_to_the_archive(self):
        added, made, _q, queries, _n = self._run([FILM], ("https://cix/1080.mp4", 0, "1080p", animecix.TAU_REFERER),
                                                 turkanimeAlternatives="anizium")
        self.assertEqual((made, added[0].url), ([], "https://arsiv/720.mp4"))   # AnimeciX not tried
        self.assertTrue(queries)


if __name__ == "__main__":
    unittest.main()
