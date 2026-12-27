#!/usr/bin/env python3
"""Upload-once outbox for Drive: each file version is copied to rclone once and recorded in a local ledger.

A successful upload is recorded per (relative path, SHA-256). Files already gone from the outbox are never sent
again, whatever happens on Drive. A recorded version that is still (or again) in the outbox is checked on Drive: there
it is only moved to the Trash; if Drive answers "not found" it is sent again (user, 2026-11-27: a subtitle waited two
weeks under an old ledger entry); if Drive cannot be asked it waits for a later run.
Only after its ledger entry is saved (remote size checked) is the local file moved to the Trash by drive_cleanup.py;
a file whose upload failed or was not verified is never moved. Trash entries this tool made are purged 120 s after
the move, on every run and also by the independent drive-cleanup timer (drive_cleanup.py). The ledger lives outside
the outbox; a corrupt ledger stops the run instead of resetting it.
Files go up in batches: one "rclone copy --files-from-raw - --transfers N" per batch (Drive caps each upload session,
so the speed comes from parallel transfers). Its JSON log is read line by line and every file rclone reports as copied
is verified, recorded and trashed at once, one at a time. Batches repeat until nothing is ready, then the run ends and
the systemd timer starts the next one. Google's rate limit halves the transfers for a while, its daily upload limit
pauses the run for hours, an invalid token stops it with a clear message.
Environment (systemd drop-in): UPLOAD_PARALEL (1-16, default 8), UPLOAD_LIMIT_BEKLEME_SAAT (hours, default 4).
Run with --once from the systemd user timer; --init and --status are for the operator.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import errno
import hashlib
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import drive_cleanup as dc   # sits next to this file in linux/; the timer runs it by path, so it is importable

try:
    import fcntl
except ImportError:      # Windows test runs only: the uploader itself runs on Linux, where the lock exists
    fcntl = None

LEDGER_VERSION = 1
MIN_AGE = 120                     # seconds since last change; only a heuristic, the app hands off complete files
EXCLUDED_SUFFIXES = (".part", ".crdownload", ".tmp")
SUBTITLE_SUFFIXES = (".srt", ".vtt", ".ass")
VIDEO_SUFFIXES = (".mp4", ".mkv", ".webm", ".m4v")
STALE_PART_AGE = 24 * 3600
CHUNK = 1024 * 1024
EMPTY_DIR_AGE = 10 * 60           # an emptied folder goes after this long untouched (user, 2026-11-30); a download
                                  # that starts meanwhile recreates its folder anyway
DEFAULT_SOURCE = str(Path.home() / "Drive-Gonder")
DEFAULT_REMOTE = "gdrive:Sunucu-Aktarim"
DEFAULT_STATE = str(Path.home() / ".local/state/drive-outbox")
DEFAULT_PARALEL = 8
DEFAULT_LIMIT_WAIT_HOURS = 4
RATE_LIMIT_WAIT = 60              # seconds before files hit by Google's rate limit go again with half the transfers
AUTH_WAIT = 30 * 60               # an invalid token needs the operator: one attempt this often, never a retry loop
HASH_THREADS = 2                  # SHA-256 of the batch is worked out while rclone uploads it
VERIFIED, MISSING, UNKNOWN = "verified", "missing", "unknown"   # what Drive says about a recorded file
NOT_FOUND_CODES = (3, 4)          # rclone exit codes: directory not found, file not found
EXIT_FAIL, EXIT_CONFIG, EXIT_REFUSED, EXIT_BUSY = 1, 2, 3, 75
# Google problems in rclone's log, most serious first. The daily upload limit also says "userRateLimitExceeded", so it
# is matched before the rate limit; --drive-stop-on-upload-limit makes rclone name it "upload limit error".
AUTH, LIMIT, RATE = "auth", "limit", "rate"
PROBLEMS = ((AUTH, re.compile(r"invalid_grant|invalid_client|unauthorized_client|token expired|expired or revoked", re.I)),
            (LIMIT, re.compile(r"uploadLimitExceeded|upload limit error", re.I)),
            (RATE, re.compile(r"rate ?limit ?exceeded", re.I)))
COPIED = ("Copied", "Multi-thread Copied", "Updated modification time")
ERROR_LEVELS = ("error", "fatal", "critical")


class ConfigError(Exception):
    pass


class OutboxNotEmpty(Exception):
    pass


def log(event, text):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event:<7} {text}", flush=True)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def signature(st):
    return st.st_size, st.st_mtime_ns, st.st_ino


def write_json_atomic(path, data):
    # Temp file in the same folder, fsync, then replace: a crash leaves the old or the new file, never half of one.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)   # a half-written temp file would hold the space a full disk needs
        raise
    try:
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass   # directory fsync is not available everywhere; the replace itself already happened


def disk_error(e):
    return "disk dolu: Errno 28, diskte yer yok" if e.errno == errno.ENOSPC else str(e)


def run_rclone(argv):
    # Argument list, never a shell string: paths and remote names are not interpreted.
    proc = subprocess.run(argv, capture_output=True, text=True, shell=False, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def start_rclone(argv, listing):
    """Starts rclone with the file list on stdin (nothing is written to a possibly full disk); its log is read live."""
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", shell=False)
    with contextlib.suppress(BrokenPipeError):   # rclone stopped before reading the list; its log says why
        proc.stdin.write(listing)
    with contextlib.suppress(BrokenPipeError):
        proc.stdin.close()
    return proc


def parse(line):
    """(level, message, object, is_stats) of one rclone --use-json-log line; anything else counts as an error."""
    try:
        entry = json.loads(line)
    except ValueError:
        entry = None
    if not isinstance(entry, dict):
        return "error", line.strip(), None, False   # e.g. rclone stopped before its logger started
    obj = entry.get("object")
    return str(entry.get("level", "")), str(entry.get("msg", "")).strip(), obj if isinstance(obj, str) else None, "stats" in entry


def problem_of(text):
    return next((kind for kind, pattern in PROBLEMS if pattern.search(text)), None)


def setting(name, default, low, high, cast=int):
    """An environment setting (systemd drop-in); a bad value falls back to the default with a warning."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = cast(raw.replace(",", "."))
    except ValueError:
        value = None
    if value is None or not low <= value <= high:
        log("AYAR", f"{name}={raw} geçersiz ({low}-{high} olmalı); varsayılan {default} kullanılıyor")
        return default
    return value


def human(n):
    return f"{n / 1024**3:.1f} GiB" if n >= 1024**3 else f"{n / 1024**2:.1f} MiB"


def duration(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h} sa {m} dk" if h else f"{m} dk {s} sn" if m else f"{s} sn"


class Outbox:
    def __init__(self, source, remote, state_dir, rclone="rclone", run=run_rclone, start=start_rclone,
                 paralel=DEFAULT_PARALEL, limit_wait=DEFAULT_LIMIT_WAIT_HOURS * 3600, sleep=time.sleep):
        self.source = Path(source)
        self.remote = remote.rstrip("/")
        self.state_dir = Path(state_dir)
        self.rclone = rclone
        self.run = run
        self.start = start
        self.paralel = paralel
        self.limit_wait = limit_wait
        self.sleep = sleep
        self.ledger_path = self.state_dir / "ledger.json"
        self.cache_path = self.state_dir / "hashes.json"

    # ----- ledger -----

    def load_ledger(self):
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ConfigError("Kayıt defteri yok. Önce boş bir Drive-Gonder ile --init çalıştırın.")
        except (OSError, ValueError) as e:
            raise ConfigError(f"Kayıt defteri okunamadı ({e}). Dosya korundu; hiçbir dosya yüklenmedi, sıfırlanmadı.")
        uploaded = data.get("uploaded") if isinstance(data, dict) else None
        valid = isinstance(data, dict) and data.get("version") == LEDGER_VERSION and isinstance(uploaded, dict) and all(
            isinstance(r, dict) and isinstance(r.get("sha256"), str) and type(r.get("size")) is int for r in uploaded.values())
        if not valid:
            raise ConfigError("Kayıt defteri biçimi tanınmadı. Dosya korundu; hiçbir dosya yüklenmedi, sıfırlanmadı.")
        return data

    def save_ledger(self, data):
        write_json_atomic(self.ledger_path, data)

    def load_cache(self):
        try:
            cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return cache if isinstance(cache, dict) else {}
        except (OSError, ValueError):
            return {}   # only a speed-up: a bad cache is rebuilt from disk and never stops a run

    # ----- outbox scan -----

    def entries(self):
        if not self.source.is_dir():
            raise ConfigError(f"Gönderi klasörü yok: {self.source}")
        return list(self.source.iterdir())

    def files(self):
        for dirpath, dirnames, filenames in os.walk(self.source):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not os.path.islink(os.path.join(dirpath, d)))
            for name in sorted(filenames):
                yield Path(dirpath) / name

    def ready(self, path, now):
        """(None, lstat) for a file to upload, or (reason, None) for one to skip this run."""
        if path.is_symlink():
            return "bağlantı (symlink), atlandı", None
        if path.name.startswith(".") or path.name.lower().endswith(EXCLUDED_SUFFIXES):
            return "tamamlanmamış dosya", None
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return "normal dosya değil", None
        if now - st.st_mtime < MIN_AGE:
            return "yeni değişti, sonraki turda", None
        if path.suffix.lower() in SUBTITLE_SUFFIXES and self.video_pending(path.parent, now):
            return "videosu henüz bitmedi, bekliyor", None
        return None, st

    @staticmethod
    def video_pending(folder, now):
        for entry in os.scandir(folder):
            name = entry.name.lower()
            limit = (STALE_PART_AGE if name.endswith(EXCLUDED_SUFFIXES) else
                     MIN_AGE if name.endswith(VIDEO_SUFFIXES) else 0)
            try:
                if limit and now - entry.stat(follow_symlinks=False).st_mtime < limit:
                    return True
            except FileNotFoundError:
                return True
        return False

    def digest(self, path, st, rel, cache):
        sig = signature(st)
        cached = cache.get(rel)
        if isinstance(cached, dict) and (cached.get("size"), cached.get("mtime_ns"), cached.get("ino")) == sig:
            return cached.get("sha256")   # unchanged stat: no re-read of a 1 TB outbox every minute
        sha = sha256_file(path)
        if signature(os.lstat(path)) != sig:
            return None                   # changed while hashing: decide on a later run
        cache[rel] = {"size": sig[0], "mtime_ns": sig[1], "ino": sig[2], "sha256": sha}
        return sha

    def scan(self, ledger, cache, now, seen, noted, done, counts):
        """Files to upload now as {rel: (path, lstat)}; a recorded, unchanged file is only moved to the Trash."""
        t = time.time() if now is None else now
        batch = {}
        for path in self.files():
            rel = path.relative_to(self.source).as_posix()
            if rel in done:
                continue
            reason, st = self.ready(path, t)
            if not reason:
                seen.add(rel)
                recorded = ledger["uploaded"].get(rel)
                # Only a name already in the ledger needs its hash first; a new file is hashed once rclone sent it.
                sha = self.digest(path, st, rel, cache) if recorded else ""
                reason = "okunurken değişti" if sha is None else None
            if reason:
                if rel not in noted:   # once per run, however many batches look at it
                    noted.add(rel)
                    counts["SKIP"] += 1
                    log("SKIP", f"{rel}: {reason}")
                continue
            if recorded and recorded["sha256"] == sha and recorded["size"] == st.st_size:
                remote = self.remote_state(rel, st.st_size)
                if remote != MISSING:
                    counts["ALREADY"] += 1   # quiet per file: counted in the summary only
                    done.add(rel)
                    self.retry_trash(path, rel, sha, st.st_size, remote)   # an earlier move failed: retry it
                    continue
                log("RESEND", f"{rel}: kayıtta yüklü görünüyor ama Drive'da yok; yeniden gönderiliyor")
            batch[rel] = (path, st)
        return batch

    # ----- commands -----

    def init(self):
        if self.ledger_path.exists():
            raise ConfigError("Kayıt defteri zaten var; --init yeniden çalıştırılmadı.")
        found = self.entries()
        if found:
            names = ", ".join(sorted(p.name for p in found)[:10])
            raise OutboxNotEmpty(f"{len(found)} öğe var ({names}). Önce Drive'da doğrulanmış olanları Drive-Gonder DIŞINA taşıyın.")
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.save_ledger({"version": LEDGER_VERSION, "uploaded": {},
                          "createdAt": datetime.datetime.now().isoformat(timespec="seconds")})
        log("INIT", f"kayıt defteri oluşturuldu; gönderi klasörü boş: {self.source}")
        return 0

    def status(self):
        try:
            ledger = self.load_ledger()
        except ConfigError as e:
            log("STATUS", str(e))
            return EXIT_CONFIG
        known = ledger["uploaded"]
        names = [p.relative_to(self.source).as_posix() for p in self.files()]
        log("STATUS", f"kayıtlı sürüm: {len(known)}; klasördeki dosya: {len(names)}; kayıtsız isim: {sum(1 for n in names if n not in known)}")
        return 0

    def once(self, now=None):
        ledger = self.load_ledger()
        self.entries()    # the source must exist; it is never created here
        cache = self.load_cache()
        seen, noted, done = set(), set(), set()   # done: dealt with in this run; a failed file waits for the next run
        counts = {"SENT": 0, "ALREADY": 0, "SKIP": 0, "FAIL": 0}
        paralel, code = self.paralel, 0
        try:
            while True:   # the next batch starts at once: files finished meanwhile do not wait for the timer
                batch = self.scan(ledger, cache, now, seen, noted, done, counts)
                if not batch:
                    break
                problem, unsent, rate_failed = self.upload(batch, ledger, cache, paralel, counts)
                if problem == AUTH:
                    counts["FAIL"] += len(unsent)
                    log("YETKI", "Google Drive yetkisi geçersiz (invalid_grant / token süresi dolmuş). Gerekli: rclone config "
                        "reconnect gdrive: — ardından: systemctl --user restart --no-block drive-gonder.service. "
                        f"Düzelene kadar {AUTH_WAIT // 60} dakikada bir yalnız tek deneme yapılır.")
                    self.sleep(AUTH_WAIT)
                    code = EXIT_CONFIG
                    break
                if problem == LIMIT:
                    back = time.strftime("%H:%M", time.localtime(time.time() + self.limit_wait))
                    log("LIMIT", "Google Drive yükleme sınırı (günlük ~750 GB) veya depolama kotası doldu; hata döngüsüne "
                        f"girilmiyor. {self.limit_wait / 3600:g} saat bekleniyor, {back} civarı yeniden denenecek. "
                        "Hemen denemek için: systemctl --user restart --no-block drive-gonder.service")
                    self.sleep(self.limit_wait)
                    log("LIMIT", f"bekleme bitti; gönderilemeyen {len(unsent)} dosya yeniden deneniyor")
                    paralel = self.paralel
                    continue      # every file not sent goes again after the wait
                again = rate_failed if problem == RATE and paralel > 1 else set()
                counts["FAIL"] += len(unsent - again)
                done |= set(batch) - again
                if problem == RATE:
                    slower = max(1, paralel // 2)
                    log("SINIR", f"Google hız sınırı (rateLimitExceeded): paralel {paralel} → {slower}"
                        + (f"; {len(again)} dosya {RATE_LIMIT_WAIT} sn sonra yeniden denenecek" if again else ""))
                    paralel = slower
                    if again:
                        self.sleep(RATE_LIMIT_WAIT)
                else:
                    paralel = min(self.paralel, paralel * 2)   # the slowdown lasts only while Google limits
        finally:
            try:
                write_json_atomic(self.cache_path, {k: v for k, v in cache.items() if k in seen})   # drop deleted files
            except OSError:
                pass
            self.purge_trash()   # every run, idle or not; touches only Trash entries this tool made
            self.prune_empty(now)
            log("SUMMARY", f"gönderildi={counts['SENT']} zaten_yüklü={counts['ALREADY']} atlandı={counts['SKIP']} hata={counts['FAIL']}")
        return code or (EXIT_FAIL if counts["FAIL"] else 0)

    def prune_empty(self, now=None):
        """Folders left empty once their files went to Drive are removed (user, 2026-11-30: <Dizi>/Sezon N piled up),
        deepest first, so <Dizi>/Sezon 1/Kaynak/Video goes in one run. Only a folder untouched for EMPTY_DIR_AGE
        (its age read before anything is removed) with nothing in it; never the outbox itself, never a link.
        rmdir refuses a folder a file appeared in meanwhile."""
        now = time.time() if now is None else now
        try:
            walk = list(os.walk(self.source, topdown=False, followlinks=False))
            ages = {d: now - os.lstat(d).st_mtime for d, _sub, _files in walk}
        except OSError:
            return
        removed = set()
        for d, subs, files in walk:
            if os.path.normpath(d) == os.path.normpath(str(self.source)):
                continue
            if files or any(os.path.join(d, s) not in removed for s in subs) or ages.get(d, 0) < EMPTY_DIR_AGE:
                continue
            try:
                if os.path.islink(d):
                    continue
                os.rmdir(d)
                removed.add(d)
            except OSError:
                continue
        if removed:
            log("BOS", f"{len(removed)} boş klasör silindi")

    def copy_argv(self, paralel):
        # --files-from-raw: names are taken as they are (no comment or space handling); the folder layout is kept.
        # --checksum: a file already on Drive is skipped only if its MD5 matches. Chunk size comes from rclone.conf.
        return [self.rclone, "copy", str(self.source), self.remote, "--files-from-raw", "-", "--transfers", str(paralel),
                "--checksum", "--drive-stop-on-upload-limit", "--retries", "3", "--use-json-log", "--log-level", "INFO",
                "--stats", "30s", "--stats-one-line", "--stats-log-level", "NOTICE"]

    def upload(self, batch, ledger, cache, paralel, counts):
        """One rclone run for the batch. Returns (worst Google problem or None, files not sent, files the rate limit failed)."""
        total = sum(st.st_size for _, st in batch.values())
        log("PARTI", f"başladı: {len(batch)} dosya, {human(total)}, paralel {paralel}")
        began = time.monotonic()
        # Bookkeeping never holds up rclone: hashes are worked out while it uploads, and one helper thread records and
        # trashes the copied files one at a time (so the ledger is still written by a single writer).
        hasher = concurrent.futures.ThreadPoolExecutor(HASH_THREADS)
        shas = {rel: hasher.submit(self.digest, path, st, rel, cache) for rel, (path, st) in batch.items()}
        sent, failed, found, queued, errors = {}, {}, set(), set(), []   # sent: rel -> recorded
        copied = queue.Queue()
        recorder = threading.Thread(target=self.recorder, args=(copied, batch, shas, sent, ledger, cache, counts, errors),
                                    daemon=True)
        recorder.start()
        try:
            proc = self.start(self.copy_argv(paralel), "".join(rel + "\n" for rel in batch))
            try:
                for line in proc.stderr:
                    if not line.strip():
                        continue
                    level, text, obj, stats = parse(line)
                    kind = problem_of(text)
                    if kind:
                        found.add(kind)
                    rel = obj if obj in batch else None
                    if stats:
                        log("HIZ", text)
                    elif rel and text.startswith(COPIED):
                        failed.pop(rel, None)   # an earlier attempt failed, rclone's retry worked
                        if rel not in queued:
                            queued.add(rel)
                            copied.put(rel)
                    elif rel and level in ERROR_LEVELS:
                        failed[rel] = text
                    elif level not in ("info", "debug"):
                        log("RCLONE", text[:300])
            except BaseException:
                proc.kill()
                raise
        finally:
            copied.put(None)
            recorder.join()
        if errors:
            raise errors[0]
        code = proc.wait()
        problem = next((kind for kind, _ in PROBLEMS if kind in found), None)
        for rel, (path, st) in batch.items():
            if rel in sent:
                continue
            if rel in failed:
                log("FAIL", f"{rel}: {failed[rel][:300]}")
            elif problem != AUTH and self.verify(rel, st.st_size):
                # rclone logs nothing for a file it skipped as identical on Drive (e.g. sent before a ledger write failed)
                sent[rel] = self.record(rel, path, st, ledger, cache, counts, verified=True, sha=shas[rel])
            else:
                log("FAIL", f"{rel}: rclone sonuç bildirmedi (çıkış kodu {code}); kayıt yapılmadı")
        hasher.shutdown(cancel_futures=True)
        ok = [rel for rel, good in sent.items() if good]
        took = time.monotonic() - began
        speed = sum(batch[rel][1].st_size for rel in ok) / 1024**2 / max(took, 1)
        log("PARTI", f"bitti: {len(batch)} dosya, {human(total)}, {duration(took)}, ort. {speed:.1f} MiB/s, "
                     f"başarılı {len(ok)}, başarısız {len(batch) - len(ok)}")
        unsent = set(batch) - set(ok)
        return problem, unsent, {rel for rel in unsent if problem_of(failed.get(rel, "")) == RATE}

    def recorder(self, copied, batch, shas, sent, ledger, cache, counts, errors):
        """Helper thread of upload(): records the files rclone reported copied, in that order."""
        try:
            while (rel := copied.get()) is not None:
                sent[rel] = self.record(rel, *batch[rel], ledger, cache, counts, sha=shas[rel])
        except BaseException as e:   # upload() raises it once rclone's log is read to the end
            errors.append(e)

    def record(self, rel, path, st, ledger, cache, counts, verified=False, sha=None):
        """Records and trashes one file rclone sent. Any doubt leaves the file in place and returns False.
        sha: the hash worked out while it uploaded (a future), else it is computed here."""
        try:
            if signature(os.lstat(path)) == signature(st):
                sha = sha.result() if sha else self.digest(path, st, rel, cache)
            else:
                sha = None
        except OSError:
            sha = None
        if sha is None:
            log("FAIL", f"{rel}: yükleme sırasında değişti; kayıt yapılmadı, sonraki turda denenecek")
            return False
        if not verified and not self.verify(rel, st.st_size):
            log("FAIL", f"{rel}: uzak boyut doğrulanamadı; kayıt yapılmadı")
            return False
        ledger["uploaded"][rel] = {"sha256": sha, "size": st.st_size,
                                   "uploadedAt": datetime.datetime.now().isoformat(timespec="seconds")}
        try:
            self.save_ledger(ledger)
        except OSError as e:
            # The old ledger stays intact. Next run rclone finds the file on Drive (MD5 equal, not sent again), records it.
            log("FAIL", f"{rel}: Drive'a gitti ama kayıt defteri yazılamadı ({disk_error(e)}); dosya yerinde, "
                        "sonraki turda yeniden gönderilmeden kaydedilecek")
            return False
        counts["SENT"] += 1
        log("SENT", f"{rel} ({st.st_size} bayt)")
        self.trash_sent(path, rel, sha, st.st_size)   # only now: the ledger entry is already on disk
        return True

    def remote_state(self, rel, size):
        """VERIFIED (a file of this size), MISSING (Drive answered "not found", or a different size / a folder there),
        or UNKNOWN (Drive could not be asked: network, token, quota...). Only MISSING may cause a resend."""
        code, out, err = self.run([self.rclone, "lsjson", "--stat", "--no-modtime", "--no-mimetype", f"{self.remote}/{rel}"])
        if code in NOT_FOUND_CODES and "not found" in (err or "").lower():
            return MISSING
        if code:
            return UNKNOWN
        try:
            obj = json.loads(out)
            obj = obj[0] if isinstance(obj, list) and obj else obj
        except ValueError:
            return UNKNOWN
        if not isinstance(obj, dict):
            return UNKNOWN
        return VERIFIED if not obj.get("IsDir") and obj.get("Size") == size else MISSING

    def verify(self, rel, size):
        # Consistency check on the remote: exists, is a file, same size. Any doubt means "not recorded".
        return self.remote_state(rel, size) == VERIFIED

    # ----- local cleanup (drive_cleanup.py does every safety check; a refusal keeps the local file) -----

    def trash_sent(self, path, rel, sha, size):
        # Called only after the ledger entry for this exact version is saved.
        res = dc.trash_verified(path, self.source, sha, size, self.state_dir)
        if res.status == dc.TRASHED:
            log("TRASHED", f"{rel} -> {res.path}")
        else:
            log("CLEANUP", f"{rel}: yerinde bırakıldı ({res.status}): {res.detail}")

    def retry_trash(self, path, rel, sha, size, remote=None):
        # The ledger already holds this version (an earlier move failed): the local copy goes only once Drive has it.
        if (remote or self.remote_state(rel, size)) == VERIFIED:
            self.trash_sent(path, rel, sha, size)
        else:
            log("CLEANUP", f"{rel}: Drive'a ulaşılamadı, doğrulanamadı; yerinde bırakıldı, sonraki turda yeniden bakılacak")

    def purge_trash(self):
        for res in dc.purge_owned(self.state_dir):
            if res.status == dc.PURGED:
                log("PURGED", f"{res.path} ({res.detail})")
            elif res.status != dc.KEPT:
                log("CLEANUP", f"{res.status}: {res.path}: {res.detail}")


def acquire_lock(state_dir):
    if fcntl is None:
        raise ConfigError("Yükleyici kilidi Linux'ta çalışır.")
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(state_dir / "lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle   # held open for the whole run; the kernel releases it when the process exits


def main(argv=None):
    parser = argparse.ArgumentParser(description="Drive outbox: upload each file version once (see module docstring).")
    parser.add_argument("--source", default=DEFAULT_SOURCE, help="gönderi klasörü (Drive-Gonder)")
    parser.add_argument("--remote", default=DEFAULT_REMOTE, help="rclone uzak yolu, örn. gdrive:Sunucu-Aktarim")
    parser.add_argument("--state-dir", default=DEFAULT_STATE, help="kayıt defteri klasörü; gönderi klasörünün DIŞINDA olmalı")
    parser.add_argument("--rclone", default=shutil.which("rclone") or "/usr/bin/rclone")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true", help="ilk kurulum: gönderi klasörü boşken kayıt defteri oluşturur")
    mode.add_argument("--status", action="store_true", help="kayıt sayısını gösterir")
    mode.add_argument("--once", action="store_true", help="bir yükleme turu (zamanlayıcı bunu çağırır)")
    args = parser.parse_args(argv)
    source, state = Path(args.source).resolve(), Path(args.state_dir).resolve()
    if state == source or source in state.parents:
        log("ERROR", "kayıt defteri klasörü gönderi klasörünün içinde olamaz")
        return EXIT_CONFIG
    if not os.path.isfile(args.rclone):
        log("ERROR", f"rclone bulunamadı: {args.rclone}")
        return EXIT_CONFIG
    outbox = Outbox(args.source, args.remote, state, args.rclone,
                    paralel=setting("UPLOAD_PARALEL", DEFAULT_PARALEL, 1, 16),
                    limit_wait=setting("UPLOAD_LIMIT_BEKLEME_SAAT", DEFAULT_LIMIT_WAIT_HOURS, 0.1, 48, float) * 3600)
    lock = None
    try:
        lock = acquire_lock(state)
        if lock is None:
            log("BUSY", "başka bir yükleme turu çalışıyor; bu tur atlandı")
            return EXIT_BUSY
        if args.init:
            return outbox.init()
        if args.status:
            return outbox.status()
        return outbox.once()
    except OutboxNotEmpty as e:
        log("REFUSED", str(e))
        return EXIT_REFUSED
    except ConfigError as e:
        log("ERROR", str(e))
        return EXIT_CONFIG
    except OSError as e:   # e.g. a full disk: a clear line instead of a traceback; the timer tries again
        log("ERROR", f"{disk_error(e)}; bu tur durdu, zamanlayıcı bir sonraki turda yeniden dener")
        return EXIT_FAIL
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
