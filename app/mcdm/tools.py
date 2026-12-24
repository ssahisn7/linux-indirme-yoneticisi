"""Installs yt-dlp, ffmpeg and deno from their official GitHub releases into the app's bin folder
(%APPDATA%\\Linux Download Manager\\bin on Windows, ~/.local/share/linux-download-manager/bin on Linux).
Every install is checked against the published SHA-256 checksums."""
import hashlib
import os
import platform
import re
import shutil
import tarfile
import threading
import zipfile

import requests

from . import paths
from .i18n import _
from .segmented import SegmentedDownloader, unhide_file
from .system import exe_name, is_windows
from .video import tool_version

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"

YTDLP_BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
FFMPEG_BASE = "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/"
DENO_BASE = "https://github.com/denoland/deno/releases/latest/download/"
TOOLS = {"yt-dlp": "~18 MB", "ffmpeg": "~200 MB", "deno": "~45 MB"}   # size shown on the install buttons


class InstallError(Exception):
    pass


def _linux_arch():
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "x64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise InstallError(_("Automatic download is not available for this CPU ({0}). Install the tools with your package manager.").format(machine))


def _spec(tool):
    """Download URL, checksum file, checksum name and archive type for this OS and CPU (Windows: always x64)."""
    win = is_windows()
    arch = "x64" if win else _linux_arch()
    if tool == "yt-dlp":
        name = "yt-dlp.exe" if win else ("yt-dlp_linux" if arch == "x64" else "yt-dlp_linux_aarch64")
        return {"url": YTDLP_BASE + name, "sums": YTDLP_BASE + "SHA2-256SUMS", "sum_name": name, "archive": None}
    if tool == "ffmpeg":
        if win:
            name, archive = "ffmpeg-master-latest-win64-gpl.zip", "zip"
        else:
            name, archive = f"ffmpeg-master-latest-linux{'64' if arch == 'x64' else 'arm64'}-gpl.tar.xz", "tar"
        return {"url": FFMPEG_BASE + name, "sums": FFMPEG_BASE + "checksums.sha256", "sum_name": name, "archive": archive}
    triple = ("x86_64-pc-windows-msvc" if win else
              "x86_64-unknown-linux-gnu" if arch == "x64" else "aarch64-unknown-linux-gnu")
    name = f"deno-{triple}.zip"
    return {"url": DENO_BASE + name, "sums": DENO_BASE + name + ".sha256sum", "sum_name": None, "archive": "zip"}


def _make_executable(path):
    if not is_windows():
        os.chmod(path, 0o755)


class ToolInstaller:
    """One install at a time. Callbacks run on background threads."""

    def __init__(self):
        self.busy = False
        self.progress = 0.0
        self.message = ""
        self._lock = threading.Lock()

    def install(self, tool, on_done):
        """on_done(error or None, version or None)"""
        with self._lock:
            if self.busy:
                on_done(InstallError(_("Another tool install is in progress.")), None)
                return
            self.busy = True
        self.progress = 0.0
        self.message = _("Downloading {0}…").format(tool)
        try:
            spec = _spec(tool)
        except InstallError as e:
            self._done(e, None, on_done, None)
            return
        bindir = paths.bin_dir()
        tmp = bindir / f".{tool}.download"
        total = {"n": -1}
        dl = SegmentedDownloader(spec["url"], {"User-Agent": UA}, str(tmp), 4)

        def probe(p):
            total["n"] = p.total

        def progress(received, _segs):
            if total["n"] > 0:
                self.progress = received / total["n"]

        def finish(err):
            if err:
                self._done(err, None, on_done, tmp)
                return
            self.message = _("Verifying…")
            try:
                version = self._install_downloaded(tool, spec, tmp)
                self._done(None, version, on_done, tmp)
            except Exception as e:
                self._done(e, None, on_done, tmp)

        dl.on_probe, dl.on_progress, dl.on_finish = probe, progress, finish
        dl.start()

    def _done(self, err, version, on_done, tmp):
        try:
            if tmp is not None and tmp.exists():
                os.remove(tmp)
        except OSError:
            pass
        self.busy = False
        self.progress = 0.0
        self.message = (_("{0} installed.").format(version) if not err
                        else _("Install failed: {0}").format(err))
        on_done(err, version)

    def _install_downloaded(self, tool, spec, tmp):
        unhide_file(tmp)
        verify_checksum(tmp, spec["sums"], spec["sum_name"])
        bindir = paths.bin_dir()
        if tool == "yt-dlp":
            dest = bindir / exe_name("yt-dlp")
            check = bindir / ("." + exe_name("yt-dlp.check"))   # Windows needs an .exe name to run
            os.replace(tmp, check)
            _make_executable(check)
            v = tool_version(str(check))
            if not v:
                os.remove(check)
                raise InstallError(_("The downloaded yt-dlp binary could not be executed."))
            os.replace(check, dest)
            return "yt-dlp " + v
        staging = bindir / f".{tool}-unpack"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            if spec["archive"] == "zip":
                with zipfile.ZipFile(tmp) as z:
                    z.extractall(staging)
            else:
                with tarfile.open(tmp) as t:
                    t.extractall(staging, filter="data")
            wanted = [exe_name("deno")] if tool == "deno" else [exe_name("ffmpeg"), exe_name("ffprobe")]
            found = {}
            for root, _dirs, files in os.walk(staging):
                for f in files:
                    if f.lower() in wanted:
                        found[f.lower()] = os.path.join(root, f)
            if wanted[0] not in found:
                raise InstallError(_("The {0} archive could not be unpacked.").format(tool))
            _make_executable(found[wanted[0]])
            v = tool_version(found[wanted[0]])
            if not v:
                raise InstallError(_("The downloaded {0} binary could not be executed.").format(tool))
            for name, src in found.items():
                _make_executable(src)
                os.replace(src, bindir / name)
            return v
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def verify_checksum(file, sums_url, name):
    """Compares the file's SHA-256 with a `<hash>  <name>` line of the published checksum file."""
    try:
        r = requests.get(sums_url, headers={"User-Agent": UA}, timeout=30)
        r.raise_for_status()
        text = r.text
    except Exception:
        raise InstallError(_("Could not fetch the checksum for verification."))
    expected = None
    if name is None:
        # Single-file checksum: "<hash>  <name>" or PowerShell Get-FileHash output ("Hash : <HASH>").
        m = re.search(r"\b[0-9a-fA-F]{64}\b", text)
        expected = m.group(0).lower() if m else None
    else:
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].lstrip("*") == name:
                expected = parts[0].lower()
                break
    if not expected or len(expected) != 64:
        raise InstallError(_("Could not fetch the checksum for verification."))
    h = hashlib.sha256()
    with open(file, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != expected:
        raise InstallError(_("Checksum mismatch; the download was discarded."))
