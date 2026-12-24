"""Persistent Anizium season queue; the browser resolves media, the existing store downloads it."""
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from . import paths, video
from .store import NewDownloadRequest, item_bytes, sanitize
from .handoff import hand_off, handoff_root, pair_split

LONG_SEASON = 50  # A conservative UI recommendation, not a known server limit.
SPACE_RESERVE = 2 * 1024**3
DISK_FULL = "Kayıt diskinde yer kalmadı; tamamlanan dosyalar korundu. Yer açılınca sezon kendiliğinden sürer (ya da Sürdür / yeniden dene)."
LOW_SPACE = "Kayıt diskinde sıradaki bölüm için yeterli boş alan yok. Yer açılınca sezon kendiliğinden sürer (ya da Sürdür / yeniden dene)."
DISK_WAIT = "Diskte yer bekleniyor: boş alan devam eşiğini geçince sıradaki bölüm yakalanır (journalctl -t linux-download-manager)."
# Per-episode fallback order (each stage runs once): selected MP4 -> 1440p (2K) MP4 -> 1080p MP4 -> HLS -> site Beta.
STAGE_ORDER = ("direct", "direct1440", "direct1080", "hls", "beta")
STAGE_KEY = {"direct": "", "direct1440": ":1440", "direct1080": ":1080", "hls": ":alternative", "beta": ":beta"}
STAGE_LABEL = {"direct": "MP4 en yüksek kalite", "direct1440": "MP4 1440p (2K)", "direct1080": "MP4 1080p", "hls": "HLS",
               "beta": "Beta"}
DIRECT_RETRY = {"direct1440": 1440, "direct1080": 1080}   # lower MP4 retries of the same player source
# Only real download failures move to the next stage; disk-full and other errors keep the current stage.
FALLBACK_ERROR = re.compile(r"HTTP (?:Error )?[45]\d\d|IncompleteRead|Connection|timed? out|fragment|parçası atlandı", re.I)
# One episode never stops the season: it is skipped and retried once at the end. A capture wait counts only while the
# extension polls; several skips in a row look like a site/session/browser problem, so the season pauses instead.
CAPTURE_WAIT = 5 * 60
POLL_FRESH = 150
SKIP_STREAK = 3


def bounded(numbers, limit, start=1):
    """Episodes from `start` on (start included); limit 0 keeps every remaining one, otherwise only the first `limit`."""
    numbers = [n for n in numbers if n >= start or start <= 1]   # start 1 = from the beginning, episode 0 included
    return numbers[:limit] if limit else numbers


def start_error(numbers, start):
    """Message when a known, sorted season list has no episode from `start` on; "" otherwise."""
    if numbers and numbers[-1] < start:
        return f"Başlangıç bölümü {start} bu sezonda yok; sezonda en fazla {numbers[-1]} bölüm var."
    return ""


def disk_full_message(message):
    # Genuine out-of-space errors (ENOSPC) keep partial files and completed episodes; only the wording changes.
    if message and ("No space left" in message or "Errno 28" in message):
        return DISK_FULL
    return message


def stage_target(stage, original):
    """Exact height a fallback stage must deliver; the first direct stage takes the highest the player offers."""
    return {**DIRECT_RETRY, "hls": min(1080, original), "beta": min(1080, original)}.get(stage, 0)


def next_stage(stage, original, available=()):
    """Stage after `stage`, or None at the end. A lower MP4 retry runs only below the original pick and, when the
    player's list is known, only at a height it offers (a missing 2K is not waited for); HLS and Beta always follow."""
    for nxt in STAGE_ORDER[STAGE_ORDER.index(stage) + 1:]:
        height = DIRECT_RETRY.get(nxt)
        if not height or (height < original and (not available or height in available)):
            return nxt
    return None


def url_height(url):
    match = re.search(r"(2160|1440|1080|720|480|360)p", url or "", re.I)
    return int(match[1]) if match else 0


def episode_numbers(urls, path, season):
    if not isinstance(urls, list) or len(urls) > 999:
        raise ValueError("Bölüm listesi en fazla 999 bölüm içerebilir.")
    numbers = set()
    for raw in urls:
        p, s, n = episode_url(raw)
        if (p, s) != (path, season):
            raise ValueError("Bölüm listesi başka seriye/sezona ait.")
        numbers.add(n)
    if numbers and numbers != set(range(0 if 0 in numbers else 1, max(numbers) + 1)):   # some seasons open with episode 0
        raise ValueError("Bölüm listesi eksik.")
    return sorted(numbers)


def media_size(value):
    return value if type(value) is int and 0 < value <= 10 * 1024**4 else 0


def estimated_space(count, sample, softsub):
    # shortcut: one observed episode is a sample; use per-episode sizes when the site exposes them.
    return int(count * sample * (2 if softsub else 1) * 1.05) if count and sample else 0


def episode_url(raw):
    u = urlsplit(str(raw))
    q = parse_qs(u.query)
    if u.scheme != "https" or u.netloc != "anizium.co" or not re.fullmatch(r"/watch/\d+/?", u.path):
        raise ValueError("Yalnız Anizium bölüm bağlantıları destekleniyor.")
    season, episode = q.get("season", [""])[0], q.get("episode", [""])[0]
    if not re.fullmatch(r"\d{1,3}", season) or not re.fullmatch(r"\d{1,3}", episode) or int(episode) < 0:   # season 0: Anizium specials (user, 2026-11-27)
        raise ValueError("Geçersiz sezon/bölüm.")
    return u.path.rstrip("/"), int(season), int(episode)


def probe(path):
    tool = video.locate_ffprobe()
    if not tool:
        raise ValueError("ffprobe bulunamadı. Ayarlar > Video bölümünden FFmpeg kurun.")
    p = subprocess.run([tool, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                       capture_output=True, timeout=20, creationflags=video.CREATE_NO_WINDOW)
    if p.returncode:
        raise ValueError("Medya doğrulanamadı: " + Path(path).name)
    return json.loads(p.stdout)


def validate_softsub(source, target, language):
    src, dst = probe(source), probe(target)
    def tracks(data, kind):
        return [s for s in data["streams"] if s["codec_type"] == kind]
    sv, dv = tracks(src, "video"), tracks(dst, "video")
    sa, da, subs = tracks(src, "audio"), tracks(dst, "audio"), tracks(dst, "subtitle")
    if len(sv) != 1 or len(dv) != 1 or not sa:
        raise ValueError("Video veya ses parçası eksik.")
    if any(sv[0].get(k) != dv[0].get(k) for k in ("codec_name", "width", "height")) or [s["codec_name"] for s in sa] != [s["codec_name"] for s in da]:
        raise ValueError("Çıktının görüntü/ses özellikleri kaynakla eşleşmiyor.")
    if len(subs) != 1 or subs[0]["codec_name"] != "subrip" or subs[0].get("tags", {}).get("language") != language or subs[0].get("disposition", {}).get("default") != 1:
        raise ValueError("Seçilebilir altyazı doğrulanamadı.")
    duration = dv[0].get("tags", {}).get("DURATION", "").split(":")
    if len(duration) != 3 or abs(sum(float(n) * w for n, w in zip(duration, (3600, 60, 1))) - float(src["format"]["duration"])) > 2:
        raise ValueError("Kaynak ve çıktı video süreleri eşleşmiyor.")
    if Path(target).stat().st_size <= 0:
        raise ValueError("Boş çıktı dosyası.")


def finished_softsub(job):
    return job["state"] == "completed" and bool(job["episodes"]) and all(
        ep["state"] == "completed" and ep.get("output") for ep in job["episodes"])


def active_episode(job):
    """The episode in work: the first one not completed, skipped or failed (skipped ones come back at the end)."""
    return next((e for e in job["episodes"] if e["state"] not in ("completed", "skipped", "failed")), None)


class SeasonQueue(QObject):
    changed = Signal()
    preview_requested = Signal(object)
    completed = Signal(object)
    handoff_failed = Signal(str, str)   # name, message

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.file = paths.data_dir() / "seasons.json"
        self.jobs = []
        self.process = None
        self.closing = False
        self.load_error = ""
        self.restore_pending = True
        self.polled = {}   # job id -> last /seasons/next of the extension; memory only, so a restart never skips
        self.disk_checked = {}   # job id -> last free-space check of a season stopped for disk space
        migrated = False
        if self.file.exists():
            try:
                self.jobs = json.loads(self.file.read_text(encoding="utf-8"))
                if not isinstance(self.jobs, list):
                    raise ValueError("Sezon kaydı liste değil.")
                for j in self.jobs:
                    j["seen"] = time.time()
                    if j["state"] == "muxing":
                        j["state"] = "softsub_queued" if j.get("softsubOnly") else "downloading"
                    for ep in j.get("episodes", []):
                        migrated = self.migrate(ep) or migrated
            except Exception as e:
                self.jobs = []
                self.load_error = f"Sezon kayıtları okunamadı; dosya korunuyor: {e}"
        if not self.load_error and (migrated or any(finished_softsub(j) for j in self.jobs)):
            self.save()
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def save(self):
        if self.load_error:
            raise ValueError(self.load_error)
        tmp = self.file.with_suffix(".tmp")
        pending = [j for j in self.jobs if not finished_softsub(j)]
        tmp.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(10):
            try:
                tmp.replace(self.file)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.05)  # Windows readers can briefly prevent replacing an open file.
        self.jobs[:] = pending
        self.changed.emit()

    def migrate(self, ep):
        """Episodes saved before fallback stages. A failed same-quality HLS retry moves on to the next stage on load."""
        if "stage" in ep or ep.get("state") == "completed":   # finished episodes keep their saved records as they are
            return False
        ep["stage"], ep["attempt"] = "direct", ""
        ep["failedIds"] = [ep.pop("failedVideoId")] if ep.get("failedVideoId") else []
        if ep.pop("alternative", False):
            original = ep.get("minimumHeight", 0)
            ep["originalHeight"], ep["target"], ep["stage"] = original, original, "hls"
            failed = self.store.get(ep["ids"].get("video"))
            if failed and failed.state in ("failed", "cancelled"):
                ep["failedIds"].append(failed.id)
                ep["ids"].pop("video", None)
                # A higher original goes to the lower MP4 retries first; a 1080p-or-lower original has none left.
                ep["stage"] = next_stage("direct" if original > 1080 else "hls", original)
                ep["target"], ep["attempt"] = stage_target(ep["stage"], original), str(uuid.uuid4())
        ep.pop("minimumHeight", None)
        return True

    def advance(self, ep, failed=None):
        """Starts the next fallback stage. The failed item keeps its record and partial files until the episode has a verified copy."""
        stage, original = ep.get("stage", "direct"), ep.get("originalHeight", 0)
        nxt = next_stage(stage, original, ep.get("availableHeights", ()))
        if nxt:
            if failed:
                ep.setdefault("failedIds", []).append(failed.id)
            ep["stage"], ep["target"] = nxt, stage_target(nxt, original)
            ep["attempt"] = str(uuid.uuid4())
            ep["ids"].pop("video", None)
            ep.pop("sources", None)
            self.save()
        return nxt

    def create(self, descriptor, seasons, folder, height, language, auto_softsub=False, connection_mode="auto",
               episode_limit=0, allow_low_space=False, start_episode=1):
        path, _, _ = episode_url(descriptor["url"])
        if self.load_error:
            raise ValueError(self.load_error)
        root = Path(folder)
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("Mevcut bir kayıt klasörü seçin.")
        if height not in (0, 1080, 2160) or language not in ("tur", "eng"):
            raise ValueError("Geçersiz kalite/altyazı dili.")
        if not seasons or not set(seasons).issubset(set(descriptor["seasons"])):
            raise ValueError("Sayfada bulunan sezonlardan seçim yapın.")
        title = sanitize(str(descriptor["title"])[:100]).strip(" .")
        if not title:
            raise ValueError("Dizi adı boş olamaz.")
        if not isinstance(auto_softsub, bool):
            raise ValueError("Geçersiz otomatik softsub seçimi.")
        if connection_mode not in ("auto", "current"):
            raise ValueError("Geçersiz bağlantı seçimi.")
        if type(episode_limit) is not int or not 0 <= episode_limit <= 999:
            raise ValueError("Bölüm limiti 0 (hepsi) ile 999 arasında olmalı.")
        if not isinstance(allow_low_space, bool):
            raise ValueError("Geçersiz disk alanı onayı.")
        if type(start_episode) is not int or not 1 <= start_episode <= 999:
            raise ValueError("Başlangıç bölümü 1 ile 999 arasında olmalı.")
        if auto_softsub and (not video.locate_ffmpeg() or not video.locate_ffprobe()):
            raise ValueError("FFmpeg ve ffprobe kurulmalı (Ayarlar > Video).")
        season = descriptor.get("season", seasons[0])
        listed = episode_numbers(descriptor.get("episodes", []), path, season) if season in seasons else []
        error = start_error(listed, start_episode)
        if error:
            raise ValueError(error)
        known = len(bounded(listed, episode_limit, start_episode))
        required = estimated_space(known, media_size(descriptor.get("sampleSize")), auto_softsub)
        low = shutil.disk_usage(root).free < max(SPACE_RESERVE, required + SPACE_RESERVE)
        # The estimate is a sample, so it can be wrong: the user may accept the risk explicitly (recorded per season).
        if low and not allow_low_space:
            if required:
                raise ValueError(f"Tahmini alan {required / 1024**3:.1f} GiB + 2 GiB pay; kayıt diskinde yeterli boş alan yok. Bölüm limitini düşürün, yer açın veya disk uyarısını onaylayın.")
            raise ValueError("Kayıt diskinde en az 2 GB boş alan gerekli. Yer açın veya disk uyarısını onaylayın.")
        single = episode_limit == 1   # TürkAnime fallback (anizium_lookup.py): one-episode jobs of one season may coexist
        for season in sorted(set(seasons)):
            if any(j["path"] == path and j["season"] == season and not (
                    single and j.get("episodeLimit") == 1 and j.get("startEpisode") != start_episode) for j in self.jobs):
                raise ValueError(f"Sezon {season} zaten listede. Mevcut işi sürdürün.")
        for season in sorted(set(seasons)):
            self.jobs.append(dict(id=str(uuid.uuid4()), client=descriptor["client"], path=path, title=title,
                season=season, height=height, language=language, root=str(root / title / f"Sezon {season}"),
                autoSoftsub=auto_softsub, connectionMode=connection_mode, episodeLimit=episode_limit, startEpisode=start_episode,
                lowSpaceAccepted=low, state="awaiting_browser", error="", episodes=[], seen=time.time(),
                token=str(uuid.uuid4())))
        self.save()

    def current(self):
        return next((j for j in self.jobs if j["state"] not in ("completed", "failed", "paused")), None) or next((j for j in self.jobs if j["state"] != "completed"), None)

    def next(self, client):
        j = self.current()
        if not j or j["state"] != "awaiting_browser" or j["client"] != client:
            return None
        if not self.store.can_start_in(j["root"]):
            return None   # no capture while downloads wait for space: signed links would expire in the queue
        self.polled[j["id"]] = time.time()
        ep = active_episode(j)
        if j["episodes"] and not ep:
            return None
        number = ep["number"] if ep else j.get("startEpisode", 1)
        target = ep.get("target", 0) if ep else 0
        return dict(id=j["id"], token=j["token"], url=f"https://anizium.co{j['path']}?season={j['season']}&episode={number}",
                    season=j["season"], episode=number, language=j["language"], height=target or j["height"],
                    stage=ep.get("stage", "direct") if ep else "direct", exactHeight=target,
                    attempt=ep.get("attempt", "") if ep else "", avoid=self.failed_urls(ep) if ep else [])

    def failed_urls(self, ep):
        """Addresses of this episode's earlier failed video records; a later stage must not pick them again."""
        return [i.url for i in (self.store.get(fid) for fid in ep.get("failedIds", [])) if i]

    def capture(self, obj):
        j = self.current()
        if not j or obj.get("id") != j["id"] or obj.get("token") != j["token"] or obj.get("client") != j["client"]:
            raise ValueError("Sezon görevi eşleşmedi.")
        if j["state"] != "awaiting_browser":
            return
        path, season, number = episode_url(obj.get("pageUrl"))
        if (path, season) != (j["path"], j["season"]):
            raise ValueError("Yanlış sezon sayfası.")
        if not j["episodes"]:
            listed = episode_numbers(obj.get("episodes", []), path, season)
            numbers = bounded(listed, j.get("episodeLimit", 0), j.get("startEpisode", 1))
            if not numbers:
                error = start_error(listed, j.get("startEpisode", 1))
                if error:   # the browser's full list is authoritative, so this season cannot run from the start
                    j["state"], j["error"] = "failed", error
                    self.save()
                    raise ValueError(error)
                raise ValueError("Bölüm listesi eksik veya boş.")
            j["episodes"] = [dict(number=n, state="waiting", ids={}, output="") for n in sorted(numbers)]
            self.save()
        ep = active_episode(j)
        if not ep or ep["number"] != number:
            raise ValueError("Sıradaki bölüm bekleniyor.")
        stage, target = ep.get("stage", "direct"), ep.get("target", 0)
        if obj.get("stage", "direct") != stage or obj.get("attempt", "") != ep.get("attempt", ""):
            raise ValueError("Eski kaynak aşaması yakalandı; sıradaki kaynak bekleniyor.")
        media = obj.get("media", {})
        if not isinstance(media, dict) or not isinstance(obj.get("episodes", []), list):
            raise ValueError("Geçersiz medya/bölüm listesi.")
        for role in ("video", "subtitle"):
            if not isinstance(media.get(role), dict) or not isinstance(media[role].get("cookies", []), list):
                raise ValueError("Geçersiz medya/oturum verisi.")
            if len(media[role].get("cookies", [])) > 1000 or any(not isinstance(c, dict) for c in media[role].get("cookies", [])):
                raise ValueError("Geçersiz çerez listesi.")
            u = urlsplit(str(media.get(role, {}).get("url", "")))
            if u.scheme != "https" or not u.hostname or u.username or u.password:
                raise ValueError("Video ve altyazı birlikte yakalanmalı.")
            if role == "subtitle" and not re.search(r"\.(srt|vtt)(?:$|[?&])", u.path + "?" + u.query, re.I):
                raise ValueError("Bu sürüm SRT/WebVTT altyazılarını destekliyor.")
        m = media["video"]
        is_hls = bool(re.search(r"\.m3u8(?:$|[?&])", m["url"], re.I))
        if stage == "hls" and (obj.get("playerServer") != 2 or not is_hls):
            raise ValueError("HLS kaynağı henüz yakalanmadı; kalite düşürülmedi.")
        if stage in DIRECT_RETRY and is_hls:
            raise ValueError(f"{STAGE_LABEL[stage]} kaynağı henüz yakalanmadı; kalite düşürülmedi.")
        if stage == "beta" and obj.get("playerBeta") is not True:
            raise ValueError("Beta kaynağı sayfada etkin değil; bekleniyor.")
        if m["url"] in self.failed_urls(ep):
            raise ValueError("Bu video adresi daha önce başarısız oldu; başka kaynak bekleniyor.")
        heights = obj.get("availableHeights")
        if (not isinstance(heights, list) or not heights or len(heights) > 32
                or any(type(n) is not int or not 144 <= n <= 8640 for n in heights)):
            raise ValueError("Oynatıcı kalite listesi doğrulanamadı. Eklentiyi güncelleyip sayfayı yenileyin.")
        cap = target or j["height"]
        allowed = [n for n in heights if not cap or n <= cap]
        want = target or (max(allowed) if allowed else 0)
        if target and allowed and max(allowed) != target:
            raise ValueError(f"{target}p kalite oynatıcıda henüz yok; daha düşük kalite kullanılmadı.")
        if (not allowed or (ep.get("replacedVideoId") and max(allowed) < 2160) or obj.get("selectedHeight") != want
                or m.get("height") != want):
            raise ValueError(f"{target}p hedef kalitesi henüz yakalanmadı; daha düşük kalite kullanılmadı." if target
                             else "Seçilen en yüksek kalite henüz yakalanmadı; düşük kalitede indirme başlatılmadı.")
        if url_height(m["url"]) not in (0, want):
            raise ValueError("Video bağlantısı seçilen kaliteyle eşleşmedi; indirme başlatılmadı.")
        if stage == "direct":
            ep["originalHeight"], ep["availableHeights"] = want, heights
        root = Path(j["root"])
        while not root.exists():
            root = root.parent
        required = estimated_space(1, media_size(m.get("size")), j.get("autoSoftsub", True))
        if stage != "direct":
            old = self.store.get(ep["failedIds"][-1]) if ep.get("failedIds") else None
            sample = max(media_size(m.get("size")), media_size(old.totalBytes) if old else 0)
            required = estimated_space(1, sample, True)  # HLS source and verified MP4 briefly coexist.
        if not self.store.can_start_in(j["root"], required):
            raise ValueError(DISK_WAIT)   # nothing recorded: the first poll after the wait captures fresh links
        if not j.get("lowSpaceAccepted") and shutil.disk_usage(root).free < required + SPACE_RESERVE:
            j["state"], j["error"] = "failed", LOW_SPACE
            self.save()
            raise ValueError(j["error"])
        segments = 1 if stage != "direct" or (j.get("connectionMode") == "auto" and len(j["episodes"]) >= LONG_SEASON) else None
        for role in ("video", "subtitle"):
            key = f"{j['id']}:{number}:{role}" + (STAGE_KEY[stage] if role == "video" else "")
            item = next((i for i in self.store.items if i.seasonKey == key), None)
            if not item:
                m = media[role]
                ext = ".vtt" if role == "subtitle" and ".vtt" in m["url"].lower() else ".srt"
                name = f"{j['title']} - S{season:02d}E{number:02d}" + (ext if role == "subtitle" else "")
                req = NewDownloadRequest(url=m["url"], fileName=name, kind="video" if role == "video" else "file",
                    referer=obj["pageUrl"], userAgent=str(obj.get("userAgent", ""))[:512],
                    cookieHeader=str(m.get("cookieHeader", ""))[:32768], cookies=m.get("cookies", []),
                    videoMaxHeight=cap, videoContainer="mp4", directory=str(Path(j["root"]) / "Kaynak"), seasonKey=key,
                    segments=segments)
                item = self.store.add(req, start=False, announce=False)
            elif item.state in ("failed", "cancelled"):
                # Refresh expired media URLs on the same durable job instead of adding another download.
                m = media[role]
                item.url = m["url"]
                item.headers["Cookie"] = str(m.get("cookieHeader", ""))[:32768]
                item.headers["Referer"] = obj["pageUrl"]
                if role == "video" and m.get("cookies"):
                    item.cookieFile = self.store._write_cookie_file(m["cookies"], item.id)
            if self.store.save() is False:
                raise ValueError("İndirme kaydı diske yazılamadı; indirme başlatılmadı.")
            ep["ids"][role] = item.id
            self.save()
            if item.state in ("paused", "failed", "cancelled"):
                self.store.resume(item.id)
        ep["state"], j["state"], j["error"] = "downloading", "downloading", ""
        self.save()

    def action(self, id_, action):
        j = next(j for j in self.jobs if j["id"] == id_)
        if action == "cancel":
            if j["state"] != "completed":
                self.action(id_, "pause")
            for item in list(self.store.items):
                if item.seasonKey.startswith(j["id"] + ":"):
                    if item.state != "completed":
                        self.store.cancel(item.id)
                    item.seasonKey = ""
            self.store.save()
            self.jobs.remove(j)
            self.save()
            return
        if action == "prioritize":
            if j["state"] == "completed":
                return
            other = self.current()
            if other and other is not j and other["state"] not in ("completed", "paused", "failed"):
                self.action(other["id"], "pause")
            self.jobs.remove(j)
            self.jobs.insert(0, j)
            self.action(id_, "resume")
            return
        if action == "softsub":
            if j["state"] != "completed" or not j["episodes"]:
                raise ValueError("Önce seçilen sezonun bütün indirmeleri tamamlanmalı.")
            if not video.locate_ffmpeg() or not video.locate_ffprobe():
                raise ValueError("FFmpeg ve ffprobe kurulmalı (Ayarlar > Video).")
            pending = [e for e in j["episodes"] if not e.get("output") or not Path(e["output"]).is_file()]
            for ep in pending:
                self.sources(ep)
            if pending:
                for ep in pending:
                    ep["state"] = "downloaded"
                j["softsubOnly"], j["state"], j["error"] = True, "softsub_queued", ""
                j["completionNotified"] = False
                self.save()
            return len(pending)
        if action == "handoff":
            if j["state"] != "completed" or not j["episodes"]:
                raise ValueError("Önce seçilen sezonun bütün indirmeleri tamamlanmalı.")
            if j.get("autoSoftsub", True) or j.get("softsubOnly"):
                raise ValueError("Softsub işleri hedefe taşınmaz.")
            if not self.store.settings.completedHandoffDirectory:
                raise ValueError("Önce Ayarlar > Genel bölümünde hedef klasörü seçin.")
            for ep in j["episodes"]:
                self.hand_off_episode(j, ep)
            return
        if j["state"] == "completed":
            return
        if action == "pause":
            j["state"] = "paused"
            j["token"] = str(uuid.uuid4())  # Reject browser captures already in flight.
            if not j.get("softsubOnly"):
                for ep in j["episodes"]:
                    for id_ in ep["ids"].values():
                        self.store.pause(id_)
            if self.process and j.get("id") == self.process.property("seasonId"):
                self.process.kill()
        elif action == "resume":
            active = self.current()
            if active is not j and active and active["state"] not in ("completed", "paused", "failed"):
                j["state"], j["error"] = "queued", ""
                self.save()
                return
            j["error"], j["skipStreak"] = "", 0
            if j.get("softsubOnly"):
                j["state"] = "softsub_queued"
                self.save()
                return
            if j["episodes"] and not active_episode(j):
                for e in j["episodes"]:
                    if e["state"] == "failed":
                        self.retry_episode(e)   # the user's own retry of episodes that failed twice
                self.continue_season(j)
                if not active_episode(j):
                    self.save()
                    return
            ep = active_episode(j)
            j["state"] = "downloading" if ep and len(ep["ids"]) == 2 else "awaiting_browser"
            j["seen"] = time.time()
            if ep:
                items = [self.store.get(ep["ids"].get(role)) for role in ("video", "subtitle")]
                # Recapture missing records through the browser; capture reuses surviving season keys.
                if any(i is None or i.state in ("failed", "cancelled") for i in items):
                    j["state"] = "awaiting_browser"
                    self.save()
                    return
                for id_ in ep["ids"].values():
                    self.store.resume(id_)
        else:
            raise ValueError("Geçersiz işlem.")
        self.save()

    def tick(self):
        if self.closing or self.load_error or self.process:
            return
        j = self.current()
        if self.restore_pending:
            self.restore_pending = False
            self.reconcile_sources()
            if j and j["state"] == "downloading" and not j.get("softsubOnly"):
                for ep in j["episodes"]:
                    for id_ in ep["ids"].values():
                        i = self.store.get(id_)
                        if i and i.state == "paused":
                            self.store.resume(id_)
        self.retry_disk_waits()
        j = self.current()
        if not j or j["state"] in ("paused", "failed", "muxing"):
            return
        if j["state"] == "queued":
            self.action(j["id"], "resume")
            return
        try:
            if j["state"] == "awaiting_browser":
                if not self.store.can_start_in(j["root"]):
                    # The capture wait, and with it a skip, starts again only once space is back.
                    j["seen"] = time.time()
                    if j["error"] != DISK_WAIT:
                        j["error"] = DISK_WAIT
                        self.changed.emit()
                    return
                if j["error"] == DISK_WAIT:
                    j["error"] = ""
                ep = active_episode(j)
                if ep and time.time() - j["seen"] > CAPTURE_WAIT and time.time() - self.polled.get(j["id"], 0) < POLL_FRESH:
                    stage = ep.get("stage", "direct")
                    reason = f"{STAGE_LABEL[stage]} kaynağı {CAPTURE_WAIT // 60} dakikada yakalanamadı"
                    # A fallback source that never shows up (e.g. no 2K) counts as failed; the first stage never drops quality.
                    nxt = self.advance(ep) if stage != "direct" else None
                    if nxt:
                        j["seen"], j["error"] = time.time(), f"{reason}; sıradaki kaynak: {STAGE_LABEL[nxt]}."
                        self.save()
                    else:
                        self.skip_episode(j, ep, reason)
                    return
                if time.time() - j["seen"] > 100:
                    j["error"] = "Tarayıcı/eklenti bekleniyor. Oturumu ve bölümde altyazıyı kontrol edin."
                    self.changed.emit()
                return
            ep = active_episode(j)
            if not ep:
                self.continue_season(j)
                self.save()
                return
            if j.get("softsubOnly"):
                self.mux(j, ep, *self.sources(ep))
                return
            items = [self.store.get(ep["ids"].get(role)) for role in ("video", "subtitle")]
            if any(i is None for i in items):
                raise ValueError("Bir indirme kaydı silinmiş. Sürdür / yeniden dene ile eksik kayıt yeniden oluşturulur.")
            movie = items[0]
            if movie.state == "failed" and FALLBACK_ERROR.search(movie.errorMessage or ""):
                # Unknown original quality cannot be replaced automatically without risking a downgrade.
                if not ep.get("originalHeight"):
                    ep["originalHeight"] = url_height(movie.url)
                old_stage = ep.get("stage", "direct")
                nxt = self.advance(ep, movie) if ep["originalHeight"] else None
                if nxt:
                    j["state"], j["seen"] = "awaiting_browser", time.time()
                    j["error"] = f"{STAGE_LABEL[old_stage]} aktarımı hata verdi; sıradaki kaynak: {STAGE_LABEL[nxt]}."
                    self.save()
                    return
            for i in items:
                if i.state in ("failed", "cancelled"):
                    reason = disk_full_message(i.errorMessage) or f"İndirme başarısız: {i.fileName}"
                    if i is movie and ep.get("failedIds"):
                        reason = f"Tüm kaynaklar denendi; son kaynak ({STAGE_LABEL[ep.get('stage', 'direct')]}) başarısız: {reason}"
                    if i.state == "failed" and FALLBACK_ERROR.search(i.errorMessage or ""):
                        self.skip_episode(j, ep, reason)   # a transfer error of this episode only; disk full etc. still stop
                        return
                    raise ValueError(reason)
                if i.state == "paused":
                    j["state"] = "paused"
                    self.save()
                    return
            if all(i.state == "completed" for i in items):
                self.match_subtitle_name(ep, *items)
                sources = self.sources(ep)
                if ep.get("replacedVideoId"):
                    old = self.store.get(ep["replacedVideoId"])
                    if old:
                        target, previous = Path(movie.finalPath), Path(old.finalPath)
                        prefix = f"{j['title']} - S{j['season']:02d}E{ep['number']:02d} "
                        if (old.state != "completed" or old.seasonKey != f"{j['id']}:{ep['number']}:superseded1080"
                                or previous.resolve().parent != target.resolve().parent or previous == target
                                or not previous.name.startswith(prefix)):
                            raise ValueError("Önceki kalite kaydı eşleşmedi; dosya temizlenmedi.")
                        info = probe(target)
                        if not any(s.get("codec_type") == "video" and s.get("height", 0) >= 2160 for s in info.get("streams", [])):
                            raise ValueError("Yeniden indirilen video 2160p değil; önceki dosya korunuyor.")
                        if previous.exists():
                            before = probe(previous)
                            if abs(float(info["format"]["duration"]) - float(before["format"]["duration"])) > 2:
                                raise ValueError("Yeni videonun süresi öncekiyle eşleşmedi; önceki dosya korunuyor.")
                            previous.unlink()
                        self.store.remove(old.id, delete_file=False)
                    ep.pop("replacedVideoId")
                    self.save()
                if ep.get("stage", "direct") != "direct" and not ep.get("alternativeCleaned"):
                    info = probe(movie.finalPath)
                    streams = info.get("streams", [])
                    if ("mp4" not in info.get("format", {}).get("format_name", "").split(",")
                            or float(info.get("format", {}).get("duration", 0)) <= 0
                            or not any(s.get("codec_type") == "video" and s.get("height", 0) == ep["target"] for s in streams)
                            or not any(s.get("codec_type") == "audio" for s in streams)):
                        raise ValueError("Yedek kaynak MP4 / çözünürlük / ses doğrulanamadı; eski kısmi dosya korunuyor.")
                    ep["alternativeCleaned"] = True
                    self.save()
                self.drop_failed_tries(j, ep)
                if j.get("autoSoftsub", True):
                    self.mux(j, ep, *sources)
                else:
                    self.hand_off_episode(j, ep)   # optional; a failure never blocks the episode
                    self.finish_episode(j, ep)
        except Exception as e:
            j["state"], j["error"] = "failed", str(e)
            self.save()

    def match_subtitle_name(self, ep, movie, subtitle):
        # with_suffix would cut "Dr. House - S01E01" to "Dr" when the video has no real extension.
        target = Path(movie.finalPath).with_name(pair_split(Path(movie.finalPath).name)[0] + ".srt")
        pending = ep.get("subtitleRename")
        old = Path(pending[0] if pending else subtitle.finalPath)
        if old == target:
            return
        if old.suffix.lower() != ".srt" or (pending and (pending[1] != str(target) or subtitle.finalPath not in pending)):
            raise ValueError("Altyazı adlandırma kaydı eşleşmedi; dosyalar korunuyor.")
        if not pending:
            if target.exists():
                raise ValueError("Aynı adlı altyazı zaten var; üzerine yazılmadı: " + str(target))
            ep["subtitleRename"] = [str(old), str(target)]
            self.save()
        if old.exists():
            if target.exists():
                raise ValueError("Altyazı hedefi zaten var; dosyalar korunuyor.")
            old.rename(target)
        elif not target.is_file() or not target.stat().st_size:
            raise ValueError("Yeniden adlandırılan altyazı bulunamadı.")
        subtitle.finalPath, subtitle.fileName = str(target), target.name
        if self.store.save() is False:
            raise ValueError("Altyazının yeni adı kaydedilemedi; yeniden deneyin.")
        ep.setdefault("sources", {})["subtitle"] = str(target)
        ep.pop("subtitleRename", None)
        self.save()

    def relocate_sources(self, id_, folder):
        j = next(j for j in self.jobs if j["id"] == id_)
        if j["state"] not in ("completed", "paused", "failed") or not j["episodes"]:
            raise ValueError("Konumu güncellemeden önce sezonu duraklatın.")
        root = Path(folder)
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("Mevcut bir sezon/kaynak klasörü seçin.")
        names = {}
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in (".mp4", ".mkv", ".webm", ".m4v", ".mov", ".avi", ".ts", ".srt"):
                names.setdefault(path.name.casefold(), []).append(path)
        updates = []
        for ep in j["episodes"]:
            sources = {}
            for role in ("video", "subtitle"):
                old = ep.get("sources", {}).get(role)
                if not old:
                    item = self.store.get(ep["ids"].get(role))
                    old = item.finalPath if item and item.state == "completed" else None
                if not old:
                    raise ValueError(f"S{j['season']:02d}E{ep['number']:02d}: tamamlanmış {role} kaydı yok.")
                matches = names.get(Path(old).name.casefold(), [])
                if len(matches) != 1:
                    reason = "bulunamadı" if not matches else "birden fazla kopyası bulundu; daha dar bir klasör seçin"
                    raise ValueError(f"{Path(old).name}: {reason}. Dosya adları aynı kalmalı.")
                path = matches[0]
                if not path.stat().st_size:
                    raise ValueError("Boş dosya seçilemez: " + str(path))
                if role == "subtitle" and path.suffix.lower() != ".srt":
                    raise ValueError("Sonradan softsub için SRT altyazısı gerekli.")
                sources[role] = str(path)
            updates.append((ep, sources, ep.get("sources")))
        # Validate every pair before changing any saved path; media files are never moved or written.
        try:
            for ep, sources, old in updates:
                ep["sources"] = sources
            self.save()
        except Exception:
            for ep, sources, old in updates:
                if old is None:
                    ep.pop("sources", None)
                else:
                    ep["sources"] = old
            raise
        return len(updates)

    def sources(self, ep):
        sources = []
        for role in ("video", "subtitle"):
            path = ep.get("sources", {}).get(role)
            if not path:
                item = self.store.get(ep["ids"].get(role))
                path = item.finalPath if item and item.state == "completed" else None
            if not path or not Path(path).is_file() or Path(path).stat().st_size == 0:
                raise ValueError("Kaynak dosya bulunamadı: " + str(path or role))
            sources.append(SimpleNamespace(finalPath=path, fileName=Path(path).name))
        sub = sources[1]
        if Path(sub.finalPath).suffix.lower() != ".srt":
            raise ValueError("Altyazı SRT'ye dönüştürülemedi.")
        ep["sources"] = dict(zip(("video", "subtitle"), (i.finalPath for i in sources)))
        return sources

    def mux(self, j, ep, movie, sub):
        folder = Path(j["root"]) / "Softsub"
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / f"{j['title']} - S{j['season']:02d}E{ep['number']:02d}.mkv"
        # Only recover our recorded completed rename; never adopt an unrelated existing output.
        if final.exists():
            if ep.get("output") != str(final):
                raise ValueError("Çıktı zaten var; üzerine yazılmadı: " + str(final))
            validate_softsub(movie.finalPath, final, j["language"])
            self.finish_episode(j, ep)
            return
        if shutil.disk_usage(folder).free < Path(movie.finalPath).stat().st_size * 1.03:
            raise ValueError("Softsub için diskte yeterli boş alan yok.")
        partial = folder / f".pending-{uuid.uuid4()}.mkv"
        ep["output"], ep["partial"] = str(final), str(partial)
        j["state"] = "muxing"
        self.save()
        proc = QProcess(self)
        proc.setProperty("seasonId", j["id"])
        self.process = proc
        log = paths.data_dir() / f"softsub-{j['id']}-{ep['number']}.log"
        proc.setStandardErrorFile(str(log))
        proc.setStandardOutputFile(QProcess.nullDevice())
        args = ["-hide_banner", "-nostdin", "-n", "-i", movie.finalPath, "-sub_charenc", "UTF-8", "-i", sub.finalPath,
                "-map", "0:v:0", "-map", "0:a", "-map", "1:0", "-map_metadata", "0", "-map_chapters", "0",
                "-c:v", "copy", "-c:a", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=" + j["language"],
                "-metadata:s:s:0", "title=" + ("Türkçe" if j["language"] == "tur" else "English"),
                "-disposition:s:0", "default", str(partial)]
        def finished(code, *_):
            if self.process is not proc:
                return
            self.process = None
            proc.finished.disconnect()
            proc.errorOccurred.disconnect()
            proc.deleteLater()
            if self.closing or j["state"] == "paused":
                return
            try:
                if code:
                    raise ValueError(f"FFmpeg başarısız ({code}; {proc.errorString()}). Günlük: {log}")
                validate_softsub(movie.finalPath, partial, j["language"])
                # Windows rename refuses to overwrite an existing target.
                os.rename(partial, final)
                self.finish_episode(j, ep)
            except Exception as e:
                j["state"], j["error"] = "failed", str(e)
                self.save()
        proc.finished.connect(finished)
        proc.errorOccurred.connect(lambda _: finished(-1) if proc.error() == QProcess.FailedToStart else None)
        proc.start(video.locate_ffmpeg(), args)

    def skip_episode(self, j, ep, reason):
        """Skips one episode's problem: retried once at the end, then marked failed. Records and partial files stay."""
        for id_ in ep["ids"].values():
            item = self.store.get(id_)
            if item and (item.is_active or item.state == "queued"):
                self.store.pause(id_)
        last = self.store.get(ep["ids"].get("video"))
        if last and last.state in ("failed", "cancelled") and last.id not in ep.get("failedIds", []):
            ep.setdefault("failedIds", []).append(last.id)   # so a later success can drop it too
        retried = ep.get("retried", False)
        ep["state"], ep["skipReason"] = ("failed" if retried else "skipped"), reason
        j["skipStreak"] = j.get("skipStreak", 0) + 1
        self.continue_season(j)
        if j["state"] == "awaiting_browser":
            j["error"] = f"{ep['number']}. bölüm " + ("ikinci denemede de olmadı" if retried else "atlandı, en sonda tekrar denenecek") + f": {reason}"
            if j["skipStreak"] >= SKIP_STREAK:
                self.action(j["id"], "pause")
                j["error"] = (f"Art arda {SKIP_STREAK} bölüm atlandı; site, oturum veya tarayıcı sorunu olabilir. "
                              "Kontrol edip Sürdür / yeniden dene'ye basın.")
        self.save()

    def retry_episode(self, ep):
        """Back to the first quality with a fresh attempt id; failed records stay listed, so a resumable partial continues."""
        ep.update(state="waiting", retried=True, stage="direct", target=0, attempt=str(uuid.uuid4()))
        ep["ids"].pop("video", None)
        # The failed tries are no longer avoided (their addresses may work now) but are still dropped after a success.
        ep["oldFailedIds"] = ep.get("oldFailedIds", []) + ep.pop("failedIds", [])
        for key in ("sources", "alternativeCleaned", "skipReason"):
            ep.pop(key, None)

    def drop_failed_tries(self, j, ep):
        """The episode has a verified copy: its failed/cancelled tries leave the list with their useless .part files."""
        for fid in ep.pop("failedIds", []) + ep.pop("oldFailedIds", []):
            old = self.store.get(fid)
            if old and old.state in ("failed", "cancelled") and (old.seasonKey or "").startswith(f"{j['id']}:{ep['number']}:video"):
                self.store.remove(old.id, delete_file=False)

    def retry_disk_waits(self):
        """A season stopped for disk space checks again every few minutes (setting, 0 = off) and resumes once space is back."""
        minutes = getattr(self.store.settings, "seasonDiskRetryMinutes", 15)
        for j in list(self.jobs):
            if not minutes or j["state"] != "failed" or j.get("error") not in (DISK_FULL, LOW_SPACE):
                self.disk_checked.pop(j["id"], None)
                continue
            if time.time() - self.disk_checked.setdefault(j["id"], time.time()) < minutes * 60:
                continue
            self.disk_checked[j["id"]] = time.time()
            root = Path(j["root"])
            while not root.exists():
                root = root.parent
            if shutil.disk_usage(root).free > SPACE_RESERVE:
                self.action(j["id"], "resume")

    def continue_season(self, j):
        """After an episode completes, is skipped or fails: the next episode, then each skipped one once more, then the end."""
        if not active_episode(j):
            skipped = next((e for e in j["episodes"] if e["state"] == "skipped"), None)
            if skipped:
                self.retry_episode(skipped)
        failed = [str(e["number"]) for e in j["episodes"] if e["state"] == "failed"]
        if active_episode(j):
            j["state"] = "softsub_queued" if j.get("softsubOnly") else "awaiting_browser"
        elif failed:
            j["state"], j["error"] = "failed", (f"Sezon bitti; {len(failed)} bölüm indirilemedi ({', '.join(failed)}). "
                                               "Sürdür / yeniden dene ile tekrar denenir.")
        else:
            j["state"] = "completed"
        j["seen"] = time.time()

    def episode_bytes(self, ep):
        """Downloaded video + subtitle size; stored when the episode finished, so it survives the files leaving the
        disk (Drive outbox, handoff) and the download records being removed from the list."""
        if ep.get("bytes"):
            return ep["bytes"]
        return sum(item_bytes(self.store.get(ep["ids"].get(role))) for role in ("video", "subtitle"))

    def season_bytes(self, j):
        return sum(self.episode_bytes(e) for e in j["episodes"] if e["state"] == "completed")

    def finish_episode(self, j, ep):
        ep["state"], j["skipStreak"] = "completed", 0
        ep["bytes"] = sum(item_bytes(self.store.get(ep["ids"].get(role))) for role in ("video", "subtitle"))
        self.continue_season(j)
        notify = j["state"] == "completed" and not j.get("completionNotified")
        if notify:
            j["completionNotified"] = True
            j["bytes"] = self.season_bytes(j)
        self.save()
        if notify:
            self.completed.emit(dict(id=j["id"], title=j["title"], season=j["season"], count=len(j["episodes"]),
                bytes=j["bytes"], softsub=bool(j.get("autoSoftsub", True) or j.get("softsubOnly"))))

    def hand_off_episode(self, j, ep):
        """Moves one episode's video and SRT to the handoff folder as a pair. On failure both files stay where they are."""
        folder = self.store.settings.completedHandoffDirectory
        if not folder or ep.get("handedOff"):
            return
        name = f"{j['title']} - S{j['season']:02d}E{ep['number']:02d}"
        items = [self.store.get(ep["ids"].get(role)) for role in ("video", "subtitle")]
        try:
            if any(i is None or i.state != "completed" for i in items):
                raise ValueError("Bölümün video veya altyazı kaydı eksik; hedefe taşınmadı.")
            files = [s.finalPath for s in self.sources(ep)]

            def commit(new):
                saved = [(i, i.finalPath, i.fileName) for i in items]
                old_sources = ep.get("sources")
                for i, path in zip(items, new):
                    i.finalPath, i.fileName = path, os.path.basename(path)
                ep["sources"], ep["handedOff"] = dict(zip(("video", "subtitle"), new)), True
                try:
                    # The season record is written last: if either write fails, no record claims the copies.
                    if self.store.save() is False:
                        raise OSError("İndirme kaydı diske yazılamadı.")
                    self.save()
                except Exception:
                    for i, path, file_name in saved:
                        i.finalPath, i.fileName = path, file_name
                    ep.pop("handedOff", None)
                    if old_sources is None:
                        ep.pop("sources", None)
                    else:
                        ep["sources"] = old_sources
                    self.store.save()   # best effort: the download record points at the original files again
                    raise

            target = Path(handoff_root(folder)) / j["title"] / f"Sezon {j['season']}"
            leftovers = hand_off(files, target, commit)
        except Exception as e:
            self.handoff_failed.emit(name, str(e))
            return
        if leftovers:
            self.handoff_failed.emit(name, f"Taşındı, ama eski kopya silinemedi: {leftovers[0]}")

    def reconcile_sources(self):
        """Startup only: if a download record names a moved copy that is gone, the season record's source path wins."""
        changed = False
        for j in self.jobs:
            for ep in j["episodes"]:
                for role, path in ep.get("sources", {}).items():
                    item = self.store.get(ep["ids"].get(role))
                    if item and item.finalPath != path and os.path.isfile(path) and not os.path.exists(item.finalPath or ""):
                        item.finalPath, item.fileName = path, os.path.basename(path)
                        changed = True
        if changed:
            self.store.save()

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        if self.process:
            self.process.kill()
            self.process.waitForFinished(3000)
        if not self.load_error:
            self.save()
