import errno
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

LINUX_DIR = Path(__file__).resolve().parents[2] / "linux"
sys.path.insert(0, str(LINUX_DIR))
import drive_cleanup as dc   # noqa: E402

DATA = b"episode bytes"
LATE = 10 ** 10              # far past any retention window


def sha(data):
    return hashlib.sha256(data).hexdigest()


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.outbox = root / "Drive-Gonder"
        self.outbox.mkdir()
        self.state = root / "state"                 # outside the outbox, as in production
        self.state.mkdir()
        self.trash_dir = root / "Trash"
        self.files = self.trash_dir / "files"
        self.info = self.trash_dir / "info"
        self.elsewhere = root / "elsewhere"
        self.elsewhere.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def put(self, rel, data=DATA, base=None):
        path = (base or self.outbox) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def record(self, rel, data=DATA):
        # Same ledger shape drive_outbox.py writes; the module only reads it.
        path = self.state / dc.LEDGER
        ledger = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"version": 1, "uploaded": {}}
        ledger["uploaded"][rel] = {"sha256": sha(data), "size": len(data), "uploadedAt": "2026-10-30T10:00:00"}
        path.write_text(json.dumps(ledger), encoding="utf-8")

    def trash(self, path, digest=sha(DATA), size=len(DATA)):
        return dc.trash_verified(path, self.outbox, digest, size, self.state, trash_root=self.trash_dir)

    def receipts(self):
        return dc._load_receipts(self.state)

    def purge(self, now):
        return dc.purge_owned(self.state, now=now, trash_root=self.trash_dir)

    def symlink(self, target, link):
        try:
            os.symlink(target, link, target_is_directory=os.path.isdir(target))
        except OSError as e:
            self.skipTest(f"symlink olusturulamiyor: {e}")

    def listing(self, folder):
        return sorted(os.listdir(folder)) if folder.exists() else []


class TrashTests(CleanupTests):
    def test_verified_file_is_trashed_with_info(self):
        src = self.put("show/ep1.mkv")
        self.record("show/ep1.mkv")
        res = self.trash(src)
        self.assertEqual(res.status, dc.TRASHED, res.detail)
        self.assertFalse(os.path.lexists(src))
        self.assertEqual((self.files / "ep1.mkv").read_bytes(), DATA)
        lines = (self.info / "ep1.mkv.trashinfo").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "[Trash Info]")
        self.assertEqual(urllib.parse.unquote(lines[1].removeprefix("Path=")), os.path.abspath(src))
        self.assertRegex(lines[2], r"^DeletionDate=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")
        receipt = self.receipts()[0]
        self.assertEqual((receipt["state"], receipt["name"]), ("trashed", "ep1.mkv"))

    def test_wrong_digest_size_or_missing_ledger_is_refused(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.assertEqual(self.trash(src, sha(b"other")).status, dc.REFUSED)
        self.assertEqual(self.trash(src, size=len(DATA) + 1).status, dc.REFUSED)
        other = self.put("ep2.mkv")                  # no ledger entry for this file
        self.assertEqual(self.trash(other).status, dc.REFUSED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(other.read_bytes(), DATA)
        self.assertFalse(self.files.exists())        # refused before any Trash folder is touched

    def test_changed_source_is_refused(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        src.write_bytes(b"new bytes, same name")
        self.assertEqual(self.trash(src).status, dc.REFUSED)
        self.assertEqual(src.read_bytes(), b"new bytes, same name")

    def test_edit_during_handoff_keeps_outbox_file(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        real_link = os.link

        def edit_then_link(a, b, *args, **kwargs):
            Path(a).write_bytes(b"edited while handoff")   # same inode, new content
            return real_link(a, b, *args, **kwargs)

        with patch.object(dc.os, "link", side_effect=edit_then_link):
            res = self.trash(src)
        self.assertEqual(res.status, dc.REFUSED)
        self.assertEqual(src.read_bytes(), b"edited while handoff")
        self.assertEqual(self.listing(self.files), [])
        self.assertEqual(self.receipts(), [])

    def test_path_outside_outbox_is_refused(self):
        src = self.put("ep1.mkv", base=self.elsewhere)
        self.record("ep1.mkv")
        self.assertEqual(self.trash(src).status, dc.REFUSED)
        self.assertTrue(src.exists())

    def test_traversal_out_of_outbox_is_refused(self):
        self.put("ep1.mkv", base=self.elsewhere)
        self.record("ep1.mkv")
        dotted = self.outbox / ".." / "elsewhere" / "ep1.mkv"
        self.assertEqual(self.trash(dotted).status, dc.REFUSED)
        self.assertTrue((self.elsewhere / "ep1.mkv").exists())

    def test_symlink_file_is_refused(self):
        target = self.put("real.mkv", base=self.elsewhere)
        link = self.outbox / "link.mkv"
        self.symlink(target, link)
        self.record("link.mkv")
        self.assertEqual(self.trash(link).status, dc.REFUSED)
        self.assertTrue(target.exists())
        self.assertTrue(os.path.islink(link))

    def test_symlinked_folder_is_refused(self):
        self.symlink(self.elsewhere, self.outbox / "linked")
        self.put("linked/ep1.mkv", base=self.outbox)     # writes through the link into elsewhere
        self.record("linked/ep1.mkv")
        self.assertEqual(self.trash(self.outbox / "linked" / "ep1.mkv").status, dc.REFUSED)
        self.assertTrue((self.elsewhere / "ep1.mkv").exists())

    def test_state_inside_outbox_is_refused(self):
        src = self.put("ep1.mkv")
        state = self.outbox / "state"
        state.mkdir()
        res = dc.trash_verified(src, self.outbox, sha(DATA), len(DATA), state, trash_root=self.trash_dir)
        self.assertEqual(res.status, dc.REFUSED)
        self.assertTrue(src.exists())

    def test_existing_trash_item_is_never_overwritten(self):
        self.files.mkdir(parents=True)
        (self.files / "ep1.mkv").write_bytes(b"user's own")
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        res = self.trash(src)
        self.assertEqual(res.status, dc.TRASHED, res.detail)
        self.assertEqual((self.files / "ep1.mkv").read_bytes(), b"user's own")
        self.assertEqual(Path(res.path).read_bytes(), DATA)
        self.assertNotEqual(Path(res.path).name, "ep1.mkv")

    def test_generated_name_collision_moves_on(self):
        self.files.mkdir(parents=True)
        for name in ("ep1.mkv", "ep1.abcdef01.mkv"):
            (self.files / name).write_bytes(b"user's own")
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        with patch.object(dc.secrets, "token_hex", side_effect=["abcdef01", "12345678"]):
            res = self.trash(src)
        self.assertEqual(res.status, dc.TRASHED, res.detail)
        self.assertEqual(Path(res.path).name, "ep1.12345678.mkv")
        self.assertEqual((self.files / "ep1.abcdef01.mkv").read_bytes(), b"user's own")

    def test_receipt_write_failure_keeps_source(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        with patch.object(dc, "_save_receipts", side_effect=OSError("disk full")):
            res = self.trash(src)
        self.assertEqual(res.status, dc.FAILED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(self.listing(self.files), [])
        self.assertEqual(self.listing(self.info), [])

    def test_cross_device_link_failure_keeps_source(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            res = self.trash(src)
        self.assertEqual(res.status, dc.FAILED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(self.listing(self.files), [])
        self.assertEqual(self.listing(self.info), [])
        self.assertEqual(self.receipts(), [])

    def test_other_filesystem_is_refused_without_copy(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        with patch.object(dc, "_same_fs", return_value=False):
            res = self.trash(src)
        self.assertEqual(res.status, dc.REFUSED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(self.listing(self.files), [])

    def test_failed_trashed_receipt_rolls_back(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        real_save = dc._save_receipts

        def fail_on_trashed(state, receipts):
            if any(r["state"] == "trashed" for r in receipts):
                raise OSError("disk full")
            real_save(state, receipts)

        with patch.object(dc, "_save_receipts", side_effect=fail_on_trashed):
            res = self.trash(src)
        self.assertEqual(res.status, dc.FAILED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(self.listing(self.files), [])
        self.assertEqual(self.listing(self.info), [])
        self.assertEqual(self.receipts(), [])

    def test_failed_outbox_unlink_rolls_back(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        real_unlink = os.unlink

        def unlink(path, *args, **kwargs):
            if os.path.abspath(path) == os.path.abspath(src):
                raise PermissionError("locked")
            return real_unlink(path, *args, **kwargs)

        with patch.object(dc.os, "unlink", side_effect=unlink):
            res = self.trash(src)
        self.assertEqual(res.status, dc.FAILED)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertEqual(self.listing(self.files), [])
        self.assertEqual(self.listing(self.info), [])
        self.assertEqual(self.receipts(), [])

    def test_retry_after_failed_attempt_succeeds(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        with patch.object(dc.os, "link", side_effect=OSError(errno.EXDEV, "cross-device")):
            self.assertEqual(self.trash(src).status, dc.FAILED)
        self.assertEqual(self.trash(src).status, dc.TRASHED)
        self.assertFalse(src.exists())


class PurgeTests(CleanupTests):
    def test_owned_entry_is_purged_only_after_retention(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        unrelated = self.files / "mine.txt"
        unrelated.write_bytes(b"keep")
        trashed_at = self.receipts()[0]["trashed_at"]
        (res,) = self.purge(trashed_at + 119)
        self.assertEqual(res.status, dc.KEPT)
        self.assertTrue((self.files / "ep1.mkv").exists())
        (res,) = self.purge(trashed_at + 120)
        self.assertEqual(res.status, dc.PURGED)
        self.assertFalse((self.files / "ep1.mkv").exists())
        self.assertFalse((self.info / "ep1.mkv.trashinfo").exists())
        self.assertEqual(self.receipts(), [])
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_purge_without_receipts_does_nothing(self):
        self.assertEqual(dc.purge_owned(self.state / "none", now=LATE, trash_root=self.trash_dir), [])

    def test_restored_item_is_left_alone(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        restored = self.elsewhere / "ep1.mkv"
        os.replace(self.files / "ep1.mkv", restored)       # what a restore does
        os.unlink(self.info / "ep1.mkv.trashinfo")
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.GONE)
        self.assertEqual(restored.read_bytes(), DATA)
        self.assertEqual(self.receipts(), [])

    def test_changed_trash_content_is_kept(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        (self.files / "ep1.mkv").write_bytes(b"tampered")
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.REPLACED)
        self.assertEqual((self.files / "ep1.mkv").read_bytes(), b"tampered")
        self.assertEqual(self.receipts(), [])

    def test_replaced_trash_file_is_kept(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        os.unlink(self.files / "ep1.mkv")
        (self.files / "ep1.mkv").write_bytes(b"someone else's file")
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.REPLACED)
        self.assertEqual((self.files / "ep1.mkv").read_bytes(), b"someone else's file")

    def test_tampered_receipt_cannot_reach_other_files(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        victim = self.trash_dir.parent / "victim.txt"
        victim.write_bytes(b"not ours")
        path = self.state / dc.RECEIPTS
        data = json.loads(path.read_text(encoding="utf-8"))
        data["receipts"][0]["name"] = "../../victim.txt"
        path.write_text(json.dumps(data), encoding="utf-8")
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.ERROR)
        self.assertEqual(victim.read_bytes(), b"not ours")
        self.assertTrue((self.files / "ep1.mkv").exists())

    def test_corrupt_receipts_block_trashing(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        (self.state / dc.RECEIPTS).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.trash(src).status, dc.REFUSED)
        self.assertEqual(src.read_bytes(), DATA)

    def test_pending_receipt_with_file_is_kept(self):
        self.files.mkdir(parents=True)
        (self.files / "ep1.mkv").write_bytes(b"maybe ours")
        dc._save_receipts(self.state, [self._receipt("pending")])
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.KEPT)
        self.assertEqual((self.files / "ep1.mkv").read_bytes(), b"maybe ours")
        self.assertEqual(len(self.receipts()), 1)

    def test_pending_leftover_info_is_removed(self):
        self.info.mkdir(parents=True)
        receipt = self._receipt("pending")
        (self.info / "ep1.mkv.trashinfo").write_text(dc._info_text(receipt), encoding="utf-8")
        dc._save_receipts(self.state, [receipt])
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.GONE)
        self.assertFalse((self.info / "ep1.mkv.trashinfo").exists())
        self.assertEqual(self.receipts(), [])

    def test_symlinked_trash_files_folder_is_never_purged(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        moved = self.elsewhere / "files"
        os.replace(self.files, moved)                    # the same inode now sits outside Trash ...
        self.symlink(moved, self.files)                  # ... and Trash/files points at it
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.ERROR)
        self.assertTrue((moved / "ep1.mkv").exists())
        self.assertEqual(len(self.receipts()), 1)

    def test_symlinked_trash_root_is_never_purged(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        moved = self.elsewhere / "Trash"
        os.replace(self.trash_dir, moved)
        self.symlink(moved, self.trash_dir)
        (res,) = self.purge(LATE)
        self.assertEqual(res.status, dc.ERROR)
        self.assertTrue((moved / "files" / "ep1.mkv").exists())

    def test_restored_then_trashed_again_keeps_its_own_receipt(self):
        src = self.put("ep1.mkv")
        self.record("ep1.mkv")
        self.trash(src)
        os.replace(self.files / "ep1.mkv", src)          # restored to the outbox name ...
        os.unlink(self.info / "ep1.mkv.trashinfo")
        self.assertEqual(self.trash(src).status, dc.TRASHED)   # ... and moved again, same content
        first, second = self.receipts()
        self.assertNotEqual(first["name"], second["name"])
        path = self.state / dc.RECEIPTS
        data = json.loads(path.read_text(encoding="utf-8"))
        data["receipts"][0]["trashed_at"] -= 3600        # only the old receipt is past retention
        path.write_text(json.dumps(data), encoding="utf-8")
        results = self.purge(time.time())
        self.assertEqual(sorted(r.status for r in results), [dc.GONE, dc.KEPT])
        self.assertEqual((self.files / second["name"]).read_bytes(), DATA)

    def _receipt(self, state):
        return {"id": "t1", "rel": "ep1.mkv", "name": "ep1.mkv", "original": str(self.outbox / "ep1.mkv"),
                "sha256": sha(DATA), "size": len(DATA), "deleted": "2026-10-30T10:00:00",
                "state": state, "trashed_at": None, "dev": None, "ino": None}


class DefaultsTests(unittest.TestCase):
    def test_default_trash_follows_xdg_data_home(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": os.path.join("x", "data")}):
            self.assertEqual(dc.default_trash_root(), Path("x", "data") / "Trash")


if __name__ == "__main__":
    unittest.main()
