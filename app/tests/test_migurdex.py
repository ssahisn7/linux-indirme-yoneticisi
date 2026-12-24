"""Migurdex client, the AnimeciX queue's source chain and the anime list's site chain. No network, no API."""
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from mcdm import animecix, animelist as al, migurdex as mg
from mcdm.seasons import SPACE_RESERVE, SeasonQueue
from tests.test_animelist import FakeLookup, FakeSites, MD
from tests.test_season_limits import FakeStore

MP4_HEAD = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class Resp:
    """What the opener returns: a context manager with status, headers, read(n), geturl()."""

    def __init__(self, url, status=200, headers=None, body=b""):
        self.url, self.status, self.headers, self.body = url, status, headers or {}, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body[:n]

    def geturl(self):
        return self.url


def make_opener(table):
    """url -> Resp | Exception | (status, headers, body); records every requested url in .calls."""
    calls = []

    def opener(req, timeout=None):
        url = req.full_url
        calls.append(url)
        ans = table[url]
        if isinstance(ans, Exception):
            raise ans
        if isinstance(ans, tuple):
            ans = Resp(url, *ans)
        return ans
    opener.calls = calls
    return opener


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "x", {}, None)


class TitleRules(unittest.TestCase):
    def test_sequel(self):
        for t in ("X 2. Sezon", "X 2.Sezon", "X Season 2", "X 2nd Season"):
            self.assertEqual(mg.sequel(t), ("X", 2), t)
        self.assertEqual(mg.sequel("Mob Psycho 100"), ("Mob Psycho 100", 0))
        self.assertEqual(mg.sequel("X"), ("X", 0))

    def test_matches(self):
        self.assertEqual(mg.matches({"title": "X"}, ["X"], 1), "series")
        self.assertEqual(mg.matches({"title": "x!"}, ["X"], 1), "series")   # punctuation / case do not count
        self.assertEqual(mg.matches({"title": "Y", "englishTitle": "X"}, ["X"], 1), "series")
        self.assertEqual(mg.matches({"title": "X 2. Sezon"}, ["X"], 2), "sequel")
        self.assertEqual(mg.matches({"title": "X 2. Sezon"}, ["X"], 1), "")
        self.assertEqual(mg.matches({"title": "X 2. Sezon"}, ["X 2. Sezon"], 2), "sequel")   # the name carries it
        self.assertEqual(mg.matches({"title": "X Gaiden"}, ["X"], 1), "")   # near miss = another series
        self.assertEqual(mg.matches({"title": "Mob Psycho 100"}, ["Mob Psycho"], 1), "")

    def test_episode_map_season_filter(self):
        two = {"episodes": [dict(id="a", number=1, season=1), dict(id="b", number=2, season=1),
                            dict(id="c", number=1, season=2), dict(id="n", number=None, season=2)]}
        self.assertEqual(mg.episode_map(two, "series", 2), {1: "c"})
        self.assertEqual(mg.episode_map(two, "series", 1), {1: "a", 2: "b"})
        one = {"episodes": [dict(id="a", number=1, season=1), dict(id="b", number="2.0", season=1)]}
        self.assertEqual(mg.episode_map(one, "series", 1), {1: "a", 2: "b"})
        self.assertEqual(mg.episode_map(one, "series", 2), {})   # a one-season list has no season 2
        bare = {"episodes": [dict(id="a", number=1), dict(id="b", number=2)]}
        self.assertEqual(mg.episode_map(bare, "series", 1), {1: "a", 2: "b"})
        self.assertEqual(mg.episode_map(two, "sequel", 2), {1: "a", 2: "b"})   # its own series: every episode counts
        self.assertEqual(mg.episode_map({"episodes": [dict(id="", number=1)]}, "series", 1), {})


class RankTests(unittest.TestCase):
    def test_rank(self):
        src = [dict(url="https://e", type="Embed", height=2160),
               dict(url="https://sub", type="mp4", height=1080, subtitles=[{"u": 1}]),
               dict(url="https://m3u8-1080", type="m3u8", height=1080),
               dict(url="https://mp4-1080-other", type="mp4", height=1080, group="Other"),
               dict(url="https://mp4-1080-fav", type="mp4", height=1080, group="Fav"),
               dict(url="https://mp4-1080-fav", type="mp4", height=1080, group="Fav"),   # duplicate url
               dict(url="https://mp4-720", type="mp4", quality="720p"),
               dict(url="ftp://nope", type="mp4", height=1080)]
        got = [s["url"] for _h, s in mg.rank(src, "Fav")]
        self.assertEqual(got, ["https://mp4-1080-fav", "https://mp4-1080-other", "https://m3u8-1080", "https://mp4-720"])
        self.assertEqual(mg.rank(None), [])


class VerifyTests(unittest.TestCase):
    def test_mp4_ok_and_size_from_content_range(self):
        url = "https://h/v.mp4"
        op = make_opener({url: (206, {"Content-Type": "video/mp4", "Content-Range": "bytes 0-2047/12345"}, MP4_HEAD)})
        self.assertEqual(mg.verify(dict(url=url, type="mp4"), op), 12345)

    def test_mp4_size_from_content_length_and_unknown(self):
        url = "https://h/v.mp4"
        op = make_opener({url: (200, {"Content-Length": "999"}, MP4_HEAD)})
        self.assertEqual(mg.verify(dict(url=url, type="mp4"), op), 999)
        op = make_opener({url: (206, {}, MP4_HEAD)})
        self.assertEqual(mg.verify(dict(url=url, type="mp4"), op), 0)

    def test_mp4_that_is_a_page(self):
        url = "https://h/v.mp4"
        op = make_opener({url: (200, {"Content-Type": "text/html"}, b"<html>")})
        with self.assertRaises(ValueError):
            mg.verify(dict(url=url, type="mp4"), op)

    def test_http_error(self):
        url = "https://h/v.mp4"
        op = make_opener({url: http_error(url, 403)})
        with self.assertRaises(ValueError) as cm:
            mg.verify(dict(url=url, type="mp4"), op)
        self.assertEqual(str(cm.exception), "HTTP 403")

    def test_network_error(self):
        url = "https://h/v.mp4"
        op = make_opener({url: urllib.error.URLError("dns")})
        with self.assertRaisesRegex(ValueError, "bağlanılamadı"):
            mg.verify(dict(url=url, type="mp4"), op)

    def test_m3u8_master_media_segment(self):
        op = make_opener({
            "https://h/p/master.m3u8": (200, {}, b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nmedia.m3u8\n"),
            "https://h/p/media.m3u8": (200, {}, b"#EXTM3U\n#EXTINF:4,\nseg0.ts\n"),
            "https://h/p/seg0.ts": (200, {"Content-Type": "video/mp2t"}, b"\x47" * 100)})
        self.assertEqual(mg.verify(dict(url="https://h/p/master.m3u8", type="m3u8"), op), 0)
        self.assertEqual(op.calls[-1], "https://h/p/seg0.ts")

    def test_m3u8_answering_html(self):
        url = "https://h/p.m3u8"
        op = make_opener({url: (200, {"Content-Type": "text/html"}, b"<!doctype html><html>")})
        with self.assertRaisesRegex(ValueError, "sayfa"):
            mg.verify(dict(url=url, type="m3u8"), op)

    def test_m3u8_segment_is_a_page(self):
        op = make_opener({"https://h/m.m3u8": (200, {}, b"#EXTM3U\nseg.ts\n"),
                          "https://h/seg.ts": (200, {"Content-Type": "text/html"}, b"<html>")})
        with self.assertRaises(ValueError):
            mg.verify(dict(url="https://h/m.m3u8", type="m3u8"), op)


# ---------- the client ----------
def src(url, height, type_="mp4", **kw):
    return dict(url=url, type=type_, height=height, hoster="h", **kw)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = []          # every API path asked
        self.sources = {}        # provider -> sources answer (list | Exception)
        self.videos = {}         # url -> opener answer
        self.providers = ["OpenAnime"]

    def get(self, path):
        self.paths.append(path)
        if path.startswith("/anime/search"):
            return [dict(provider=p, data=[dict(id="id-" + p, title="X")]) for p in self.providers]
        if "/sources?" in path:
            prov = path.split("/")[2]
            ans = self.sources[prov]
            if isinstance(ans, Exception):
                raise ans
            return dict(sources=ans)
        prov = path.split("/")[2]
        return dict(episodes=[dict(id=f"{prov}-e1", number=1, season=1), dict(id=f"{prov}-e2", number=2, season=1)])

    def client(self, **kw):
        return mg.Migurdex(None, Path(self.tmp.name, "cache.json"), get=self.get, opener=make_opener(self.videos),
                           start=False, **kw)

    def asked(self, prov):
        return [p for p in self.paths if p.startswith(f"/anime/{prov}/sources")]

    def test_search_skips_anizium_and_animecix_and_caches(self):
        self.providers = ["Anizium", "AnimeCiX", "OpenAnime"]
        c = self.client()
        self.assertEqual([p for p, _r in c.search("X")], ["OpenAnime"])
        c.search("x")
        self.assertEqual(len([p for p in self.paths if p.startswith("/anime/search")]), 1)
        self.assertTrue(Path(self.tmp.name, "cache.json").exists())
        again = self.client()   # the cache file is read back
        self.assertEqual([p for p, _r in again.search("X")], ["OpenAnime"])
        self.assertEqual(len([p for p in self.paths if p.startswith("/anime/search")]), 1)

    def test_listed_but_dead_1080_is_skipped(self):
        self.sources["OpenAnime"] = [src("https://v/dead", 1080), src("https://v/good", 1080), src("https://v/720", 720)]
        self.videos.update({"https://v/dead": http_error("https://v/dead", 400),
                            "https://v/good": (206, {"Content-Range": "bytes 0-1/500"}, MP4_HEAD)})
        got = self.client().best("X", 1, 1, goal=1080)
        self.assertEqual((got[0], got[1], got.height, got.provider, got.hls), ("https://v/good", 500, 1080, "OpenAnime", False))
        self.assertEqual(got[2], "1080p")

    def test_only_720_works(self):
        self.sources["OpenAnime"] = [src("https://v/dead", 1080), src("https://v/720", 720)]
        self.videos.update({"https://v/dead": http_error("https://v/dead", 400),
                            "https://v/720": (200, {"Content-Length": "7"}, MP4_HEAD)})
        got = self.client().best("X", 1, 1)
        self.assertEqual((got.height, got[0]), (720, "https://v/720"))

    def test_above_with_nothing_better(self):
        self.sources["OpenAnime"] = [src("https://v/1080", 1080)]
        c = self.client()
        with self.assertRaisesRegex(ValueError, "daha iyisi yok"):
            c.best("X", 1, 1, above=1080)
        self.assertEqual(c.opener.calls, [])   # nothing was even downloaded for it

    def test_hls_flag_and_headers(self):
        self.sources["OpenAnime"] = [src("https://v/m.m3u8", 1080, "m3u8", headers={"Referer": "https://r/", "Cookie": "a=b", "X": "1"})]
        self.videos.update({"https://v/m.m3u8": (200, {}, b"#EXTM3U\nseg.ts\n"),
                            "https://v/seg.ts": (200, {"Content-Type": "video/mp2t"}, b"\x47")})
        got = self.client().best("X", 1, 1)
        self.assertTrue(got.hls)
        self.assertEqual((got[3], got[4]), ("https://r/", {"Cookie": "a=b"}))

    def test_no_series_and_no_episode(self):
        self.providers = []
        with self.assertRaisesRegex(ValueError, "dizi yok"):
            self.client().best("X", 1, 1)
        self.providers = ["OpenAnime"]
        self.sources["OpenAnime"] = []
        Path(self.tmp.name, "cache.json").unlink()   # the empty search result was cached
        with self.assertRaisesRegex(ValueError, "bölüm yok"):
            self.client().best("X", 1, 9)

    def test_working_provider_is_remembered_and_tried_first(self):
        self.providers = ["OpenAnime", "Anizm"]   # OpenAnime is the preferred one: first on the first try
        self.sources["OpenAnime"] = [src("https://v/o720", 720)]
        self.sources["Anizm"] = [src("https://v/a1080", 1080)]
        self.videos.update({"https://v/o720": (200, {"Content-Length": "1"}, MP4_HEAD),
                            "https://v/a1080": (200, {"Content-Length": "2"}, MP4_HEAD)})
        c = self.client()
        self.assertEqual(c.best("X", 1, 1).provider, "Anizm")
        self.assertEqual(c.picked[("X", 1)][0], "Anizm")
        self.assertEqual(len(self.asked("OpenAnime")), 1)
        self.assertEqual(c.best("X", 1, 2).provider, "Anizm")
        self.assertEqual(len(self.asked("OpenAnime")), 1)   # Anizm came first, reached 1080p: the other was not asked

    def test_provider_failing_three_times_is_skipped(self):
        self.providers = ["OpenAnime", "Anizm"]
        self.sources["OpenAnime"] = ValueError("boom")
        self.sources["Anizm"] = [src("https://v/a720", 720)]
        self.videos["https://v/a720"] = (200, {"Content-Length": "1"}, MP4_HEAD)
        c = self.client()
        for _ in range(4):
            self.assertEqual(c.best("X", 1, 1).provider, "Anizm")
        self.assertEqual(len(self.asked("OpenAnime")), mg.SICK_AFTER)   # the 4th time it was left out
        self.assertFalse(c._healthy("OpenAnime"))
        c.sick["OpenAnime"][1] = 0   # the pause is over
        self.assertTrue(c._healthy("OpenAnime"))

    def test_series_prefers_sequel_record(self):
        c = self.client()
        c.get = lambda path: (
            [dict(provider="OpenAnime", data=[dict(id="s1", title="X"), dict(id="s2", title="X 2. Sezon")])]
            if path.startswith("/anime/search") else dict(episodes=[dict(id=path[-2:], number=1)]))
        got = c.series(["X"], 2)
        self.assertEqual([(p, list(m.values())) for p, m in got], [("OpenAnime", ["s2"])])   # "X" has no season 2 here

    def test_disabled(self):
        c = mg.Migurdex(SimpleNamespace(migurdexEnabled=False), None, get=self.get)
        with self.assertRaisesRegex(ValueError, "kapalı"):
            c.best("X", 1, 1)


# ---------- AnimecixQueue._chain ----------
def found(label, url="https://cix/v.mp4"):
    return (url, 100, label, "https://cix/", {}, "")


class FakeMigurdex:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def best(self, *a, **kw):
        self.calls.append((a, kw))
        if self.error:
            raise self.error
        return self.result


class ChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = SimpleNamespace(items=[], settings=SimpleNamespace(ytdlpPath=""))
        self.q = animecix.AnimecixQueue(store, Path(tmp.name, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
        self.addCleanup(self.q.close)
        self.q.wake.clear()
        self.notes = []
        self.q.notice.connect(self.notes.append)
        self.cix = found("720p")
        self.archive = ValueError("arşivde yok")
        self.q._animecix = lambda job: self.take(self.cix)
        self.q._turkanime = lambda job: self.take(self.cix)
        self.q._archive_for = lambda job, have: self.take(self.archive)
        self.job = dict(title="T", season=1, episode=2, height=animecix.BEST, state="resolving", names=["Alt"])

    @staticmethod
    def take(x):
        if isinstance(x, Exception):
            raise x
        return x

    def hit(self, label="1080p", provider="X", hls=False):
        return mg.Found("https://mg/v", 5, label, "https://r/", {}, "", provider, hls)

    def test_migurdex_beats_a_720p_when_archive_has_nothing(self):
        self.q.migurdex = FakeMigurdex(self.hit(hls=True))
        out = self.q._chain(self.job)
        self.assertEqual(out[0], "https://mg/v")
        self.assertEqual(out[-1], dict(via="Migurdex (X)", hls=True))
        self.assertEqual(self.job["via"], "Migurdex (X)")
        args, kw = self.q.migurdex.calls[0]
        self.assertEqual((args, kw["above"], kw["goal"], list(kw["names"])), (("T", 1, 2), 720, 1080, ["Alt"]))
        self.assertTrue(any("Migurdex (X)" in n for n in self.notes))

    def test_1080_from_animecix_never_asks_migurdex(self):
        self.cix = found("1080p")
        self.q.migurdex = FakeMigurdex(error=AssertionError("must not be called"))
        out = self.q._chain(self.job)
        self.assertEqual((out[2], out[-1]), ("1080p", {}))
        self.assertEqual(self.q.migurdex.calls, [])

    def test_archive_better_than_animecix_but_under_goal_still_asks_migurdex(self):
        self.archive = found("900p", "https://tka/v.mp4")
        self.q.migurdex = FakeMigurdex(self.hit("1080p", "Anizm"))
        out = self.q._chain(self.job)
        self.assertEqual(out[-1]["via"], "Migurdex (Anizm)")
        self.assertEqual(self.q.migurdex.calls[0][1]["above"], 900)

    def test_nothing_anywhere_carries_every_reason(self):
        self.cix = ValueError("cix yok")
        self.q.migurdex = FakeMigurdex(error=ValueError("mg yok"))
        with self.assertRaises(ValueError) as cm:
            self.q._chain(self.job)
        self.assertEqual(str(cm.exception), "cix yok; TürkAnime: arşivde yok; mg yok")

    def test_migurdex_error_keeps_the_720p(self):
        self.q.migurdex = FakeMigurdex(error=ValueError("daha iyisi yok"))
        out = self.q._chain(self.job)
        self.assertEqual((out[0], out[2], out[-1]), ("https://cix/v.mp4", "720p", {}))

    def test_migurdex_off(self):
        self.q.migurdex = None
        self.assertEqual(self.q._chain(self.job)[2], "720p")
        self.cix = ValueError("cix yok")
        with self.assertRaisesRegex(ValueError, "Migurdex: kapalı"):
            self.q._chain(self.job)

    def test_job_height_lowers_the_goal(self):
        self.job["height"] = 720
        self.q.migurdex = FakeMigurdex(error=AssertionError("must not be called"))
        self.assertEqual(self.q._chain(self.job)[2], "720p")


class OwnEpisodeTests(unittest.TestCase):
    def tearDown(self):
        animecix._OWN.discard("own-1")

    @staticmethod
    def item(**kw):
        base = dict(id="own-1", headers={}, fileName="T - S01E02.mp4", kind="file", videoOutputName="")
        return SimpleNamespace(**{**base, **kw})

    def test_known_by_id_without_referer(self):
        it = self.item()
        self.assertFalse(animecix.is_episode(it))
        animecix._OWN.add("own-1")
        self.assertTrue(animecix.is_episode(it))
        self.assertEqual(animecix.episodes([it]), [("T", 1, 2, it)])

    def test_video_item_by_output_name(self):
        animecix._OWN.add("own-1")
        it = self.item(kind="video", fileName="", videoOutputName="T - S01E03")
        self.assertTrue(animecix.is_episode(it))
        self.assertEqual(animecix.episodes([it])[0][:3], ("T", 1, 3))

    def test_referer_still_works(self):
        it = self.item(id="other", headers={"Referer": animecix.TAU_REFERER})
        self.assertTrue(animecix.is_episode(it))


# ---------- anime list: Anizium -> AnimeciX -> TürkAnime -> Migurdex ----------
class ListChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for p in (patch("mcdm.seasons.paths.data_dir", return_value=root),
                  patch("mcdm.seasons.shutil.disk_usage", return_value=SimpleNamespace(free=10 * SPACE_RESERVE))):
            p.start()
            self.addCleanup(p.stop)
        self.seasons = SeasonQueue(FakeStore())
        self.list = al.AnimeList(self.seasons, FakeLookup({}), SimpleNamespace(downloadDirectory=str(root)),
                                 file=root / "animelist.json")
        self.list.timer.stop()
        self.list.cix = lambda n: (_ for _ in ()).throw(ValueError("yok"))
        self.list.import_text(MD)
        self.list.set_folder(root)
        self.list.items[:] = self.list.items[:1]   # Noragami only
        self.list.sites = FakeSites()
        self.list.migurdex = SimpleNamespace(enabled=True)
        self.script, self.searched = {}, []

    def stub_search(self, id_, site, names):
        self.searched.append(site)
        exact, others, error = self.script.get(site, ([], [], f"{site} yok"))
        self.list.site_results.append((id_, site, exact, others, error))

    def run_list(self):
        """Ticks with every search thread run in place and the site search scripted."""
        def thread(target=None, args=(), **kw):
            target(*args)
            return MagicMock()
        with patch("mcdm.animelist.threading.Thread", side_effect=thread), \
                patch.object(self.list, "_search_site", side_effect=self.stub_search):
            self.list.set_running(True)
            for _ in range(6):
                self.list.tick()

    @staticmethod
    def cand(site, name="Noragami"):
        return dict(id=f"{site}:1", name=name, label=name, seasons=[[1, [1, 2]]], names=[name],
                    site=dict(site=site, slug="noragami", base="http://a/", id=5))

    def test_miss_moves_on_and_hit_on_the_last_site_starts_it(self):
        self.script["migurdex"] = ([self.cand("migurdex")], [], "")
        self.run_list()
        it = self.list.items[0]
        self.assertEqual(self.searched, ["animecix", "turkanime", "migurdex"])
        self.assertEqual(it["state"], "active")
        self.assertEqual(self.list.sites.added[0][3], dict(site="migurdex"))
        self.assertNotIn("chain", it)

    def test_hit_on_the_first_site_stops_the_chain(self):
        self.script["animecix"] = ([self.cand("animecix")], [], "")
        self.run_list()
        self.assertEqual(self.searched, ["animecix"])
        self.assertEqual(self.list.items[0]["state"], "active")

    def test_nothing_anywhere_is_notfound_with_all_errors(self):
        self.run_list()
        it = self.list.items[0]
        self.assertEqual(it["state"], "notfound")
        self.assertEqual(it["error"], "Anizium'da bulunamadı; animecix yok; turkanime yok; migurdex yok")

    def test_hits_that_are_not_exact_go_to_the_pick_list(self):
        other = self.cand("turkanime", "Noragami OVA")
        self.script["turkanime"] = ([], [other], "")
        self.run_list()
        it = self.list.items[0]
        self.assertEqual(it["state"], "choose")
        self.assertEqual([c["id"] for c in it["candidates"]], [other["id"]])

    def test_migurdex_left_out_when_off(self):
        self.list.migurdex = SimpleNamespace(enabled=False)
        self.run_list()
        self.assertEqual(self.searched, ["animecix", "turkanime"])
        self.assertEqual(self.list.items[0]["state"], "notfound")


if __name__ == "__main__":
    unittest.main()


class InstallTests(unittest.TestCase):
    """mg.install(): the release package, checked against sha256sums.txt, replaces the old install."""

    def _package(self, exe_name):
        import io, tarfile as tf
        buf = io.BytesIO()
        with tf.open(fileobj=buf, mode="w:gz") as tar:
            data = b"#!/bin/sh\n"
            info = tf.TarInfo(f"./api/{exe_name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def _opener(self, pkg, sums):
        import io
        name = mg.asset_name()
        release = json.dumps({"tag_name": "v9.9.9", "assets": [
            {"name": name, "browser_download_url": f"https://github.com/x/releases/download/v9.9.9/{name}"},
            {"name": "sha256sums.txt", "browser_download_url": "https://github.com/x/releases/download/v9.9.9/sha256sums.txt"}]}).encode()

        class R(io.BytesIO):
            def __init__(self, b):
                super().__init__(b)
                self.headers = {"Content-Length": str(len(b))}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout=None):
            url = req.full_url
            if url == mg.RELEASE_API:
                return R(release)
            if url.endswith("sha256sums.txt"):
                return R(sums.encode())
            return R(pkg)
        return opener

    def test_asset_name(self):
        self.assertEqual(mg.asset_name("Linux", "x86_64"), "migurdex-linux-x64.tar.gz")
        self.assertEqual(mg.asset_name("Linux", "aarch64"), "migurdex-linux-arm64.tar.gz")
        self.assertEqual(mg.asset_name("Windows", "AMD64"), "migurdex-win-x64.tar.gz")
        with self.assertRaises(ValueError):
            mg.asset_name("Darwin", "arm64")

    def test_install_checks_sha_and_replaces_old(self):
        import hashlib, tempfile
        pkg = self._package(mg.DEFAULT_EXE.name)
        good = f"{hashlib.sha256(pkg).hexdigest()}  {mg.asset_name()}\n"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "migurdex"
            (root / "api").mkdir(parents=True)
            (root / "api" / "eski.txt").write_text("x")
            self.assertEqual(mg.installed_version(root), None)   # no API executable yet
            stopped = []
            tag = mg.install(root=root, opener=self._opener(pkg, good), stop=lambda: stopped.append(1))
            self.assertEqual(tag, "v9.9.9")
            self.assertEqual(stopped, [1])
            self.assertEqual(mg.installed_version(root), "v9.9.9")
            self.assertFalse((root / "api" / "eski.txt").exists())
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["migurdex"])   # no leftovers

    def test_install_refuses_wrong_sha(self):
        import tempfile
        pkg = self._package(mg.DEFAULT_EXE.name)
        bad = f"{'0' * 64}  {mg.asset_name()}\n"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "migurdex"
            (root / "api").mkdir(parents=True)
            (root / "api" / mg.DEFAULT_EXE.name).write_text("old")
            with self.assertRaises(ValueError):
                mg.install(root=root, opener=self._opener(pkg, bad))
            self.assertEqual((root / "api" / mg.DEFAULT_EXE.name).read_text(), "old")   # old copy kept
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["migurdex"])

    def test_install_refuses_foreign_url(self):
        with self.assertRaises(ValueError):
            mg._download("https://evil.example/x.tar.gz")


class OrphanApiTests(unittest.TestCase):
    """An API left running by an earlier app run is found by its pid file and stopped."""

    def test_close_stops_orphan_by_pid_file(self):
        with tempfile.TemporaryDirectory() as d:
            c = mg.Migurdex(cache_file=Path(d) / "migurdex.json", start=False)
            c.pid_file.write_text("4242")
            alive = {4242: True}
            killed = []
            with patch.object(mg, "is_api_process", side_effect=lambda pid: alive.get(pid, False)), \
                    patch.object(mg.os, "kill", side_effect=lambda pid, sig: (killed.append(pid), alive.update({pid: False}))):
                c.close()
            self.assertEqual(killed, [4242])
            self.assertFalse(c.pid_file.exists())

    def test_foreign_pid_is_not_killed(self):
        with tempfile.TemporaryDirectory() as d:
            c = mg.Migurdex(cache_file=Path(d) / "migurdex.json", start=False)
            c.pid_file.write_text("4242")
            with patch.object(mg, "is_api_process", return_value=False), patch.object(mg.os, "kill") as kill:
                c.close()
            kill.assert_not_called()

    def test_is_api_process_rejects_bad_pid(self):
        self.assertFalse(mg.is_api_process(0))
        self.assertFalse(mg.is_api_process(os.getpid()))   # this test runner is not Migurdex
