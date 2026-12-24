"""Download item model (persisted to downloads.json)."""
import os
import time
import uuid
from dataclasses import dataclass, field, asdict

from .captypes import detect_category

ACTIVE_STATES = ("probing", "downloading")


@dataclass
class Segment:
    start: int
    end: int            # inclusive
    received: int = 0

    @property
    def length(self):
        return self.end - self.start + 1

    @property
    def done(self):
        return self.received >= self.length


@dataclass
class DownloadItem:
    url: str
    fileName: str
    directory: str
    kind: str = "file"                  # file | video
    state: str = "queued"               # queued probing downloading paused completed failed cancelled
    id: str = field(default_factory=lambda: str(uuid.uuid4()).upper())
    totalBytes: int = -1
    receivedBytes: int = 0
    supportsRanges: bool = False
    segments: list = field(default_factory=list)   # list[Segment]
    headers: dict = field(default_factory=dict)
    cookieFile: str = None
    errorMessage: str = None
    createdAt: float = field(default_factory=time.time)
    completedAt: float = None
    finalPath: str = None
    requestedSegments: int = 0          # 0 = value from settings
    # Multi-connection video: what is already on disk, so a pause can continue later.
    # {"formats": [format_id, ...], "streams": [{"total": n, "segments": [[start, end, received], ...]}, ...]}
    videoResume: dict = None
    videoOutputName: str = ""
    audioLanguage: str = ""
    subtitleLanguages: str = ""
    videoMaxHeight: int = None
    videoContainer: str = ""
    audioUrl: str = ""                  # Instagram: separate audio-only track merged into the video-only url
    seasonKey: str = ""                 # stable episode/role identity, for crash-safe season handoff

    # Not persisted
    speed: float = 0.0
    log: str = ""
    stage: str = ""                     # yt-dlp: current phase (downloading video/audio, merging…)

    PERSISTED = ("url", "fileName", "directory", "kind", "state", "id", "totalBytes", "receivedBytes",
                 "supportsRanges", "segments", "headers", "cookieFile", "errorMessage", "createdAt",
                 "completedAt", "finalPath", "requestedSegments", "videoResume", "videoOutputName",
                 "audioLanguage", "subtitleLanguages", "videoMaxHeight", "videoContainer", "audioUrl", "seasonKey")

    @property
    def is_active(self):
        return self.state in ACTIVE_STATES

    @property
    def part_path(self):
        # Part file: id-based so it stays the same when the name changes.
        return os.path.join(self.directory, f".dm-{self.id}.part")

    @property
    def progress(self):
        if self.totalBytes <= 0:
            return 0.0
        return min(1.0, self.receivedBytes / self.totalBytes)

    @property
    def eta(self):
        if self.totalBytes <= 0 or self.speed <= 1:
            return None
        return max(0.0, (self.totalBytes - self.receivedBytes) / self.speed)

    @property
    def category(self):
        return detect_category(self.fileName, self.kind)

    def to_json(self):
        d = asdict(self)
        return {k: d[k] for k in self.PERSISTED}

    @classmethod
    def from_json(cls, d):
        d = {k: v for k, v in d.items() if k in cls.PERSISTED}
        d["segments"] = [Segment(**s) for s in d.get("segments") or []]
        return cls(**d)
