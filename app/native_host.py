"""Native messaging host for Chrome, Chromium, Edge, Brave, Opera and Firefox on Windows and Linux.

The browser starts this program when the extension calls runtime.sendNativeMessage. It understands one request,
{"action": "launchApp"}, which starts Linux Download Manager in the background so the extension can hand over a
download while the app was not running. Nothing else (URLs, cookies) passes through here.

Protocol: each message is a 32-bit length in native byte order followed by UTF-8 JSON, on stdin/stdout.
"""
import json
import os
import struct
import subprocess
import sys

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000


def here():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def app_command():
    d = here()
    if getattr(sys, "frozen", False):
        exe = os.path.join(d, "Linux Download Manager" + (".exe" if sys.platform == "win32" else ""))
        return [exe, "--background"] if os.path.exists(exe) else None
    python = sys.executable
    w = os.path.join(os.path.dirname(python), "pythonw.exe")
    return [w if os.path.exists(w) else python, os.path.join(d, "main.py"), "--background"]


def read_message():
    header = sys.stdin.buffer.read(4)
    if len(header) != 4:
        return None
    (length,) = struct.unpack("=I", header)
    if not 0 < length <= 1 << 20:
        return None
    body = sys.stdin.buffer.read(length)
    if len(body) != length:
        return None
    try:
        obj = json.loads(body)
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def send(obj):
    body = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("=I", len(body)) + body)
    sys.stdout.buffer.flush()


def launch_app():
    """Starts the app outside the browser's job object so it keeps running when the host exits.
    A running app is left as is (the second instance hands over to the first and exits)."""
    cmd = app_command()
    if not cmd:
        return False
    if sys.platform != "win32":
        # POSIX Popen rejects creationflags; a new session keeps the app alive after the browser closes the host.
        options = [{"start_new_session": True}]
    else:
        base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        options = [{"creationflags": base | CREATE_BREAKAWAY_FROM_JOB}, {"creationflags": base}]
    for opts in options:
        try:
            subprocess.Popen(cmd, close_fds=True, cwd=here(), **opts,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


def main():
    # sendNativeMessage sends one message and closes stdin; connectNative keeps it open. Serve until EOF.
    while (message := read_message()) is not None:
        action = message.get("action")
        if action == "launchApp":
            send({"ok": launch_app()})
        elif action == "ping":
            send({"ok": True})
        else:
            send({"ok": False, "error": "unknown action"})


if __name__ == "__main__":
    main()
