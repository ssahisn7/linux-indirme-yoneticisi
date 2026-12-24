import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest import mock

from mcdm import animecix, turkanime as t

BASE = "http://127.0.0.1:8140/"


def links(*rows):
    return [{"player": p, "fansub": f, "tip": "url", "url": u} for p, f, u in rows]


def archive(eps, dead=()):
    """fetch() serving b/s.js and kaldirilan.js like the static site."""
    files = {BASE + "b/s.js": 'window.__TKA__=window.__TKA__||{};window.__TKA__["s"]=' + json.dumps(eps) + ";",
             BASE + "kaldirilan.js": "/* [not json] */\nwindow.KALDIRILAN = " + json.dumps(list(dead)) + ";\n"}
    return lambda url: (url, files[url].encode())


def ytdlp(heights, calls):
    """run() standing in for yt-dlp -J: url -> one muxed http format of that height (None = cannot read)."""
    def run(cmd, **_k):
        url = cmd[-1]
        calls.append(url)
        h = heights[url]
        if h is None:
            return N(returncode=1, stdout="", stderr="ERROR: [x] Unable to extract")
        fmt = {"url": url + ".mp4", "protocol": "https", "height": h, "vcodec": "avc1", "acodec": "mp4a",
               "http_headers": {"User-Agent": "UA"}, "cookies": "video_key=abc; Domain=cdn.x; Path=/"}
        return N(returncode=0, stdout=json.dumps({"formats": [fmt]}), stderr="")
    return run


class TurkanimeTests(unittest.TestCase):
    def setUp(self):
        t._CACHE.clear()

    def test_part_offset(self):
        def fetch(url):
            n = {"b/x-2.js": 12, "b/x-2-part-2.js": 9}.get(url[len(BASE):])
            if n is None:
                raise OSError(404)
            slug = url[len(BASE) + 2:-3]
            return url, (f'window.__TKA__["{slug}"]=' + json.dumps([{"no": i} for i in range(1, n + 1)]) + ";").encode()
        self.assertEqual(t.part_offset(BASE, "x-2-part-2", 2, fetch), 12)
        self.assertEqual(t.part_offset(BASE, "x-2-part-3", 3, fetch), 21)
        with self.assertRaises(ValueError):
            t.part_offset(BASE, "y-part-2", 2, fetch)

    def test_episodes_without_a_number_follow_the_last_one(self):
        eps = [{"no": 1, "ad": "x 1"}, {"no": 2, "ad": "x 2"}, {"ad": "x - Special"}]
        self.assertEqual([n for n, _e in t.numbered(eps)], [1, 2, 3])
        self.assertEqual([n for n, _e in t.numbered([{"ad": "OVA"}])], [1])   # a one-episode OVA page
        fetch = archive([{"ad": "Dizi OVA", "links": links(("MAIL", "F", "https://my.mail.ru/x"))}])
        self.assertEqual(t.seasons(BASE, "s", fetch)[1], [(1, [1])])
        found = t.resolve(dict(base=BASE, slug="s", episode=1, height=1080), "yt-dlp", fetch,
                          run=ytdlp({"https://my.mail.ru/x": 1080}, []))
        self.assertEqual(found[2], "1080p")

    def test_dead_list_written_as_js_is_still_read(self):
        """spiritkiller's kaldirilan.js: comment lines inside the array and a missing comma (2026-11-17)."""
        text = ('/* Otomatik üretilir */\nwindow.KALDIRILAN = [\n  "https://a/1",\n  /* 2026-10-25 VK */\n'
                '  "https://vk.com/video_ext.php?oid=-5&id=1"\n  // elle\n  "https://b/2",\n  "https://c/\\"3"\n];\n')
        fetch = lambda url: (url, text.encode())
        self.assertEqual(t.dead(BASE, fetch),
                         {"https://a/1", "https://vk.com/video_ext.php?oid=-5&id=1", "https://b/2", 'https://c/"3'})

    def test_parse_page(self):
        self.assertEqual(t.parse_page(BASE + "search.html#/anime/osake-wa-fuufu-ni-natte-kara/2/MAIL/2"),
                         (BASE, "osake-wa-fuufu-ni-natte-kara"))
        self.assertEqual(t.parse_page(t.PUBLIC + "search.html#/anime/86-2nd-season"), (t.PUBLIC, "86-2nd-season"))
        for bad in ("https://example.com/search.html#/anime/x", BASE + "search.html#/animeler", BASE + "x.php#/anime/a", ""):
            with self.assertRaises(ValueError):
                t.parse_page(bad)

    def test_season_and_title(self):
        self.assertEqual([t.season_of(s) for s in ("86-2nd-season", "x-season-3", "y-2-sezon", "one-piece")], [2, 3, 2, 1])
        eps = [{"no": 2, "ad": "Osake wa Fuufu ni Natte kara 2. Bölüm"}, {"no": 1, "ad": "Osake wa Fuufu ni Natte kara 1. Bölüm"}]
        self.assertEqual(t.seasons(BASE, "s", archive(eps)), ("Osake wa Fuufu ni Natte kara", [(1, [1, 2])]))

    def test_candidates_keep_the_fansub_then_fast_players(self):
        ls = links(("SIBNET", "A", "https://sib/1"), ("GDRIVE", "B", "https://g/1"), ("MAIL", "B", "https://m/1"),
                   ("MAIL", "A", "https://m/2"), ("VK", "A", "https://vk/1"), ("MP4UPLOAD", "A", "https://u/1"))
        order = [(l["url"], r) for l, r in t.candidates(ls, {"https://u/1"}, fansub="B")]
        self.assertEqual(order[:2], [("https://m/1", None), ("https://g/1", None)])   # fansub B first, MAIL before Drive
        self.assertEqual(dict(order)["https://sib/1"], "Sibnet (kapalı)")
        self.assertEqual(dict(order)["https://u/1"], "ölü listesinde")
        self.assertIn("VK", dict(order)["https://vk/1"])

    def test_resolve_stops_at_the_wanted_quality(self):
        eps = [{"no": 1, "links": links(("MAIL", "A", "https://m/1"), ("GDRIVE", "A", "https://g/1"), ("MAIL", "B", "https://m/2"))}]
        calls = []
        run = ytdlp({"https://m/1": 720, "https://g/1": 1080, "https://m/2": 1080}, calls)
        job = dict(base=BASE, slug="s", episode=1, height=animecix.BEST, fansub="A")
        url, _size, label, referer, headers, fansub = t.resolve(job, "yt-dlp", archive(eps), run)
        self.assertEqual((url, label, fansub), ("https://g/1.mp4", "1080p", "A"))
        self.assertEqual(calls, ["https://m/1", "https://g/1"])   # B never looked at
        self.assertEqual((referer, headers), (t.TKA_REFERER, {"User-Agent": "UA", "Cookie": "video_key=abc"}))

    def test_mp4upload_gets_its_own_referer(self):
        fmt = {"url": "https://a1.mp4upload.com:183/d/x/video.mp4", "protocol": "https", "height": 720,
               "vcodec": "avc1", "acodec": "mp4a", "http_headers": {"User-Agent": "UA"}}
        run = lambda cmd, **_k: N(returncode=0, stdout=json.dumps({"formats": [fmt]}), stderr="")
        self.assertEqual(t._ytdlp("https://www.mp4upload.com/embed-x.html", 1080, "yt-dlp", run)[3],
                         "https://www.mp4upload.com/")

    def test_resolve_takes_the_best_when_nothing_reaches_it(self):
        eps = [{"no": 1, "links": links(("MAIL", "A", "https://m/1"), ("MAIL", "B", "https://m/2"), ("GDRIVE", "B", "https://g/1"))}]
        run = ytdlp({"https://m/1": 480, "https://m/2": 720, "https://g/1": None}, [])
        job = dict(base=BASE, slug="s", episode=1, height=1080, fansub="A")
        self.assertEqual(t.resolve(job, "yt-dlp", archive(eps), run)[2::3], ("720p", "B"))
        job["height"] = 480   # 480p asked: the season's fansub already has it
        self.assertEqual(t.resolve(job, "yt-dlp", archive(eps), run)[2::3], ("480p", "A"))

    def test_resolve_lists_what_was_tried(self):
        eps = [{"no": 1, "links": links(("SIBNET", "A", "https://sib/1"), ("MAIL", "A", "https://m/1"))}]
        run = ytdlp({"https://m/1": None}, [])
        with self.assertRaisesRegex(ValueError, r"Çalışan kaynak yok — denendi: MAIL \(A\): \[x\] Unable to extract, SIBNET \(A\): Sibnet"):
            t.resolve(dict(base=BASE, slug="s", episode=1, height=1080), "yt-dlp", archive(eps), run)
        with self.assertRaisesRegex(ValueError, "arşivde yok"):
            t.resolve(dict(base=BASE, slug="s", episode=5, height=1080), "yt-dlp", archive(eps), run)

    def test_queue_downloads_with_cookie_and_keeps_the_fansub(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        added, items = [], []
        store = N(items=items, settings=N(ytdlpPath=""),   # like the store, an added download is in its list
                  add=lambda req, start=None, announce=True: added.append(req) or items.append(N(id=f"d{len(added)}", fileName=req.fileName, headers={"Referer": req.referer}, state="queued")) or items[-1])
        seen = []

        def fake(job, _ytdlp, _fetch, **_k):
            seen.append(job.get("fansub"))
            return "https://cdn/1.mp4", 0, "1080p", t.TKA_REFERER, {"User-Agent": "UA", "Cookie": "k=v"}, "House"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(t, "resolve", fake):
            q = animecix.AnimecixQueue(store, Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
            self.addCleanup(q.close)
            site = {"site": "turkanime", "base": BASE, "slug": "osake"}
            self.assertEqual(q.enqueue("osake", "Osake", [(1, [1, 2])], animecix.BEST, tmp, site=site), 2)
            self.assertEqual(q.site_label(job=q.snapshot()[0]), "TürkAnime")
            self.assertEqual(q.page_url(q.snapshot()[0]), BASE + "search.html#/anime/osake/1")
            end = time.time() + 5
            while len(added) < 2 and time.time() < end:
                app.processEvents(); time.sleep(0.01)
            self.assertEqual(seen, ["", "House"])   # episode 2 starts from the fansub episode 1 came from
            req = added[0]
            self.assertEqual((req.fileName, req.referer, req.userAgent, req.cookieHeader),
                             ("Osake - S01E01.mp4", t.TKA_REFERER, "UA", "k=v"))
            self.assertEqual(q.site_label(item=N(id="d1")), "TürkAnime")

    def test_find_an_animecix_series_in_the_archive(self):
        self.assertEqual(t.slugify("Osake wa Fuufu ni Natte kara"), "osake-wa-fuufu-ni-natte-kara")
        self.assertEqual(t.slugify("Kımı: Şöyle  Böyle!"), "kimi-soyle-boyle")
        tried = []
        page = 'window.__TKA__["86-2nd-season"]=[{"no": 1, "links": []}];'

        def fetch(url):
            tried.append(url)
            if url == t.PUBLIC + "b/86-2nd-season.js":
                return url, page.encode()
            raise OSError("404")   # nothing local, other names missing
        self.assertEqual(t.find("86", 2, fetch), (t.PUBLIC, "86-2nd-season"))
        self.assertEqual(tried[0], t.LOCAL + "b/86-2nd-season.js")   # this PC's copy is asked first
        with self.assertRaisesRegex(ValueError, "arşivinde bulunamadı"):
            t.find("Yok Böyle Dizi", 1, fetch)

    def test_right_click_sends_a_skipped_animecix_episode_to_the_archive(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        added, items = [], []
        store = N(items=items, settings=N(ytdlpPath=""),
                  add=lambda req, start=None, announce=True: added.append(req) or items.append(
                      N(id="d1", fileName=req.fileName, headers={"Referer": req.referer}, state="queued")) or items[-1])
        looked = []

        def fake(job, _ytdlp, _fetch, **_k):
            looked.append((job["base"], job["slug"]))
            return "https://cdn/2.mp4", 0, "1080p", t.TKA_REFERER, {}, "House"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(t, "resolve", fake), \
                mock.patch.object(t, "find", lambda title, season, fetch: (t.PUBLIC, "osake")):
            q = animecix.AnimecixQueue(store, Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
            self.addCleanup(q.close)
            with q.lock:
                q.jobs.append(dict(key="8283:1:2", id=8283, title="Osake", season=1, episode=2, height=1080,
                                   folder=tmp, state="skipped", error="Çalışan kaynak yok"))
            q.job_action("8283:1:2", "turkanime")
            q.wake.set()
            end = time.time() + 5
            while not added and time.time() < end:
                app.processEvents(); time.sleep(0.01)
            self.assertEqual(looked, [(t.PUBLIC, "osake")])
            self.assertEqual(added[0].fileName, "Osake - S01E02.mp4")
            self.assertEqual(q.site_label(item=items[0]), "TürkAnime")

    def test_under_the_floor_is_held_back_unless_allowed(self):
        eps = [{"no": 1, "links": links(("MAIL", "A", "https://m/1"))}]
        run = ytdlp({"https://m/1": 720}, [])
        job = dict(base=BASE, slug="s", episode=1, height=animecix.BEST)
        with self.assertRaises(t.LowQuality) as low:
            t.resolve(job, "yt-dlp", archive(eps), run, min_height=1080)
        self.assertEqual((low.exception.height, low.exception.fansub), (720, "A"))
        self.assertEqual(t.resolve(job, "yt-dlp", archive(eps), run, min_height=720)[2], "720p")   # floor met
        self.assertEqual(t.resolve(job, "yt-dlp", archive(eps), run, min_height=0)[2], "720p")     # Kapalı
        self.assertEqual(t.resolve(dict(job, allow_low=True), "yt-dlp", archive(eps), run, min_height=1080)[2], "720p")
        self.assertEqual(t.resolve(dict(job, height=720), "yt-dlp", archive(eps), run, min_height=1080)[2], "720p")  # asked for 720

    def test_animecix_search_takes_only_the_same_name(self):
        res = {"results": [{"id": 11409, "name": "Sousou no Frieren: no Mahou", "title_type": "anime"},
                           {"id": 11130, "name": "Sousou no Frieren", "name_english": "Frieren: Beyond Journey's End", "title_type": "anime"}]}
        fetch = lambda url: (url, json.dumps(res).encode())
        self.assertEqual(animecix.search("Sousou no Frieren", fetch), 11130)
        self.assertEqual(animecix.search("frieren beyond journey s end", fetch), 11130)
        with self.assertRaises(ValueError):
            animecix.search("Sousou no", fetch)   # a near hit is another series

    def _floor_queue(self, tmp, animecix_result):
        """Queue with one archive episode whose archive copy is 720p; animecix_result = AnimeciX's answer or an error."""
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        added, items = [], []
        store = N(items=items, settings=N(ytdlpPath="", turkanimeMinHeight=1080),
                  add=lambda req, start=None, announce=True: added.append(req) or items.append(
                      N(id=f"d{len(added)}", fileName=req.fileName, headers={"Referer": req.referer}, state="queued")) or items[-1])
        low = ("https://arsiv/720.mp4", 0, "720p", t.TKA_REFERER, {"Cookie": "k=v"}, "House")

        def fake_tka(job, _y, _f, min_height=0):
            if job.get("allow_low"):
                return low
            raise t.LowQuality(low)

        def fake_cix(id_, season, episode, height, fetch):
            if isinstance(animecix_result, Exception):
                raise animecix_result
            return animecix_result
        patches = [mock.patch.object(t, "resolve", fake_tka), mock.patch.object(animecix, "resolve", fake_cix),
                   mock.patch.object(animecix, "search", lambda name, fetch: 8283)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        q = animecix.AnimecixQueue(store, Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
        self.addCleanup(q.close)
        q.enqueue("osake", "Osake", [(1, [2])], animecix.BEST, tmp, site={"site": "turkanime", "base": BASE, "slug": "osake"})
        end = time.time() + 5
        while not added and time.time() < end:
            app.processEvents(); time.sleep(0.01)
        return added, q

    def test_under_the_floor_animecix_wins_when_it_has_better(self):
        with tempfile.TemporaryDirectory() as tmp:
            added, q = self._floor_queue(tmp, ("https://cix/1080.mp4", 0, "1080p", animecix.TAU_REFERER))
            self.assertEqual((added[0].url, added[0].referer), ("https://cix/1080.mp4", animecix.TAU_REFERER))
            self.assertEqual(q.site_label(item=N(id="d1")), "AnimeciX")

    def test_under_the_floor_back_to_the_archive_when_animecix_has_nothing(self):
        for answer in (ValueError("Çalışan kaynak yok"), ("https://cix/480.mp4", 0, "480p", animecix.TAU_REFERER)):
            with tempfile.TemporaryDirectory() as tmp:
                added, q = self._floor_queue(tmp, answer)
                self.assertEqual((added[0].url, added[0].cookieHeader), ("https://arsiv/720.mp4", "k=v"))
                self.assertEqual(q.site_label(item=N(id="d1")), "TürkAnime")

    def _dead_queue(self, tmp, title, cix_ids, cix_result, names=None, slug="osake"):
        """One archive episode with no working source at all; cix_ids: AnimeciX search name -> title id."""
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        added, items, asked = [], [], []
        store = N(items=items, settings=N(ytdlpPath="", turkanimeMinHeight=1080),
                  add=lambda req, start=None, announce=True: added.append(req) or items.append(
                      N(id=f"d{len(added)}", fileName=req.fileName, headers={"Referer": req.referer}, state="queued")) or items[-1])

        def dead(job, _y, _f, min_height=0):
            raise ValueError("Çalışan kaynak yok — denendi: SIBNET (x): Sibnet (kapalı)")

        def search(name, fetch):
            if name not in cix_ids:
                raise ValueError("AnimeciX'te bu adla bir dizi yok")
            return cix_ids[name]

        def fake_cix(id_, season, episode, height, fetch):
            asked.append((id_, season, episode))
            if isinstance(cix_result, Exception):
                raise cix_result
            return cix_result
        patches = [mock.patch.object(t, "resolve", dead), mock.patch.object(animecix, "resolve", fake_cix),
                   mock.patch.object(animecix, "search", search), mock.patch.object(t, "part_offset", lambda b, s, p, f: 12)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        q = animecix.AnimecixQueue(store, Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"), pause=0)
        self.addCleanup(q.close)
        q.enqueue(slug, title, [(1, [2])], animecix.BEST, tmp, site={"site": "turkanime", "base": BASE, "slug": slug},
                  names=names)
        end = time.time() + 5
        while not added and time.time() < end and not any(j["state"] == "skipped" for j in q.snapshot()):
            app.processEvents(); time.sleep(0.01)
        app.processEvents()
        return added, q, asked

    def test_no_working_archive_source_goes_to_animecix(self):
        with tempfile.TemporaryDirectory() as tmp:   # the archive's name is unknown there; the list's English name is not
            added, q, asked = self._dead_queue(tmp, "Xian Wang de Richang Shenghuo", {"The Daily Life of the Immortal King": 9810},
                                               ("https://cix/720.mp4", 0, "720p", animecix.TAU_REFERER),
                                               names=["Xian Wang de Richang Shenghuo", "The Daily Life of the Immortal King"])
            self.assertEqual(asked, [(9810, 1, 2)])
            self.assertEqual(added[0].url, "https://cix/720.mp4")
            self.assertEqual(added[0].fileName, "Xian Wang de Richang Shenghuo - S01E02.mp4")   # same name and folder

    def test_no_working_archive_source_part_maps_to_the_animecix_season(self):
        with tempfile.TemporaryDirectory() as tmp:   # archive "X Season 2 Part 2" E02 = AnimeciX X S2E14
            added, q, asked = self._dead_queue(tmp, "Mahoutsukai no Yome Season 2 Part 2", {"Mahoutsukai no Yome": 7274},
                                               ("https://cix/1080.mp4", 0, "1080p", animecix.TAU_REFERER),
                                               slug="mahoutsukai-no-yome-season-2-part-2")
            self.assertEqual(asked, [(7274, 2, 14)])
            self.assertEqual(len(added), 1)

    def test_no_working_source_anywhere_is_skipped_as_an_archive_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            added, q, asked = self._dead_queue(tmp, "Osake", {}, None)
            self.assertEqual(added, [])
            job = q.snapshot()[0]
            self.assertEqual((job["state"], job["site"], job["slug"]), ("skipped", "turkanime", "osake"))
            self.assertIn("TürkAnime: Çalışan kaynak yok", job["error"])
            self.assertIn("AnimeciX: AnimeciX'te bu adla bir dizi yok", job["error"])
            self.assertNotIn("archive", job)

    def test_skipped_animecix_episode_switches_to_the_archive(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            q = animecix.AnimecixQueue(N(items=[]), Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"))
            self.addCleanup(q.close)
            q.wake.clear()
            with q.lock:   # what 1.7.11 left behind: AnimeciX found no working source
                q.jobs.append(dict(key="8283:1:2", id=8283, title="Osake", season=1, episode=2, height=1080,
                                   folder=tmp, state="skipped", error="Çalışan kaynak yok"))
            site = {"site": "turkanime", "base": BASE, "slug": "osake"}
            self.assertEqual(q.enqueue("osake", "Osake", [(1, [2])], 1080, tmp, site=site), 1)
            job = q.snapshot()[0]
            self.assertEqual((job["site"], job["slug"], job["key"]), ("turkanime", "osake", "osake:1:2"))
            self.assertIn(job["state"], ("waiting", "resolving"))   # the worker may already be on it


if __name__ == "__main__":
    unittest.main()
