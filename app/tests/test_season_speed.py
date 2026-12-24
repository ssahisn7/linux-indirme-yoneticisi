import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from mcdm.seasons import SPACE_RESERVE, SeasonQueue
from mcdm.ui.season_dialog import SeasonDialog
from test_season_limits import EPISODES, FakeStore, disk

MB = 1024 ** 2


class SeasonSpeedTests(unittest.TestCase):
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
        self.descriptor = dict(url=EPISODES[0], title="Test Series", seasons=[4], season=4, episodes=EPISODES, client="client")
        with disk(10 * SPACE_RESERVE):
            self.queue.create(self.descriptor, [4], str(self.root), 0, "tur", False)
        job = self.queue.jobs[0]
        task = self.queue.next("client")
        self.queue.capture(dict(**task, client="client", pageUrl=task["url"], episodes=EPISODES,
                                availableHeights=[1080, 2160], selectedHeight=2160,
                                media={"video": dict(url="https://cdn.example/video.mp4", height=2160),
                                       "subtitle": dict(url="https://cdn.example/file.vtt")}))
        self.episode = job["episodes"][0]
        self.video = self.store.get(self.episode["ids"]["video"])
        self.subtitle = self.store.get(self.episode["ids"]["subtitle"])
        self.video.state, self.video.totalBytes, self.video.receivedBytes, self.video.speed = "downloading", 100, 61, 45 * MB
        self.subtitle.state, self.subtitle.totalBytes = "completed", 0   # finished, byte count unknown
        self.episode["state"] = job["state"] = "downloading"
        self.dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)), self.descriptor)

    def tearDown(self):
        self.dialog.timer.stop()
        self.dialog.close()
        self.queue.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def details(self):
        self.dialog.refresh()
        return self.dialog.table.item(0, 2).text()

    def test_active_video_shows_speed_beside_percentage_and_completed_subtitle_reads_100(self):
        self.assertEqual(self.details(), "video: 61% · 45.0 MB/s | altyazı: 100%")

    def test_completed_subtitle_does_not_show_a_stale_speed(self):
        self.subtitle.speed = 3 * MB
        self.assertEqual(self.details(), "video: 61% · 45.0 MB/s | altyazı: 100%")

    def test_changing_item_speed_updates_the_display_on_refresh(self):
        self.video.speed = 2 * MB
        self.assertEqual(self.details(), "video: 61% · 2.0 MB/s | altyazı: 100%")
        self.video.speed = 10 * MB
        self.assertEqual(self.details(), "video: 61% · 10.0 MB/s | altyazı: 100%")

    def test_zero_speed_keeps_the_percentage_without_a_speed(self):
        self.video.speed = 0
        self.assertEqual(self.details(), "video: 61% | altyazı: 100%")

    def test_paused_item_shows_no_speed(self):
        self.video.state = "paused"
        self.assertEqual(self.details(), "video: 61% | altyazı: 100%")

    def test_missing_record_is_skipped(self):
        self.store.items.remove(self.subtitle)
        self.assertEqual(self.details(), "video: 61% · 45.0 MB/s")

    def test_non_downloading_episode_shows_no_cached_speed(self):
        self.episode["state"] = self.queue.jobs[0]["state"] = "paused"
        self.assertEqual(self.details(), "")


if __name__ == "__main__":
    unittest.main()
