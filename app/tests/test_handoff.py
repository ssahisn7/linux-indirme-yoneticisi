import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication
from mcdm import handoff
from mcdm.models import DownloadItem
from mcdm.seasons import SeasonQueue
from mcdm.settings import DEFAULTS
from mcdm.store import DownloadStore


class HandoffMoveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.src = self.root / "download"; self.src.mkdir()
        self.dst = self.root / "drive"; self.dst.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def pair(self):
        video = self.src / "Show - S01E01.mp4"; video.write_bytes(b"video bytes")
        sub = self.src / "Show - S01E01.srt"; sub.write_text("1\n", encoding="utf-8")
        return video, sub

    def test_pair_moves_under_one_basename_and_removes_sources(self):
        video, sub = self.pair()
        committed = []
        leftovers = handoff.hand_off([str(video), str(sub)], str(self.dst), committed.append)
        self.assertEqual(leftovers, [])
        self.assertEqual(committed, [[str(self.dst / "Show - S01E01.mp4"), str(self.dst / "Show - S01E01.srt")]])
        self.assertEqual((self.dst / "Show - S01E01.mp4").read_bytes(), b"video bytes")
        self.assertFalse(video.exists()); self.assertFalse(sub.exists())
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["Show - S01E01.mp4", "Show - S01E01.srt"])

    def test_same_name_takes_next_free_pair_and_never_overwrites(self):
        video, sub = self.pair()
        (self.dst / "Show - S01E01.mp4").write_bytes(b"other episode kept")
        handoff.hand_off([str(video), str(sub)], str(self.dst), lambda new: None)
        self.assertEqual((self.dst / "Show - S01E01.mp4").read_bytes(), b"other episode kept")
        self.assertEqual((self.dst / "Show - S01E01 (2).mp4").read_bytes(), b"video bytes")
        self.assertTrue((self.dst / "Show - S01E01 (2).srt").is_file())

    def test_commit_failure_keeps_sources_and_removes_published_copies(self):
        video, sub = self.pair()

        def fail(new):
            raise OSError("disk full")

        with self.assertRaisesRegex(OSError, "disk full"):
            handoff.hand_off([str(video), str(sub)], str(self.dst), fail)
        self.assertEqual(video.read_bytes(), b"video bytes")
        self.assertTrue(sub.is_file())
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_failed_cross_filesystem_copy_leaves_no_partial_file(self):
        video, _ = self.pair()

        def partial_copy(src, dst, *args, **kwargs):
            Path(dst).write_bytes(b"part")
            raise OSError("network dropped")

        with patch("mcdm.handoff.os.link", side_effect=OSError("cross-device")), \
                patch("mcdm.handoff.shutil.copyfile", side_effect=partial_copy):
            with self.assertRaisesRegex(OSError, "network dropped"):
                handoff.hand_off([str(video)], str(self.dst), lambda new: None)
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertEqual(video.read_bytes(), b"video bytes")

    def test_cross_filesystem_source_is_copied_then_hard_linked_into_place(self):
        video, sub = self.pair()
        real_link = os.link

        def cross_device(src, dst, *args, **kwargs):
            if Path(src) == video:           # the source lives on another filesystem: no direct link
                raise OSError(18, "Invalid cross-device link")
            return real_link(src, dst, *args, **kwargs)

        with patch("mcdm.handoff.os.link", side_effect=cross_device):
            self.assertEqual(handoff.hand_off([str(video), str(sub)], str(self.dst), lambda new: None), [])
        self.assertEqual((self.dst / "Show - S01E01.mp4").read_bytes(), b"video bytes")
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["Show - S01E01.mp4", "Show - S01E01.srt"])
        self.assertFalse(video.exists()); self.assertFalse(sub.exists())

    def test_destination_without_hard_links_fails_safely_and_keeps_sources(self):
        video, sub = self.pair()
        with patch("mcdm.handoff.os.link", side_effect=OSError("no hard links")):
            with self.assertRaisesRegex(OSError, "no hard links"):
                handoff.hand_off([str(video), str(sub)], str(self.dst), lambda new: self.fail("commit must not run"))
        self.assertEqual(video.read_bytes(), b"video bytes")
        self.assertTrue(sub.is_file())
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_destination_file_created_after_the_check_is_never_overwritten(self):
        video, sub = self.pair()
        (self.dst / "Show - S01E01.srt").write_text("kept\n", encoding="utf-8")
        # Simulates the race: the name looked free when checked, but another writer creates it before publishing.
        with patch("mcdm.handoff._free_stem", return_value="Show - S01E01"):
            with self.assertRaises(FileExistsError):
                handoff.hand_off([str(video), str(sub)], str(self.dst), lambda new: self.fail("commit must not run"))
        self.assertEqual((self.dst / "Show - S01E01.srt").read_text(encoding="utf-8"), "kept\n")
        self.assertEqual(list(self.dst.iterdir()), [self.dst / "Show - S01E01.srt"])
        self.assertEqual(video.read_bytes(), b"video bytes")
        self.assertTrue(sub.is_file())

    def test_missing_or_relative_folder_is_never_created(self):
        missing = self.root / "not mounted"
        with self.assertRaises(OSError):
            handoff.handoff_root(str(missing))
        self.assertFalse(missing.exists())
        with self.assertRaises(OSError):
            handoff.handoff_root("relative/folder")


class StandaloneHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.download = self.root / "download"; self.download.mkdir()
        self.drive = self.root / "drive"; self.drive.mkdir()
        # Only the methods the completion path touches; the real constructor needs the installer and app data.
        self.store = DownloadStore.__new__(DownloadStore)
        QObject.__init__(self.store)
        self.store.settings = SimpleNamespace(completedHandoffDirectory=str(self.drive), organizeByCategory=False,
                                              downloadDirectory=str(self.download))
        self.store.items = []
        self.store.save = lambda: True
        self.store._schedule_save = lambda: None
        self.store.pump_queue = lambda: None
        self.store._video_jobs, self.store._video_phase, self.store._downloaders = {}, {}, {}
        self.store._cookieless, self.store._no_fast, self.store._fast = set(), set(), set()   # as in DownloadStore.__init__
        self.store.last_finish_reason = None
        self.events = []
        self.store.handoff_failed.connect(lambda name, message: self.events.append((name, message)))

    def tearDown(self):
        self.temp.cleanup()

    def video(self, name="Clip.mp4", state="downloading", kind="video"):
        path = self.download / name
        path.write_bytes(b"clip")
        item = DownloadItem("https://cdn.example/clip.mp4", name, str(self.download), kind=kind, state=state)
        item.finalPath = str(path)
        self.store.items.append(item)
        return item

    def test_completed_standalone_video_moves_and_updates_record(self):
        item = self.video()
        self.store._handle_video_finish(item.id, None, item.finalPath)
        self.assertEqual(item.state, "completed")
        self.assertEqual(item.finalPath, str(self.drive / "Clip.mp4"))
        self.assertEqual(item.fileName, "Clip.mp4")
        self.assertEqual((self.drive / "Clip.mp4").read_bytes(), b"clip")
        self.assertFalse((self.download / "Clip.mp4").exists())
        self.assertEqual(self.events, [])

    def test_direct_video_file_completion_is_moved_too(self):
        item = DownloadItem("https://cdn.example/movie.mp4", "Movie.mp4", str(self.download), kind="file", state="downloading")
        item.totalBytes = 4
        Path(item.part_path).write_bytes(b"movi")
        self.store.items.append(item)
        self.store._handle_finish(item.id, None)
        self.assertEqual(item.finalPath, str(self.drive / "Movie.mp4"))
        self.assertEqual((self.drive / "Movie.mp4").read_bytes(), b"movi")

    def test_incomplete_failed_and_paused_videos_are_not_moved(self):
        failed = self.video("Failed.mp4")
        self.store._handle_video_finish(failed.id, Exception("HTTP 500"), None)
        paused = self.video("Paused.mp4", state="paused")
        self.store._handle_video_finish(paused.id, None, paused.finalPath)
        self.assertEqual(failed.state, "failed")
        self.assertEqual(paused.state, "paused")
        self.assertEqual(list(self.drive.iterdir()), [])

    def test_name_collision_never_overwrites_the_drive_file(self):
        (self.drive / "Clip.mp4").write_bytes(b"older")
        item = self.video()
        self.store._handle_video_finish(item.id, None, item.finalPath)
        self.assertEqual((self.drive / "Clip.mp4").read_bytes(), b"older")
        self.assertEqual(item.finalPath, str(self.drive / "Clip (2).mp4"))

    def test_save_failure_keeps_file_reports_error_and_retry_moves_it(self):
        item = self.video()
        self.store.save = lambda: False
        self.store._handle_video_finish(item.id, None, item.finalPath)
        self.assertEqual(item.state, "completed")
        self.assertEqual(item.finalPath, str(self.download / "Clip.mp4"))
        self.assertTrue((self.download / "Clip.mp4").is_file())
        self.assertEqual(list(self.drive.iterdir()), [])
        self.assertEqual(self.events[0][0], "Clip.mp4")
        self.assertIn("diske yazılamadı", self.events[0][1])
        self.assertTrue(self.store.handoff_pending(item))
        self.store.save = lambda: True
        self.store.hand_off_item(item)
        self.assertEqual(item.finalPath, str(self.drive / "Clip.mp4"))
        self.assertFalse(self.store.handoff_pending(item))

    def test_season_items_and_non_video_files_are_not_moved_by_the_store(self):
        season = self.video("Season.mp4")
        season.seasonKey = "job:1:video"
        self.store._handle_video_finish(season.id, None, season.finalPath)
        archive = self.video("archive.zip", state="completed", kind="file")
        self.store.hand_off_item(archive)
        self.assertEqual(season.finalPath, str(self.download / "Season.mp4"))
        self.assertEqual(archive.finalPath, str(self.download / "archive.zip"))
        self.assertEqual(list(self.drive.iterdir()), [])

    def test_animecix_episode_keeps_its_season_folder(self):
        from mcdm import animecix
        here = self.drive / "Amagi Brilliant Park" / "Sezon 1"   # downloaded into the handoff folder's tree: stays
        here.mkdir(parents=True)
        (here / "Amagi Brilliant Park - S01E01.mp4").write_bytes(b"x")
        inside = self.video("Amagi Brilliant Park - S01E01.mp4", state="completed")
        inside.finalPath, inside.headers = str(here / inside.fileName), {"Referer": animecix.TAU_REFERER}
        self.assertFalse(self.store.handoff_pending(inside))
        away = self.video("Amagi Brilliant Park - S01E02.mp4", state="completed")   # elsewhere: <Dizi>/Sezon N
        away.headers = {"Referer": animecix.TAU_REFERER}
        self.store.hand_off_item(away)
        self.assertEqual(away.finalPath, str(here / "Amagi Brilliant Park - S01E02.mp4"))

    def test_handoff_is_off_by_default(self):
        self.assertEqual(DEFAULTS["completedHandoffDirectory"], "")
        self.store.settings.completedHandoffDirectory = ""
        item = self.video()
        self.store._handle_video_finish(item.id, None, item.finalPath)
        self.assertEqual(item.finalPath, str(self.download / "Clip.mp4"))
        self.assertFalse(self.store.handoff_pending(item))


class SeasonHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.download = self.root / "download"; self.download.mkdir()
        self.drive = self.root / "drive"; self.drive.mkdir()
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.store = FakeSeasonStore()
        self.store.settings.completedHandoffDirectory = str(self.drive)
        self.queue = SeasonQueue(self.store)
        self.events = []
        self.queue.handoff_failed.connect(lambda name, message: self.events.append((name, message)))

    def tearDown(self):
        self.queue.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def start(self):
        descriptor = dict(url="https://anizium.co/watch/123?season=4&episode=1", title="Test Series", seasons=[4], client="client")
        self.queue.create(descriptor, [4], str(self.root), 0, "tur", False)
        task = self.queue.next("client")
        self.queue.capture(dict(**task, client="client", pageUrl=task["url"], episodes=[task["url"]],
                                availableHeights=[1080, 2160], selectedHeight=2160,
                                media={"video": dict(url="https://cdn.example/video.mp4", height=2160),
                                       "subtitle": dict(url="https://cdn.example/file.vtt")}))
        return self.queue.jobs[0]

    def finished_items(self, job, subtitle=True):
        ep = job["episodes"][0]
        movie = self.store.get(ep["ids"]["video"])
        sub = self.store.get(ep["ids"]["subtitle"])
        video = self.download / "Test Series - S04E01.mp4"
        video.write_bytes(b"video fixture")
        movie.state, movie.finalPath = "completed", str(video)
        if subtitle:
            srt = self.download / "subtitle-source.srt"
            srt.write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
            sub.state, sub.finalPath = "completed", str(srt)
        return ep, movie, sub

    def test_video_waits_for_subtitle_then_pair_moves_and_persists_new_paths(self):
        job = self.start()
        ep, movie, sub = self.finished_items(job, subtitle=False)
        self.queue.tick()
        self.assertEqual(job["state"], "downloading")
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        self.assertTrue((self.download / "Test Series - S04E01.mp4").is_file())
        sub.state, sub.finalPath = "completed", str(self.download / "subtitle-source.srt")
        (self.download / "subtitle-source.srt").write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
        self.queue.tick()
        target = self.drive / "Test Series" / "Sezon 4"
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["Test Series - S04E01.mp4", "Test Series - S04E01.srt"])
        self.assertEqual(movie.finalPath, str(target / "Test Series - S04E01.mp4"))
        self.assertEqual(sub.finalPath, str(target / "Test Series - S04E01.srt"))
        self.assertEqual(ep["sources"], {"video": movie.finalPath, "subtitle": sub.finalPath})
        self.assertTrue(ep["handedOff"])
        self.assertEqual(job["state"], "completed")
        self.assertFalse((self.download / "Test Series - S04E01.mp4").exists())
        saved = json.loads(self.queue.file.read_text(encoding="utf-8"))
        self.assertEqual(saved[0]["episodes"][0]["sources"]["video"], movie.finalPath)
        self.assertEqual(self.events, [])

    def test_startup_tick_resumes_paused_items_of_a_running_job(self):
        job = self.start()
        _, movie, _ = self.finished_items(job)
        movie.state = "paused"
        self.queue.tick()   # a fresh queue has restore_pending=True: the production startup resume
        self.assertEqual(movie.state, "downloading")
        self.assertEqual(job["state"], "downloading")

    def test_paused_or_failed_season_items_are_not_moved(self):
        job = self.start()
        _, movie, _ = self.finished_items(job)
        self.queue.restore_pending = False   # a running session, not startup: a paused item pauses the job
        movie.state = "paused"
        self.queue.tick()
        self.assertEqual(job["state"], "paused")
        movie.state, movie.errorMessage = "failed", "disk error"
        job["state"] = "downloading"
        self.queue.tick()
        self.assertEqual(job["state"], "failed")
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))

    def test_autosoftsub_job_is_never_moved(self):
        job = self.start()
        job["autoSoftsub"] = True
        self.finished_items(job)
        with patch.object(self.queue, "mux") as mux:
            self.queue.tick()
        mux.assert_called_once()
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        self.assertTrue((self.download / "Test Series - S04E01.mp4").is_file())

    def test_save_failure_keeps_both_files_completes_episode_and_retry_moves_pair(self):
        job = self.start()
        ep, movie, sub = self.finished_items(job)
        real_hand_off = handoff.hand_off

        def failing_persist(files, folder, commit):
            # Only the handoff's own store save fails; the subtitle rename before it has already been saved.
            self.store.saves_ok = False
            try:
                return real_hand_off(files, folder, commit)
            finally:
                self.store.saves_ok = True

        with patch("mcdm.seasons.hand_off", side_effect=failing_persist):
            self.queue.tick()
        video_src = self.download / "Test Series - S04E01.mp4"
        srt_src = self.download / "Test Series - S04E01.srt"
        self.assertEqual(job["state"], "completed")
        self.assertEqual(ep["state"], "completed")
        self.assertNotIn("handedOff", ep)
        self.assertTrue(video_src.is_file()); self.assertTrue(srt_src.is_file())
        self.assertEqual(movie.finalPath, str(video_src)); self.assertEqual(sub.finalPath, str(srt_src))
        self.assertEqual(ep["sources"], {"video": str(video_src), "subtitle": str(srt_src)})
        self.assertEqual(json.loads(self.queue.file.read_text(encoding="utf-8"))[0]["episodes"][0]["sources"]["video"], str(video_src))
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        self.assertEqual(len(self.events), 1)
        self.assertIn("diske yazılamadı", self.events[0][1])
        self.queue.action(job["id"], "handoff")
        target = self.drive / "Test Series" / "Sezon 4"
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["Test Series - S04E01.mp4", "Test Series - S04E01.srt"])
        self.assertTrue(ep["handedOff"])
        self.assertEqual(movie.finalPath, str(target / "Test Series - S04E01.mp4"))
        self.assertEqual(sub.finalPath, str(target / "Test Series - S04E01.srt"))
        self.assertFalse(video_src.exists()); self.assertFalse(srt_src.exists())
        self.assertEqual(len(self.events), 1)

    def test_manual_retry_never_moves_softsub_jobs(self):
        job = self.start()
        job["autoSoftsub"] = True
        self.finished_items(job)
        job["state"] = "completed"
        with self.assertRaisesRegex(ValueError, "Softsub"):
            self.queue.action(job["id"], "handoff")
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        self.assertTrue((self.download / "Test Series - S04E01.mp4").is_file())

    def test_disabled_handoff_keeps_season_files_and_retry_is_refused(self):
        job = self.start()
        self.store.settings.completedHandoffDirectory = ""
        ep, movie, _ = self.finished_items(job)
        self.queue.tick()
        self.assertNotIn("handedOff", ep)
        self.assertEqual(movie.finalPath, str(self.download / "Test Series - S04E01.mp4"))
        with self.assertRaisesRegex(ValueError, "Genel"):
            self.queue.action(job["id"], "handoff")

    def fail_while_handed_off(self, original_save):
        # Fails only the season-record write that would store the handoff (rollback saves still work).
        def save():
            if any(e.get("handedOff") for j in self.queue.jobs for e in j["episodes"]):
                raise OSError("Sezon kaydı diske yazılamadı.")
            original_save()
        return save

    def test_season_record_failure_rolls_back_and_keeps_both_files_then_retry_moves_pair(self):
        job = self.start()
        ep, movie, sub = self.finished_items(job)
        video_src = self.download / "Test Series - S04E01.mp4"
        srt_src = self.download / "Test Series - S04E01.srt"
        with patch.object(self.queue, "save", side_effect=self.fail_while_handed_off(self.queue.save)):
            self.queue.tick()
        self.assertEqual(job["state"], "completed")
        self.assertNotIn("handedOff", ep)
        self.assertEqual(movie.finalPath, str(video_src)); self.assertEqual(sub.finalPath, str(srt_src))
        self.assertEqual(ep["sources"], {"video": str(video_src), "subtitle": str(srt_src)})
        self.assertTrue(video_src.is_file()); self.assertTrue(srt_src.is_file())
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        saved = json.loads(self.queue.file.read_text(encoding="utf-8"))[0]["episodes"][0]
        self.assertNotIn("handedOff", saved)
        self.assertEqual(saved["sources"], {"video": str(video_src), "subtitle": str(srt_src)})
        self.assertEqual([m for _, m in self.events], ["Sezon kaydı diske yazılamadı."])
        self.queue.action(job["id"], "handoff")
        target = self.drive / "Test Series" / "Sezon 4"
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["Test Series - S04E01.mp4", "Test Series - S04E01.srt"])
        self.assertTrue(ep["handedOff"])
        self.assertFalse(video_src.exists()); self.assertFalse(srt_src.exists())

    def test_failed_rollback_then_restart_points_download_record_back_at_the_source(self):
        job = self.start()
        ep, movie, sub = self.finished_items(job)
        video_src = self.download / "Test Series - S04E01.mp4"
        # tick: subtitle rename save (ok), handoff store save (ok), rollback store save (fails).
        with patch.object(self.queue, "save", side_effect=self.fail_while_handed_off(self.queue.save)), \
                patch.object(self.store, "save", side_effect=[True, True, False]):
            self.queue.tick()
        self.assertEqual(len(self.events), 1)
        self.assertTrue(video_src.is_file())
        self.assertFalse(any(p.is_file() for p in self.drive.rglob("*")))
        self.assertNotIn("handedOff", ep)
        movie.finalPath = str(self.drive / "Test Series" / "Sezon 4" / "Test Series - S04E01.mp4")   # stale record after the failed rollback
        restarted = SeasonQueue(self.store)
        restarted.reconcile_sources()
        self.assertEqual(movie.finalPath, str(video_src))
        restarted.action(job["id"], "handoff")
        self.assertEqual(len(list((self.drive / "Test Series" / "Sezon 4").iterdir())), 2)
        restarted.shutdown()

    def test_source_cleanup_failure_reports_remaining_copies_and_is_never_moved_again(self):
        job = self.start()
        ep, movie, sub = self.finished_items(job)
        video_src = self.download / "Test Series - S04E01.mp4"
        real_remove = os.remove

        def stubborn(path):
            if path == str(video_src):
                raise PermissionError("locked by another program")
            return real_remove(path)

        with patch("mcdm.handoff.os.remove", side_effect=stubborn):
            self.queue.tick()
        self.assertEqual(len(self.events), 1)
        self.assertIn("eski kopya silinemedi", self.events[0][1])
        self.assertTrue(ep["handedOff"])
        self.assertTrue(video_src.is_file())
        target = self.drive / "Test Series" / "Sezon 4"
        self.queue.action(job["id"], "handoff")
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["Test Series - S04E01.mp4", "Test Series - S04E01.srt"])


class FakeSeasonStore:
    def __init__(self):
        self.items = []
        self.settings = SimpleNamespace(completedHandoffDirectory="")
        self.saves_ok = True

    def get(self, id_):
        return next((i for i in self.items if i.id == id_), None)

    def save(self):
        return self.saves_ok

    def add(self, req, **kw):
        item = DownloadItem(req.url, req.fileName, req.directory, kind=req.kind, state="paused",
                            seasonKey=req.seasonKey, requestedSegments=req.segments or 0)
        self.items.append(item)
        return item

    def resume(self, id_):
        self.get(id_).state = "downloading"

    def can_start_in(self, directory, need=0):
        return True   # disk guard: always room here (tested in test_disk_guard.py)


if __name__ == "__main__":
    unittest.main()
