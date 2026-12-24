"""120 s retention, the receipts lock and the cleanup CLI. Every path lives in a temp folder; XDG_DATA_HOME points there too.

The flock tests run only where fcntl exists (Linux). Windows runs the rest in one process, with no lock.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

LINUX_DIR = Path(__file__).resolve().parents[2] / "linux"
sys.path.insert(0, str(LINUX_DIR))
import drive_cleanup as dc   # noqa: E402
import drive_outbox as dob   # noqa: E402

DATA = b"episode bytes"
CLEANUP_PY = LINUX_DIR / "drive_cleanup.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.outbox = self.root / "Drive-Gonder"
        self.outbox.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.trash_dir = self.root / "Trash"          # the CLI reads XDG_DATA_HOME=root, so it uses this folder too
        self.files = self.trash_dir / "files"
        self.info = self.trash_dir / "info"

    def tearDown(self):
        self.temp.cleanup()

    def record(self, name, data=DATA):
        # Writes the outbox file and the ledger entry drive_outbox.py saves after a verified upload.
        path = self.outbox / name
        path.write_bytes(data)
        ledger = self.state / dc.LEDGER
        obj = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {"version": 1, "uploaded": {}}
        obj["uploaded"][name] = {"sha256": sha(data), "size": len(data), "uploadedAt": "2026-10-30T10:00:00"}
        ledger.write_text(json.dumps(obj), encoding="utf-8")
        return path

    def handoff(self, name, data=DATA):
        path = self.record(name, data)
        res = dc.trash_verified(path, self.outbox, sha(data), len(data), self.state, trash_root=self.trash_dir)
        self.assertEqual(res.status, dc.TRASHED, res.detail)
        return Path(res.path)

    def receipts(self):
        return dc._load_receipts(self.state)

    def age(self, seconds):
        # Moves every owned receipt's trashed_at back, as if the move happened that many seconds ago.
        path = self.state / dc.RECEIPTS
        data = json.loads(path.read_text(encoding="utf-8"))
        for r in data["receipts"]:
            r["trashed_at"] -= seconds
        path.write_text(json.dumps(data), encoding="utf-8")

    def cli(self, timeout=30):
        env = dict(os.environ, XDG_DATA_HOME=str(self.root), PYTHONIOENCODING="utf-8")   # Turkish text in the log lines
        return subprocess.run([sys.executable, "-B", str(CLEANUP_PY), "--state-dir", str(self.state)],
                              capture_output=True, encoding="utf-8", env=env, timeout=timeout)

    def test_default_retention_is_two_minutes(self):
        self.assertEqual(dc.DEFAULT_RETENTION, 120)

    def test_entry_is_kept_at_119_seconds_and_purged_at_121(self):
        path = self.handoff("ep1.mkv")
        trashed_at = self.receipts()[0]["trashed_at"]
        (res,) = dc.purge_owned(self.state, now=trashed_at + 119, trash_root=self.trash_dir)
        self.assertEqual(res.status, dc.KEPT)
        self.assertTrue(path.exists())
        (res,) = dc.purge_owned(self.state, now=trashed_at + 121, trash_root=self.trash_dir)
        self.assertEqual(res.status, dc.PURGED)
        self.assertFalse(path.exists())
        self.assertEqual(self.receipts(), [])

    def test_unrelated_trash_items_are_never_touched(self):
        self.handoff("ep1.mkv")
        mine = self.files / "mine.txt"
        mine.write_bytes(b"keep")
        os.utime(mine, (0, 0))                        # ancient, but not ours: no receipt
        (self.info / "mine.txt.trashinfo").write_text("[Trash Info]\nPath=/x\n", encoding="utf-8")
        results = dc.purge_owned(self.state, now=time.time() + 10 ** 6, trash_root=self.trash_dir)
        self.assertEqual([r.status for r in results], [dc.PURGED])
        self.assertEqual(mine.read_bytes(), b"keep")
        self.assertTrue((self.info / "mine.txt.trashinfo").exists())

    @unittest.skipIf(dc.fcntl is None, "flock is Linux-only")
    def test_receipts_survive_trash_and_purge_running_at_the_same_time(self):
        for i in range(15):
            self.handoff(f"old{i}.mkv", DATA + str(i).encode())
        self.age(3600)                                # these 15 are due for purge
        fresh = [(f"new{i}.mkv", DATA + str(i).encode()) for i in range(15)]
        paths = [self.record(name, data) for name, data in fresh]
        statuses, done = [], threading.Event()

        def trasher():
            for path, (name, data) in zip(paths, fresh):
                res = dc.trash_verified(path, self.outbox, sha(data), len(data), self.state, trash_root=self.trash_dir)
                statuses.append(res.status)

        def purger():
            while not done.is_set():
                dc.purge_owned(self.state, trash_root=self.trash_dir)

        purge_thread, trash_thread = threading.Thread(target=purger), threading.Thread(target=trasher)
        purge_thread.start()
        trash_thread.start()
        trash_thread.join(120)
        done.set()
        purge_thread.join(120)
        self.assertFalse(purge_thread.is_alive() or trash_thread.is_alive(), "a receipts operation did not finish")
        self.assertEqual(statuses, [dc.TRASHED] * 15)
        left = self.receipts()
        self.assertEqual(sorted(r["name"] for r in left), sorted(name for name, _ in fresh))
        self.assertTrue(all(r["state"] == "trashed" for r in left))
        for name, _ in fresh:
            self.assertTrue((self.files / name).exists(), name)
        for i in range(15):
            self.assertFalse(os.path.lexists(self.files / f"old{i}.mkv"), f"old{i}.mkv was not purged")

    @unittest.skipIf(dc.fcntl is None, "flock is Linux-only")
    def test_cleanup_does_not_wait_for_a_running_upload(self):
        self.handoff("ep1.mkv")
        self.age(3600)
        upload = dob.acquire_lock(self.state)         # the uploader's run lock, as during a long upload
        self.assertIsNotNone(upload)
        try:
            proc = self.cli(timeout=30)               # TimeoutExpired here would mean the cleaner waited
        finally:
            upload.close()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PURGED", proc.stdout)

    def test_cli_purges_due_entry_and_logs_it(self):
        path = self.handoff("ep1.mkv")
        self.age(3600)
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PURGED", proc.stdout)
        self.assertFalse(path.exists())
        self.assertEqual(self.receipts(), [])

    def test_cli_keeps_fresh_entry_and_prints_nothing(self):
        path = self.handoff("ep1.mkv")
        proc = self.cli()
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)
        self.assertTrue(path.exists())

    def test_cli_logs_a_refusal_and_exits_nonzero(self):
        self.handoff("ep1.mkv")
        path = self.state / dc.RECEIPTS
        data = json.loads(path.read_text(encoding="utf-8"))
        data["receipts"][0]["name"] = "../victim.txt"   # tampered: refused, nothing deleted
        path.write_text(json.dumps(data), encoding="utf-8")
        proc = self.cli()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("CLEANUP", proc.stdout)
        self.assertIn("error:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
