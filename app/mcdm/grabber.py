"""Site grabber: collects the file links of a web page (links, images, audio/video sources).
The browser extension sends the links of the open tab (works on pages behind a login and on pages built by
JavaScript); the app can also fetch a page itself from its address."""
import codecs
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import requests

from .captypes import detect_category, url_extension

MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_LINKS = 5000

# tag -> attributes holding a URL
_URL_ATTRS = {"a": ("href",), "area": ("href",), "img": ("src", "data-src"), "source": ("src",),
              "video": ("src", "poster"), "audio": ("src",), "track": ("src",), "embed": ("src",)}


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = []          # (url, text)
        self.title = ""
        self._in_title = False
        self._anchor = None      # index in found of the open <a>, to collect its text

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "base" and a.get("href") and not getattr(self, "base", None):
            self.base = a["href"]
        for name in _URL_ATTRS.get(tag, ()):
            if a.get(name):
                self.found.append([a[name], a.get("title") or a.get("alt") or ""])
                if tag == "a":
                    self._anchor = len(self.found) - 1
        if tag == "img" and a.get("srcset"):
            for part in a["srcset"].split(","):
                u = part.strip().split(" ")[0]
                if u:
                    self.found.append([u, a.get("alt") or ""])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "a":
            self._anchor = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._anchor is not None:
            entry = self.found[self._anchor]
            if len(entry[1]) < 120:
                entry[1] = (entry[1] + " " + data.strip()).strip()


def parse_html(html, page_url):
    """Returns (title, [{"url", "text"}]) with absolute, de-duplicated http(s) URLs."""
    p = _Parser()
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    base = urljoin(page_url, getattr(p, "base", "") or "")
    return " ".join(p.title.split()), normalize([{"url": urljoin(base, u), "text": t} for u, t in p.found])


def normalize(links):
    out, seen = [], set()
    for l in links:
        url = urldefrag(str(l.get("url") or "").strip())[0]
        if not re.match(r"^https?://", url, re.I) or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "text": " ".join(str(l.get("text") or "").split())[:200]})
        if len(out) >= MAX_LINKS:
            break
    return out


class Blocked(Exception):
    """The site refused the app (bot check such as Cloudflare, or a login): only the browser can read the page."""
    def __init__(self, status, challenge):
        super().__init__(status)
        self.status, self.challenge = status, challenge


def page_charset(content_type, data):
    """Charset from the Content-Type header, else the page's <meta charset>, else UTF-8. requests would fall back
    to ISO-8859-1 for text/html without a charset, which turns "Türkçe" into "TÃ¼rkÃ§e"."""
    m = re.search(r"charset=[\"']?([\w.:-]+)", content_type or "", re.I) or \
        re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", data[:8192], re.I)
    name = m.group(1) if m else "utf-8"
    name = name.decode("ascii", "ignore") if isinstance(name, bytes) else name
    try:
        return codecs.lookup(name).name
    except LookupError:
        return "utf-8"


def fetch_page(url, user_agent):
    """Downloads a page and returns (final_url, title, links). Raises Blocked, requests and ValueError errors."""
    r = requests.get(url, headers={"User-Agent": user_agent}, timeout=(15, 30), stream=True)
    try:
        if r.status_code in (401, 403, 429, 503):
            challenge = bool(r.headers.get("cf-mitigated")) or "cloudflare" in r.headers.get("server", "").lower()
            raise Blocked(r.status_code, challenge)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "html" not in ctype and "xml" not in ctype:
            raise ValueError(ctype or "not a web page")
        data = b""
        for chunk in r.iter_content(256 * 1024):
            data += chunk
            if len(data) > MAX_PAGE_BYTES:
                break
        html = data.decode(page_charset(ctype, data), errors="replace")
    finally:
        r.close()
    title, links = parse_html(html, r.url)
    return r.url, title, links


def link_info(url):
    """(file name, extension, category) of a link; files without an extension are "other"."""
    name = unquote(urlsplit(url).path.rstrip("/").split("/")[-1]) or urlsplit(url).hostname or url
    ext = url_extension(url)
    return name, ext, detect_category(name, "file") if ext else "other"
