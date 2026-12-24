"""Bugs found in the 2026-12-22 review: each test failed on 1.7.29."""
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from mcdm import animecix, paths, store as st, video
from mcdm.animelist import AnimeList
from mcdm.models import DownloadItem
from mcdm.scheduler import Scheduler
from mcdm.segmented import filename_from_content_disposition
from mcdm.settings import Settings

BODY = b"x" * 4000


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/busy"):
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        if self.path.startswith("/named"):
            self._headers_buffer.append('Content-Disposition: attachment; filename="Türkçe Ödev.pdf"\r\n'.encode())
        self.end_headers()
        self.wfile.write(BODY)


class ReviewFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "indirilen"
        self.folder.mkdir()
        for p in (patch("mcdm.paths.data_dir", return_value=self.root),
                  patch("mcdm.diskguard.free_bytes", return_value=10**12)):
            p.start()
            self.addCleanup(p.stop)
        st.init_main_invoker()
        self.settings = Settings()
        self.settings.downloadDirectory = str(self.folder)
        self.store = self.new_store()

    def new_store(self):
        store = st.DownloadStore(self.settings, None)
        self.addCleanup(self.stop, store)
        return store

    @staticmethod
    def stop(store):
        store._timer.stop()
        store._save_timer.stop()
        for d in store._downloaders.values():
            d.stop()
        for j in store._video_jobs.values():
            j.terminate()

    def spin(self, until, seconds=5):
        end = time.time() + seconds
        while time.time() < end and not until():
            self.app.processEvents()
            time.sleep(.01)
        return until()

    def add(self, path="/f.bin", **kw):
        return self.store.add(st.NewDownloadRequest(url=self.url + path, **kw))

    def queue(self, episodes, gate=None):
        """An AnimeciX queue whose link lookup waits for `gate` and leads to a server that keeps the download waiting."""
        q = animecix.AnimecixQueue(self.store, self.root / "animecix.json", pause=0)
        self.addCleanup(q.close)
        if gate:
            self.addCleanup(gate.set)
        looked = []

        def chain(job):
            looked.append(job["episode"])
            if gate:
                gate.wait(10)
            return self.url + "/busy.mp4", 0, "1080p", animecix.TAU_REFERER, {}, "", {}
        q._chain = chain
        self.store.animecix_queue = q
        q.enqueue(1, "Dizi", [(1, list(range(1, episodes + 1)))], 1080, str(self.folder))
        return q, looked

    # 1
    def test_pause_all_stops_the_animecix_queue_and_resume_all_continues_it(self):
        self.settings.maxConcurrent = 1
        gate = threading.Event()
        q, looked = self.queue(4, gate)
        self.assertTrue(self.spin(lambda: looked))
        self.store.pause_all()
        gate.set()
        self.assertTrue(self.spin(lambda: self.store.items))
        self.spin(lambda: False, .5)
        self.assertEqual([i.state for i in self.store.items], ["paused"])   # the one being looked up arrives paused
        self.assertEqual([j["state"] for j in q.snapshot()], ["paused"] * 3)
        self.store.resume_all()
        self.assertTrue(self.spin(lambda: len(self.store.items) > 1))

    def test_quitting_leaves_the_queue_waiting_for_the_next_start(self):
        q, _ = self.queue(2, threading.Event())
        self.store.shutdown()
        self.assertNotIn("paused", [j["state"] for j in q.snapshot()])

    # 2
    def test_when_done_waits_for_the_animecix_queue(self):
        self.settings.afterDone = "shutdown"
        sch = Scheduler(self.store, self.settings)
        self.addCleanup(lambda: sch._timer.stop())
        fired = []
        sch.when_done.connect(fired.append)
        q, looked = self.queue(2, threading.Event())
        item = self.add()
        self.assertTrue(self.spin(lambda: item.state == "completed"))
        self.spin(lambda: False, .7)
        self.assertEqual(fired, [])
        self.assertTrue(sch.has_work())
        q.pause_all()
        self.assertFalse(q.has_work())   # a paused queue does not keep the computer on

    def test_running_anime_list_counts_as_work(self):
        row = lambda state, **kw: dict(state=state, jobs=[], picked=[], films=[], **kw)
        lst = N(load_error="", items=[row("done"), row("waiting")], data={"running": True}, seasons=N(jobs=[]),
                pending_films=AnimeList.pending_films, _site_left=lambda it: (0, 0, 0, 0))
        self.assertTrue(AnimeList.has_work(lst))
        lst.items.append(row("active"))
        lst.items[-1]["jobs"] = ["a"]
        lst.seasons.jobs = [dict(id="a", state="failed")]
        self.assertFalse(AnimeList.has_work(lst))   # the next series does not start behind a stopped season
        lst.items = [row("waiting", retryAt=time.time() + 600)]
        self.assertFalse(AnimeList.has_work(lst))   # the browser is closed
        lst.items = [row("waiting")]
        lst.data["running"] = False
        self.assertFalse(AnimeList.has_work(lst))

    # 3
    def damaged(self, cut):
        item = DownloadItem(url="u", fileName="a", directory=str(self.folder), state="paused", totalBytes=10, receivedBytes=5)
        Path(item.part_path).write_bytes(b"12345")
        self.store.items.append(item)
        self.store.save()
        if cut != "no backup":
            self.new_store()   # a good start keeps the backup
        f = self.root / "downloads.json"
        f.write_text(f.read_text(encoding="utf-8")[:-20], encoding="utf-8")
        return item

    def test_damaged_list_comes_back_from_the_backup(self):
        item = self.damaged("")
        store = self.new_store()
        self.assertEqual([i.id for i in store.items], [item.id])
        self.assertIn("yedekten 1 kayıt", store.load_notice)
        self.assertEqual(len(list(self.root.glob("downloads.bozuk-*.json"))), 1)

    def test_damaged_list_without_backup_keeps_file_and_partial_downloads(self):
        item = self.damaged("no backup")
        store = self.new_store()
        self.assertEqual(store.items, [])
        store.shutdown()
        self.new_store()   # the start after it deleted the partial files
        self.assertTrue(Path(item.part_path).exists())
        self.assertIn(item.id, next(self.root.glob("downloads.bozuk-*.json")).read_text(encoding="utf-8"))

    def test_one_bad_record_does_not_lose_the_others(self):
        item = self.damaged("")
        (self.root / "downloads.json").write_text(json.dumps([item.to_json(), {"id": "x"}]), encoding="utf-8")
        self.assertEqual([i.id for i in self.new_store().items], [item.id])

    def test_unreadable_animecix_queue_is_kept(self):
        f = self.root / "animecix.json"
        f.write_text('{"jobs": [', encoding="utf-8")
        q = animecix.AnimecixQueue(self.store, f)
        self.addCleanup(q.close)
        q.save()
        self.assertEqual(len(list(self.root.glob("animecix.bozuk-*.json"))), 1)

    # 4
    def test_long_turkish_and_japanese_names_complete(self):
        for name in ("Ş" * 140 + ".bin", "進" * 100 + ".bin", "進" * 190):
            with self.subTest(name[:2]):
                item = self.add(fileName=name)
                self.assertTrue(self.spin(lambda: item.state in ("completed", "failed")))
                self.assertEqual((item.state, item.errorMessage), ("completed", None))
                self.assertEqual(os.path.splitext(item.fileName)[1], os.path.splitext(name)[1])

    def test_download_saved_with_a_too_long_name_can_finish(self):
        item = self.store.add(st.NewDownloadRequest(url=self.url + "/f.bin"), start=False)
        item.fileName = "Ş" * 140 + ".bin"   # as 1.7.29 stored it
        self.store.resume(item.id)
        self.assertTrue(self.spin(lambda: item.state in ("completed", "failed")))
        self.assertEqual(item.state, "completed")

    def test_name_limits(self):
        self.assertEqual(st.sanitize("Türkçe Ödev.pdf"), "Türkçe Ödev.pdf")
        self.assertEqual(st.sanitize("a" * 210 + ".zip"), "a" * 180 + ".zip")
        name = video.short_name("進" * 80 + " - S01E02")
        self.assertTrue(name.endswith(" - S01E02"))
        self.assertLessEqual(len(name.encode()), video.NAME_BYTES)
        self.assertEqual(video.short_name("Kısa ad - S01E02"), "Kısa ad - S01E02")

    # 5
    def test_utf8_name_in_plain_content_disposition(self):
        item = self.add("/named")
        self.assertTrue(self.spin(lambda: item.state in ("completed", "failed")))
        self.assertEqual(item.fileName, "Türkçe Ödev.pdf")
        self.assertEqual(filename_from_content_disposition('attachment; filename="caf\xe9.pdf"'), "café.pdf")   # Latin-1

    # 6
    def test_pausing_a_season_whose_last_episode_is_being_looked_up(self):
        gate = threading.Event()
        q, looked = self.queue(1, gate)
        self.assertTrue(self.spin(lambda: looked))
        q.season_action("Dizi", 1, "pause")
        gate.set()
        self.assertTrue(self.spin(lambda: self.store.items))
        self.assertEqual(self.store.items[0].state, "paused")

    def test_paused_season_found_on_anizium_is_not_started_there(self):
        q, looked = self.queue(1, threading.Event())
        self.assertTrue(self.spin(lambda: looked))
        q.season_action("Dizi", 1, "pause")
        sent = []
        q.anizium = N(enqueue=lambda *a: sent.append(a))
        q._on_resolved((q.jobs[0], None, dict(moving=[q.jobs[0]], anime_id="1", episodes=[1], height=1080, client="c")))
        self.assertEqual((sent, q.snapshot()[0]["state"]), ([], "paused"))

    # 7
    def test_missing_ytdlp_does_not_leave_videos_queued(self):
        with patch("mcdm.video.locate_ytdlp", return_value=None):
            for n in range(5):
                self.store.add(st.NewDownloadRequest(url=f"https://example.com/{n}", kind="video"), start=False).state = "queued"
            self.store.pump_queue()
        self.assertEqual({i.state for i in self.store.items}, {"failed"})

    # 8
    def test_server_wait_is_shown(self):
        item = self.add("/busy")
        self.assertTrue(self.spin(lambda: item.stage))
        self.assertIn("503", item.stage)

    # found while fixing
    def test_killed_video_job_does_not_fail_the_resumed_download(self):
        tool = self.root / "yt-dlp"
        tool.write_text("#!/bin/sh\nexec sleep 20\n", encoding="utf-8")
        tool.chmod(0o755)
        self.settings.ytdlpPath = str(tool)
        item = self.store.add(st.NewDownloadRequest(url="https://example.com/v", kind="video", subtitleLanguages="tr"))
        self.store.pause(item.id)
        self.store.resume(item.id)
        self.spin(lambda: item.state == "failed", 1)
        self.assertEqual(item.state, "downloading")

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_files_with_cookies_are_private(self):
        mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
        self.store.save()
        cookie = self.store._write_cookie_file([dict(name="a", value="b", domain="x.com")], "ID")
        self.new_store()
        self.assertEqual([mode(p) for p in (self.root / "downloads.json", self.root / "downloads.bak", cookie)], [0o600] * 3)


if __name__ == "__main__":
    unittest.main()
