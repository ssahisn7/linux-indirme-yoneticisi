"""Plain-language summary of a video download's yt-dlp log, for people who do not read yt-dlp output.
The raw log stays available in the detail window ("Show technical details")."""
import ntpath
import os
import posixpath
import re

from .i18n import _

_FRAGMENTS = re.compile(r"Total fragments: (\d+)")


def friendly_log(raw):
    out, parts = [], ""

    def add(text):
        if text and (not out or out[-1] != text):   # yt-dlp repeats steps after a redirect
            out.append(text)

    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("MCFMT|"):
            continue
        if s.startswith("ERROR:"):
            add(_("Error: {0}").format(s[6:].strip()))
        elif "Falling back on generic information extractor" in s:
            add(_("The site is not recognised; trying the general method."))
        elif s.startswith("WARNING:") and "older than 90 days" in s:
            add(_("yt-dlp is more than 3 months old; YouTube may stop working. Update it in Settings ▸ Video."))
        elif s.startswith("WARNING:") and "challenge" in s:   # [jsc] / "n challenge solving failed" lines
            add(_("YouTube's protection could not be solved; only some formats (or none) are available."))
        elif s.startswith("WARNING:"):
            add(_("Warning: {0}").format(s[8:].strip()))
        elif s.startswith("[redirect]"):
            add(_("The address redirects elsewhere; following it."))
        elif "Downloading webpage" in s or "Extracting URL" in s:
            add(_("Reading the video page…"))
        elif "Destination: " in s:
            ext = os.path.splitext(s)[1].lower()
            step = _("Downloading audio…") if ext in (".m4a", ".mp3", ".opus", ".aac") else _("Downloading video…")
            add(f"{step} ({_('{0} parts').format(parts)})" if parts else step)
            parts = ""
        elif m := _FRAGMENTS.search(s):   # printed just before the Destination line it belongs to
            parts = m.group(1)
        elif s.startswith("[Merger]"):
            add(_("Merging video and audio into one file…"))
        elif "Not remuxing" in s:
            add(_("The file is already in the chosen format; no conversion needed."))
        elif s.startswith("[VideoRemuxer]") or s.startswith("[VideoConvertor]"):
            add(_("Converting the file to the chosen format…"))
        elif s.startswith("→ ") and "stream is not a plain" not in s:
            add(s[2:])   # the app's own notes are already written for people
        elif s.startswith("Seçilen:") or s.startswith("Selected:"):
            add(s.replace("unknown · ", ""))
        elif (ntpath.isabs(s) or posixpath.isabs(s)) and not s.startswith("["):   # the finished file's path, last
            add(_("Saved: {0}").format(s))
    return "\n".join(out)


def failure_hint(raw):
    """What the user can do when YouTube's challenge was not solved (yt-dlp says it only in English)."""
    if "challenge solving failed" not in raw:
        return ""
    if "older than 90 days" in raw:
        return _("yt-dlp is out of date, so YouTube could not be read. "
                 "Update it in Settings ▸ Video (Install / Update) and try again.")
    return _("YouTube could not be read. Update yt-dlp and deno in Settings ▸ Video (Install / Update) and try again.")
