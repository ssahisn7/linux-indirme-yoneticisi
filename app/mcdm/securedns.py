import asyncio
import ipaddress
import json
import socket
import threading
import time
import urllib.parse
import urllib.request

DOH_URL = "https://1.1.1.1/dns-query"
LOCAL_SUFFIXES = (".local", ".localhost", ".lan", ".home", ".internal", ".home.arpa")
MIN_TTL, MAX_TTL, RETRY_SECONDS = 30, 600, 30
MAX_HEAD = 65536

_system_getaddrinfo = socket.getaddrinfo
_enabled = False
_cache = {}
_down_until = 0.0
_lock = threading.Lock()
_proxy_port = 0


def set_enabled(value):
    global _enabled, _down_until
    _enabled = bool(value)
    _down_until = 0.0
    _cache.clear()
    if _enabled:
        socket.getaddrinfo = _getaddrinfo


def _is_public_name(host):
    if not isinstance(host, str):
        return False
    name = host.rstrip(".").lower()
    if "." not in name or name.endswith(LOCAL_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(name.split("%")[0])
        return False
    except ValueError:
        return True


def _query(name, record):
    url = DOH_URL + "?" + urllib.parse.urlencode({"name": name, "type": record})
    request = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as r:
        answers = json.load(r).get("Answer") or []
    wanted = {"A": 1, "AAAA": 28}[record]
    found = [a for a in answers if a.get("type") == wanted]
    ttl = min((int(a.get("TTL", MIN_TTL)) for a in found), default=MIN_TTL)
    return [a["data"] for a in found], max(MIN_TTL, min(MAX_TTL, ttl))


def lookup(host, record):
    global _down_until
    name = host.rstrip(".").lower()
    hit = _cache.get((name, record))
    now = time.monotonic()
    if hit and hit[1] > now:
        return hit[0]
    if now < _down_until:
        return []
    try:
        addresses, ttl = _query(name.encode("idna").decode("ascii"), record)
    except UnicodeError:
        return []
    except (OSError, ValueError):
        _down_until = time.monotonic() + RETRY_SECONDS
        return []
    _cache[(name, record)] = (addresses, time.monotonic() + ttl)
    return addresses


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if _enabled and _is_public_name(host):
        addresses = lookup(host, "A") if family in (0, socket.AF_INET) else []
        if not addresses and family in (0, socket.AF_INET6):
            addresses = lookup(host, "AAAA")
        found = []
        for address in addresses:
            try:
                found += _system_getaddrinfo(address, port, family, type, proto, flags)
            except socket.gaierror:
                continue
        if found:
            return found
    return _system_getaddrinfo(host, port, family, type, proto, flags)


def proxy_arguments():
    if not _enabled:
        return []
    return ["--proxy", f"http://127.0.0.1:{_start_proxy()}"]


def _start_proxy():
    global _proxy_port
    with _lock:
        if not _proxy_port:
            listener = socket.create_server(("127.0.0.1", 0))
            threading.Thread(target=lambda: asyncio.run(_serve(listener)), name="mcdm-securedns", daemon=True).start()
            _proxy_port = listener.getsockname()[1]
        return _proxy_port


async def _serve(listener):
    server = await asyncio.start_server(_handle, sock=listener, limit=MAX_HEAD)
    async with server:
        await server.serve_forever()


def _parse(head):
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ")
    if method == "CONNECT":
        parts = urllib.parse.urlsplit("//" + target)
        if not parts.hostname or not parts.port:
            raise ValueError(target)
        return parts.hostname, parts.port, b""
    parts = urllib.parse.urlsplit(target)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError(target)
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    kept = [line for line in lines[1:] if line and line.split(":")[0].lower() not in
            ("connection", "proxy-connection", "proxy-authorization", "keep-alive")]
    request = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close", "", ""])
    return parts.hostname, parts.port or 80, request.encode("latin-1")


async def _handle(reader, writer):
    remote = None
    try:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            host, port, request = _parse(head)
        except (ValueError, asyncio.LimitOverrunError):
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        try:
            remote_reader, remote = await asyncio.wait_for(asyncio.open_connection(host, port), 30)
        except (OSError, asyncio.TimeoutError):
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        if request:
            remote.write(request)
        else:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        upload = asyncio.create_task(_pipe(reader, remote))
        try:
            await _pipe(remote_reader, writer)
        finally:
            upload.cancel()
    except (OSError, EOFError, asyncio.TimeoutError):
        pass
    finally:
        for w in (remote, writer):
            if w:
                w.close()


async def _pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        pass
