"""yt-dlp (VideoJob) retry safety: a skipped or unavailable HLS fragment is never a completed download, and a
known-bad final file from an earlier run is never accepted as 'already downloaded'. yt-dlp is replaced by a fake
process; no network and no real download."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from mcdm import video

ITEM, OTHER = "ITEM-1", "ITEM-2"
HLS = "https://cdn.example/master.m3u8"


class FakeStream:
    """Canned yt-dlp output. Lines are released only after the fake process has 'written' its files."""

    def __init__(self, lines, gate):
        self.lines = [line.encode("utf-8") + b"\n" for line in lines]
        self.gate = gate

    def readline(self):
        self.gate.wait(5)
        return self.lines.pop(0) if self.lines else b""


class FakeProc:
    def __init__(self, out_lines=(), err_lines=(), code=0, write=None, hold=False):
        self.gate, self.done = threading.Event(), threading.Event()
        self.stdout, self.stderr = FakeStream(out_lines, self.gate), FakeStream(err_lines, self.gate)
        self.code, self.write, self.pid = code, write, 4242
        if not hold:
            self.done.set()

    def wait(self):
        self.done.wait(5)
        if self.write:
            self.write()
        self.gate.set()
        return self.code

    def poll(self):
        return self.code if self.done.is_set() else None

    def kill(self):
        self.done.set()


def start_job(proc, out_dir, url=HLS, item=ITEM, popen_hook=None):
    """Runs VideoJob with the fake process; returns (error, path, Popen mock)."""
    finished = threading.Event()
    results = []

    def on_finish(err, path):
        results.append((err, path))
        finished.set()

    def popen(*args, **kwargs):
        if popen_hook:
            popen_hook()
        return proc

    with patch("mcdm.video.subprocess.Popen", side_effect=popen) as mock_popen, \
            patch("mcdm.video.locate_ffmpeg", return_value=None), patch("mcdm.video.locate_deno", return_value=None):
        video.VideoJob("yt-dlp", url, str(out_dir), [], {}, None, False, lambda *_: None, lambda *_: None,
                       on_finish, output_name="episode", item_id=item)
    assert finished.wait(5), "yt-dlp job never finished"
    err, path = results[0]
    return err, path, mock_popen


class HlsRetrySafetyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)
        self.final = self.out / "episode [v1] [ITEM-1].mkv"
        self.part = self.out / "episode [v1] [ITEM-1].mkv.part"
        self.sibling = self.out / "episode [v2] [ITEM-2].mkv"
        self.sibling.write_bytes(b"other job")

    def tearDown(self):
        self._tmp.cleanup()

    def write_final(self, data=b"partial"):
        return lambda: self.final.write_bytes(data)

    def test_skipped_fragment_with_exit_zero_is_not_completed(self):
        proc = FakeProc(out_lines=["[download] fragment not found; Skipping fragment 310 ...", str(self.final)],
                        write=self.write_final())
        err, path, _ = start_job(proc, self.out)
        self.assertIsInstance(err, Exception)
        self.assertIsNone(path)
        self.assertFalse(self.final.exists())
        self.assertEqual(self.sibling.read_bytes(), b"other job")

    def test_error_line_with_exit_zero_is_not_completed(self):
        proc = FakeProc(out_lines=[str(self.final)], err_lines=["ERROR: Postprocessing: Conversion failed"],
                        write=self.write_final())
        err, path, _ = start_job(proc, self.out)
        self.assertIn("Postprocessing", str(err))
        self.assertIsNone(path)
        self.assertFalse(self.final.exists())

    def test_abort_on_unavailable_fragment_keeps_resume_state(self):
        proc = FakeProc(err_lines=["ERROR: fragment 310 not found, unable to continue"], code=1,
                        write=lambda: self.part.write_bytes(b"resume me"))
        err, path, _ = start_job(proc, self.out)
        self.assertEqual(str(err), "ERROR: fragment 310 not found, unable to continue")
        self.assertIsNone(path)
        self.assertEqual(self.part.read_bytes(), b"resume me")
        self.assertEqual(self.sibling.read_bytes(), b"other job")

    def test_abort_flag_is_passed_to_yt_dlp(self):
        proc = FakeProc(out_lines=[str(self.final)], write=self.write_final(b"full"))
        _, _, popen = start_job(proc, self.out)
        args = popen.call_args.args[0]
        self.assertIn("--abort-on-unavailable-fragments", args)

    def test_clean_hls_download_is_completed(self):
        proc = FakeProc(out_lines=[str(self.final)], write=self.write_final(b"full"))
        err, path, _ = start_job(proc, self.out)
        self.assertIsNone(err)
        self.assertEqual(path, str(self.final))
        self.assertEqual(self.final.read_bytes(), b"full")

    def test_retry_does_not_accept_known_bad_output(self):
        self.final.write_bytes(b"truncated by an earlier run")
        seen = []
        proc = FakeProc(out_lines=[str(self.final)], write=self.write_final(b"fresh and complete"))
        err, path, _ = start_job(proc, self.out, popen_hook=lambda: seen.append(self.final.exists()))
        self.assertEqual(seen, [False])   # yt-dlp starts only after the bad file is gone
        self.assertIsNone(err)
        self.assertEqual(self.final.read_bytes(), b"fresh and complete")

    def test_paused_job_never_reports_completion_and_keeps_part(self):
        proc = FakeProc(code=-15, hold=True, write=lambda: self.part.write_bytes(b"resume me"))
        finished, results = threading.Event(), []
        with patch("mcdm.video.subprocess.Popen", return_value=proc), patch("mcdm.video.locate_ffmpeg", return_value=None), \
                patch("mcdm.video.locate_deno", return_value=None):
            job = video.VideoJob("yt-dlp", HLS, str(self.out), [], {}, None, False, lambda *_: None, lambda *_: None,
                                 lambda err, path: (results.append((err, path)), finished.set()),
                                 output_name="episode", item_id=ITEM)
        with patch("mcdm.video.kill_tree", side_effect=lambda p: p.kill()):
            job.terminate()
        self.assertTrue(finished.wait(5))
        err, path = results[0]
        self.assertIsInstance(err, Exception)
        self.assertIsNone(path)
        self.assertEqual(self.part.read_bytes(), b"resume me")


class DiscardItemOutputTest(unittest.TestCase):
    def test_removes_only_this_items_final_file(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            names = ["episode [v1] [ITEM-1].mkv", "episode [v1] [ITEM-1].mkv.part", "episode [v1] [ITEM-1].mkv.ytdl",
                     "episode [v1] [ITEM-1].f137.mp4", "episode [v2] [ITEM-2].mkv", "plain.mkv"]
            for name in names:
                (out / name).write_bytes(b"x")
            video.discard_item_output(folder, "ITEM-1")
            self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(names[1:]))

    def test_empty_item_id_removes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            keep = Path(folder) / "episode [v1].mkv"
            keep.write_bytes(b"x")
            video.discard_item_output(folder, "")
            self.assertTrue(keep.exists())


class ItemTempFilesTest(unittest.TestCase):
    def test_lists_only_this_items_ytdlp_temp_files(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            temp = ["ep [v1] [ITEM-1].f137.mp4.part", "ep [v1] [ITEM-1].f137.mp4.part-Frag4",
                    "ep [v1] [ITEM-1].f137.mp4.part-Frag10.part", "ep [v1] [ITEM-1].f137.mp4.ytdl",
                    "ep [v1] [ITEM-1].mkv.part", "ep [v1] [ITEM-1].temp.mp4", "ep [v1] [ITEM-1].f251.webm"]
            keep = ["ep [v1] [ITEM-1].mkv", "ep [v1] [ITEM-1].fr.vtt", "ep [v2] [ITEM-2].f137.mp4.part-Frag4",
                    "ep [v2] [ITEM-2].mkv.ytdl", "plain.mp4.part"]
            for name in temp + keep:
                (out / name).write_bytes(b"x")
            found = sorted(Path(p).name for p in video.item_temp_files(folder, "ITEM-1"))
            self.assertEqual(found, sorted(temp))
            self.assertEqual(video.item_temp_files(folder, ""), [])


if __name__ == "__main__":
    unittest.main()
