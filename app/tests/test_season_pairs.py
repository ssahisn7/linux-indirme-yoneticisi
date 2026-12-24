import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from mcdm.handoff import pair_split
from mcdm.seasons import SPACE_RESERVE, SeasonQueue
from test_season_limits import FakeStore, disk

EPISODE = "https://anizium.co/watch/9?season=1&episode=1"


class PairNameTests(unittest.TestCase):
    def test_only_a_short_plain_extension_is_cut(self):
        self.assertEqual(pair_split("Dr. House - S01E01.mp4"), ("Dr. House - S01E01", ".mp4"))
        self.assertEqual(pair_split("Dr. House - S01E01"), ("Dr. House - S01E01", ""))
        self.assertEqual(pair_split("Show v1.2 - S01E04.srt"), ("Show v1.2 - S01E04", ".srt"))
        self.assertEqual(pair_split("Show - S01E04 (2).mp4"), ("Show - S01E04 (2)", ".mp4"))


class SubtitlePairTests(unittest.TestCase):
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
        self.store = FakeStore()
        self.queue = SeasonQueue(self.store)
        self.events = []
        self.queue.handoff_failed.connect(lambda name, message: self.events.append((name, message)))
        self.descriptor = dict(url=EPISODE, title="Dr. House", seasons=[1], season=1, episodes=[EPISODE], client="client")

    def tearDown(self):
        self.queue.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def start(self):
        with disk(10 * SPACE_RESERVE):
            self.queue.create(self.descriptor, [1], str(self.download), 0, "tur", False)
        task = self.queue.next("client")
        self.queue.capture(dict(**task, client="client", pageUrl=task["url"], episodes=[EPISODE],
                                availableHeights=[1080, 2160], selectedHeight=2160,
                                media={"video": dict(url="https://cdn.example/video.mp4", height=2160),
                                       "subtitle": dict(url="https://cdn.example/file.vtt")}))
        return self.queue.jobs[0]

    def complete(self, job, video_name, subtitle_name):
        ep = job["episodes"][0]
        video = self.download / video_name
        video.write_bytes(b"video fixture")
        sub = self.download / subtitle_name
        sub.write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
        for role, path in (("video", video), ("subtitle", sub)):
            item = self.store.get(ep["ids"][role])
            item.state, item.finalPath = "completed", str(path)
        return ep, video, sub

    def test_extensionless_video_gets_its_srt_next_to_the_full_name(self):
        # A platform without a usable MIME extension leaves "Dr. House - S01E01"; the SRT must not become "Dr.srt".
        job = self.start()
        ep, video, sub = self.complete(job, "Dr. House - S01E01", "subtitle-1.srt")
        self.queue.tick()
        target = self.download / "Dr. House - S01E01.srt"
        self.assertEqual(job["state"], "completed")
        self.assertTrue(target.is_file())
        self.assertFalse(sub.exists())
        self.assertEqual(ep["sources"], {"video": str(video), "subtitle": str(target)})
        self.assertFalse((self.download / "Dr.srt").exists())

    def test_dotted_title_pair_moves_to_drive_under_one_basename(self):
        self.store.settings.completedHandoffDirectory = str(self.drive)
        job = self.start()
        self.complete(job, "Dr. House - S01E01.mp4", "subtitle-1.srt")
        self.queue.tick()
        target = self.drive / "Dr. House" / "Sezon 1"
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["Dr. House - S01E01.mp4", "Dr. House - S01E01.srt"])
        self.assertEqual(list(self.download.iterdir()), [])
        self.assertEqual(self.events, [])

    def test_unrelated_srt_with_the_same_name_is_never_overwritten_and_resume_completes_the_pair(self):
        unrelated = self.download / "Dr. House - S01E01.srt"
        unrelated.write_text("unrelated", encoding="utf-8")
        job = self.start()
        ep, video, sub = self.complete(job, "Dr. House - S01E01.mp4", "subtitle-1.srt")
        self.queue.tick()
        self.assertEqual(job["state"], "failed")
        self.assertIn("üzerine yazılmadı", job["error"])
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "unrelated")
        self.assertTrue(video.is_file()); self.assertTrue(sub.is_file())
        self.assertNotIn("subtitleRename", ep)
        unrelated.rename(self.download / "moved-away.srt")   # the user resolves the collision
        self.queue.action(job["id"], "resume")
        self.queue.tick()
        self.assertEqual(job["state"], "completed")
        self.assertEqual(ep["sources"]["subtitle"], str(self.download / "Dr. House - S01E01.srt"))
        self.assertEqual((self.download / "moved-away.srt").read_text(encoding="utf-8"), "unrelated")

    def test_drive_name_collision_moves_the_whole_pair_to_the_next_free_name(self):
        self.store.settings.completedHandoffDirectory = str(self.drive)
        target = self.drive / "Dr. House" / "Sezon 1"
        target.mkdir(parents=True)
        (target / "Dr. House - S01E01.mp4").write_bytes(b"other episode")
        job = self.start()
        ep, _, _ = self.complete(job, "Dr. House - S01E01.mp4", "subtitle-1.srt")
        self.queue.tick()
        self.assertEqual(sorted(p.name for p in target.iterdir()),
                         ["Dr. House - S01E01 (2).mp4", "Dr. House - S01E01 (2).srt", "Dr. House - S01E01.mp4"])
        self.assertEqual((target / "Dr. House - S01E01.mp4").read_bytes(), b"other episode")
        self.assertEqual(ep["sources"], {"video": str(target / "Dr. House - S01E01 (2).mp4"),
                                         "subtitle": str(target / "Dr. House - S01E01 (2).srt")})


if __name__ == "__main__":
    unittest.main()
