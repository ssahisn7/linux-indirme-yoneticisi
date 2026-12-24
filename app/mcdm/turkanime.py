"""TürkAnime archive (a copy of GenesisAnime/TurkAnimeTV__Arsiv, served locally or on GitHub Pages): a static site with one
b/<slug>.js per series (one season each) listing every episode's embeds per fansub. Episodes go through the
AnimeciX queue; this module only reads the archive and turns one episode into a direct MP4 link."""
import json
import re
import subprocess
import unicodedata
from urllib.parse import urlsplit

from . import animecix
from .system import CREATE_NO_WINDOW

TKA_REFERER = animecix.TKA_REFERER
LOCAL = "http://127.0.0.1:8140/"   # the archive's README (python -m http.server 8140) and tka_local.py
# genesisanime.github.io and nutaliaxd.github.io answer 404 (the original account is gone, 2026-11-17); see tka_local.ZIPS
PUBLIC = "https://spiritkiller.github.io/TurkAnimeTV_Arsiv/"
# Players worth trying, fastest first. Checked 2026-11-04 on archive samples: MAIL / GDRIVE give a direct MP4
# (1080p), OK.ru goes through animecix's own reader.
RANK = {"MAIL": 0, "ODNOKLASSNIKI": 1, "OK.RU": 1, "GDRIVE": 2}
# Never tried: Sibnet answers 403 even in a browser, yt-dlp cannot read VK / UQLOAD / VOE / MEGA,
# Dailymotion is HLS only (no single MP4 for the download list).
SKIP = {"SIBNET": "Sibnet (kapalı)", "VK": "VK (okunamıyor)", "UQLOAD": "Uqload (okunamıyor)",
        "VOE": "Voe (okunamıyor)", "MEGA": "Mega (desteklenmiyor)", "DAILYMOTION": "Dailymotion (yalnız HLS)"}
GOAL = 1080   # "En iyi mevcut": nothing in the archive is above 1080p, so stop at the first 1080p
_PAGES = {"127.0.0.1", "localhost", "spiritkiller.github.io", "genesisanime.github.io", "nutaliaxd.github.io"}
_COOKIE_ATTRS = {"domain", "path", "expires", "max-age", "secure", "httponly", "samesite"}
_CACHE = {}   # (base, file) -> parsed data; shortcut: kept for the app's lifetime, restart to refresh


def parse_page(url):
    """'http://127.0.0.1:8140/search.html#/anime/<slug>/2/MAIL/2' -> ('http://127.0.0.1:8140/', '<slug>')"""
    u = urlsplit(str(url or ""))
    m = re.match(r"/anime/([a-z0-9][a-z0-9-]*)(?:/|$)", u.fragment)
    if u.scheme not in ("http", "https") or u.hostname not in _PAGES or not m or not u.path.endswith(("/", "search.html")):
        raise ValueError("Yalnız TürkAnime arşivinin anime sayfaları destekleniyor.")
    return f"{u.scheme}://{u.netloc}{u.path.rsplit('/', 1)[0]}/", m.group(1)


def _array(text, marker):
    """The JSON array right after marker; raw_decode stops at its end whatever follows."""
    return json.JSONDecoder().raw_decode(text, text.index("[", text.index(marker) + len(marker) - 1))[0]


def _get(base, file, marker, fetch):
    if (base, file) not in _CACHE:
        _CACHE[base, file] = _array(fetch(base + file)[1].decode("utf-8"), marker)
    return _CACHE[base, file]


def numbered(eps):
    """-> [(number, episode)]. OVA / special pages often give no "no" (user, 2026-11-30: DanMachi OVA, Tonari no
    Kaibutsu-kun - Special): those follow the page's last numbered episode in page order, so a one-episode OVA is 1."""
    out, last = [], max((int(e["no"]) for e in eps if str(e.get("no", "")).isdigit()), default=0)
    for e in eps:
        if str(e.get("no", "")).isdigit():
            out.append((int(e["no"]), e))
        else:
            last += 1
            out.append((last, e))
    return out


def episodes(base, slug, fetch=animecix._fetch):
    return _get(base, f"b/{slug}.js", f'["{slug}"]=', fetch)   # window.__TKA__["<slug>"]=[...]


def _strings(text, marker):
    """Every quoted string of the JS array after marker. spiritkiller's kaldirilan.js is JS, not JSON: comment
    lines and a few missing commas inside the array made json read it as empty (2026-11-17)."""
    start = text.index("[", text.index(marker) + len(marker) - 1)
    body = re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", text[start:text.index("];", start)], flags=re.S | re.M)
    return [json.loads(s) for s in re.findall(r'"(?:[^"\\\n]|\\.)*"', body)]


def dead(base, fetch=animecix._fetch):
    """Links the archive's own checker marked dead (kaldirilan.js); an unreadable list hides nothing."""
    key = (base, "kaldirilan.js")
    try:
        if key not in _CACHE:
            _CACHE[key] = _strings(fetch(base + "kaldirilan.js")[1].decode("utf-8"), "window.KALDIRILAN")
        return set(_CACHE[key])
    except (ValueError, OSError):
        return set()


def season_of(slug):
    m = re.search(r"-(\d+)(?:st|nd|rd|th)-season$|-season-(\d+)$|-(\d+)-sezon$", slug)
    return int(next(g for g in m.groups() if g)) if m else 1


def title_of(eps, slug):
    name = re.sub(r"\s*\d+\.\s*Bölüm\s*$", "", str((eps or [{}])[0].get("ad") or "")).strip()
    return name[:100] or slug.replace("-", " ").title()


def slugify(title):
    """'Osake wa Fuufu ni Natte kara' -> 'osake-wa-fuufu-ni-natte-kara' (the archive's own slugs)."""
    text = unicodedata.normalize("NFKD", str(title).lower().translate(str.maketrans("ıİ", "ii")))
    return re.sub(r"[^a-z0-9]+", "-", text.encode("ascii", "ignore").decode()).strip("-")


def find(title, season, fetch=animecix._fetch, bases=(LOCAL, PUBLIC)):
    """An AnimeciX series in the archive: the local copy first, then the public one; later seasons are separate
    pages named '-2nd-season', '-season-2' or '-2-sezon'. -> (base, slug)"""
    slug = slugify(title)
    nth = {1: "st", 2: "nd", 3: "rd"}.get(season if season < 20 else season % 10, "th")
    names = [slug] if season == 1 else [f"{slug}-{season}{nth}-season", f"{slug}-season-{season}", f"{slug}-{season}-sezon"]
    for base in bases:
        for name in names:
            try:
                if episodes(base, name, fetch):
                    return base, name
            except (OSError, ValueError):   # 404 / no server on this PC / not the archive's format
                continue
    raise ValueError("TürkAnime arşivinde bulunamadı (denendi: " + ", ".join(names) + ")")


def part_offset(base, slug, part, fetch=animecix._fetch):
    """'x-2-part-3' -> episodes of 'x-2' (or 'x-2-part-1') and 'x-2-part-2': the archive numbers each part from 1,
    AnimeciX runs the parts on in one season (user, 2026-11-04: Hanako-kun 2 Part 2 E05 = AnimeciX S2E17)."""
    stem, total = re.sub(r"-part-\d+$", "", slug), 0
    for k in range(1, part):
        for name in ([stem, f"{stem}-part-1"] if k == 1 else [f"{stem}-part-{k}"]):
            try:
                total += max(int(e["no"]) for e in episodes(base, name, fetch) if e.get("no"))
                break
            except (OSError, ValueError):
                continue
        else:
            raise ValueError(f"arşivde {k}. part bulunamadı")
    return total


def seasons(base, slug, fetch=animecix._fetch):
    """-> (title, [(season, [episode numbers])]): an archive page is one season."""
    eps = episodes(base, slug, fetch)
    return title_of(eps, slug), [(season_of(slug), sorted(n for n, _e in numbered(eps)))]


def candidates(links, gone, fansub=""):
    """-> [(link, None)] to try in order, or [(link, reason)] for ones never tried: the season's fansub first,
    then the others; within a fansub MAIL, OK.ru, Drive, then anything else."""
    order = []
    for i, link in enumerate(links):
        player = str(link.get("player") or "").upper()
        reason = SKIP.get(player) or ("ölü listesinde" if link.get("url") in gone else None)
        if not str(link.get("url") or "").startswith("http"):
            reason = "adres yok"
        order.append(((link.get("fansub") != fansub) if fansub else False, RANK.get(player, 5), i, link, reason))
    return [(link, reason) for *_k, link, reason in sorted(order, key=lambda r: r[:3])]


def _cookie(field):
    """yt-dlp's Set-Cookie style 'k=v; Domain=..; Path=/' -> a Cookie header 'k=v'."""
    pairs = (p.strip() for p in str(field or "").split(";"))
    return "; ".join(p for p in pairs if "=" in p and p.split("=", 1)[0].strip().lower() not in _COOKIE_ATTRS)


def _ytdlp(url, max_height, ytdlp, run):
    """Any yt-dlp host -> the best single-file http(s) format (video + audio) at or under max_height."""
    if not ytdlp:
        raise ValueError("yt-dlp bulunamadı")
    r = run([ytdlp, "--no-warnings", "--no-playlist", "-J", url], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90, creationflags=CREATE_NO_WINDOW)
    if r.returncode:
        lines = (r.stderr or "").strip().splitlines()
        raise ValueError(re.sub(r"^ERROR:\s*", "", lines[-1])[:160] if lines else "yt-dlp okuyamadı")
    info = json.loads(r.stdout)
    fmts = [dict(f, label=f"{f['height']}p" if f.get("height") else "") for f in info.get("formats") or []
            if f.get("url") and f.get("protocol") in ("http", "https") and "none" not in (f.get("vcodec"), f.get("acodec"))]
    if not fmts:
        raise ValueError("tek dosya MP4 yok")
    best = animecix.pick_quality(fmts, max_height)
    sent = best.get("http_headers") or {}
    headers = {"User-Agent": sent.get("User-Agent", "")}
    if cookie := _cookie(best.get("cookies")):
        headers["Cookie"] = cookie
    # mp4upload answers 403 unless the request comes from its own page (user, 2026-11-05)
    host = urlsplit(best["url"]).hostname or ""
    referer = sent.get("Referer") or ("https://www.mp4upload.com/" if host.endswith("mp4upload.com") else TKA_REFERER)
    return best["url"], int(best.get("filesize") or 0), best["label"], referer, headers


def _probe(link, max_height, ytdlp, fetch, run):
    """-> (mp4_url, size, label, referer, headers)"""
    if str(link.get("player") or "").upper() in ("ODNOKLASSNIKI", "OK.RU"):
        return animecix._ok(link["url"], max_height, fetch) + ({},)
    return _ytdlp(link["url"], max_height, ytdlp, run)


class LowQuality(ValueError):
    """Only a video under the setting's floor was found; the queue looks at AnimeciX before taking it."""

    def __init__(self, found):
        self.found, self.label, self.fansub = found, found[2], found[5]
        self.height = animecix.label_height(found[2])
        super().__init__(f"yalnız {self.label or 'kalitesi bilinmeyen'} video var")


def resolve(job, ytdlp, fetch=animecix._fetch, run=subprocess.run, min_height=0):
    """Tries the episode's links in candidates() order and takes the first that reaches the wanted quality;
    when none does, the best one found (the season's fansub wins a tie).
    -> (mp4_url, size, label, referer, headers, fansub)"""
    eps = dict(numbered(episodes(job["base"], job["slug"], fetch)))
    ep = eps.get(job["episode"])
    if ep is None:
        raise ValueError("Bu bölüm arşivde yok.")
    goal = min(job["height"], GOAL)
    tried, best = [], None
    for link, reason in candidates(ep.get("links") or [], dead(job["base"], fetch), job.get("fansub", "")):
        name = f"{link.get('player')} ({link.get('fansub') or '?'})"
        if reason:
            tried.append(f"{name}: {reason}")
            continue
        try:
            found = _probe(link, job["height"], ytdlp, fetch, run) + (link.get("fansub") or "",)
        except (ValueError, KeyError, AttributeError, OSError, subprocess.TimeoutExpired) as e:
            tried.append(f"{name}: {e}")
            continue
        height = animecix.label_height(found[2])
        if height >= goal:
            return found
        tried.append(f"{name}: {found[2] or 'kalite bilinmiyor'}")
        if best is None or height > animecix.label_height(best[2]):
            best = found
    if best and min_height and animecix.label_height(best[2]) < min(min_height, goal) and not job.get("allow_low"):
        raise LowQuality(best)   # Ayarlar ▸ Anime Siteleri floor: other sites first (user, 2026-11-04)
    if best:
        return best
    raise ValueError("Çalışan kaynak yok — denendi: " + ", ".join(dict.fromkeys(tried)))
