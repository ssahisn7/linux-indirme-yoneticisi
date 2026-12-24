import json
import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from mcdm import animecix


def fake(routes):
    """routes: url prefix -> (final_url, payload)"""
    def fetch(url):
        for prefix, (final, payload) in routes.items():
            if url.startswith(prefix):
                return final or url, json.dumps(payload).encode()
        raise AssertionError(url)
    return fetch


class AnimecixTests(unittest.TestCase):
    def test_title_id(self):
        self.assertEqual(animecix.title_id("https://animecix.tv/titles/7761/yeon-ae-halujeon/season/1/episode/1"), 7761)
        self.assertEqual(animecix.title_id("https://animecix.tv/titles/7761"), 7761)
        for bad in ("http://animecix.tv/titles/7761", "https://evil.tv/titles/7761", "https://animecix.tv/browse",
                    "https://animecix.tv/titles/abc", None):
            with self.assertRaises(ValueError):
                animecix.title_id(bad)

    def test_seasons_use_real_episode_list(self):
        def related(s, eps):   # the site also lists the neighbour seasons' edge episodes
            return (None, {"videos": [{"season_num": s - 1, "episode_num": 10}] + [{"season_num": s, "episode_num": e} for e in eps]})
        fetch = fake({
            "https://animecix.tv/secure/first-video-extended?titleId=7&season=1": (None, {"firstVideo": {"id": 11, "episode_num": 1}}),
            "https://animecix.tv/secure/first-video-extended?titleId=7&season=2": (None, {"firstVideo": {"id": 22, "episode_num": 1}}),
            "https://animecix.tv/secure/first-video-extended?titleId=7&season=3": (None, {"videoFromHistory": None, "firstVideo": None}),
            "https://animecix.tv/secure/related-videos?episode=1&season=1&videoId=11": related(1, [2, 1, 3]),
            "https://animecix.tv/secure/related-videos?episode=1&season=2&videoId=22": related(2, range(1, 151)),
        })
        got = animecix.seasons(7, fetch)
        self.assertEqual(got[0], (1, [1, 2, 3]))
        self.assertEqual((got[1][0], len(got[1][1])), (2, 150))   # longer than any fixed guess
        self.assertEqual(len(got), 2)

    def test_title_name(self):
        self.assertEqual(animecix.title_name("Yeon-ae Halujeon (2018) 1. Sezon 1. Bölüm - AnimeciX"), "Yeon-ae Halujeon")
        self.assertEqual(animecix.title_name("One Piece 3. Sezon Bölüm Listesi - AnimeciX"), "One Piece")
        self.assertEqual(animecix.title_name("", "https://animecix.tv/titles/7761/yeon-ae-halujeon/season/1"), "Yeon Ae Halujeon")
        self.assertEqual(animecix.title_name("", "https://animecix.tv/titles/7761/season/1"), "AnimeciX")

    def test_split_sequel(self):
        self.assertEqual(animecix.split_sequel("Jibaku Shounen Hanako-kun 2"), ("Jibaku Shounen Hanako-kun", 2))
        self.assertEqual(animecix.split_sequel("Dr. Stone 3rd Season"), ("Dr. Stone", 3))
        self.assertEqual(animecix.split_sequel("Overlord Season 4"), ("Overlord", 4))
        self.assertEqual(animecix.split_sequel("Mob Psycho 100"), ("Mob Psycho 100", 0))
        self.assertEqual(animecix.split_sequel("Naruto"), ("Naruto", 0))

    def test_episodes_from_store(self):
        from types import SimpleNamespace as N
        tau = {"Referer": animecix.TAU_REFERER}
        items = [N(fileName="B - S01E02.mp4", headers=tau), N(fileName="B - S01E01 (2).mp4", headers=tau),
                 N(fileName="B - S01E03.mp4", headers={}), N(fileName="other.mp4", headers=tau)]
        self.assertEqual([r[:3] for r in animecix.episodes(items)], [("B", 1, 1), ("B", 1, 2)])

    def test_quality(self):
        urls = [{"label": "720p", "url": "b"}, {"label": "480p", "url": "a"}, {"label": "1080p", "url": "c"}]
        self.assertEqual(animecix.pick_quality(urls, 720)["url"], "b")
        self.assertEqual(animecix.pick_quality(urls, 1080)["url"], "c")
        self.assertEqual(animecix.pick_quality(urls, 360)["url"], "a")   # nothing fits -> lowest
        with self.assertRaises(ValueError):
            animecix.pick_quality([], 720)

    def test_resolve_tau(self):
        fetch = fake({
            "https://animecix.tv/secure/best-video": ("https://tau-video.xyz/embed/abc123?vid=5", {}),
            "https://tau-video.xyz/api/video/abc123?vid=5": (None, {"urls": [
                {"label": "480p", "url": "https://x.cfd/a.mp4", "size": 1}, {"label": "720p", "url": "https://x.cfd/b.mp4", "size": 2}]}),
        })
        self.assertEqual(animecix.resolve(7, 1, 2, 1080, fetch), ("https://x.cfd/b.mp4", 2, "720p", animecix.TAU_REFERER))

    @staticmethod
    def _site(pick, listed, tau_urls, ok_videos):
        """A fake AnimeciX: best-video -> pick; secure/videos -> listed embeds for S01E02; Tau and OK.ru answers."""
        import html as h
        meta = json.dumps({"videos": ok_videos})   # OK.ru sends this JSON as a string inside data-options
        ok_page = '<div data-options="%s"></div>' % h.escape(json.dumps({"flashvars": {"metadata": meta}}))
        def fetch(url):
            if "best-video" in url:
                return pick, b""
            if "/secure/videos" in url:
                data = [{"id": 9, "season_num": 1, "episode_num": 2, "url": u} for u in listed]
                return url, json.dumps({"pagination": {"data": data, "last_page": 1}}).encode()
            if "tau-video.xyz/api" in url:
                return url, json.dumps({"urls": tau_urls}).encode()
            if "ok.ru/videoembed" in url:
                return url, ok_page.encode()
            raise AssertionError(url)
        return fetch

    def test_fallback_like_anizium(self):
        sib, st, ok, tau = ("https://video.sibnet.ru/shell.php?videoid=1", "https://streamtape.com/e/x",
                            "https://odnoklassniki.ru/videoembed/55", "https://tau-video.xyz/embed/t2")
        hd = [{"name": "sd", "url": "https://ok/sd.mp4"}, {"name": "hd", "url": "https://ok/hd.mp4"}]
        animecix._SOURCES.clear()
        # the site's pick is the closed Sibnet: another translation's Tau Video is used first
        got = animecix.resolve(7, 1, 2, 1080, self._site(sib, [st, ok, tau], [{"label": "720p", "url": "https://x/t.mp4"}], hd))
        self.assertEqual(got, ("https://x/t.mp4", 0, "720p", animecix.TAU_REFERER))
        animecix._SOURCES.clear()
        # Tau has no file: OK.ru is next, quality cap honoured
        got = animecix.resolve(7, 1, 2, 480, self._site(sib, [st, ok, tau], [], hd))
        self.assertEqual(got, ("https://ok/sd.mp4", 0, "480p", animecix.OK_REFERER))
        animecix._SOURCES.clear()
        # nothing usable: the message says what was tried
        with self.assertRaisesRegex(ValueError, r"Çalışan kaynak yok — denendi: Sibnet \(kapandı\), streamtape.com"):
            animecix.resolve(7, 1, 2, 720, self._site(sib, [st], [], hd))
        animecix._SOURCES.clear()

    def test_deleted_ok_video(self):
        fetch = lambda url: (url, b"<html>Author not found or blocked</html>")
        with self.assertRaisesRegex(ValueError, "video silinmiş"):
            animecix._ok("https://ok.ru/videoembed/1", 720, fetch)

    def test_fetch_backs_off_on_429(self):
        import io, urllib.error
        from unittest.mock import patch, MagicMock
        ok = MagicMock()
        ok.__enter__.return_value.geturl.return_value = "u"
        ok.__enter__.return_value.read.return_value = b"{}"
        busy = urllib.error.HTTPError("u", 429, "busy", {"Retry-After": "2"}, io.BytesIO())
        waits = []
        def opener(*responses):
            o = MagicMock()
            o.open.side_effect = list(responses)
            return patch("urllib.request.build_opener", return_value=o)
        with opener(busy, ok):
            self.assertEqual(animecix._fetch("https://animecix.tv/x", sleep=waits.append), ("u", b"{}"))
        self.assertEqual(waits, [2])
        flap = urllib.error.HTTPError("u", 502, "bad", {}, io.BytesIO())
        with opener(flap, ok):
            self.assertEqual(animecix._fetch("https://animecix.tv/x", sleep=waits.append)[0], "u")
        self.assertEqual(waits, [2, 5])
        gone = urllib.error.HTTPError("u", 500, "bad", {}, io.BytesIO())
        with opener(gone), self.assertRaisesRegex(ValueError, "video bulunamad"):
            animecix._fetch("https://animecix.tv/secure/best-video?x", sleep=waits.append)

    def test_queue_survives_and_resolves(self):
        import tempfile, time
        from types import SimpleNamespace as N
        from PySide6.QtWidgets import QApplication   # not QCoreApplication: later widget tests reuse this instance
        app = QApplication.instance() or QApplication([])
        added = []
        store = N(items=[], add=lambda req, start=None, announce=True: added.append(req))
        def fetch(url):
            if "best-video" in url:
                if "episode=2&" in url:
                    raise ValueError("Bu bölüm için video bulunamadı (HTTP 500).")
                return "https://tau-video.xyz/embed/x?vid=1", b"{}"
            return url, json.dumps({"urls": [{"label": "720p", "url": "https://x.cfd/v.mp4"}]}).encode()
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp, "animecix.json")
            f.write_text(json.dumps([dict(key="7:1:9", id=7, title="T", season=1, episode=9, height=1080,
                                          folder=tmp, state="resolving", error="")]), encoding="utf-8")
            q = animecix.AnimecixQueue(store, f, fetch=fetch, pause=0)
            self.addCleanup(q.close)   # no worker thread may outlive the test (test_drive_outbox checks)
            notes = []
            q.notice.connect(notes.append)
            self.assertEqual(q.enqueue(7, "T", [(1, [1, 2, 3])], 1080, tmp), 3)
            self.assertEqual(q.enqueue(7, "T", [(1, [1, 2, 3])], 1080, tmp), 0)   # no duplicates
            end = time.time() + 5
            while (len(added) < 3 or any(j["state"] != "skipped" for j in q.snapshot())) and time.time() < end:
                app.processEvents(); time.sleep(0.01)
            self.assertEqual(sorted(r.fileName for r in added), ["T - S01E01.mp4", "T - S01E03.mp4", "T - S01E09.mp4"])
            self.assertEqual([(j["episode"], j["state"]) for j in q.snapshot()], [(2, "skipped")])
            self.assertTrue(any("720p indirilecek" in n for n in notes))
            self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["jobs"][0]["episode"], 2)   # saved to disk
            # (the file written by 1.7.7–1.7.9 was a plain list; this test starts from one, so that format still loads)
            self.assertEqual(q.enqueue(7, "T", [(1, [2])], 1080, tmp), 1)   # asking again retries the skipped one
            end = time.time() + 5
            while q.snapshot()[0]["state"] != "skipped" and time.time() < end:   # let it finish before tmp goes away
                app.processEvents(); time.sleep(0.01)

    def _queue(self, items, tmp, calls):
        from types import SimpleNamespace as N
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        store = N(items=items, pause=lambda i: calls.append(("pause", i)), resume=lambda i: calls.append(("resume", i)),
                  cancel=lambda i: calls.append(("cancel", i)), remove=lambda i: calls.append(("remove", i)))
        q = animecix.AnimecixQueue(store, Path(tmp, "q.json"), fetch=lambda u: ("", b"{}"))
        self.addCleanup(q.close)
        q.wake.clear()   # no worker activity: these tests check the bookkeeping only
        return q

    @staticmethod
    def _item(name, state):
        from mcdm.models import DownloadItem
        i = DownloadItem(url="u", fileName=name, directory="d")
        i.headers, i.state = {"Referer": animecix.TAU_REFERER}, state
        return i

    @staticmethod
    def _job(title, ep, state="waiting"):
        return dict(key=f"{title}:1:{ep}", id=1, title=title, season=1, episode=ep, height=720, folder="d", state=state, error="")

    def test_season_actions(self):
        import tempfile
        calls = []
        items = [self._item("A - S01E01.mp4", "completed"), self._item("A - S01E02.mp4", "downloading"),
                 self._item("B - S01E01.mp4", "downloading")]
        with tempfile.TemporaryDirectory() as tmp:
            q = self._queue(items, tmp, calls)
            with q.lock:
                q.jobs[:] = [self._job("A", 3, "paused"), self._job("B", 2, "paused")]   # paused: the idle worker skips them
            q.season_action("A", 1, "pause")
            self.assertEqual(calls, [("pause", items[0].id), ("pause", items[1].id)])
            calls.clear()
            q.season_action("A", 1, "prioritize")   # B is running -> paused; A goes first and resumes
            self.assertEqual([j["title"] for j in q.jobs], ["A", "B"])
            self.assertIn(q.jobs[0]["state"], ("waiting", "resolving"))   # the woken worker may already have taken it
            self.assertEqual(q.jobs[1]["state"], "paused")
            self.assertIn(("pause", items[2].id), calls)
            self.assertIn(("resume", items[1].id), calls)
            calls.clear()
            q.season_action("A", 1, "cancel")   # the finished file stays; the unfinished one is cancelled and leaves the list
            self.assertEqual([j["title"] for j in q.jobs], ["B"])
            self.assertEqual(calls, [("cancel", items[1].id), ("remove", items[1].id)])
            with self.assertRaises(ValueError):
                q.season_action("B", 1, "softsub")

    def test_failed_episode_is_looked_up_again(self):
        import tempfile
        calls = []
        failed = self._item("A - S01E02.mp4", "failed")   # e.g. an expired OK.ru link
        with tempfile.TemporaryDirectory() as tmp:
            q = self._queue([failed], tmp, calls)
            q.origin[failed.id] = {k: v for k, v in self._job("A", 2).items() if k not in ("state", "error")}
            q.wake.clear()
            q.season_action("A", 1, "resume")
            self.assertEqual(calls, [("remove", failed.id)])   # not store.resume: that would reuse the stale link
            self.assertEqual([(j["episode"]) for j in q.jobs], [2])
            self.assertNotIn(failed.id, q.origin)

    def test_single_episode_actions(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            q = self._queue([], tmp, [])
            with q.lock:
                q.jobs[:] = [dict(self._job("A", 2, "skipped"), error="Çalışan kaynak yok"), self._job("A", 3, "paused")]
            q.job_action("A:1:3", "remove")
            self.assertEqual([j["episode"] for j in q.jobs], [2])
            self.assertEqual(q.page_url(q.jobs[0]), "https://animecix.tv/titles/1/season/1/episode/2")
            q.wake.clear()
            with q.lock:   # stop the worker from taking it before we look
                q.jobs[0]["state"] = "skipped"
            q.job_action("A:1:2", "retry")
            self.assertIn(q.jobs[0]["state"], ("waiting", "resolving"))
            self.assertEqual(q.jobs[0]["error"] if q.jobs[0]["state"] == "waiting" else "", "")

    def test_failed_download_tries_the_other_site(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            q = self._queue([], tmp, calls)
            q.origin["dl1"] = dict(self._job("A", 5), site="turkanime", base="b/", slug="a-2", fansub="F")
            del q.origin["dl1"]["state"], q.origin["dl1"]["error"]
            q.failed_to("dl1", "animecix")
            self.assertEqual(calls, [("remove", "dl1")])
            job = q.jobs[0]   # the worker may already have tried AnimeciX (fake: nothing) and gone back to the archive
            self.assertEqual(job["key"], "A:1:5")
            self.assertTrue(job.get("fallback", {}).get("slug") == "a-2" or job.get("allow_low"))
            self.assertNotIn("dl1", q.origin)

    def test_one_notification_per_season(self):
        import tempfile
        from mcdm.models import DownloadItem
        items = [self._item("A - S01E01.mp4", "completed"), self._item("A - S01E02.mp4", "downloading")]
        with tempfile.TemporaryDirectory() as tmp:
            q = self._queue(items, tmp, [])
            self.assertIs(q.finished_season(items[0]), False)                     # season still running: stay quiet
            items[1].state = "completed"
            with q.lock:
                q.jobs[:] = [self._job("A", 3, "skipped")]
            for i in items:
                i.totalBytes = i.receivedBytes = 700 * 1024**2
            self.assertEqual(q.finished_season(items[1]), ("A", 1, 2, 1, 1400 * 1024**2))   # last one: season notice + size
            self.assertIsNone(q.finished_season(DownloadItem(url="u", fileName="x.zip", directory="d")))   # normal download

    def test_best_video_redirect_is_read_not_followed(self):
        import io, urllib.error
        from unittest.mock import patch, MagicMock
        moved = urllib.error.HTTPError("u", 302, "Found", {"Location": "https://video.sibnet.ru/shell.php?videoid=1"}, io.BytesIO())
        opener = MagicMock()
        opener.open.side_effect = moved
        with patch("urllib.request.build_opener", return_value=opener) as build:
            self.assertEqual(animecix._fetch("https://animecix.tv/secure/best-video?x"), ("https://video.sibnet.ru/shell.php?videoid=1", b""))
        self.assertIs(build.call_args.args[0], animecix._NoRedirect)
        animecix._SOURCES.clear()
        with self.assertRaisesRegex(ValueError, r"kaynak listesi alınamadı.*Sibnet \(kapandı\)"):   # list unreadable: still a clean skip
            animecix.resolve(7, 1, 2, 720, lambda url: ("https://video.sibnet.ru/shell.php?videoid=1", b""))
        animecix._SOURCES.clear()

    def test_target(self):
        d, name = animecix.target("D:/Anime", 'Re:Zero?', 2, 5)
        self.assertEqual(Path(d), Path("D:/Anime", "Re_Zero_", "Sezon 2"))
        self.assertEqual(name, "Re_Zero_ - S02E05.mp4")
        self.assertEqual(animecix.target("D:/A", "OP", 1, 1080)[1], "OP - S01E1080.mp4")
        self.assertEqual(animecix.target("D:/A", "OP", 1, 120)[1], "OP - S01E120.mp4")


if __name__ == "__main__":
    unittest.main()
