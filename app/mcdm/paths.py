"""Filesystem locations: %APPDATA% on Windows, XDG base directories on Linux."""
import os
import sys
import time
from pathlib import Path

from . import APP_NAME
from .system import is_windows

LINUX_DIR_NAME = "linux-download-manager"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Folder holding the executable (frozen) or the app/ source folder (development)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """Bundled read-only data (PyInstaller puts it under _internal)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", app_dir()))
    return app_dir()


def data_dir() -> Path:
    """%APPDATA%\\Linux Download Manager (Windows) or $XDG_DATA_HOME/linux-download-manager (Linux):
    settings, download list, cookies, tools."""
    if is_windows():
        d = Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")) / APP_NAME
    else:
        base = os.environ.get("XDG_DATA_HOME", "")
        d = Path(base if os.path.isabs(base) else Path.home() / ".local" / "share") / LINUX_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_private(path, text):
    """Replaces path with text in one step, readable by the owner only: these files hold site cookies."""
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        if os.name != "nt":
            os.fchmod(f.fileno(), 0o600)   # a leftover .tmp keeps its old mode otherwise
        f.write(text)
    tmp.replace(path)


def set_aside(path):
    """An unreadable record file is renamed to <name>.bozuk-<time><suffix>, so the next save does not overwrite it.
    -> its new path, or None when it could not be renamed."""
    path = Path(path)
    kept = path.with_name(f"{path.stem}.bozuk-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
    try:
        path.replace(kept)
        return kept
    except OSError:
        return None


def bin_dir() -> Path:
    """Tools installed by the app (yt-dlp, ffmpeg, deno)."""
    d = data_dir() / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundled_tools_dir() -> Path:
    """yt-dlp.exe / ffmpeg.exe shipped next to the app (app/tools in development)."""
    return app_dir() / "tools"


def _xdg_downloads() -> Path:
    """XDG_DOWNLOAD_DIR from ~/.config/user-dirs.dirs (Ubuntu sets it), falls back to ~/Downloads."""
    conf = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "user-dirs.dirs"
    try:
        for line in conf.read_text(encoding="utf-8").splitlines():
            if line.startswith("XDG_DOWNLOAD_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                return Path(value.replace("$HOME", str(Path.home())))
    except OSError:
        pass
    return Path.home() / "Downloads"


def downloads_dir() -> Path:
    """The user's Downloads folder (Known Folder on Windows, XDG on Linux, falls back to ~/Downloads)."""
    if not is_windows():
        return _xdg_downloads()
    try:
        import ctypes
        from ctypes import wintypes
        import uuid

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}")  # FOLDERID_Downloads
        g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        p = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
            path = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            if path:
                return Path(path)
    except Exception:
        pass
    return Path.home() / "Downloads"


def default_download_dir() -> Path:
    return downloads_dir() / APP_NAME


def extension_source_dir() -> Path:
    """The shared WebExtension (repo's Extension/ folder; bundled as 'extension' when frozen)."""
    if env := os.environ.get("MCDM_EXTENSION_DIR"):
        return Path(env)
    if is_frozen():
        return resource_dir() / "extension"
    return app_dir().parent / "Extension"
