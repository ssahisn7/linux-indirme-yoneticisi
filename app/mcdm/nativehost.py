"""Registers the native messaging host with Chrome, Edge, Brave, Opera, Opera GX, Chromium and Firefox.
Windows: browsers find hosts through the registry: HKCU\\Software\\<Browser>\\NativeMessagingHosts\\<name> (default
value) = path of the host manifest JSON.
Linux: each browser reads <config>/NativeMessagingHosts/<name>.json (Firefox: ~/.mozilla/native-messaging-hosts).
The host (native_host.py / mcdm-native-host.exe) only starts the app so the extension can hand over a download."""
import hashlib
import json
import os
import re
import shlex
import sys
import threading
from pathlib import Path

from . import APP_NAME, paths
from .system import exe_name, is_windows

if is_windows():
    import winreg

HOST_NAME = "local.linuxdownloadmanager"
LEGACY_HOST_NAMES = ["com.mesutcevik.mcdownloadmanager", "local.windownloadmanager"]   # removed at launch
FIREFOX_ADDON_ID = "linux-download-manager@local"

CHROMIUM_KEYS = [
    r"Software\Google\Chrome\NativeMessagingHosts",
    r"Software\Google\Chrome Beta\NativeMessagingHosts",
    r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    r"Software\Microsoft\Edge\NativeMessagingHosts",
    r"Software\Chromium\NativeMessagingHosts",
    r"Software\Vivaldi\NativeMessagingHosts",
    r"Software\Opera Software\Opera GX Stable\NativeMessagingHosts",
    r"Software\Opera Software\Opera GX\NativeMessagingHosts",
    r"Software\Opera Software\Opera Stable\NativeMessagingHosts",
    r"Software\Opera Software\NativeMessagingHosts",
]
FIREFOX_KEY = r"Software\Mozilla\NativeMessagingHosts"

# Linux: profile folders relative to $HOME. A manifest is written only where the browser has already created its folder.
# Ubuntu ships Firefox and Chromium as snaps, which keep their profiles under ~/snap/<name>/common.
LINUX_CHROMIUM_DIRS = [".config/google-chrome", ".config/chromium", ".config/microsoft-edge",
                       ".config/BraveSoftware/Brave-Browser", ".config/opera", "snap/chromium/common/chromium"]
LINUX_FIREFOX_DIRS = [".mozilla", "snap/firefox/common/.mozilla"]
AUTOSTART_FILE = "linux-download-manager.desktop"

_lock = threading.Lock()


def unpacked_extension_id(path):
    """Chromium id of an unpacked extension without a "key": SHA-256 of the folder path, first 128 bits, hex digits
    mapped 0-f → a-p. Windows: UTF-16LE of the path, drive letter upper-cased. Linux: UTF-8 of the resolved path
    (from Chromium's source, not verified in a browser; the id is also learned from the bridge when it connects)."""
    p = str(path)
    if is_windows():
        if len(p) >= 2 and p[1] == ":":
            p = p[0].upper() + p[1:]
        raw = p.encode("utf-16-le")
    else:
        raw = os.path.realpath(p).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def is_valid_chromium_id(i):
    return len(i) == 32 and all("a" <= c <= "p" for c in i)


def host_command():
    """The executable browsers start. Frozen: mcdm-native-host(.exe) next to the app.
    Development: a launcher (.bat on Windows, sh script on Linux) that runs native_host.py with this Python."""
    if paths.is_frozen():
        exe = paths.app_dir() / exe_name("mcdm-native-host")
        return str(exe) if exe.exists() else None
    script = paths.app_dir() / "native_host.py"
    python = sys.executable
    d = paths.data_dir() / "native-host"
    d.mkdir(parents=True, exist_ok=True)
    if is_windows():
        if python.lower().endswith("pythonw.exe"):
            python = python[:-len("pythonw.exe")] + "python.exe"
        bat = d / "mcdm-native-host.bat"
        _write_if_changed(bat, f'@echo off\r\n"{python}" "{script}" %*\r\n')
        return str(bat)
    launcher = d / "mcdm-native-host"
    _write_if_changed(launcher, f'#!/bin/sh\nexec {shlex.quote(python)} {shlex.quote(str(script))} "$@"\n')
    os.chmod(launcher, 0o755)
    return str(launcher)


def allowed_chromium_ids(settings):
    from .browser import plugin_folder, CHROMIUM_BROWSERS
    ids = set(settings.chromiumExtensionIDs or [])
    for b in CHROMIUM_BROWSERS:
        ids.add(unpacked_extension_id(plugin_folder(b)))
    return sorted(ids)


def note_extension_id(settings, ext_id):
    """Called by the bridge with the id of a Chromium extension that talked to it."""
    if not is_valid_chromium_id(ext_id) or ext_id in (settings.chromiumExtensionIDs or []):
        return
    settings.chromiumExtensionIDs = sorted(set(settings.chromiumExtensionIDs or []) | {ext_id})
    threading.Thread(target=register, args=(settings,), daemon=True).start()


def _write_if_changed(path, text):
    try:
        with path.open(encoding="utf-8", newline="") as f:   # Path.read_text has no newline arg before Python 3.13
            if f.read() == text:
                return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def _write_json(path, obj):
    _write_if_changed(path, json.dumps(obj, indent=2, sort_keys=True))


def _set_key(key_path, manifest_path):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path + "\\" + HOST_NAME) as k:
        try:
            if winreg.QueryValueEx(k, "")[0] == str(manifest_path):
                return
        except OSError:
            pass
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(manifest_path))


def _linux_manifest_dirs(folders, subdir):
    home = Path.home()
    return [home / f / subdir for f in folders if (home / f).is_dir()]


def _copy_manifest(src, dest_dirs):
    data = src.read_text(encoding="utf-8")
    for d in dest_dirs:
        _write_if_changed(d / f"{HOST_NAME}.json", data)


def register(settings):
    """Writes both manifests and points every browser at them. Rewritten at each launch
    so moving the app keeps the path current."""
    with _lock:
        cmd = host_command()
        if not cmd:
            return
        d = paths.data_dir() / "native-host"
        chromium = d / f"{HOST_NAME}.chromium.json"
        firefox = d / f"{HOST_NAME}.firefox.json"
        base = {"name": HOST_NAME, "description": f"{APP_NAME} launcher", "path": cmd, "type": "stdio"}
        _write_json(chromium, {**base, "allowed_origins": [f"chrome-extension://{i}/" for i in allowed_chromium_ids(settings)]})
        _write_json(firefox, {**base, "allowed_extensions": [FIREFOX_ADDON_ID]})
        if is_windows():
            for key in CHROMIUM_KEYS:
                try:
                    _set_key(key, chromium)
                except OSError:
                    pass
            try:
                _set_key(FIREFOX_KEY, firefox)
            except OSError:
                pass
        else:
            _copy_manifest(chromium, _linux_manifest_dirs(LINUX_CHROMIUM_DIRS, "NativeMessagingHosts"))
            _copy_manifest(firefox, _linux_manifest_dirs(LINUX_FIREFOX_DIRS, "native-messaging-hosts"))
        for name in LEGACY_HOST_NAMES:
            if is_windows():
                _delete_keys(name)
            else:
                for browser_dir in (_linux_manifest_dirs(LINUX_CHROMIUM_DIRS, "NativeMessagingHosts")
                                    + _linux_manifest_dirs(LINUX_FIREFOX_DIRS, "native-messaging-hosts")):
                    (browser_dir / f"{name}.json").unlink(missing_ok=True)
            for f in d.glob(f"{name}.*.json"):
                try:
                    f.unlink()
                except OSError:
                    pass


def _delete_keys(name):
    for key in CHROMIUM_KEYS + [FIREFOX_KEY]:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + "\\" + name)
        except OSError:
            pass


def unregister():
    if is_windows():
        _delete_keys(HOST_NAME)
        return
    dirs = (_linux_manifest_dirs(LINUX_CHROMIUM_DIRS, "NativeMessagingHosts")
            + _linux_manifest_dirs(LINUX_FIREFOX_DIRS, "native-messaging-hosts"))
    for d in dirs:
        (d / f"{HOST_NAME}.json").unlink(missing_ok=True)


# ---------- Start with Windows / login ----------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_NAME


def app_launch_command(background=True):
    if paths.is_frozen():
        cmd = [sys.executable]
    else:
        python = sys.executable
        if is_windows() and python.lower().endswith("python.exe"):
            w = python[:-len("python.exe")] + "pythonw.exe"
            if os.path.exists(w):
                python = w
        cmd = [python, str(paths.app_dir() / "main.py")]
    if background:
        cmd.append("--background")
    return cmd


def _desktop_quote(arg):
    """Desktop Entry Exec argument: always double-quoted; \\ " ` $ are escaped and % is doubled (field code)."""
    return '"' + re.sub(r'(["`$\\])', r"\\\1", arg.replace("%", "%%")) + '"'


def _set_xdg_autostart(enabled, hidden):
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / AUTOSTART_FILE
    if not enabled:
        path.unlink(missing_ok=True)
        return
    exec_line = " ".join(_desktop_quote(c) for c in app_launch_command(hidden))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nExec={exec_line}\nTerminal=false\n"
                    "X-GNOME-Autostart-enabled=true\n", encoding="utf-8")


def set_launch_at_login(enabled, hidden=True):
    """hidden: start in the notification area without opening the window.
    Windows: Run registry value. Linux: ~/.config/autostart/*.desktop (XDG autostart, read by GNOME/KDE)."""
    if not is_windows():
        return _set_xdg_autostart(enabled, hidden)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if enabled:
            value = " ".join(f'"{c}"' if not c.startswith("--") else c for c in app_launch_command(hidden))
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, value)
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except OSError:
                pass
