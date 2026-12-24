"""Remove a Drive-uploaded outbox file safely: move it to the Trash, then purge only the entries this module made.

Standard library only, no Qt. Same filesystem only: the Trash copy is a hard link, then the outbox name is removed.
Across devices (or without hard-link support) the call fails and the source stays; nothing is copied.

API (paths may be str or Path):
  trash_verified(source, outbox_root, expected_sha256, expected_size, state_dir, trash_root=None) -> Result
      Call only after drive_outbox.py has saved the ledger entry for this file; the entry is checked again here
      (read only). Statuses: TRASHED (done), CHANGED (outbox name now holds another file; Trash copy kept as owned),
      REFUSED (a safety check failed), FAILED (I/O error). Never uploads, creates or restores outbox files.
  purge_owned(state_dir, retention_seconds=DEFAULT_RETENTION (120), now=None, trash_root=None) -> list[Result]
      Deletes owned Trash entries older than the retention, after re-checking inode, size and SHA-256.
      Statuses: PURGED, KEPT, GONE (restored or missing), REPLACED (refused, ownership dropped), ERROR.
      ERROR (receipt kept, nothing deleted) when the Trash folder or its files/info folder is a symlink.
      An entry is eligible once 120 s have passed since the move; the cleanup timer adds its interval and hashing time.
trash_root=None means $XDG_DATA_HOME/Trash (default ~/.local/share/Trash).
Both calls hold a short flock on state_dir/trash-receipts.lock while they read and write the receipts (local work only,
no network). They never take the uploader's run lock (state_dir/lock), so the cleanup timer does not wait for a long
upload. Without fcntl (Windows) no lock is taken: the cleaner is Linux-only; the Windows tests run in one process.
CLI for the cleanup timer: python3 drive_cleanup.py --state-dir DIR. Logs PURGED and refusals; exit 1 on any ERROR.
A Trash name that an existing receipt still points at is never reused, so a restored and re-trashed file gets its
own receipt and an older receipt cannot purge it early. Limit: a same-user symlink swap in the microseconds between
the last check and an unlink is not defended (no dir_fd on this path).
"""
import argparse
import contextlib
import hashlib
import json
import os
import secrets
import stat
import sys
import time
import urllib.parse
import uuid
from collections import namedtuple
from pathlib import Path

try:
    import fcntl
except ImportError:      # Windows: no lock, see the module docstring
    fcntl = None

LEDGER = "ledger.json"            # written by drive_outbox.py; only read here
RECEIPTS = "trash-receipts.json"  # this module's ownership record, kept in state_dir
RECEIPTS_LOCK = "trash-receipts.lock"   # short flock around receipt reads and writes; not the uploader's run lock
RECEIPT_VERSION = 1
DEFAULT_RETENTION = 120           # seconds after the move before purge_owned deletes an owned entry
CHUNK = 1024 * 1024
NAME_TRIES = 20
TRASHED, CHANGED, REFUSED, FAILED = "trashed", "changed", "refused", "failed"
PURGED, KEPT, GONE, REPLACED, ERROR = "purged", "kept", "gone", "replaced", "error"

Result = namedtuple("Result", "status path detail")


class Refused(Exception):
    """A safety check failed; nothing was changed."""


def default_trash_root():
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(data_home) / "Trash"


def trash_verified(source, outbox_root, expected_sha256, expected_size, state_dir, trash_root=None):
    outbox, src, state = (Path(os.path.abspath(p)) for p in (outbox_root, source, state_dir))
    trash = Path(trash_root) if trash_root else default_trash_root()
    try:
        with _receipts_lock(state):
            rel, st = _check_source(src, outbox, state, expected_sha256, expected_size)
            files, info = _trash_dirs(trash)
            if not _same_fs(src, files):
                raise Refused("kaynak ve Çöp Kutusu farklı dosya sistemlerinde; taşınmadı, dosya yerinde")
            receipts = _load_receipts(state)
            taken = {r["name"] for r in receipts}             # names an existing receipt still points at
            for name in _candidate_names(src.name):
                if name in taken or os.path.lexists(files / name):
                    continue                                  # never overwrite a Trash item or reuse a receipt's name
                receipt = {"id": uuid.uuid4().hex, "rel": rel, "name": name, "original": str(src),
                           "sha256": expected_sha256, "size": expected_size, "deleted": _iso(time.time()),
                           "state": "pending", "trashed_at": None, "dev": None, "ino": None}
                _save_receipts(state, receipts + [receipt])   # recorded before the Trash changes
                info_path = info / (name + ".trashinfo")
                try:
                    _write_info(info_path, receipt)
                except FileExistsError:
                    _save_receipts(state, receipts)           # someone else's info file: try the next name
                    continue
                try:
                    os.link(src, files / name)
                except FileExistsError:
                    _forget(state, receipts, receipt, info_path)
                    continue
                except OSError:
                    _forget(state, receipts, receipt, info_path)
                    raise
                return _finish(src, st, expected_sha256, expected_size, files / name, info_path, receipts, receipt, state)
            raise Refused("Çöp Kutusu'nda kullanılabilir bir ad kalmadı")
    except Refused as e:
        return Result(REFUSED, str(src), str(e))
    except OSError as e:
        return Result(FAILED, str(src), f"Çöp Kutusu'na taşınamadı, kaynak yerinde ({e})")


def purge_owned(state_dir, retention_seconds=DEFAULT_RETENTION, now=None, trash_root=None):
    state = Path(os.path.abspath(state_dir))
    trash = Path(trash_root) if trash_root else default_trash_root()
    now = time.time() if now is None else now
    try:
        with _receipts_lock(state):
            try:
                receipts = _load_receipts(state)
            except Refused as e:
                return [Result(ERROR, str(state), str(e))]
            results, kept = [], []
            for receipt in receipts:
                result, keep = _purge_one(receipt, trash, now, retention_seconds)
                results.append(result)
                if keep:
                    kept.append(receipt)
            if len(kept) != len(receipts):
                try:
                    _save_receipts(state, kept)
                except OSError as e:
                    results.append(Result(ERROR, str(state), f"kayıt güncellenemedi: {e}"))
            return results
    except OSError as e:
        return [Result(ERROR, str(state), f"kayıt kilidi alınamadı: {e}")]


# ----- handoff -----

def _finish(src, st, sha, size, trash_path, info_path, receipts, receipt, state):
    # The Trash copy must be the verified version before the outbox name goes away.
    cst = os.lstat(trash_path)
    try:
        good = _ident(cst) == _ident(st) and _fingerprint(trash_path, cst) == (sha, size)
    except (OSError, Refused):
        good = False
    if not good:
        if _unlink_own_copy(src, trash_path, _ident(cst)):
            _forget(state, receipts, receipt, info_path)
        else:
            _save_receipts(state, receipts)               # file no longer matches our record: not ours
        return Result(REFUSED, str(src), "dosya kontrol sırasında değişti; kaynak yerinde bırakıldı")
    receipt.update(state="trashed", trashed_at=time.time(), dev=cst.st_dev, ino=cst.st_ino)
    try:
        _save_receipts(state, receipts + [receipt])
    except OSError:
        if _unlink_own_copy(src, trash_path, _ident(cst)):
            _forget(state, receipts, receipt, info_path)
        raise
    try:
        same = _ident(os.lstat(src)) == _ident(cst)
    except FileNotFoundError:
        same = False
    if not same:
        return Result(CHANGED, str(trash_path), "kaynak bu sırada değişti; yerinde bırakıldı, Çöp kopyası kayıtlı")
    try:
        os.unlink(src)
    except OSError:
        if _unlink_own_copy(src, trash_path, _ident(cst)):
            _forget(state, receipts, receipt, info_path)
        raise
    return Result(TRASHED, str(trash_path), f"geri alma bilgisi: {info_path}")


def _unlink_own_copy(src, trash_path, ident):
    # Our Trash hard link goes only while the outbox name still points at that inode, so no data is lost.
    try:
        if _ident(os.lstat(src)) != ident:
            return False
    except FileNotFoundError:
        return False
    os.unlink(trash_path)
    return True


def _forget(state, receipts, receipt, info_path):
    # Undoes a handoff that did not finish; any leftover is conservative and purge_owned reports or removes it.
    try:
        _remove_info(info_path, receipt)
        _save_receipts(state, receipts)
    except OSError:
        pass


# ----- purge -----

def _purge_one(receipt, trash, now, retention):
    path, info_path = trash / "files" / receipt["name"], trash / "info" / (receipt["name"] + ".trashinfo")
    problem = _trash_dir_problem(trash)                 # checked per receipt, just before any delete
    if problem:
        return Result(ERROR, str(path), problem), True
    try:
        if receipt["state"] == "pending":
            if os.path.lexists(path):
                return Result(KEPT, str(path), "yarım kalmış kayıt; dosya elle incelenmeli"), True
            _remove_info(info_path, receipt)
            return Result(GONE, str(path), "yarım kalmış kayıt temizlendi"), False
        if now - receipt["trashed_at"] < retention:
            return Result(KEPT, str(path), "bekleme süresi dolmadı"), True
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            _remove_info(info_path, receipt)
            return Result(GONE, str(path), "Çöp Kutusu'nda yok (geri yüklenmiş ya da silinmiş)"), False
        if not stat.S_ISREG(st.st_mode) or _ident(st) != (receipt["dev"], receipt["ino"]):
            return Result(REPLACED, str(path), "kayıtlı dosya yerine başka öğe var; silinmedi"), False
        try:
            same = _fingerprint(path, st) == (receipt["sha256"], receipt["size"])
        except Refused:
            same = False
        if not same:
            return Result(REPLACED, str(path), "içerik kayıttan farklı; silinmedi"), False
        os.unlink(path)
        _remove_info(info_path, receipt)
        return Result(PURGED, str(path), "Çöp Kutusu'ndan kalıcı silindi"), False
    except OSError as e:
        return Result(ERROR, str(path), f"silinemedi, kayıt korundu: {e}"), True


# ----- checks and helpers -----

def _check_source(src, outbox, state, sha, size):
    if type(size) is not int or not isinstance(sha, str):
        raise Refused("beklenen sha256 veya boyut geçersiz")
    if outbox not in src.parents:
        raise Refused("dosya gönderi klasörünün içinde değil")
    if state == outbox or outbox in state.parents:
        raise Refused("kayıt defteri gönderi klasörünün içinde olamaz")
    if stat.S_ISLNK(os.lstat(outbox).st_mode):
        raise Refused("gönderi klasörü bir bağlantı (symlink)")
    parts = src.relative_to(outbox).parts
    current = outbox
    for part in parts:
        current = current / part
        st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode):
            raise Refused(f"bağlantı (symlink) yolu: {part}")
    if not stat.S_ISREG(st.st_mode):
        raise Refused("normal dosya değil")
    rel = "/".join(parts)
    try:
        entry = json.loads((state / LEDGER).read_text(encoding="utf-8"))["uploaded"][rel]
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    if not isinstance(entry, dict) or entry.get("sha256") != sha or entry.get("size") != size:
        raise Refused("kayıt defterinde bu dosyanın bu sürümü yok; silme yapılmadı")
    if _fingerprint(src, st) != (sha, size):
        raise Refused("dosya kayıttan sonra değişmiş; silinmedi")
    return rel, st


def _fingerprint(path, st):
    # SHA-256 and size, only while path is still the regular file st describes; symlinks are not followed.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or _ident(opened) != _ident(st):
            raise Refused("dosya bu sırada değiştirildi")
        digest = hashlib.sha256()
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    if _sig(os.lstat(path)) != _sig(opened):
        raise Refused("dosya okunurken değiştirildi")
    return digest.hexdigest(), opened.st_size


def _trash_dir_problem(trash):
    # Purge must never follow a symlinked Trash folder: the delete would land in another directory.
    for d in (trash, trash / "files", trash / "info"):
        if os.path.islink(d):
            return f"Çöp klasörü bağlantı (symlink), silinmedi: {d}"
    return None


def _trash_dirs(trash):
    files, info = trash / "files", trash / "info"
    for d in (trash, files, info):
        os.makedirs(d, mode=0o700, exist_ok=True)
        if os.path.islink(d):
            raise Refused(f"Çöp klasörü bağlantı (symlink): {d}")
    return files, info


def _same_fs(a, b):
    return os.stat(a).st_dev == os.stat(b).st_dev


def _candidate_names(basename):
    yield basename
    stem, ext = os.path.splitext(basename)
    for _ in range(NAME_TRIES):
        yield f"{stem}.{secrets.token_hex(4)}{ext}"


def _write_info(path, receipt):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # FileExistsError: not ours, leave it alone
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_info_text(receipt))
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        os.unlink(path)
        raise


def _remove_info(info_path, receipt):
    # Only our exact text is removed; anything else at that name is not ours.
    try:
        with open(info_path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return
    if text == _info_text(receipt):
        os.unlink(info_path)


def _info_text(receipt):
    return ("[Trash Info]\n"
            f"Path={urllib.parse.quote(receipt['original'])}\n"
            f"DeletionDate={receipt['deleted']}\n")


def _load_receipts(state):
    try:
        data = json.loads((state / RECEIPTS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise Refused(f"Çöp kayıt dosyası okunamadı ({e}); hiçbir işlem yapılmadı")
    items = data.get("receipts") if isinstance(data, dict) and data.get("version") == RECEIPT_VERSION else None
    if not isinstance(items, list) or not all(_valid(r) for r in items):
        raise Refused("Çöp kayıt dosyası biçimi tanınmadı; hiçbir işlem yapılmadı")
    return items


def _valid(r):
    if not isinstance(r, dict) or not all(isinstance(r.get(k), str) for k in ("id", "rel", "name", "original", "deleted", "sha256")):
        return False
    if r["name"] in ("", ".", "..") or any(c in r["name"] for c in "/\\\0"):
        return False                                   # a tampered name must never point outside Trash/files
    if type(r.get("size")) is not int or r.get("state") not in ("pending", "trashed"):
        return False
    return r["state"] == "pending" or (type(r.get("dev")) is int and type(r.get("ino")) is int
                                       and type(r.get("trashed_at")) in (int, float))


def _save_receipts(state, receipts):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state / RECEIPTS
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": RECEIPT_VERSION, "receipts": receipts}, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _ident(st):
    return st.st_dev, st.st_ino


def _sig(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


@contextlib.contextmanager
def _receipts_lock(state):
    # "a" never truncates; the kernel drops the flock when the file closes or the process exits, so nothing goes stale.
    if fcntl is None:
        yield
        return
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(state / RECEIPTS_LOCK, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)     # waits only for another short receipts operation, never for an upload
        yield


# ----- command line (the cleanup timer runs this; stdlib only) -----

def log(event, text):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event:<7} {text}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Purge owned Trash entries older than the retention (see module docstring).")
    parser.add_argument("--state-dir", required=True, help="drive-outbox state folder (holds trash-receipts.json)")
    args = parser.parse_args(argv)
    code = 0
    for res in purge_owned(args.state_dir):
        if res.status == PURGED:
            log("PURGED", f"{res.path} ({res.detail})")
        elif res.status != KEPT:
            log("CLEANUP", f"{res.status}: {res.path}: {res.detail}")
        if res.status == ERROR:
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
