import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
from mcdm.models import DownloadItem
from mcdm.seasons import DISK_FULL, SPACE_RESERVE, SeasonQueue, estimated_space
from mcdm.ui.season_dialog import SeasonDialog

EPISODES = [f"https://anizium.co/watch/123?season=4&episode={n}" for n in range(1, 6)]
LONG_EPISODES = [f"https://anizium.co/watch/123?season=4&episode={n}" for n in range(1, 81)]


class FakeStore:
    def __init__(self):
        self.items = []
        self.settings = SimpleNamespace(completedHandoffDirectory="")

    def get(self, id_):
        return next((i for i in self.items if i.id == id_), None)

    def save(self):
        return True

    def add(self, req, **kw):
        item = DownloadItem(req.url, req.fileName, req.directory, kind=req.kind, state="paused",
                            seasonKey=req.seasonKey, requestedSegments=req.segments or 0)
        self.items.append(item)
        return item

    def resume(self, id_):
        item = self.get(id_)
        if item.state in ("paused", "failed", "cancelled"):
            item.state = "downloading"

    def pause(self, id_):
        item = self.get(id_)
        if item.state != "completed":
            item.state = "paused"

    def remove(self, id_, delete_file=False):
        self.items.remove(self.get(id_))

    def cancel(self, id_):
        self.get(id_).state = "cancelled"

    def can_start_in(self, directory, need=0):
        return True   # disk guard: always room here (tested in test_disk_guard.py)


def disk(free):
    return patch("mcdm.seasons.shutil.disk_usage", return_value=SimpleNamespace(free=free))


class SeasonLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.store = FakeStore()
        self.queue = SeasonQueue(self.store)
        self.descriptor = dict(url=EPISODES[0], title="Test Series", seasons=[4, 5], season=4,
                               episodes=EPISODES, client="client")

    def tearDown(self):
        self.queue.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def create(self, limit=0, seasons=(4,), low=False, free=10 * SPACE_RESERVE, start=1, episodes=EPISODES):
        with disk(free):
            self.queue.create(dict(self.descriptor, episodes=episodes), list(seasons), str(self.root), 0, "tur", False,
                              episode_limit=limit, allow_low_space=low, start_episode=start)
        return self.queue.jobs

    def capture_next(self, episodes=EPISODES):
        task = self.queue.next("client")
        self.queue.capture(dict(**task, client="client", pageUrl=task["url"], episodes=episodes,
                                availableHeights=[1080, 2160], selectedHeight=2160,
                                media={"video": dict(url="https://cdn.example/video.mp4", height=2160),
                                       "subtitle": dict(url="https://cdn.example/file.vtt")}))
        return task["episode"]

    def finish(self, job, number):
        ep = next(e for e in job["episodes"] if e["number"] == number)
        video = self.root / f"Test Series - S04E{number:02d}.mp4"
        video.write_bytes(b"video fixture")
        srt = self.root / f"subtitle-{number}.srt"
        srt.write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
        for role, path in (("video", video), ("subtitle", srt)):
            item = self.store.get(ep["ids"][role])
            item.state, item.finalPath = "completed", str(path)
        self.queue.tick()
        return video

    def test_limit_keeps_first_episodes_and_stops_the_queue(self):
        job = self.create(limit=2)[0]
        for number in (1, 2):
            self.assertEqual(self.capture_next(), number)
            self.finish(job, number)
        self.assertEqual([e["number"] for e in job["episodes"]], [1, 2])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(len(self.store.items), 4)   # two episodes x (video + subtitle) only
        self.assertIsNone(self.queue.next("client"))
        self.assertEqual(json.loads(self.queue.file.read_text(encoding="utf-8"))[0]["episodeLimit"], 2)

    def test_zero_limit_keeps_every_episode(self):
        job = self.create(limit=0)[0]
        self.assertEqual(self.capture_next(), 1)
        self.assertEqual([e["number"] for e in job["episodes"]], [1, 2, 3, 4, 5])
        self.assertEqual(job["episodeLimit"], 0)

    def test_limit_is_stored_for_each_selected_season(self):
        jobs = self.create(limit=2, seasons=(4, 5))
        self.assertEqual([j["episodeLimit"] for j in jobs], [2, 2])

    def test_invalid_limit_is_rejected_before_any_job_is_added(self):
        for bad in (-1, 1000, True, "50", 2.0):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Bölüm limiti"):
                self.create(limit=bad)
        self.assertEqual(self.queue.jobs, [])

    def test_low_space_blocks_a_new_season_unless_the_user_accepts(self):
        with disk(SPACE_RESERVE - 1), self.assertRaisesRegex(ValueError, "disk uyarısını onaylayın"):
            self.queue.create(self.descriptor, [4], str(self.root), 0, "tur", False)
        self.assertEqual(self.queue.jobs, [])

    def test_accepted_low_space_creates_job_and_episode_starts_on_low_disk(self):
        job = self.create(limit=2, low=True, free=SPACE_RESERVE - 1)[0]
        self.assertTrue(job["lowSpaceAccepted"])
        with disk(SPACE_RESERVE - 1):
            self.assertEqual(self.capture_next(), 1)
        self.assertEqual(job["state"], "downloading")
        saved = json.loads(self.queue.file.read_text(encoding="utf-8"))[0]
        self.assertTrue(saved["lowSpaceAccepted"])
        self.assertEqual(saved["episodeLimit"], 2)

    def test_unaccepted_low_space_stops_episode_at_capture_before_any_download_starts(self):
        job = self.create()[0]
        with disk(SPACE_RESERVE - 1), self.assertRaisesRegex(ValueError, "yeterli boş alan"):
            self.capture_next()
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.store.items, [])
        self.assertEqual(job["episodes"][0]["ids"], {})

    def test_disk_full_keeps_completed_episode_and_resume_asks_for_browser_again(self):
        job = self.create(limit=2)[0]
        self.capture_next()
        first_video = self.finish(job, 1)
        self.capture_next()
        video = self.store.get(job["episodes"][1]["ids"]["video"])
        video.state, video.errorMessage = "failed", "[Errno 28] No space left on device"
        self.queue.tick()
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error"], DISK_FULL)
        self.assertEqual(job["episodes"][0]["state"], "completed")
        self.assertTrue(first_video.is_file())
        self.queue.action(job["id"], "resume")
        self.assertEqual(job["state"], "awaiting_browser")
        self.assertTrue(first_video.is_file())

    def test_default_start_is_episode_one_and_is_persisted(self):
        job = self.create(limit=2)[0]
        self.assertEqual(job["startEpisode"], 1)
        self.assertEqual(self.queue.next("client")["episode"], 1)
        self.assertEqual(json.loads(self.queue.file.read_text(encoding="utf-8"))[0]["startEpisode"], 1)

    def test_invalid_start_is_rejected_before_any_job_is_added(self):
        for bad in (-1, 0, 1000, True, "16", 16.0):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Başlangıç bölümü 1 ile 999"):
                self.create(start=bad)
        self.assertEqual(self.queue.jobs, [])

    def test_start_16_with_count_50_selects_16_to_65_and_asks_the_browser_for_16_first(self):
        job = self.create(limit=50, start=16, episodes=LONG_EPISODES)[0]
        task = self.queue.next("client")
        self.assertEqual(task["episode"], 16)
        self.assertTrue(task["url"].endswith("?season=4&episode=16"))
        self.assertEqual(self.capture_next(LONG_EPISODES), 16)
        self.assertEqual([e["number"] for e in job["episodes"]], list(range(16, 66)))
        self.assertEqual(self.store.items[0].fileName, "Test Series - S04E16")   # no renumbering

    def test_start_3_with_count_zero_selects_from_start_to_the_end(self):
        job = self.create(limit=0, start=3, episodes=LONG_EPISODES)[0]
        self.assertEqual(self.capture_next(LONG_EPISODES), 3)
        self.assertEqual([e["number"] for e in job["episodes"]], list(range(3, 81)))
        self.assertEqual(job["episodeLimit"], 0)

    def test_count_near_the_season_end_is_trimmed_naturally(self):
        job = self.create(limit=50, start=78, episodes=LONG_EPISODES)[0]
        self.assertEqual(self.capture_next(LONG_EPISODES), 78)
        self.assertEqual([e["number"] for e in job["episodes"]], [78, 79, 80])

    def test_start_beyond_a_known_season_end_is_rejected_before_the_job_is_created(self):
        with self.assertRaisesRegex(ValueError, "Başlangıç bölümü 81 bu sezonda yok; sezonda en fazla 80 bölüm var"):
            self.create(start=81, episodes=LONG_EPISODES)
        self.assertEqual(self.queue.jobs, [])

    def test_start_beyond_an_unknown_season_end_fails_the_job_cleanly_at_capture(self):
        job = self.create(start=81, episodes=[])[0]
        self.assertEqual(self.queue.next("client")["episode"], 81)
        with self.assertRaisesRegex(ValueError, "Başlangıç bölümü 81 bu sezonda yok"):
            self.capture_next(LONG_EPISODES)
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["episodes"], [])
        self.assertEqual(self.store.items, [])

    def test_start_and_count_survive_reload(self):
        self.create(limit=3, start=16, episodes=LONG_EPISODES)
        restored = SeasonQueue(self.store)
        try:
            self.assertEqual((restored.jobs[0]["startEpisode"], restored.jobs[0]["episodeLimit"]), (16, 3))
            self.assertEqual(restored.next("client")["episode"], 16)
        finally:
            restored.shutdown()

    def test_job_saved_before_the_start_field_defaults_to_episode_one_and_keeps_progress(self):
        job = self.create(limit=3, episodes=LONG_EPISODES)[0]
        self.capture_next(LONG_EPISODES)
        self.finish(job, 1)
        saved = json.loads(self.queue.file.read_text(encoding="utf-8"))
        for entry in saved:
            entry.pop("startEpisode")
        self.queue.file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        restored = SeasonQueue(self.store)
        try:
            old = restored.jobs[0]
            self.assertNotIn("startEpisode", old)
            self.assertEqual(old["episodes"][0]["state"], "completed")
            self.assertEqual(restored.next("client")["episode"], 2)
        finally:
            restored.shutdown()

    def test_resume_after_a_completed_selected_episode_starts_the_next_actual_episode(self):
        job = self.create(limit=3, start=16, episodes=LONG_EPISODES)[0]
        self.capture_next(LONG_EPISODES)
        self.finish(job, 16)
        self.queue.action(job["id"], "pause")
        self.queue.action(job["id"], "resume")
        self.assertEqual(job["state"], "awaiting_browser")
        self.assertEqual(self.queue.next("client")["episode"], 17)


class SeasonLimitDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.store = FakeStore()
        self.queue = SeasonQueue(self.store)
        self.descriptor = dict(url=EPISODES[0], title="Test Series", seasons=[4], season=4,
                               episodes=EPISODES, client="client")
        self.dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)), self.descriptor)

    def tearDown(self):
        self.dialog.close()
        self.queue.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def labels(self):
        return [label.text() for label in self.dialog.findChildren(QLabel)]

    def test_dialog_limit_bounds_count_estimate_and_states_its_scope(self):
        with disk(10 * SPACE_RESERVE):
            self.dialog.episode_limit.setValue(2)
            count, _, _ = self.dialog.update_capacity()
        self.assertEqual(count, 2)
        self.assertIn("ilk 2 bölüm", self.dialog.capacity.text())
        self.assertIn("Her seçili sezonda bölüm sayısı (başlangıç dahil):", self.labels())
        self.assertTrue(self.dialog.low_space.text().startswith("Disk alanı yetmese de devam et"))

    def test_dialog_start_defaults_to_one_and_is_bounded(self):
        self.assertEqual((self.dialog.start_episode.value(), self.dialog.start_episode.minimum(),
                          self.dialog.start_episode.maximum()), (1, 1, 999))
        self.assertIn("Başlangıç bölümü:", self.labels())

    def test_dialog_start_and_count_pass_to_the_queue_and_the_estimate_matches_the_range(self):
        descriptor = dict(self.descriptor, episodes=LONG_EPISODES, sampleSize=1024**3)
        dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)), descriptor)
        self.addCleanup(dialog.close)
        dialog.start_episode.setValue(16)
        dialog.episode_limit.setValue(50)
        with disk(100 * SPACE_RESERVE):
            count, required, _ = dialog.update_capacity()
            self.assertEqual((count, required), (50, estimated_space(50, 1024**3, False)))
            self.assertIn("16. bölümden itibaren ilk 50 bölüm", dialog.capacity.text())
            with patch("mcdm.ui.season_dialog.QMessageBox.question", return_value=QMessageBox.Yes):
                dialog.create(descriptor, QPushButton())
        job = self.queue.jobs[0]
        self.assertEqual((job["startEpisode"], job["episodeLimit"]), (16, 50))

    def test_dialog_shows_the_start_error_and_creates_no_job(self):
        descriptor = dict(self.descriptor, episodes=LONG_EPISODES)
        dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)), descriptor)
        self.addCleanup(dialog.close)
        dialog.start_episode.setValue(81)
        warnings = []
        with disk(100 * SPACE_RESERVE), \
                patch("mcdm.ui.season_dialog.QMessageBox.warning", side_effect=lambda *a: warnings.append(a)):
            dialog.create(descriptor, QPushButton())
        self.assertEqual(self.queue.jobs, [])
        self.assertIn("Başlangıç bölümü 81 bu sezonda yok", warnings[0][2])
        self.assertIn("Başlangıç bölümü 81", dialog.capacity.text())

    def test_dialog_blocks_low_disk_until_the_continue_checkbox_and_confirmation(self):
        warnings = []
        with disk(SPACE_RESERVE - 1), \
                patch("mcdm.ui.season_dialog.QMessageBox.warning", side_effect=lambda *a: warnings.append(a)), \
                patch("mcdm.ui.season_dialog.QMessageBox.question", return_value=QMessageBox.Yes) as question:
            self.dialog.episode_limit.setValue(2)
            self.dialog.create(self.descriptor, QPushButton())
            self.assertEqual(self.queue.jobs, [])
            self.assertEqual(len(warnings), 1)
            self.dialog.low_space.setChecked(True)
            self.dialog.create(self.descriptor, QPushButton())
        self.assertEqual(question.call_count, 1)
        self.assertEqual(len(self.queue.jobs), 1)
        self.assertTrue(self.queue.jobs[0]["lowSpaceAccepted"])
        self.assertEqual(self.queue.jobs[0]["episodeLimit"], 2)


if __name__ == "__main__":
    unittest.main()
