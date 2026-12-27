"""Browser extension setup helpers.
Windows: Google Chrome, Microsoft Edge, Brave, Opera / Opera GX (unpacked extension) and Firefox (temporary add-on),
found through the registry. Linux: Chrome, Chromium, Edge, Brave, Opera and Firefox, found on PATH."""
import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from . import paths
from .system import is_windows, reveal_path

if is_windows():
    import winreg

FIREFOX_GECKO_ID = "linux-download-manager@local"
FIREFOX_MIN_VERSION = "140.0"
FIREFOX_UPDATE_URL = "https://raw.githubusercontent.com/ssahisn7/linux-indirme-yoneticisi/main/firefox/updates.json"
FIREFOX_RELEASES = "https://github.com/ssahisn7/linux-indirme-yoneticisi/releases"
FIREFOX_XPI_NAME = "linux-download-manager-firefox.xpi"
FIREFOX_XPI_URL = f"{FIREFOX_RELEASES}/latest/download/{FIREFOX_XPI_NAME}"

BROWSERS = {
    "chrome": {"name": "Google Chrome", "exe": "chrome.exe", "page": "chrome://extensions"},
    "edge": {"name": "Microsoft Edge", "exe": "msedge.exe", "page": "edge://extensions"},
    "brave": {"name": "Brave", "exe": "brave.exe", "page": "brave://extensions"},
    "opera": {"name": "Opera", "exe": "opera.exe", "page": "opera://extensions"},
    "operagx": {"name": "Opera GX", "exe": "opera.exe", "page": "opera://extensions"},
    "firefox": {"name": "Firefox", "exe": "firefox.exe", "page": "about:debugging#/runtime/this-firefox"},
}
CHROMIUM_BROWSERS = ["chrome", "edge", "brave", "opera", "operagx"]
if not is_windows():
    # Linux command names, tried in order. chromium-browser is skipped: on Ubuntu it is a snap installer stub.
    LINUX_EXECUTABLES = {
        "chrome": ["google-chrome-stable", "google-chrome"],
        "chromium": ["chromium"],
        "edge": ["microsoft-edge-stable", "microsoft-edge"],
        "brave": ["brave-browser", "brave"],
        "opera": ["opera"],
        "firefox": ["firefox"],
    }
    BROWSERS = {
        "chrome": {"name": "Google Chrome", "page": "chrome://extensions"},
        "chromium": {"name": "Chromium", "page": "chrome://extensions"},
        "edge": {"name": "Microsoft Edge", "page": "edge://extensions"},
        "brave": {"name": "Brave", "page": "brave://extensions"},
        "opera": {"name": "Opera", "page": "opera://extensions"},
        "firefox": {"name": "Firefox", "page": "about:debugging#/runtime/this-firefox"},
    }
    CHROMIUM_BROWSERS = ["chrome", "chromium", "edge", "brave", "opera"]

_FALLBACK_PATHS = {
    "chrome.exe": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                   r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                   r"%LocalAppData%\Google\Chrome\Application\chrome.exe"],
    "msedge.exe": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                   r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"],
    "brave.exe": [r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
                  r"%LocalAppData%\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "opera.exe": [r"%LocalAppData%\Programs\Opera\opera.exe",
                  r"%ProgramFiles%\Opera\opera.exe",
                  r"%ProgramFiles(x86)%\Opera\opera.exe"],
    "operagx.exe": [r"%LocalAppData%\Programs\Opera GX\opera.exe",
                    r"%ProgramFiles%\Opera GX\opera.exe",
                    r"%ProgramFiles(x86)%\Opera GX\opera.exe"],
    "firefox.exe": [r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
                    r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"],
}


def _find_opera_exe(folder):
    if not folder:
        return None
    folder = os.path.expandvars(str(folder).strip('"'))
    if not os.path.isdir(folder):
        return None
    for name in ("opera.exe", "launcher.exe"):
        p = os.path.join(folder, name)
        if os.path.isfile(p):
            return p
    try:
        for entry in os.scandir(folder):
            if entry.is_dir():
                for name in ("opera.exe", "launcher.exe"):
                    sub = os.path.join(entry.path, name)
                    if os.path.isfile(sub):
                        return sub
    except OSError:
        pass
    return None


def browser_exe(kind):
    if not is_windows():
        for name in LINUX_EXECUTABLES.get(kind, []):
            if found := shutil.which(name):
                return found
        return None
    return _windows_exe(kind)


def _windows_exe(kind):
    if kind == "operagx":
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Opera Software") as k:
                    p = winreg.QueryValueEx(k, "Last Opera GX Stable Install Path")[0]
                    found = _find_opera_exe(p)
                    if found:
                        return found
            except OSError:
                pass
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\opera.exe") as k:
                    p = winreg.QueryValueEx(k, "")[0]
                    if p:
                        clean_p = p.strip('"')
                        if "opera gx" in clean_p.lower() and os.path.isfile(clean_p):
                            return clean_p
                        found = _find_opera_exe(os.path.dirname(clean_p))
                        if found and "opera gx" in found.lower():
                            return found
            except OSError:
                pass
        for p in _FALLBACK_PATHS.get("operagx.exe", []):
            p = os.path.expandvars(p)
            if os.path.isfile(p):
                return p
            found = _find_opera_exe(p if os.path.isdir(p) else os.path.dirname(p))
            if found:
                return found
        return None

    if kind == "opera":
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Opera Software") as k:
                    p = winreg.QueryValueEx(k, "Last Stable Install Path")[0]
                    found = _find_opera_exe(p)
                    if found:
                        return found
            except OSError:
                pass
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\opera.exe") as k:
                    p = winreg.QueryValueEx(k, "")[0]
                    if p:
                        clean_p = p.strip('"')
                        if "opera gx" not in clean_p.lower() and os.path.isfile(clean_p):
                            return clean_p
                        found = _find_opera_exe(os.path.dirname(clean_p))
                        if found and "opera gx" not in found.lower():
                            return found
            except OSError:
                pass
        for p in _FALLBACK_PATHS.get("opera.exe", []):
            p = os.path.expandvars(p)
            if os.path.isfile(p):
                return p
            found = _find_opera_exe(p if os.path.isdir(p) else os.path.dirname(p))
            if found:
                return found
        return None

    exe = BROWSERS[kind]["exe"]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                p = winreg.QueryValueEx(k, "")[0]
                if p and os.path.isfile(p.strip('"')):
                    return p.strip('"')
        except OSError:
            pass
    for p in _FALLBACK_PATHS.get(exe, []):
        p = os.path.expandvars(p)
        if os.path.isfile(p):
            return p
    return None


def installed_browsers():
    return [k for k in BROWSERS if browser_exe(k)]


def plugins_root():
    """%USERPROFILE%\\Downloads\\Linux Download Manager\\Browser Plugins"""
    return paths.default_download_dir() / "Browser Plugins"


def plugin_folder(kind):
    return plugins_root() / BROWSERS[kind]["name"]


def _copy_extension(dest):
    src = paths.extension_source_dir()
    if not (src / "manifest.json").exists():
        raise FileNotFoundError(f"Extension not found: {src}")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".DS_Store"))


def prepare_files(kind):
    """Copies the unpacked extension into the browser's plugin folder. Returns the folder."""
    dest = plugin_folder(kind)
    plugins_root().mkdir(parents=True, exist_ok=True)
    if kind == "firefox":
        prepare_firefox(dest)
        return dest
    _copy_extension(dest)
    m = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    if kind not in ("opera", "operagx"):
        m.pop("sidebar_action", None)
        m["side_panel"] = {"default_path": "popup.html"}
        m["permissions"].append("sidePanel")
    (dest / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    info = BROWSERS[kind]
    (dest / "README.txt").write_text(
        f"Linux Download Manager - {info['name']} extension\r\n\r\n"
        f"1. Open {info['page']} in {info['name']}.\r\n"
        "2. Turn on \"Developer mode\".\r\n"
        "3. Click \"Load unpacked\" and select this folder.\r\n\r\n"
        "Do not move or delete this folder while the extension is installed.\r\n", encoding="utf-8")
    return dest


def prepare_firefox(dest):
    """Firefox variant: background.scripts instead of a service worker, plus the gecko id.
    Also packs an .xpi; unsigned add-ons load only temporarily through about:debugging."""
    _copy_extension(dest)
    m = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    m["background"] = {"scripts": ["background.js"]}
    m.pop("side_panel", None)
    m["permissions"] = [p for p in m["permissions"] if p != "sidePanel"]
    m["browser_specific_settings"] = {"gecko": {
        "id": FIREFOX_GECKO_ID,
        "strict_min_version": FIREFOX_MIN_VERSION,
        "update_url": FIREFOX_UPDATE_URL,
        "data_collection_permissions": {"required": ["none"]},
    }}
    (dest / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    xpi = dest.parent / "mc-download-manager-firefox.xpi"
    with zipfile.ZipFile(xpi, "w", zipfile.ZIP_DEFLATED) as z:
        for f in dest.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(dest).as_posix())
    return dest


def open_signed_firefox_addon():
    exe = browser_exe("firefox")
    if not exe:
        return False
    try:
        subprocess.Popen([exe, FIREFOX_XPI_URL], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def files_prepared(kind):
    return (plugin_folder(kind) / "manifest.json").exists()


def open_extensions_page(kind):
    """Opens the browser's extensions page. Blocking (up to ~10 s): call it off the UI thread.

    Browsers refuse internal pages (chrome://extensions, edge://…, about:debugging) passed on the command line
    and open an empty tab instead. So the browser is started with a new window and, once that window is in the
    foreground, the address is typed into its address bar (Ctrl+L, address, Enter). Keys are only sent when the
    foreground window belongs to the browser. Returns False when that could not be confirmed."""
    exe = browser_exe(kind)
    if not exe:
        return False
    if not is_windows():
        # No keystroke injection on Linux: the page address is passed directly (opens in the running browser).
        try:
            subprocess.Popen([exe, BROWSERS[kind]["page"]], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
    try:
        args = [exe, "-new-window", "about:blank"] if kind == "firefox" else [exe, "--new-window", "about:blank"]
        subprocess.Popen(args)
    except OSError:
        return False
    exe_name = os.path.basename(exe).lower()
    matching_names = {exe_name, "opera.exe"} if exe_name in ("launcher.exe", "opera.exe") else {exe_name}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        time.sleep(0.3)
        fg_name, fg_path = _foreground_exe()
        if fg_name in matching_names:
            if kind == "operagx" and "opera gx" not in fg_path:
                continue
            if kind == "opera" and "opera gx" in fg_path:
                continue
            time.sleep(1.5)   # let the new window's address bar get ready
            check_name, check_path = _foreground_exe()
            if check_name not in matching_names:
                continue
            if kind == "operagx" and "opera gx" not in check_path:
                continue
            if kind == "opera" and "opera gx" in check_path:
                continue
            _type_into_address_bar(BROWSERS[kind]["page"])
            return True
    return False


# ---------- Keyboard input (Win32) ----------

def _foreground_exe():
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return "", ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return "", ""
        full_path = buf.value.lower()
        return os.path.basename(full_path), full_path
    finally:
        kernel32.CloseHandle(h)


def _send_keys(events):
    """events: list of (vk, scan, flags). Uses SendInput so typing does not depend on the keyboard layout."""
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    arr = (INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = 1   # INPUT_KEYBOARD
        arr[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def _type_into_address_bar(text):
    KEYUP, UNICODE = 0x0002, 0x0004
    VK_CONTROL, VK_L, VK_RETURN = 0x11, 0x4C, 0x0D
    VK_A = 0x41
    # Ctrl+L focuses the address bar; Ctrl+A then selects whatever is there (a window that was still starting
    # may have taken the "l" as text), so the typed address replaces it.
    _send_keys([(VK_CONTROL, 0, 0), (VK_L, 0, 0), (VK_L, 0, KEYUP), (VK_CONTROL, 0, KEYUP)])
    time.sleep(0.3)
    _send_keys([(VK_CONTROL, 0, 0), (VK_A, 0, 0), (VK_A, 0, KEYUP), (VK_CONTROL, 0, KEYUP)])
    time.sleep(0.15)
    chars = []
    for ch in text:
        chars += [(0, ord(ch), UNICODE), (0, ord(ch), UNICODE | KEYUP)]
    _send_keys(chars)
    time.sleep(0.1)
    _send_keys([(VK_RETURN, 0, 0), (VK_RETURN, 0, KEYUP)])


def reveal(path: Path):
    reveal_path(path)
