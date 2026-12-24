import errno
import os
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from mcdm.diskguard import GB, SUMMARY_EVERY, DiskGuard
from mcdm.models import DownloadItem
from mcdm.settings import Settings
from mcdm import store as store_module
from mcdm.store import DownloadStore

Usage = namedtuple("Usage", "total used free")


class DiskFixture(unittest.TestCase):
    """shutil.disk_usage reports self.free; guard messages are collected in self.logs instead of the journal."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.free = 25 * GB
        self.calls = 0
        self.logs = []

        def usage(path):
            self.calls += 1
            return Usage(171 * GB, 0, self.free)

        for target, fn in (("mcdm.diskguard.shutil.disk_usage", usage), ("mcdm.diskguard.log", self.logs.append)):
            p = patch(target, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)


class DiskGuardTests(DiskFixture):
    def setUp(self):
        super().setUp()
        self.guard = DiskGuard(SimpleNamespace())   # defaults: 20 / 40 / 5 GB, every 300 s

    def later(self, seconds=301):
        return self.guard.checked + seconds

    def stop_at(self, free):
        self.free = free
        self.assertFalse(self.guard.allows(self.root))
        self.assertTrue(self.guard.paused)
        # A Linux clock after ~4 h of uptime: an hour later it passes 2**14, so start + 3600 - start is not exact.
        self.guard.checked = self.guard.reported = 14000.123456789

    def test_25_gb_free_starts_a_download(self):
        self.assertTrue(self.guard.allows(self.root))
        self.assertFalse(self.guard.paused)
        self.assertEqual(self.logs, [])

    def test_19_gb_free_stops_new_downloads(self):
        self.stop_at(19 * GB)
        self.assertEqual(self.logs, ["DISK DURAKLAT: 19.0 GB boş (eşik 20 GB). Yeni indirmeler bekletiliyor."])

    def test_the_user_is_told_once_when_the_queue_stops_and_again_when_it_restarts(self):
        changes = []
        self.guard.on_change = lambda: changes.append(self.guard.paused)
        self.stop_at(8.5 * GB)
        self.assertIn("8.5 GB boş, en az 40 GB gerekli", self.guard.notice)
        self.free = 30 * GB
        self.guard.recheck(now=self.later())
        self.assertIn("30.0 GB boş", self.guard.notice)
        self.free = 41 * GB
        self.assertTrue(self.guard.recheck(now=self.later()))
        self.assertEqual((changes, self.guard.notice), ([True, False], ""))

    def test_levels_changed_in_settings_apply_at_once(self):
        self.stop_at(8.5 * GB)
        self.guard.reload(SimpleNamespace(diskStopGB=5, diskResumeGB=8))
        self.assertTrue(self.guard.recheck(now=14001))   # one second after stop_at: no 5-minute wait after a change

    def test_stopped_at_30_gb_still_waits(self):
        self.stop_at(19 * GB)
        self.free = 30 * GB
        self.assertFalse(self.guard.recheck(now=self.later()))
        self.assertTrue(self.guard.paused)
        self.assertFalse(self.guard.allows(self.root))

    def test_stopped_at_41_gb_resumes(self):
        self.stop_at(19 * GB)
        self.free = 41 * GB
        self.assertTrue(self.guard.recheck(now=self.later()))
        self.assertFalse(self.guard.paused)
        self.assertEqual(self.logs[-1], "DISK DEVAM: 41.0 GB boş (eşik 40 GB). İndirmeler sürüyor.")
        self.assertTrue(self.guard.allows(self.root))

    def test_22_gb_free_and_a_5_gb_file_does_not_start(self):
        self.free = 22 * GB
        self.assertFalse(self.guard.allows(self.root, need=5 * GB))
        self.assertTrue(self.guard.paused)
        self.assertIn("sıradaki dosya 5.0 GB", self.logs[-1])

    def test_bytes_that_running_downloads_still_write_count_as_used(self):
        self.free = 25 * GB
        self.assertFalse(self.guard.allows(self.root, reserved=6 * GB))   # 19 GB left once they finish
        self.assertIn("kalan 6.0 GB'ı düşüldü", self.logs[-1])

    def test_waiting_checks_the_disk_every_check_interval_only(self):
        self.stop_at(19 * GB)
        self.free, calls = 41 * GB, self.calls
        self.assertFalse(self.guard.recheck(now=self.later(299)))   # within 5 minutes: no disk check at all
        self.assertFalse(self.guard.allows(self.root))
        self.assertEqual(self.calls, calls)
        self.assertTrue(self.guard.recheck(now=self.later(300)))

    def test_waiting_logs_a_summary_at_most_every_30_minutes(self):
        self.stop_at(19 * GB)
        self.free, start = 30 * GB, self.guard.checked
        for minute in range(5, 66, 5):
            self.guard.recheck(now=start + minute * 61)   # checks a little past each mark, never exactly on one
        summaries = [m for m in self.logs if m.startswith("DISK BEKLE")]
        self.assertEqual(len(summaries), 2)   # at 30 and at 60 minutes, not at every check
        self.assertEqual(SUMMARY_EVERY, 30 * 60)

    def test_a_large_file_that_stopped_the_queue_must_fit_before_it_resumes(self):
        self.free = 40 * GB
        self.assertFalse(self.guard.allows(self.root, need=30 * GB))
        self.free = 45 * GB                           # above 40 GB, but the 30 GB file would leave 15 GB
        self.assertFalse(self.guard.recheck(now=self.later()))
        self.free = 51 * GB
        self.assertTrue(self.guard.recheck(now=self.later(602)))
        self.assertEqual(sum(m.startswith("DISK DEVAM") for m in self.logs), 1)   # no stop/start flapping

    def test_critical_level(self):
        self.free = 5 * GB - 1
        self.assertTrue(self.guard.critical(self.root))
        self.free = 5 * GB
        self.assertFalse(self.guard.critical(self.root))

    def test_resume_level_not_above_stop_level_falls_back_to_the_defaults_with_a_warning(self):
        guard = DiskGuard(SimpleNamespace(diskStopGB=30, diskResumeGB=30))
        self.assertEqual((guard.stop, guard.resume), (20 * GB, 40 * GB))
        self.assertIn("devam eşiği (30 GB) durdurma eşiğinden (30 GB) büyük olmalı", self.logs[-1])

    def test_bad_values_fall_back_to_their_defaults_with_a_warning(self):
        guard = DiskGuard(SimpleNamespace(diskStopGB="20", diskCriticalGB=-1, diskCheckSeconds=True, diskResumeGB=50))
        self.assertEqual((guard.stop, guard.resume, guard.critical_level, guard.every), (20 * GB, 50 * GB, 5 * GB, 300))
        self.assertEqual(len(self.logs), 3)

    def test_missing_download_folder_is_checked_on_its_existing_parent(self):
        self.assertTrue(self.guard.allows(self.root / "not" / "yet" / "made"))


class StoreDiskTests(DiskFixture):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        p = patch("mcdm.paths.data_dir", return_value=self.root)
        p.start()
        self.addCleanup(p.stop)
        settings = Settings()
        settings.downloadDirectory = str(self.root)
        self.store = DownloadStore(settings, None)
        self.addCleanup(self.store._timer.stop)
        self.addCleanup(self.store._save_timer.stop)
        self.started, self.stopped = [], []
        self.store._start_item = lambda item: (self.started.append(item.id), setattr(item, "state", "downloading"))

    def add(self, state="queued", total=-1, received=0):
        item = DownloadItem("https://example.com/file.bin", "file.bin", str(self.root), state=state)
        item.totalBytes, item.receivedBytes = total, received
        self.store.items.insert(0, item)   # newest first, as DownloadStore.add does
        if state in ("probing", "downloading"):
            self.store._downloaders[item.id] = SimpleNamespace(stop=lambda id_=item.id: self.stopped.append(id_))
        return item

    def test_queue_starts_nothing_below_the_stop_level(self):
        first, second = self.add(), self.add()
        self.free = 19 * GB
        self.store.pump_queue()
        self.assertEqual((self.started, first.state, second.state), ([], "queued", "queued"))
        self.free = 25 * GB
        self.store.pump_queue()   # stopped: only the periodic check ends the wait
        self.assertEqual(self.started, [])

    def test_queue_counts_known_sizes_of_running_and_next_downloads(self):
        self.add(state="downloading", total=10 * GB, received=4 * GB)   # still writes 6 GB
        waiting = self.add(total=5 * GB)
        self.free = 30 * GB                                              # 30 - 6 - 5 = 19 GB < 20 GB
        self.store.pump_queue()
        self.assertEqual((self.started, waiting.state), ([], "queued"))

    def test_mp4upload_gets_its_own_referer(self):
        from mcdm.store import NewDownloadRequest
        item = self.store.add(NewDownloadRequest(url="https://a1.mp4upload.com:183/d/x/video.mp4",
                                                 referer="http://127.0.0.1:8140/"), start=False, announce=False)
        self.assertEqual(item.headers["Referer"], "https://www.mp4upload.com/")

    def test_queue_starts_in_order_when_there_is_room(self):
        first, second = self.add(), self.add()
        self.store.pump_queue()
        self.assertEqual(self.started, [first.id, second.id])

    def test_critical_level_puts_running_downloads_back_in_line_with_their_partial_files(self):
        a, b = self.add(state="downloading", total=8 * GB, received=2 * GB), self.add(state="downloading")
        self.add()                                  # queued behind them
        Path(a.part_path).write_bytes(b"partial")
        self.free = 4 * GB
        self.store._check_disk()
        self.assertEqual((a.state, b.state), ("queued", "queued"))
        self.assertEqual(sorted(self.stopped), sorted([a.id, b.id]))
        self.assertEqual(Path(a.part_path).read_bytes(), b"partial")
        self.assertTrue(self.store.disk.paused)
        self.assertIn("DISK KRİTİK: 4.0 GB boş (kritik eşik 5 GB). Süren 2 indirme duraklatıldı", self.logs[-1])
        self.assertEqual(self.started, [])   # pausing them did not start anything queued

    def test_waiting_queue_starts_again_on_the_periodic_check_above_the_resume_level(self):
        item = self.add()
        self.free = 19 * GB
        self.store.pump_queue()
        self.free = 41 * GB
        self.store._check_disk()                   # within the check interval: still waiting
        self.assertEqual(self.started, [])
        self.store.disk.checked -= 301
        self.store._check_disk()
        self.assertEqual(self.started, [item.id])

    def test_tick_runs_the_disk_check_every_5_seconds(self):
        with patch.object(self.store, "_check_disk") as check:
            for _ in range(20):
                self.store._tick()
        self.assertEqual(check.call_count, 2)

    def test_download_list_is_rewritten_every_15_seconds_while_downloading(self):
        self.add(state="downloading")
        with patch.object(self.store, "save") as save, patch.object(self.store, "_check_disk"):
            for _ in range(60):   # 30 s of 500 ms ticks
                self.store._tick()
        self.assertEqual(save.call_count, 2)

    def test_idle_list_is_not_rewritten_by_the_timer(self):
        self.add(state="completed")
        with patch.object(self.store, "save") as save:
            for _ in range(60):
                self.store._tick()
        self.assertEqual(save.call_count, 0)

    def test_size_learned_when_connecting_that_does_not_fit_goes_back_in_line(self):
        item = self.add(state="probing")
        self.free = 22 * GB
        self.store._handle_probe(item.id, SimpleNamespace(total=5 * GB, supports_ranges=True, suggested_name=None,
                                                          final_url=None, content_type=None))
        self.assertEqual((item.state, item.totalBytes, self.stopped), ("queued", 5 * GB, [item.id]))
        self.assertIn("sıradaki dosya 5.0 GB", self.logs[-1])

    def test_full_disk_error_puts_the_download_back_in_line_with_its_partial_and_stops_the_queue(self):
        item, waiting = self.add(state="downloading", total=8 * GB, received=3 * GB), self.add()
        Path(item.part_path).write_bytes(b"partial")
        item.segments = ["kept"]
        self.store._handle_finish(item.id, OSError(errno.ENOSPC, "No space left on device"))
        self.assertEqual((item.state, item.errorMessage, item.segments), ("queued", None, ["kept"]))
        self.assertEqual(Path(item.part_path).read_bytes(), b"partial")
        self.assertTrue(self.store.disk.paused)            # waiting mode: resumes above the resume level
        self.assertEqual((self.started, waiting.state), ([], "queued"))
        self.assertIn("DISK DOLU: file.bin yazılamadı (Errno 28", self.logs[-1])
        self.free = 41 * GB
        self.store.disk.checked -= 301
        self.store._check_disk()
        self.assertEqual(self.started, [item.id, waiting.id])   # back in order, from its partial file

    def test_full_disk_reported_as_text_by_a_video_job_also_waits_instead_of_failing(self):
        item = self.add(state="downloading")
        item.kind, item.videoResume = "video", {"formats": ["137"], "streams": []}
        self.store._handle_video_finish(item.id, Exception("ERROR: [Errno 28] No space left on device"), None)
        self.assertEqual((item.state, item.videoResume["formats"]), ("queued", ["137"]))
        self.assertTrue(self.store.disk.paused)

    def test_other_errors_still_fail(self):
        item = self.add(state="downloading")
        self.store._handle_finish(item.id, OSError(errno.ECONNRESET, "Connection reset"))
        self.assertEqual(item.state, "failed")
        self.assertFalse(self.store.disk.paused)

    def test_a_preallocated_part_file_is_not_counted_twice(self):
        item = self.add(state="downloading", total=10 * GB, received=1 * GB)
        Path(item.part_path).write_bytes(b"x")
        real_stat = os.stat
        blocks = lambda path, *a, **k: SimpleNamespace(st_blocks=10 * GB // 512) if path == item.part_path else real_stat(path, *a, **k)
        with patch("mcdm.store.os.stat", side_effect=blocks):
            self.assertEqual(store_module.remaining(item), 0)   # fallocate already took the 10 GB from free space
        self.assertEqual(store_module.remaining(item), 9 * GB)  # no block count (Windows) or no part file: received

    def test_new_download_folder_takes_waiting_downloads_and_ends_the_wait_on_the_old_disk(self):
        fresh, started = self.add(), self.add(received=1 * GB)
        self.free = 4 * GB
        self.store.pump_queue()
        self.assertTrue(self.store.disk.paused)
        new = self.root / "D"
        self.store.settings.downloadDirectory = str(new)
        self.assertEqual((fresh.directory, started.directory), (str(new), str(self.root)))   # a partial stays put
        self.free = 41 * GB
        self.store._check_disk()                    # no 5-minute wait after the change
        self.assertFalse(self.store.disk.paused)

    def test_size_learned_when_connecting_that_fits_keeps_downloading(self):
        item = self.add(state="probing")
        self.store._handle_probe(item.id, SimpleNamespace(total=1 * GB, supports_ranges=True, suggested_name=None,
                                                          final_url=None, content_type=None))
        self.assertEqual((item.state, self.stopped), ("downloading", []))


if __name__ == "__main__":
    unittest.main()
