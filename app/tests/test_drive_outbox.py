import contextlib
import errno
import hashlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

LINUX_DIR = Path(__file__).resolve().parents[2] / "linux"
import sys
sys.path.insert(0, str(LINUX_DIR))
import drive_outbox as dob   # noqa: E402
dc = dob.dc

REMOTE = "gdrive:Sunucu-Aktarim"
OLD = time.time() - 3600     # older than MIN_AGE: eligible


def isolate_trash(test):
    # Trash and purge resolve $XDG_DATA_HOME/Trash: point it at a temp folder so the real Trash is never touched.
    env = patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(test.temp.name) / "xdg")})
    env.start()
    test.addCleanup(env.stop)


class FakeDrive:
    """Stands in for rclone. start(): one "copy" per batch uploads the listed files and answers with rclone's JSON log
    lines; like rclone --checksum it skips, without a log line, a file whose content is already on Drive.
    run(): "lsjson --stat" reads a size back. Deletes on Drive are simulated by the test."""

    def __init__(self):
        self.files, self.hashes = {}, {}   # remote rel -> size / sha256
        self.copies, self.calls, self.listings = [], [], []
        self.fail = set()
        self.fail_message = "2026/10/30 quota exceeded for this account"
        self.extra = []                    # lines rclone logs after the files (stats, Google errors)
        self.on_copy = None
        self.on_start = None
        self.lie_size = None

    def __call__(self, argv):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv), "rclone argv must be a list of strings"
        assert argv[1] == "lsjson", "unexpected rclone call: " + argv[1]
        rel = argv[-1][len(REMOTE) + 1:]
        if rel not in self.files:
            return 3, "", "object not found"
        return 0, json.dumps({"Path": rel, "Size": self.files[rel], "IsDir": False}), ""

    def start(self, argv, listing):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv), "rclone argv must be a list of strings"
        assert argv[1] == "copy" and argv[3] == REMOTE, argv
        names = listing.splitlines()
        self.calls.append(argv)
        self.listings.append(names)
        if self.on_start:
            self.on_start()
        lines = []
        for rel in names:
            if rel in self.fail:
                lines.append({"level": "error", "msg": "Failed to copy: " + self.fail_message, "object": rel})
                continue
            src = os.path.join(argv[2], rel)
            data = Path(src).read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            if self.hashes.get(rel) == sha:
                continue
            if self.on_copy:
                self.on_copy(src)
            self.copies.append(rel)
            self.files[rel] = len(data) if self.lie_size is None else self.lie_size
            self.hashes[rel] = sha
            lines.append({"level": "info", "msg": "Copied (new)", "object": rel, "objectType": "*local.Object"})
        lines += self.extra
        code = 1 if self.fail & set(names) or any(line["level"] == "error" for line in self.extra) else 0
        return SimpleNamespace(stderr=iter([json.dumps(line) + "\n" for line in lines]), wait=lambda: code,
                               kill=lambda: None)


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "Drive-Gonder"
        self.source.mkdir()
        self.state = self.root / "state"           # outside the outbox, as in production
        self.trash_files = self.root / "xdg" / "Trash" / "files"
        isolate_trash(self)
        self.drive = FakeDrive()
        self.sleeps = []
        self.outbox = dob.Outbox(self.source, REMOTE, self.state, rclone="rclone", run=self.drive,
                                 start=self.drive.start, sleep=self.nap)

    def tearDown(self):
        self.temp.cleanup()

    def nap(self, seconds):
        # The wait passes and Google's limit with it: the next rclone run succeeds.
        self.sleeps.append(seconds)
        self.drive.fail.clear()
        self.drive.extra = []

    def put(self, rel, data=b"episode bytes", age=OLD):
        path = self.source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (age, age))
        return path

    def quiet(self, fn, *args, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = fn(*args, **kwargs)
        return result, out.getvalue()

    def ledger(self):
        return json.loads((self.state / "ledger.json").read_text(encoding="utf-8"))["uploaded"]

    def init_empty(self):
        self.quiet(self.outbox.init)

    def trashed(self):
        return sorted(os.listdir(self.trash_files)) if self.trash_files.is_dir() else []

    def age_receipts(self, seconds=3600):
        # Pretends the owned Trash entries were moved there an hour ago, so the next run purges them.
        path = self.state / dc.RECEIPTS
        data = json.loads(path.read_text(encoding="utf-8"))
        for receipt in data["receipts"]:
            receipt["trashed_at"] -= seconds
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_trash_calls_resolve_only_the_isolated_folder(self):
        self.assertEqual(dc.default_trash_root(), self.root / "xdg" / "Trash")

    # ----- first activation (migration) -----

    def test_init_refuses_a_non_empty_outbox_and_writes_no_ledger(self):
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.put("otomatik-test.txt", b"old test file")
        with self.assertRaisesRegex(dob.OutboxNotEmpty, "2 öğe var"):
            self.quiet(self.outbox.init)
        self.assertFalse((self.state / "ledger.json").exists())
        self.assertEqual(self.drive.copies, [])
        self.assertTrue((self.source / "otomatik-test.txt").is_file())

    def test_init_on_empty_outbox_then_rerun_of_init_is_refused_and_uploads_keep_working(self):
        self.init_empty()
        with self.assertRaisesRegex(dob.ConfigError, "zaten var"):
            self.quiet(self.outbox.init)
        self.put("Dizi/Sezon 1/Dizi - S01E02.mp4")   # a new file after activation is uploaded, no empty-folder gate
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(list(self.ledger()), ["Dizi/Sezon 1/Dizi - S01E02.mp4"])

    def test_run_without_ledger_stops_before_any_upload(self):
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        with self.assertRaisesRegex(dob.ConfigError, "Kayıt defteri yok"):
            self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, [])

    # ----- upload-once semantics -----

    def test_successful_upload_is_recorded_then_the_local_file_moves_to_the_trash(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"video")
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(self.drive.copies, ["Dizi/Sezon 1/Dizi - S01E01.mp4"])
        self.assertEqual(self.ledger()["Dizi/Sezon 1/Dizi - S01E01.mp4"]["size"], 5)
        self.assertFalse(path.exists())
        self.assertEqual(self.trashed(), ["Dizi - S01E01.mp4"])
        self.assertIn("SENT", out)
        self.assertIn("TRASHED", out)

    def test_emptied_folders_are_removed_after_a_while(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"video")
        (self.source / "Dizi" / "Sezon 1" / "Kaynak" / "Video").mkdir(parents=True)
        (self.source / "Yeni" / "Sezon 1").mkdir(parents=True)   # a season about to download
        self.put("Baska/Sezon 1/Baska - S01E01.mp4.part", b"half")
        old = time.time() - dob.EMPTY_DIR_AGE - 5
        for d in ("Dizi/Sezon 1/Kaynak/Video", "Dizi/Sezon 1/Kaynak", "Dizi/Sezon 1", "Dizi"):
            os.utime(self.source / d, (old, old))
        self.quiet(self.outbox.once)   # the upload itself touches Dizi/Sezon 1: it is old again only later
        self.assertTrue((self.source / "Dizi").exists())
        later = time.time() + dob.EMPTY_DIR_AGE + 5
        code, out = self.quiet(lambda: self.outbox.once(now=later))
        self.assertFalse((self.source / "Dizi").exists())
        self.assertFalse((self.source / "Yeni").exists())   # empty for long enough: gone too
        self.assertTrue((self.source / "Baska" / "Sezon 1").exists())   # a download in progress stays
        self.assertTrue(self.source.is_dir())
        self.assertIn("boş klasör silindi", out)

    def test_remote_delete_or_move_after_success_is_never_resent(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.quiet(self.outbox.once)
        self.drive.files.clear()                       # user deleted it on Drive ...
        self.drive.copies.clear()
        code, out = self.quiet(self.outbox.once)      # ... and the next minute's run stays quiet
        self.assertEqual((code, self.drive.copies), (0, []))
        self.assertNotIn("SENT", out)

    def test_same_content_recreated_locally_is_not_uploaded_again(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"same bytes")
        self.quiet(self.outbox.once)                  # uploaded, then moved to the Trash
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"same bytes")
        self.drive.copies.clear()
        code, out = self.quiet(self.outbox.once)      # checked on Drive, moved again, never uploaded
        self.assertEqual((code, self.drive.copies), (0, []))
        self.assertIn("TRASHED", out)

    def test_changed_content_under_the_same_name_is_uploaded_again(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"first version")
        self.quiet(self.outbox.once)
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"second, longer version")
        self.drive.copies.clear()
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual((code, self.drive.copies), (0, ["Dizi/Sezon 1/Dizi - S01E01.mp4"]))
        self.assertEqual(self.ledger()["Dizi/Sezon 1/Dizi - S01E01.mp4"]["size"], len(b"second, longer version"))

    def test_failed_upload_is_never_recorded_and_the_next_run_retries_it(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.drive.fail.add("Dizi/Sezon 1/Dizi - S01E01.mp4")
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger(), {})
        self.assertIn("quota exceeded", out)
        self.drive.fail.clear()
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertIn("Dizi/Sezon 1/Dizi - S01E01.mp4", self.ledger())

    def test_remote_size_mismatch_after_copy_is_not_recorded(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"abcdef")
        self.drive.lie_size = 3
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger(), {})
        self.assertIn("uzak boyut doğrulanamadı", out)

    def test_file_changed_during_upload_is_not_recorded(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"before")

        def writer_still_going(src):
            with open(src, "ab") as f:
                f.write(b" more")

        self.drive.on_copy = writer_still_going
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger(), {})
        self.assertIn("yükleme sırasında değişti", out)
        self.assertTrue(path.is_file())

    def test_change_during_upload_is_caught_even_when_the_hash_is_cached(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"before")
        self.drive.lie_size = 3
        self.quiet(self.outbox.once)                   # hashed (now cached) after the copy; remote check failed
        self.drive.lie_size, self.drive.hashes = None, {}

        def writer_still_going(src):
            with open(src, "ab") as f:
                f.write(b" more")

        self.drive.on_copy = writer_still_going
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger(), {})            # the cached hash of the old content is not recorded
        self.assertIn("yükleme sırasında değişti", out)
        self.assertTrue(path.is_file())

    def test_unfinished_excluded_hidden_young_and_symlinked_entries_are_skipped(self):
        self.init_empty()
        for name in ("movie.mp4.part", "clip.crdownload", "x.tmp", ".handoff-1.tmp", ".hidden.mp4"):
            self.put(name)
        self.put("young.mp4", age=time.time())
        self.put("ok.mp4")
        target = self.put("real.mp4")
        try:
            os.symlink(target, self.source / "link.mp4")
        except (OSError, NotImplementedError):
            target = None
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(self.drive.copies, sorted(["ok.mp4", "real.mp4"]))
        self.assertNotIn("link.mp4", self.drive.copies)
        self.assertIn("young.mp4: yeni değişti", out)

    def test_subtitle_waits_until_its_folder_has_no_unfinished_or_fresh_video(self):
        self.init_empty()
        srt = "Dizi/Sezon 1/Kaynak/Video/Dizi - S01E02.srt"
        part = self.put("Dizi/Sezon 1/Kaynak/Video/.dm-1-0.part", age=time.time())
        self.put(srt)
        self.put("Baska/Sezon 1/Baska - S01E01.srt")
        _, out = self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, ["Baska/Sezon 1/Baska - S01E01.srt"])
        self.assertIn("videosu henüz bitmedi", out)
        video = part.rename(part.with_name("Dizi - S01E02.mp4"))
        self.quiet(self.outbox.once)
        self.assertNotIn(srt, self.drive.copies)
        os.utime(video, (OLD, OLD))
        self.quiet(self.outbox.once)
        self.assertIn(srt, self.drive.copies)

    def test_abandoned_part_does_not_hold_a_subtitle_forever(self):
        self.init_empty()
        self.put("Dizi/eski.part", age=time.time() - 2 * 86400)
        self.put("Dizi/Dizi - S01E01.srt")
        self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, ["Dizi/Dizi - S01E01.srt"])

    def test_corrupt_ledger_stops_without_reset_or_upload(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        (self.state / "ledger.json").write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(dob.ConfigError, "Dosya korundu"):
            self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, [])
        self.assertEqual((self.state / "ledger.json").read_text(encoding="utf-8"), "{not json")

    def test_wrong_ledger_schema_is_treated_like_corruption(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        (self.state / "ledger.json").write_text(json.dumps({"version": 1, "uploaded": {"a": "x"}}), encoding="utf-8")
        with self.assertRaisesRegex(dob.ConfigError, "biçimi tanınmadı"):
            self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, [])

    def test_failed_ledger_write_keeps_the_previous_ledger_and_reports_the_error(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.quiet(self.outbox.once)
        before = (self.state / "ledger.json").read_text(encoding="utf-8")
        path = self.put("Dizi/Sezon 1/Dizi - S01E02.mp4")
        with patch("drive_outbox.os.replace", side_effect=OSError("disk full")):
            code, out = self.quiet(self.outbox.once)   # no traceback: a clear line, the next run tries again
        self.assertEqual(code, 1)
        self.assertIn("kayıt defteri yazılamadı (disk full)", out)
        self.assertEqual((self.state / "ledger.json").read_text(encoding="utf-8"), before)
        self.assertTrue(path.is_file())

    def test_status_reports_counts_without_running_rclone(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.quiet(self.outbox.once)
        self.put("Dizi/Sezon 1/Dizi - S01E02.mp4")
        code, out = self.quiet(self.outbox.status)
        self.assertEqual(code, 0)
        self.assertIn("kayıtlı sürüm: 1; klasördeki dosya: 1; kayıtsız isim: 1", out)
        self.assertEqual(self.drive.copies, ["Dizi/Sezon 1/Dizi - S01E01.mp4"])

    # ----- move to the Trash after a verified upload (drive_cleanup.py) -----

    def test_failed_upload_never_moves_the_local_file(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.drive.fail.add("Dizi/Sezon 1/Dizi - S01E01.mp4")
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertTrue(path.is_file())
        self.assertEqual(self.trashed(), [])
        self.assertEqual(self.ledger(), {})

    def test_failed_remote_check_never_moves_the_local_file(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4", b"abcdef")
        self.drive.lie_size = 3
        self.quiet(self.outbox.once)
        self.assertTrue(path.is_file())
        self.assertEqual(self.trashed(), [])
        self.assertEqual(self.ledger(), {})

    def test_failed_ledger_save_never_moves_the_local_file(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        with patch.object(dob, "write_json_atomic", side_effect=OSError("disk full")):
            code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertTrue(path.is_file())
        self.assertEqual(self.trashed(), [])
        self.assertEqual(self.ledger(), {})

    def test_ledger_entry_is_saved_before_the_local_file_is_trashed(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        seen = []
        real_trash = dc.trash_verified

        def spy(src, *args, **kwargs):
            seen.append(("Dizi/Sezon 1/Dizi - S01E01.mp4" in self.ledger(), Path(src).exists()))
            return real_trash(src, *args, **kwargs)

        with patch.object(dc, "trash_verified", side_effect=spy):
            self.quiet(self.outbox.once)
        self.assertEqual(seen, [(True, True)])       # recorded and still in place when the move starts
        self.assertFalse(path.exists())

    def test_expired_owned_entry_is_purged_on_an_idle_run(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.quiet(self.outbox.once)
        self.age_receipts()
        code, out = self.quiet(self.outbox.once)    # nothing in the outbox: an idle run still purges
        self.assertEqual((code, self.drive.copies), (0, ["Dizi/Sezon 1/Dizi - S01E01.mp4"]))
        self.assertEqual(self.trashed(), [])
        self.assertIn("PURGED", out)

    def test_unrelated_trash_items_survive_the_purge(self):
        self.init_empty()
        self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        self.quiet(self.outbox.once)
        (self.trash_files / "mine.txt").write_bytes(b"keep")
        self.age_receipts()
        self.quiet(self.outbox.once)
        self.assertEqual(self.trashed(), ["mine.txt"])

    def test_failed_move_is_retried_later_without_uploading_again(self):
        self.init_empty()
        path = self.put("Dizi/Sezon 1/Dizi - S01E01.mp4")
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)                    # a failed move is not an upload failure
        self.assertTrue(path.is_file())
        self.assertIn("CLEANUP", out)
        code, out = self.quiet(self.outbox.once)     # next run: the move works
        self.assertFalse(path.exists())
        self.assertEqual(self.trashed(), ["Dizi - S01E01.mp4"])
        self.assertEqual(self.drive.copies, ["Dizi/Sezon 1/Dizi - S01E01.mp4"])   # one upload in total
        self.assertIn("TRASHED", out)

    def test_recorded_file_still_in_outbox_but_missing_on_drive_is_sent_again(self):
        self.init_empty()
        rel = "Dizi/Sezon 1/Dizi - S01E01.srt"
        path = self.put(rel)
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            self.quiet(self.outbox.once)            # uploaded, local move failed: the file stays
        self.drive.files.clear(); self.drive.hashes.clear()   # it never stayed on Drive (deleted / lost)
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(self.drive.copies, [rel, rel])   # sent again
        self.assertIn("RESEND", out)
        self.assertFalse(path.exists())             # verified this time, so the local copy goes to the Trash
        self.assertIn(rel, self.drive.files)

    def test_recorded_file_is_not_resent_when_drive_cannot_be_asked(self):
        self.init_empty()
        rel = "Dizi/Sezon 1/Dizi - S01E01.mp4"
        path = self.put(rel)
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            self.quiet(self.outbox.once)
        self.drive.files.clear(); self.drive.hashes.clear()
        self.outbox.run = lambda argv: (1, "", "Failed to create file system: couldn't fetch token: invalid_grant")
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, [rel])  # token / network trouble: never a resend
        self.assertTrue(path.is_file())
        self.assertIn("doğrulanamadı", out)
        self.assertNotIn("RESEND", out)

    def test_file_gone_from_outbox_is_never_resent_after_a_drive_move(self):
        self.init_empty()
        rel = "Dizi/Sezon 1/Dizi - S01E01.mp4"
        path = self.put(rel)
        self.quiet(self.outbox.once)                # uploaded and trashed locally
        self.assertFalse(path.exists())
        self.drive.files.clear(); self.drive.hashes.clear()   # the user moves it elsewhere on Drive
        self.quiet(self.outbox.once)
        self.assertEqual(self.drive.copies, [rel])  # nothing left locally: nothing to send

    def test_modified_source_is_not_moved_under_the_old_ledger_entry(self):
        self.init_empty()
        rel = "Dizi/Sezon 1/Dizi - S01E01.mp4"
        path = self.put(rel, b"first version")
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            self.quiet(self.outbox.once)            # first version recorded, move failed
        path.write_bytes(b"second, longer version")  # changed locally
        os.utime(path, (OLD, OLD))
        self.drive.fail.add(rel)
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)                    # the new version's upload failed
        self.assertEqual(path.read_bytes(), b"second, longer version")
        self.assertEqual(self.trashed(), [])
        first_sha = hashlib.sha256(b"first version").hexdigest()
        self.assertEqual(self.ledger()[rel]["sha256"], first_sha)
        res = dc.trash_verified(path, self.source, first_sha, len(b"first version"), self.state)
        self.assertEqual(res.status, dc.REFUSED)
        self.assertEqual(path.read_bytes(), b"second, longer version")

    # ----- batches: one rclone copy with parallel transfers -----

    def series(self, count):
        names = [f"Dizi/Sezon 1/Dizi - S01E{n:02d}.mp4" for n in range(1, count + 1)]
        for name in names:
            self.put(name)
        return names

    def test_one_rclone_copy_sends_the_batch_in_parallel_and_keeps_the_folder_layout(self):
        self.init_empty()
        names = ["Bleach/Sezon 1/Bleach - S01E01.mp4", "Bleach/Sezon 1/Bleach - S01E01.srt", "Bleach/Sezon 1/Bleach - S01E02.mp4"]
        for name in names:
            self.put(name)
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.drive.calls), 1)                   # one rclone process, not one per file
        argv = self.drive.calls[0]
        self.assertEqual(argv[1:4], ["copy", str(self.source), REMOTE])
        pairs = [argv[i:i + 2] for i in range(len(argv))]
        for flag in (["--files-from-raw", "-"], ["--transfers", "8"], ["--log-level", "INFO"], ["--stats", "30s"],
                     ["--stats-log-level", "NOTICE"]):
            self.assertIn(flag, pairs)
        self.assertTrue({"--use-json-log", "--stats-one-line"} <= set(argv))
        self.assertFalse(any("chunk" in a for a in argv))            # chunk size comes from rclone.conf
        self.assertEqual(self.drive.listings[0], names)              # relative paths: Bleach/Sezon 1/... on Drive too
        self.assertEqual(sorted(self.ledger()), sorted(names))
        self.assertEqual(self.trashed(), sorted(os.path.basename(n) for n in names))
        self.assertIn("PARTI   başladı: 3 dosya", out)
        self.assertIn("başarılı 3, başarısız 0", out)

    def test_batch_of_8_with_6_sent_and_2_failed_moves_only_the_6(self):
        self.init_empty()
        names = self.series(8)
        self.drive.fail = {names[2], names[5]}
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.drive.calls), 1)                   # failed files wait for the next run
        self.assertEqual(sorted(self.ledger()), sorted(set(names) - self.drive.fail))
        self.assertEqual(len(self.trashed()), 6)
        left = sorted(p.relative_to(self.source).as_posix() for p in self.source.rglob("*.mp4"))
        self.assertEqual(left, sorted(self.drive.fail))
        self.assertEqual(sum(line.split()[2] == "SENT" for line in out.splitlines()), 6)
        self.assertIn("başarılı 6, başarısız 2", out)
        self.assertIn("SUMMARY gönderildi=6 zaten_yüklü=0 atlandı=0 hata=2", out)
        self.drive.fail.clear()
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual((code, self.drive.listings[-1]), (0, left))   # the next run sends only those two

    def test_rate_limit_halves_the_transfers_waits_and_retries_those_files(self):
        self.init_empty()
        names = self.series(3)
        self.drive.fail = {names[0], names[1]}
        self.drive.fail_message = "googleapi: Error 403: Rate Limit Exceeded, rateLimitExceeded"
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual([c[c.index("--transfers") + 1] for c in self.drive.calls], ["8", "4"])
        self.assertEqual(self.sleeps, [dob.RATE_LIMIT_WAIT])
        self.assertEqual(self.drive.listings[1], names[:2])          # only the rate-limited files went again
        self.assertEqual(sorted(self.ledger()), names)
        self.assertIn("paralel 8 → 4", out)

    def test_rate_limit_never_goes_below_one_transfer(self):
        self.init_empty()
        self.outbox.paralel = 1
        names = self.series(2)
        self.drive.fail = set(names)
        self.drive.fail_message = "googleapi: Error 403: User Rate Limit Exceeded, userRateLimitExceeded"
        code, out = self.quiet(self.outbox.once)
        self.assertEqual((code, len(self.drive.calls), self.sleeps), (1, 1, []))   # left for the next run
        self.assertIn("paralel 1 → 1", out)

    def test_upload_limit_waits_hours_once_instead_of_looping(self):
        self.init_empty()
        names = self.series(2)
        self.drive.fail = set(names)
        self.drive.fail_message = "googleapi: Error 403: User rate limit exceeded., userRateLimitExceeded"
        self.drive.extra = [{"level": "error", "object": "Google drive root 'Sunucu-Aktarim'", "objectType": "*drive.Fs",
                             "msg": "Received upload limit error: googleapi: Error 403: User rate limit exceeded., "
                                    "userRateLimitExceeded"}]
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(self.sleeps, [4 * 3600])                    # one long wait, no retry loop meanwhile
        self.assertEqual(len(self.drive.calls), 2)                   # one try before the wait, one after it
        self.assertEqual((code, sorted(self.ledger())), (0, names))
        self.assertIn("4 saat bekleniyor", out)
        self.assertNotIn("SINIR", out)                               # not mistaken for the short rate limit

    def test_upload_limit_wait_is_configurable(self):
        self.init_empty()
        self.outbox.limit_wait = 2 * 3600
        self.drive.fail = set(self.series(1))
        self.drive.fail_message = "googleapi: Error 403: The user has exceeded their uploadLimitExceeded"
        self.quiet(self.outbox.once)
        self.assertEqual(self.sleeps, [7200])

    def test_invalid_token_logs_the_reconnect_command_and_does_not_retry_in_a_loop(self):
        self.init_empty()
        rel = self.series(1)[0]
        self.drive.fail = {rel}
        self.drive.fail_message = ("couldn't fetch token: invalid_grant: maybe token expired? - try refreshing with "
                                   '"rclone config reconnect gdrive:"')
        code, out = self.quiet(self.outbox.once)
        self.assertEqual(code, dob.EXIT_CONFIG)
        self.assertEqual(len(self.drive.calls), 1)                   # no second try inside the run
        self.assertEqual(self.sleeps, [dob.AUTH_WAIT])               # the timer's next run comes only after the wait
        self.assertIn("YETKI", out)
        self.assertIn("rclone config reconnect gdrive: — ardından: systemctl --user restart --no-block drive-gonder.service", out)
        self.assertTrue((self.source / rel).is_file())
        self.assertEqual(self.ledger(), {})

    def test_full_disk_on_ledger_write_keeps_the_old_ledger_and_the_next_run_neither_resends_nor_skips(self):
        self.init_empty()
        rel = self.series(1)[0]
        before = (self.state / "ledger.json").read_text(encoding="utf-8")

        def full_disk(data, f, **kwargs):
            f.write('{"version": 1, "upl')                           # half written, then the disk is full
            raise OSError(errno.ENOSPC, "No space left on device")

        with patch.object(dob.json, "dump", side_effect=full_disk):
            code, out = self.quiet(self.outbox.once)                 # no traceback
        self.assertEqual(code, 1)
        self.assertIn("disk dolu: Errno 28", out)
        self.assertEqual((self.state / "ledger.json").read_text(encoding="utf-8"), before)
        self.assertEqual([p.name for p in self.state.iterdir() if p.name.endswith(".tmp")], [])
        self.assertTrue((self.source / rel).is_file())
        self.assertEqual(self.trashed(), [])
        code, out = self.quiet(self.outbox.once)                     # space is back
        self.assertEqual(code, 0)
        self.assertEqual(self.drive.copies, [rel])                   # identical on Drive: not sent a second time,
        self.assertIn(rel, self.ledger())                            # but not skipped either: recorded and trashed
        self.assertEqual(self.trashed(), ["Dizi - S01E01.mp4"])

    def test_files_finishing_during_a_batch_go_in_the_next_batch_without_waiting_for_the_timer(self):
        self.init_empty()
        self.series(1)
        late = ["Dizi/Sezon 1/Dizi - S01E02.mp4"]
        self.drive.on_start = lambda: late and self.put(late.pop())   # a download completes meanwhile
        code, _ = self.quiet(self.outbox.once)
        self.assertEqual(code, 0)
        self.assertEqual(self.drive.listings, [["Dizi/Sezon 1/Dizi - S01E01.mp4"], ["Dizi/Sezon 1/Dizi - S01E02.mp4"]])
        self.assertEqual((self.sleeps, len(self.ledger())), ([], 2))

    def test_bookkeeping_never_holds_up_reading_rclones_log(self):
        self.init_empty()
        names = self.series(3)
        consumed, total, waited = [], [], []

        def start(argv, listing):
            proc = self.drive.start(argv, listing)
            lines = list(proc.stderr)
            total.append(len(lines))

            def reading():
                for line in lines:
                    consumed.append(line)
                    yield line
            proc.stderr = reading()
            return proc

        real_trash = dc.trash_verified

        def slow_first_move(*args, **kwargs):
            if not waited:   # the first move holds until the reader has gone through rclone's whole log
                deadline = time.monotonic() + 5
                while len(consumed) < total[0] and time.monotonic() < deadline:
                    time.sleep(.01)
                waited.append(len(consumed) == total[0])
            return real_trash(*args, **kwargs)

        self.outbox.start = start
        with patch.object(dc, "trash_verified", side_effect=slow_first_move):
            code, out = self.quiet(self.outbox.once)
        self.assertEqual(waited, [True])
        self.assertEqual((code, sorted(self.ledger()), len(self.trashed())), (0, names, 3))
        self.assertFalse([t for t in threading.enumerate() if t.daemon and t.is_alive() and t.name.startswith("Thread")])
        self.assertIn("başarılı 3, başarısız 0", out)

    def test_each_file_is_hashed_once_by_the_uploader(self):
        self.init_empty()
        self.series(3)
        with patch.object(dob, "sha256_file", side_effect=dob.sha256_file) as hashed:
            self.quiet(self.outbox.once)
        self.assertEqual(hashed.call_count, 3)

    def test_an_unexpected_error_while_recording_is_raised_not_swallowed(self):
        self.init_empty()
        self.series(2)
        with patch.object(dob.Outbox, "verify", side_effect=RuntimeError("beklenmedik")), \
                self.assertRaisesRegex(RuntimeError, "beklenmedik"):
            self.quiet(self.outbox.once)

    def test_speed_and_progress_go_to_the_journal(self):
        self.init_empty()
        self.series(1)
        self.drive.extra = [{"level": "notice", "msg": "  1.200 GiB / 2.400 GiB, 50%, 54.321 MiB/s, ETA 22s\n",
                             "stats": {"bytes": 1288490188, "speed": 56960000}}]
        _, out = self.quiet(self.outbox.once)
        self.assertIn("HIZ     1.200 GiB / 2.400 GiB, 50%, 54.321 MiB/s, ETA 22s", out)


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "Drive-Gonder"
        self.source.mkdir()
        self.state = self.root / "state"
        self.rclone = self.root / "rclone"
        self.rclone.write_text("placeholder for the path check", encoding="utf-8")
        isolate_trash(self)
        # Windows has no fcntl; the real lock is tested separately below. Everything else only needs a handle.
        self.fake_lock = patch("drive_outbox.acquire_lock", side_effect=lambda state: open(os.devnull, "w"))
        self.fake_lock.start()
        self.addCleanup(self.fake_lock.stop)

    def tearDown(self):
        self.temp.cleanup()

    def args(self, *mode):
        return ["--source", str(self.source), "--remote", REMOTE, "--state-dir", str(self.state),
                "--rclone", str(self.rclone), *mode]

    def test_state_dir_inside_the_outbox_is_refused(self):
        code = self.run_main(["--source", str(self.source), "--remote", REMOTE,
                              "--state-dir", str(self.source / "state"), "--rclone", str(self.rclone), "--status"])
        self.assertEqual(code, dob.EXIT_CONFIG)

    def test_init_with_leftover_file_exits_refused_without_creating_ledger(self):
        (self.source / "otomatik-test.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.run_main(self.args("--init")), dob.EXIT_REFUSED)
        self.assertFalse((self.state / "ledger.json").exists())

    def test_second_invocation_is_refused_while_a_run_holds_the_lock(self):
        if dob.fcntl is None:
            self.skipTest("file lock needs Linux fcntl")
        self.fake_lock.stop()   # use the real lock for this test only
        held = dob.acquire_lock(self.state)
        self.addCleanup(held.close)
        self.assertEqual(self.run_main(self.args("--once")), dob.EXIT_BUSY)

    def test_missing_rclone_is_a_config_error(self):
        self.assertEqual(self.run_main(["--source", str(self.source), "--remote", REMOTE,
                                        "--state-dir", str(self.state), "--rclone", str(self.root / "nope"), "--once"]),
                         dob.EXIT_CONFIG)

    def test_rclone_is_started_with_an_argument_list_and_no_shell(self):
        with patch("drive_outbox.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as run:
            dob.run_rclone(["/usr/bin/rclone", "copyto", "/a b/c;rm -rf x.mp4", "gdrive:Sunucu-Aktarim/c;rm -rf x.mp4"])
        args, kwargs = run.call_args
        self.assertIsInstance(args[0], list)
        self.assertFalse(kwargs.get("shell", False))

    def test_batch_rclone_gets_its_file_list_on_stdin_and_no_shell(self):
        written = []
        stdin = SimpleNamespace(write=written.append, close=lambda: None)
        with patch("drive_outbox.subprocess.Popen", return_value=SimpleNamespace(stdin=stdin)) as popen:
            dob.start_rclone(["/usr/bin/rclone", "copy", "/a b", REMOTE, "--files-from-raw", "-"], "c;rm -rf x.mp4\n")
        args, kwargs = popen.call_args
        self.assertIsInstance(args[0], list)
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(written, ["c;rm -rf x.mp4\n"])              # data on stdin, never a temp file on a full disk

    def test_parallel_and_limit_wait_come_from_the_environment_with_checked_ranges(self):
        with patch.dict(os.environ, {"UPLOAD_PARALEL": "4", "UPLOAD_LIMIT_BEKLEME_SAAT": "2,5"}):
            self.assertEqual(dob.setting("UPLOAD_PARALEL", 8, 1, 16), 4)
            self.assertEqual(dob.setting("UPLOAD_LIMIT_BEKLEME_SAAT", 4, 0.1, 48, float), 2.5)
        for bad in ("0", "17", "sekiz", "4.5"):
            with patch.dict(os.environ, {"UPLOAD_PARALEL": bad}), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(dob.setting("UPLOAD_PARALEL", 8, 1, 16), 8)
            self.assertIn("UPLOAD_PARALEL=" + bad + " geçersiz", out.getvalue())

    def test_full_disk_error_is_a_clear_line_not_a_traceback(self):
        with patch.object(dob.Outbox, "once", side_effect=OSError(errno.ENOSPC, "No space left on device")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = dob.main(self.args("--once"))
        self.assertEqual(code, dob.EXIT_FAIL)
        self.assertIn("disk dolu: Errno 28", out.getvalue())

    def run_main(self, argv):
        with contextlib.redirect_stdout(io.StringIO()):
            return dob.main(argv)


if __name__ == "__main__":
    unittest.main()
