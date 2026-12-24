"""The few operations that differ between Windows and Linux: process flags, opening files, killing process trees,
keeping the computer awake and power actions. Platform is checked at call time so tests can exercise both."""
import os
import signal
import subprocess
import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0   # POSIX Popen rejects non-zero creationflags
_QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

_inhibitor = None


def is_windows():
    return sys.platform == "win32"


def exe_name(name):
    """yt-dlp -> yt-dlp.exe on Windows, yt-dlp on Linux."""
    return name + ".exe" if is_windows() else name


def open_path(path):
    """Opens a file or folder with its default application. Arguments are passed as a list, never through a shell."""
    if is_windows():
        os.startfile(path)
    else:
        subprocess.Popen(["xdg-open", os.path.abspath(str(path))], start_new_session=True, **_QUIET)


def reveal_path(path):
    """Windows: Explorer with the file selected. Linux: the containing folder (xdg-open cannot select a file)."""
    path = os.path.normpath(str(path))
    if is_windows():
        if os.path.isdir(path):
            os.startfile(path)
        else:
            subprocess.Popen(["explorer", "/select,", path])
    else:
        open_path(path if os.path.isdir(path) else os.path.dirname(path))


def kill_tree(proc):
    """Stops a process and its children (yt-dlp starts ffmpeg). Linux: the process was started with
    start_new_session=True, so its pid is also its process group id."""
    if is_windows():
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], creationflags=CREATE_NO_WINDOW, **_QUIET)
    else:
        os.killpg(proc.pid, signal.SIGKILL)


def keep_awake(on):
    """Stops sleep while downloads run. Windows: execution state. Linux: a systemd-inhibit lock (no lock without systemd)."""
    global _inhibitor
    if is_windows():
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    elif on and _inhibitor is None:
        try:
            _inhibitor = subprocess.Popen(
                ["systemd-inhibit", "--what=sleep:idle", "--who=Linux Download Manager",
                 "--why=Downloads are running", "sleep", "infinity"], start_new_session=True, **_QUIET)
        except OSError:
            pass
    elif not on and _inhibitor is not None:
        _inhibitor.terminate()
        _inhibitor = None


def power_action(action):
    """'shutdown' or 'sleep'. Linux goes through systemd, which the desktop session may authorise."""
    if is_windows():
        import ctypes
        if action == "shutdown":
            subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=CREATE_NO_WINDOW)
        else:
            # SetSuspendState(hibernate=False, force=True, disableWakeEvents=False); hibernates if Windows
            # is set up to hibernate instead of sleeping.
            ctypes.windll.powrprof.SetSuspendState(False, True, False)
    else:
        subprocess.Popen(["systemctl", "poweroff" if action == "shutdown" else "suspend"], **_QUIET)
