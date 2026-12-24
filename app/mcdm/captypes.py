"""File types the app captures (browser downloads, clipboard links), and file categories."""
import posixpath
import re
from urllib.parse import urlsplit, unquote

# (group id, category id, extensions)
GROUPS = [
    ("compressed", "compressed", ["zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso", "img", "cab"]),
    ("apps", "apps", ["dmg", "pkg", "exe", "msi", "apk", "ipa", "deb", "rpm", "appimage", "jar", "bin", "msix", "appx"]),
    ("video", "video", ["mp4", "m4v", "mkv", "webm", "mov", "avi", "flv", "wmv", "mpg", "mpeg", "m3u8", "3gp", "srt", "vtt", "ass", "ssa", "sub", "ttml"]),
    ("music", "music", ["mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "wma", "aiff"]),
    ("document", "document", ["pdf", "epub", "mobi", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "csv"]),
    ("image", "image", ["jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "tiff", "psd", "svg", "raw"]),
]

DEFAULT_GROUP_IDS = {"compressed", "apps", "video", "music", "document"}


def capture_extensions(group_ids, custom):
    out = []
    for gid, _cat, exts in GROUPS:
        if gid in group_ids:
            out += exts
    for token in re.split(r"[,\s;]+", (custom or "").lower()):
        e = token.strip(". ")
        if e and e not in out:
            out.append(e)
    return out


def url_extension(url):
    try:
        path = unquote(urlsplit(url).path)
    except ValueError:
        return ""
    return posixpath.splitext(path)[1].lstrip(".").lower()


def matches(url, extensions):
    ext = url_extension(url)
    return bool(ext) and ext in extensions


# ---------- Categories ----------

CATEGORIES = ["image", "music", "video", "apps", "document", "compressed", "other"]

_TABLE = {
    "image": {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tiff", "tif", "svg", "psd", "ai", "raw", "cr2", "nef", "ico"},
    "music": {"mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "wma", "aiff", "alac"},
    "video": {"mp4", "m4v", "mkv", "webm", "mov", "avi", "flv", "wmv", "mpg", "mpeg", "ts", "m3u8", "3gp", "srt", "vtt", "ass", "ssa", "sub", "ttml"},
    "apps": {"dmg", "pkg", "app", "exe", "msi", "msix", "appx", "apk", "ipa", "deb", "rpm", "appimage", "jar", "xpi", "crx"},
    "document": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "odt", "ods", "odp", "epub", "mobi", "csv", "md"},
    "compressed": {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso", "img", "cab"},
}


def detect_category(file_name, kind):
    if kind == "video":
        return "video"
    ext = posixpath.splitext(file_name)[1].lstrip(".").lower()
    for cat, exts in _TABLE.items():
        if ext in exts:
            return cat
    return "other"
