import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from mcdm.models import DownloadItem
from mcdm.seasons import (CAPTURE_WAIT, DISK_FULL, DISK_WAIT, FALLBACK_ERROR, SeasonQueue, active_episode, next_stage,
                          stage_target)

URL1, URL2, URL3, URL4 = (f"https://anizium.co/watch/123?season=4&episode={n}" for n in (1, 2, 3, 4))
MP4 = {720: "https://cdn.example/720p.original.mp4", 1080: "https://cdn.example/1080p.original.mp4",
       1440: "https://cdn.example/1440p.original.mp4", 2160: "https://cdn.example/2160p.original.mp4"}
HLS = "https://cdn.example/1080p-original/master.m3u8"
BETA = "https://cdn.example/beta-1080.original.mp4"   # a Beta address that never failed in this episode
PROBE_1080 = {"format": {"format_name": "mov,mp4", "duration": "100"},
              "streams": [{"codec_type": "video", "height": 1080}, {"codec_type": "audio"}]}
PROBE_1440 = {"format": PROBE_1080["format"], "streams": [{"codec_type": "video", "height": 1440}, {"codec_type": "audio"}]}
FAILS = {"direct": "Sunucu HTTP 503 döndürdü", "direct1080": "IncompleteRead(1024 bytes read)",
         "hls": "A video fragment was skipped; the file is not treated as complete."}


class Store:
    room = True   # what the disk guard answers (see test_disk_guard.py)

    def __init__(self):
        self.items = []
        self.settings = SimpleNamespace(completedHandoffDirectory="")
    def get(self, id_):
        return next((i for i in self.items if i.id == id_), None)
    def save(self):
        pass
    def add(self, req, **kw):
        item = DownloadItem(req.url, req.fileName, req.directory, kind=req.kind, state="paused", seasonKey=req.seasonKey,
                            requestedSegments=req.segments or 0)
        self.items.append(item)
        return item
    def resume(self, id_):
        self.get(id_).state = "downloading"
    def pause(self, id_):
        self.get(id_).state = "paused"
    def remove(self, id_, delete_file=False):
        self.items.remove(self.get(id_))
    def cancel(self, id_):
        self.get(id_).state = "cancelled"
    def can_start_in(self, directory, need=0):
        return self.room


class StageRules(unittest.TestCase):
    def test_stage_plan_follows_the_user_order_once(self):
        self.assertEqual(next_stage("direct", 2160), "direct1440")   # 4K -> 2K -> 1080p MP4 -> HLS -> Beta
        self.assertEqual(next_stage("direct1440", 2160), "direct1080")
        self.assertEqual(next_stage("direct", 2160, [720, 1080, 2160]), "direct1080")   # no 2K in the player: not waited for
        self.assertEqual(next_stage("direct", 1440), "direct1080")   # identical 2K retry is skipped
        self.assertEqual(next_stage("direct", 1080), "hls")   # identical 1080p MP4 retry is skipped
        self.assertEqual(next_stage("direct", 720), "hls")
        self.assertEqual(next_stage("direct1080", 2160), "hls")
        self.assertEqual(next_stage("hls", 2160), "beta")
        self.assertIsNone(next_stage("beta", 2160))
        self.assertEqual((stage_target("direct1440", 2160), stage_target("direct1080", 2160), stage_target("hls", 2160)),
                         (1440, 1080, 1080))
        self.assertEqual((stage_target("hls", 720), stage_target("beta", 720)), (720, 720))
        self.assertEqual(stage_target("direct", 2160), 0)

    def test_only_real_download_failures_match_fallback(self):
        for message in ("Sunucu HTTP 503 döndürdü", "HTTP Error 404: Not Found", "IncompleteRead(0 bytes read)",
                        "Bir video parçası atlandı; dosya tamamlanmış sayılmadı.", FAILS["hls"],
                        "Connection reset by peer", "timed out"):
            with self.subTest(message=message):
                self.assertTrue(FALLBACK_ERROR.search(message))
        for message in ("No space left on device", DISK_FULL, "Permission denied"):
            with self.subTest(message=message):
                self.assertIsNone(FALLBACK_ERROR.search(message))


class FallbackStages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch("mcdm.seasons.paths.data_dir", return_value=self.root)
        self.paths.start()
        self.store = Store()
        self.queues = []
        self.queue = self.open_queue()
        self.episodes = [URL1, URL2]
        self.d = dict(url=URL1, title="Test Series", seasons=[4], client="client", season=4, episodes=self.episodes)

    def tearDown(self):
        for q in self.queues:
            q.shutdown()
        self.paths.stop()
        self.temp.cleanup()

    def open_queue(self):
        queue = SeasonQueue(self.store)
        self.queues.append(queue)
        return queue

    def start(self, height=0):
        self.queue.create(self.d, [4], str(self.root), height, "tur", False)
        return self.queue.next("client")

    def capture(self, task, url, height, heights=(1080, 2160), server=1, beta=False, page=URL1, queue=None):
        return (queue or self.queue).capture(dict(
            id=task["id"], token=task["token"], client="client", pageUrl=page, episodes=list(self.episodes),
            stage=task["stage"], attempt=task["attempt"], availableHeights=list(heights), selectedHeight=height,
            playerServer=server, playerBeta=beta,
            media={"video": {"url": url, "height": height}, "subtitle": {"url": "https://cdn.example/file.vtt"}}))

    def current_ep(self):
        return active_episode(self.queue.current())

    def fail_video(self, message):
        item = self.store.get(self.current_ep()["ids"]["video"])
        item.state, item.errorMessage = "failed", message
        self.queue.tick()

    def complete_subtitle(self):
        sub = self.store.get(self.current_ep()["ids"]["subtitle"])
        path = self.root / "Test Series - S04E01.srt"
        path.write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
        sub.state, sub.finalPath, sub.fileName = "completed", str(path), path.name

    def complete_episode(self, number):
        """Finishes the current episode's video and subtitle on disk and lets the queue take the next step."""
        ep = self.current_ep()
        for role, suffix in (("video", " [2160p.original].mp4"), ("subtitle", ".srt")):
            item = self.store.get(ep["ids"][role])
            path = self.root / f"Test Series - S04E{number:02d}{suffix}"
            path.write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n" if role == "subtitle" else "video", encoding="utf-8")
            item.state, item.finalPath, item.fileName = "completed", str(path), path.name
        self.queue.tick()

    def wait_out(self):
        """The extension keeps polling but no capture arrives for longer than the capture wait."""
        self.queue.next("client")
        self.queue.jobs[0]["seen"] -= CAPTURE_WAIT + 1
        self.queue.tick()

    def reach(self, stage):
        """Runs the real chain with real failures until the next stage to try is `stage`."""
        task = self.start()
        while task["stage"] != stage:
            current = task["stage"]
            if current == "direct":
                self.capture(task, MP4[2160], 2160)
            elif current == "direct1080":
                self.capture(task, MP4[1080], 1080)
            else:
                self.capture(task, HLS, 1080, server=2)
            self.fail_video(FAILS[current])
            task = self.queue.next("client")
        return task

    def test_chain_without_2k_goes_4k_1080_hls_beta_then_skips_the_episode(self):
        task = self.start()
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("direct", 0, 0))
        self.capture(task, MP4[2160], 2160, heights=(720, 1080, 2160))
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("direct1080", 1080, 1080))
        self.capture(task, MP4[1080], 1080, heights=(720, 1080, 2160))
        self.fail_video(FAILS["direct1080"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"]), ("hls", 1080))
        with self.assertRaisesRegex(ValueError, "HLS"):
            self.capture(task, MP4[1080], 1080, server=2)
        self.capture(task, HLS, 1080, server=2)
        self.fail_video(FAILS["hls"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"]), ("beta", 1080))
        with self.assertRaisesRegex(ValueError, "Beta"):
            self.capture(task, MP4[1080], 1080)
        self.capture(task, BETA, 1080, beta=True)
        self.fail_video(FAILS["direct"])
        ep = self.queue.jobs[0]["episodes"][0]
        self.assertEqual(ep["state"], "skipped")   # the season goes on; this episode is retried at the end
        self.assertIn("son kaynak (Beta)", ep["skipReason"])
        self.assertEqual(self.queue.next("client")["episode"], 2)
        self.assertEqual(len(ep["failedIds"]), 4)   # 4K, 1080p, HLS and the Beta try
        self.assertEqual(len([i for i in self.store.items if i.kind == "file"]), 1)

    def test_player_with_2k_goes_4k_then_2k_then_1080p_mp4(self):
        task = self.start()
        self.capture(task, MP4[2160], 2160, heights=(1080, 1440, 2160))
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("direct1440", 1440, 1440))
        with self.assertRaisesRegex(ValueError, "1440p"):   # the 2K stage is an MP4 of the same source, never HLS
            self.capture(task, "https://cdn.example/1440p-original/master.m3u8", 1440, heights=(1080, 1440, 2160))
        self.capture(task, MP4[1440], 1440, heights=(1080, 1440, 2160))
        self.assertTrue(self.store.get(self.current_ep()["ids"]["video"]).seasonKey.endswith(":1440"))
        self.fail_video(FAILS["direct1080"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"]), ("direct1080", 1080))

    def test_disk_wait_hands_out_no_capture_and_never_counts_as_a_missed_capture(self):
        self.capture(self.start(), MP4[2160], 2160)
        self.complete_episode(1)                          # episode 2 now waits for the browser
        job, task = self.queue.jobs[0], self.queue.next("client")
        self.store.room = False                           # the store's disk guard stopped new downloads
        self.assertIsNone(self.queue.next("client"))      # no fresh links that would expire in the queue
        count = len(self.store.items)
        with self.assertRaisesRegex(ValueError, "Diskte yer bekleniyor"):
            self.capture(task, MP4[2160], 2160, page=URL2)   # a capture already in flight starts nothing
        self.assertEqual(len(self.store.items), count)
        job["seen"] -= CAPTURE_WAIT + 1                    # longer than the capture wait, polls still fresh
        self.queue.tick()
        ep = self.current_ep()
        self.assertEqual((ep["number"], ep["state"], ep.get("stage", "direct"), job["error"]), (2, "waiting", "direct", DISK_WAIT))
        self.store.room = True                            # space is back: the capture wait starts from now
        self.queue.tick()
        self.assertEqual((job["error"], self.current_ep()["state"]), ("", "waiting"))
        self.assertEqual(self.queue.next("client")["episode"], 2)

    def test_beta_that_never_shows_up_skips_the_episode_only_while_the_extension_polls(self):
        from mcdm.ui.season_dialog import SeasonDialog
        task = self.reach("beta")
        job = self.queue.jobs[0]
        self.queue.polled.clear()
        job["seen"] -= CAPTURE_WAIT + 1
        self.queue.tick()   # no poll: the browser may be closed, so nothing is skipped
        self.assertNotEqual(job["episodes"][0]["state"], "skipped")
        self.wait_out()
        ep = job["episodes"][0]
        self.assertEqual(ep["state"], "skipped")
        self.assertIn("Beta kaynağı 5 dakikada yakalanamadı", ep["skipReason"])
        self.assertEqual((self.queue.next("client")["episode"], job["state"]), (2, "awaiting_browser"))
        dialog = SeasonDialog(self.queue, SimpleNamespace(downloadDirectory=str(self.root)))
        try:
            self.assertEqual(dialog.table.item(0, 1).text(), "Atlandı (en sonda tekrar denenecek)")
            self.assertIn("Beta kaynağı", dialog.table.item(0, 2).text())
            self.assertEqual(dialog.table.item(1, 1).text(), "Tarayıcı / medya bekleniyor")
        finally:
            dialog.close()

    def test_skipped_episode_is_retried_once_at_the_end_from_the_first_quality_then_fails(self):
        task = self.reach("beta")
        first_4k = self.current_ep()["failedIds"][0]   # the original 2160p attempt; its .part files are kept
        self.capture(task, BETA, 1080, beta=True)
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.assertEqual((task["episode"], task["stage"]), (2, "direct"))
        self.capture(task, MP4[2160], 2160, page=URL2)
        self.complete_episode(2)
        task = self.queue.next("client")   # round 1 is over: episode 1 once more from the first quality
        self.assertEqual((task["episode"], task["stage"], task["exactHeight"], task["avoid"]), (1, "direct", 0, []))
        self.assertTrue(task["attempt"])
        self.capture(task, MP4[2160], 2160)
        self.assertEqual(self.current_ep()["ids"]["video"], first_4k)   # the same record resumes its kept partial download
        self.fail_video(FAILS["direct"])
        for stage, url, server, beta in (("direct1080", MP4[1080], 1, False), ("hls", HLS, 2, False), ("beta", BETA, 1, True)):
            task = self.queue.next("client")
            self.assertEqual((task["episode"], task["stage"]), (1, stage))
            self.capture(task, url, 1080, server=server, beta=beta)
            self.fail_video(FAILS["hls"] if stage == "hls" else FAILS["direct"])
        job = self.queue.jobs[0]
        self.assertEqual([e["state"] for e in job["episodes"]], ["failed", "completed"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("1 bölüm indirilemedi (1)", job["error"])
        self.assertIsNone(self.queue.next("client"))
        self.assertIsNotNone(self.store.get(first_4k))
        self.queue.action(job["id"], "resume")   # the user's own retry of the failed episode
        self.assertEqual((job["state"], self.queue.next("client")["episode"]), ("awaiting_browser", 1))

    def test_retry_round_success_drops_every_failed_try_of_the_episode(self):
        task = self.reach("beta")
        first_4k = self.current_ep()["failedIds"][0]
        tries = list(self.current_ep()["failedIds"])
        self.capture(task, BETA, 1080, beta=True)
        beta = self.current_ep()["ids"]["video"]
        self.fail_video(FAILS["direct"])
        self.capture(self.queue.next("client"), MP4[2160], 2160, page=URL2)
        self.complete_episode(2)
        self.capture(self.queue.next("client"), MP4[2160], 2160)   # the retry: the same 4K record resumes and finishes
        self.complete_episode(1)
        self.assertEqual([e["state"] for e in self.queue.jobs[0]["episodes"]], ["completed", "completed"])
        self.assertEqual(self.store.get(first_4k).state, "completed")
        self.assertEqual([self.store.get(i) for i in tries[1:] + [beta]], [None, None, None])

    def test_disk_full_season_resumes_by_itself_once_space_is_back(self):
        self.start()
        job = self.queue.jobs[0]
        job["state"], job["error"] = "failed", DISK_FULL
        self.store.settings.seasonDiskRetryMinutes = 15
        roomy, full = SimpleNamespace(free=100 * 1024**3), SimpleNamespace(free=1024**3)
        with patch("mcdm.seasons.shutil.disk_usage", return_value=roomy):
            self.queue.tick()   # the interval starts now: nothing is checked yet
            self.assertEqual(job["state"], "failed")
            self.queue.disk_checked[job["id"]] -= 15 * 60 + 1
            with patch("mcdm.seasons.shutil.disk_usage", return_value=full):
                self.queue.tick()   # still no room: it waits for the next interval
            self.assertEqual(job["state"], "failed")
            self.store.settings.seasonDiskRetryMinutes = 0
            self.queue.disk_checked[job["id"]] = 0
            self.queue.tick()   # 0 = off
            self.assertEqual(job["state"], "failed")
            self.store.settings.seasonDiskRetryMinutes = 15
            self.queue.tick()
            self.queue.disk_checked[job["id"]] -= 15 * 60 + 1
            self.queue.tick()
        self.assertEqual((job["state"], job["error"]), ("awaiting_browser", ""))

    def test_three_skips_in_a_row_pause_the_season_and_resume_goes_on(self):
        self.episodes += [URL3, URL4]
        task = self.start()
        with self.assertRaisesRegex(ValueError, "kalite"):   # a refused capture still brings the episode list
            self.capture(task, MP4[720], 720)
        job = self.queue.jobs[0]
        for number in (1, 2, 3):
            self.assertEqual(self.queue.next("client")["episode"], number)
            self.wait_out()
        self.assertEqual([e["state"] for e in job["episodes"]], ["skipped", "skipped", "skipped", "waiting"])
        self.assertEqual(job["state"], "paused")
        self.assertIn("Art arda 3 bölüm", job["error"])
        self.queue.action(job["id"], "resume")
        self.assertEqual((job["state"], job["skipStreak"]), ("awaiting_browser", 0))
        self.assertEqual(self.queue.next("client")["episode"], 4)

    def test_1080_success_never_starts_hls_and_next_episode_starts_at_first_quality(self):
        task = self.reach("direct1080")
        self.capture(task, MP4[1080], 1080)
        video = self.store.get(self.current_ep()["ids"]["video"])
        self.assertEqual(video.seasonKey, f"{self.queue.jobs[0]['id']}:1:video:1080")
        video.state, video.finalPath = "completed", str(self.root / "Test Series - S04E01 [1080p.original].mp4")
        Path(video.finalPath).write_bytes(b"video 1080")
        self.complete_subtitle()
        with patch("mcdm.seasons.probe", return_value=PROBE_1080):
            self.queue.tick()
        self.assertEqual(self.queue.jobs[0]["episodes"][0]["state"], "completed")
        self.assertFalse(any(i.seasonKey.endswith(":alternative") for i in self.store.items))
        # The 1080p drop belonged to episode 1: episode 2 starts again from the first (highest) quality.
        task = self.queue.next("client")
        self.assertEqual((task["episode"], task["stage"], task["exactHeight"], task["height"], task["attempt"], task["avoid"]),
                         (2, "direct", 0, 0, "", []))
        self.capture(task, MP4[2160], 2160, page=URL2)
        self.assertEqual(self.store.get(self.current_ep()["ids"]["video"]).seasonKey, f"{self.queue.jobs[0]['id']}:2:video")

    def test_original_1080_or_lower_skips_identical_1080_retry(self):
        task = self.start(1080)   # the job's cap is 1080, so the player's highest allowed 1080 is the original
        self.capture(task, MP4[1080], 1080)
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"]), ("hls", 1080))

    def test_player_max_below_cap_keeps_hls_at_that_original(self):
        # Job cap 1080 but the player's highest is 720: the original is 720, so no 1080p stage and HLS stays at 720.
        task = self.start(1080)
        self.capture(task, MP4[720], 720, heights=(480, 720))
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("hls", 720, 720))
        # Only 720p exists: a 1080p claim is refused, and the remaining sources stay at 720p, never above it.
        with self.assertRaisesRegex(ValueError, "720p"):
            self.capture(task, "https://cdn.example/alt/master.m3u8", 1080, heights=(480, 720), server=2)
        self.capture(task, "https://cdn.example/720p-original/master.m3u8", 720, heights=(480, 720), server=2)
        self.fail_video(FAILS["hls"])
        task = self.queue.next("client")
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("beta", 720, 720))

    def test_stage_and_attempt_survive_restart_and_failed_item_is_not_reused(self):
        task = self.start()
        self.capture(task, MP4[2160], 2160)
        failed = self.store.get(self.current_ep()["ids"]["video"])
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        restored = self.open_queue()
        again = restored.next("client")
        self.assertEqual((again["stage"], again["attempt"]), ("direct1080", task["attempt"]))
        self.assertNotIn("video", restored.jobs[0]["episodes"][0]["ids"])
        with self.assertRaisesRegex(ValueError, "aşaması"):
            self.capture(dict(task, stage="direct", attempt=""), MP4[1080], 1080, queue=restored)
        # A late reply of the right stage but an older attempt id is ignored too and starts no download.
        with self.assertRaisesRegex(ValueError, "aşaması"):
            self.capture(dict(again, attempt="older-attempt"), MP4[1080], 1080, queue=restored)
        self.assertNotIn("video", restored.jobs[0]["episodes"][0]["ids"])
        self.capture(again, MP4[1080], 1080, queue=restored)
        new = self.store.get(restored.jobs[0]["episodes"][0]["ids"]["video"])
        self.assertNotEqual(new.id, failed.id)
        self.assertTrue(new.seasonKey.endswith(":1080"))

    def test_disk_full_keeps_current_stage_and_fails_visibly(self):
        task = self.start()
        self.capture(task, MP4[2160], 2160)
        self.fail_video("No space left on device")
        job = self.queue.jobs[0]
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error"], DISK_FULL)
        self.assertEqual(job["episodes"][0].get("stage", "direct"), "direct")
        self.assertNotIn("failedIds", job["episodes"][0])

    def test_beta_unavailable_waits_and_never_reports_success(self):
        task = self.reach("beta")
        with self.assertRaisesRegex(ValueError, "Beta"):
            self.capture(task, MP4[1080], 1080)
        self.queue.tick()
        job = self.queue.jobs[0]
        self.assertEqual(job["state"], "awaiting_browser")
        self.assertFalse(any(i.seasonKey.endswith(":beta") for i in self.store.items))
        self.assertIsNotNone(self.queue.next("client"))

    def test_fallback_pair_renames_reused_subtitle_and_keeps_old_partial(self):
        task = self.start()
        self.capture(task, MP4[2160], 2160)
        old = self.store.get(self.current_ep()["ids"]["video"])
        partial = self.root / "Test Series - S04E01 [2160p.original].mp4"
        partial.write_bytes(b"partial 2160")
        old.finalPath = str(partial)
        self.complete_subtitle()
        subtitle_id = self.current_ep()["ids"]["subtitle"]
        self.fail_video(FAILS["direct"])
        task = self.queue.next("client")
        self.capture(task, MP4[1080], 1080)
        self.assertEqual(self.current_ep()["ids"]["subtitle"], subtitle_id)
        video = self.store.get(self.current_ep()["ids"]["video"])
        new = self.root / "Test Series - S04E01 [1080p.original].mp4"
        new.write_bytes(b"video 1080")
        video.state, video.finalPath = "completed", str(new)
        with patch("mcdm.seasons.probe", return_value=PROBE_1080):
            self.queue.tick()
        target = new.with_suffix(".srt")
        ep = self.queue.jobs[0]["episodes"][0]
        self.assertEqual(self.store.get(subtitle_id).finalPath, str(target))
        self.assertTrue(target.is_file())
        self.assertFalse((self.root / "Test Series - S04E01.srt").exists())
        self.assertEqual(ep["sources"]["subtitle"], str(target))
        self.assertIsNone(self.store.get(old.id))  # a verified copy exists: the failed try leaves the list (its .part with it)
        self.assertTrue(partial.exists())

    def test_completed_episode_and_its_records_are_untouched(self):
        task = self.start()
        self.capture(task, MP4[2160], 2160)
        first = self.queue.jobs[0]["episodes"][0]
        for item in self.store.items:
            item.state = "completed"
        self.queue.finish_episode(self.queue.jobs[0], first)   # the real completion path: episode done, job waits for the next one
        before = json.dumps(first, sort_keys=True), [(i.id, i.state, i.finalPath) for i in self.store.items]
        task = self.queue.next("client")
        self.assertEqual(task["episode"], 2)
        self.capture(task, MP4[2160], 2160, page=URL2)
        self.fail_video(FAILS["direct"])
        self.assertEqual(self.queue.next("client")["stage"], "direct1080")
        self.assertEqual(json.dumps(first, sort_keys=True), before[0])
        self.assertEqual([(i.id, i.state, i.finalPath) for i in self.store.items][:2], before[1])

    def test_legacy_failed_same_quality_hls_goes_to_2k_on_load_and_to_1080_when_2k_never_shows_up(self):
        job_id = "legacy-job"
        failed_mp4 = DownloadItem(MP4[2160], "a.mp4", str(self.root), kind="video", state="failed",
                                  seasonKey=f"{job_id}:1:video", errorMessage="HTTP 503")
        failed_hls = DownloadItem(HLS, "b.mp4", str(self.root), kind="video", state="failed",
                                  seasonKey=f"{job_id}:1:video:alternative", errorMessage=FAILS["hls"])
        sub = DownloadItem("https://cdn.example/file.vtt", "x.srt", str(self.root), kind="file", state="completed",
                           seasonKey=f"{job_id}:1:subtitle")
        self.store.items += [failed_mp4, failed_hls, sub]
        ep = dict(number=1, state="waiting", ids={"video": failed_hls.id, "subtitle": sub.id}, output="",
                  alternative=True, failedVideoId=failed_mp4.id, minimumHeight=2160)
        job = dict(id=job_id, client="client", path="/watch/123", title="Test Series", season=4, height=0, language="tur",
                   root=str(self.root / "Test Series" / "Sezon 4"), autoSoftsub=False, connectionMode="auto",
                   episodeLimit=0, startEpisode=1, lowSpaceAccepted=False, state="awaiting_browser",
                   error="MP4 aktarımı hata verdi", episodes=[ep], seen=0, token="tok")
        (self.root / "seasons.json").write_text(json.dumps([job]), encoding="utf-8")
        restored = self.open_queue()
        ep = restored.jobs[0]["episodes"][0]
        self.assertEqual((ep["stage"], ep["target"]), ("direct1440", 1440))
        self.assertEqual(ep["failedIds"], [failed_mp4.id, failed_hls.id])
        self.assertNotIn("video", ep["ids"])
        self.assertEqual(ep["ids"]["subtitle"], sub.id)
        self.assertFalse({"alternative", "minimumHeight", "failedVideoId"} & set(ep))
        task = restored.next("client")
        self.assertEqual((task["stage"], task["exactHeight"], task["height"]), ("direct1440", 1440, 1440))
        self.assertEqual(restored.jobs[0]["state"], "awaiting_browser")
        self.assertEqual(json.loads((self.root / "seasons.json").read_text())[0]["episodes"][0]["stage"], "direct1440")
        # The old record does not know the player's list: a 2K that never shows up drops to 1080p, the episode is kept.
        restored.jobs[0]["seen"] -= CAPTURE_WAIT + 1
        restored.tick()
        task = restored.next("client")
        self.assertEqual((task["episode"], task["stage"], task["exactHeight"]), (1, "direct1080", 1080))
        self.assertNotIn("skipReason", restored.jobs[0]["episodes"][0])

    def test_legacy_inprogress_hls_keeps_its_item_and_stage(self):
        job_id = "legacy-live"
        live = DownloadItem(HLS, "b.mp4", str(self.root), kind="video", state="downloading",
                            seasonKey=f"{job_id}:1:video:alternative")
        sub = DownloadItem("https://cdn.example/file.vtt", "x.srt", str(self.root), kind="file", state="completed",
                           seasonKey=f"{job_id}:1:subtitle")
        self.store.items += [live, sub]
        ep = dict(number=1, state="downloading", ids={"video": live.id, "subtitle": sub.id}, output="",
                  alternative=True, minimumHeight=2160)
        job = dict(id=job_id, client="client", path="/watch/123", title="Test Series", season=4, height=0, language="tur",
                   root=str(self.root), autoSoftsub=False, connectionMode="auto", episodeLimit=0, startEpisode=1,
                   lowSpaceAccepted=False, state="downloading", error="", episodes=[ep], seen=0, token="tok")
        (self.root / "seasons.json").write_text(json.dumps([job]), encoding="utf-8")
        restored = self.open_queue()
        ep = restored.jobs[0]["episodes"][0]
        self.assertEqual((ep["stage"], ep["target"]), ("hls", 2160))
        self.assertEqual(ep["ids"], {"video": live.id, "subtitle": sub.id})
        self.assertEqual(restored.jobs[0]["state"], "downloading")

    def test_beta_cannot_reuse_a_failed_source_address(self):
        task = self.reach("beta")
        self.assertTrue({MP4[1080], HLS, MP4[2160]} <= set(task["avoid"]))
        with self.assertRaisesRegex(ValueError, "daha önce başarısız"):
            self.capture(task, MP4[1080], 1080, beta=True)
        self.assertFalse(any(i.seasonKey.endswith(":beta") for i in self.store.items))
        self.capture(task, BETA, 1080, beta=True)
        self.assertTrue(any(i.seasonKey.endswith(":beta") for i in self.store.items))

    def test_legacy_cancelled_hls_does_not_block_the_next_stage_and_keeps_its_record_and_files(self):
        job_id = "legacy-cancel"
        failed_mp4 = DownloadItem(MP4[2160], "a.mp4", str(self.root), kind="video", state="failed",
                                  seasonKey=f"{job_id}:1:video", errorMessage="HTTP 503")
        cancelled_hls = DownloadItem(HLS, "b.mp4", str(self.root), kind="video", state="cancelled",
                                     seasonKey=f"{job_id}:1:video:alternative")
        sub = DownloadItem("https://cdn.example/file.vtt", "x.srt", str(self.root), kind="file", state="completed",
                           seasonKey=f"{job_id}:1:subtitle")
        (self.root / "b.mp4").write_bytes(b"cancelled partial")
        (self.root / "x.srt").write_text("1\n00:00:00,100 --> 00:00:01,500\nTest\n", encoding="utf-8")
        sub.finalPath = str(self.root / "x.srt")
        cancelled_hls.finalPath = str(self.root / "b.mp4")
        self.store.items += [failed_mp4, cancelled_hls, sub]
        ep = dict(number=1, state="waiting", ids={"video": cancelled_hls.id, "subtitle": sub.id}, output="",
                  alternative=True, failedVideoId=failed_mp4.id, minimumHeight=2160)
        job = dict(id=job_id, client="client", path="/watch/123", title="Test Series", season=4, height=0, language="tur",
                   root=str(self.root / "Test Series" / "Sezon 4"), autoSoftsub=False, connectionMode="auto",
                   episodeLimit=0, startEpisode=1, lowSpaceAccepted=False, state="awaiting_browser", error="",
                   episodes=[ep], seen=0, token="tok")
        (self.root / "seasons.json").write_text(json.dumps([job]), encoding="utf-8")
        restored = self.open_queue()
        self.assertEqual(restored.jobs[0]["episodes"][0]["failedIds"], [failed_mp4.id, cancelled_hls.id])
        task = restored.next("client")
        self.assertEqual(task["stage"], "direct1440")
        self.assertEqual(set(task["avoid"]), {MP4[2160], HLS})
        self.capture(task, MP4[1440], 1440, heights=(1080, 1440, 2160), queue=restored)
        video = self.store.get(restored.jobs[0]["episodes"][0]["ids"]["video"])
        movie = self.root / "Test Series - S04E01 [1440p.original].mp4"
        movie.write_bytes(b"video 1440")
        video.state, video.finalPath = "completed", str(movie)
        with patch("mcdm.seasons.probe", return_value=PROBE_1440):
            restored.tick()
        self.assertEqual(restored.jobs[0]["episodes"][0]["state"], "completed")
        self.assertIsNone(self.store.get(failed_mp4.id))
        self.assertIsNone(self.store.get(cancelled_hls.id))
        self.assertEqual((self.root / "b.mp4").read_bytes(), b"cancelled partial")

    def test_completed_legacy_episode_keeps_its_saved_records(self):
        job_id = "legacy-done"
        done_hls = DownloadItem(HLS, "b.mp4", str(self.root), kind="video", state="completed",
                                seasonKey=f"{job_id}:1:video:alternative")
        sub = DownloadItem("https://cdn.example/file.vtt", "x.srt", str(self.root), kind="file", state="completed",
                           seasonKey=f"{job_id}:1:subtitle")
        self.store.items += [done_hls, sub]
        ep = dict(number=1, state="completed", ids={"video": done_hls.id, "subtitle": sub.id}, output="",
                  alternative=True, minimumHeight=2160, sources={"video": "b.mp4", "subtitle": "x.srt"})
        job = dict(id=job_id, client="client", path="/watch/123", title="Test Series", season=4, height=0, language="tur",
                   root=str(self.root), autoSoftsub=False, connectionMode="auto", episodeLimit=0, startEpisode=1,
                   lowSpaceAccepted=False, state="completed", error="", episodes=[ep], seen=0, token="tok")
        (self.root / "seasons.json").write_text(json.dumps([job]), encoding="utf-8")
        before = json.loads((self.root / "seasons.json").read_text(encoding="utf-8"))[0]["episodes"][0]
        restored = self.open_queue()
        self.assertEqual(restored.jobs[0]["episodes"][0], before)
        self.assertNotIn("stage", restored.jobs[0]["episodes"][0])


if __name__ == "__main__":
    unittest.main()
