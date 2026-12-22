"""Fetch rich torrent details from the origin site (Nyaa / PirateBay / YTS).

Each source exposes data differently, so there's a small adapter per engine:
  * Nyaa        — scrape the /view HTML page (no API).
  * Apibay (TPB)— JSON endpoints t.php (details) + f.php (file list).
  * YTS         — movie_details JSON API.
Other sources return ``(None, reason)`` so the caller can say "not available".

Also assesses whether subtitles are embedded in the video: a filename/metadata
heuristic always, plus a definitive ffprobe check when ffmpeg is installed and a
copy of the video has already been downloaded.
"""

# i18n: converted
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from html import unescape

import requests

from torrent_finder.constants import get_download_dir
from torrent_finder.i18n import N_, t, tn

_UA = {"User-Agent": "Mozilla/5.0"}
_VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".ts")
_SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx")


@dataclass
class TorrentInfo:
    source: str
    title: str
    page_url: str = ""
    category: str = ""
    uploader: str = ""
    date: str = ""
    seeders: str = ""
    leechers: str = ""
    size: str = ""
    info_hash: str = ""
    description: str = ""
    files: list = field(default_factory=list)        # (name, size_str)
    embedded_subs: str = ""                            # human-readable assessment


# --------------------------------------------------------------------------- #
# HTML helpers
# --------------------------------------------------------------------------- #
def _strip_tags(html: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", html)).strip()


def _clean(html: str) -> str:
    """Strip tags but keep line breaks (<br>, block ends) for readable text."""
    html = re.sub(r"(?i)<br\s*/?>", "\n", html)
    html = re.sub(r"(?i)</(p|div|li)>", "\n", html)
    text = unescape(re.sub(r"<[^>]+>", "", html))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- #
# Origin answers that aren't the details
# --------------------------------------------------------------------------- #
# Messages with values stay English like the others and are matched back in
# info_label to be shown in the interface language.
_HTTP_ERROR = N_("{source} returned HTTP {code}.")
_BLOCKED = N_("{source}'s {check} browser check blocked the app. The app can't pass that check; "
              "open the page in your browser.")
_TEMPLATES = (_HTTP_ERROR, _BLOCKED)


def _page_problem(response, source: str, gone: str = "") -> str:
    """Why *response* isn't the origin's details, or "": an anti-bot check,
    *gone* for a 404 (when given), or another HTTP error."""
    from torrent_finder.search_diagnostics import challenge
    check = challenge(response)
    if check:
        return _BLOCKED.format(source=source, check=check)
    code = getattr(response, "status_code", 200)
    if code == 404 and gone:
        return gone
    if code != 200:
        return _HTTP_ERROR.format(source=source, code=code)
    return ""


# --------------------------------------------------------------------------- #
# Nyaa
# --------------------------------------------------------------------------- #
def _nyaa_field(html: str, label: str) -> str:
    # The value div sometimes carries extra attributes (e.g. Date has
    # data-timestamp), so allow anything up to the closing '>'.
    m = re.search(
        r'col-md-1">' + re.escape(label) + r':</div>\s*<div class="col-md-\d+"[^>]*>(.*?)</div>',
        html, re.S,
    )
    return _strip_tags(m.group(1)) if m else ""


def _fetch_nyaa(result: dict):
    url = result.get("page_url")
    if not url:
        return None, N_("No Nyaa page link for this result.")
    try:
        response = requests.get(url, headers=_UA, timeout=20)
        html = response.text
    except Exception as e:
        return None, f"Couldn't reach Nyaa ({type(e).__name__})."  # i18n: ignore — stable identity, source/tool data or public English value
    problem = _page_problem(response, "Nyaa", N_("Nyaa no longer has this torrent (its page is gone)."))  # i18n: ignore — source identity
    if problem:
        return None, problem
    if "Info hash:" not in html:  # i18n: ignore — Nyaa's page text
        return None, N_("Nyaa answered with a page that isn't a torrent's page.")

    title_m = re.search(r"<h3 class=\"panel-title\">(.*?)</h3>", html, re.S)
    info = TorrentInfo(
        source="Nyaa",  # i18n: ignore — stable identity, source/tool data or public English value
        title=_strip_tags(title_m.group(1)) if title_m else result.get("name", ""),
        page_url=url,
        category=_nyaa_field(html, "Category"),  # i18n: ignore — stable identity, source/tool data or public English value
        uploader=_nyaa_field(html, "Submitter"),  # i18n: ignore — stable identity, source/tool data or public English value
        date=_nyaa_field(html, "Date"),  # i18n: ignore — stable identity, source/tool data or public English value
        seeders=_nyaa_field(html, "Seeders"),  # i18n: ignore — stable identity, source/tool data or public English value
        leechers=_nyaa_field(html, "Leechers"),  # i18n: ignore — stable identity, source/tool data or public English value
        size=_nyaa_field(html, "File size"),  # i18n: ignore — stable identity, source/tool data or public English value
        info_hash=_nyaa_field(html, "Info hash") or result.get("info_hash", ""),  # i18n: ignore — stable identity, source/tool data or public English value
    )

    desc_m = re.search(r'id="torrent-description">(.*?)</div>', html, re.S)
    if desc_m:
        info.description = _clean(desc_m.group(1))

    flist_m = re.search(r'torrent-file-list panel-body">(.*?)</div>', html, re.S)
    if flist_m:
        for fm in re.finditer(
            r'fa-file"></i>\s*(.*?)\s*<span class="file-size">\((.*?)\)</span>',
            flist_m.group(1), re.S,
        ):
            info.files.append((_strip_tags(fm.group(1)), fm.group(2).strip()))

    return info, ""


# --------------------------------------------------------------------------- #
# Apibay (The Pirate Bay)
# --------------------------------------------------------------------------- #
def _fetch_apibay(result: dict):
    tid = ""
    m = re.search(r"id=(\d+)", result.get("page_url", ""))
    if m:
        tid = m.group(1)
    if not tid:
        return None, N_("No PirateBay id for this result.")
    try:
        # apibay.org is slow (~20s behind Cloudflare) — use a generous timeout.
        response = requests.get("https://apibay.org/t.php", params={"id": tid}, timeout=25, headers=_UA)
        problem = _page_problem(response, "The Pirate Bay")  # i18n: ignore — source identity
        if problem:
            return None, problem
        d = response.json()
    except Exception as e:
        return None, f"Couldn't reach PirateBay API ({type(e).__name__})."  # i18n: ignore — stable identity, source/tool data or public English value
    if not isinstance(d, dict):
        return None, N_("The Pirate Bay's API answered with something that isn't torrent details.")
    # A removed torrent: {"id": 0, "name": "Torrent does not exsist.", ...} (sic).
    if str(d.get("id", "")) == "0":
        return None, N_("The Pirate Bay no longer has this torrent.")
    try:
        files = requests.get("https://apibay.org/f.php", params={"id": tid}, timeout=25, headers=_UA).json()
    except Exception:
        files = []  # the details are still worth showing without the file list

    info = TorrentInfo(
        source="Apibay",  # i18n: ignore — stable identity, source/tool data or public English value
        title=d.get("name", result.get("name", "")),
        page_url=result.get("page_url", ""),
        category=_apibay_category(d.get("category", "")),
        uploader=d.get("username", ""),
        seeders=str(d.get("seeders", "")),
        leechers=str(d.get("leechers", "")),
        size=_human_size(d.get("size")) if str(d.get("size", "")).isdigit() else str(d.get("size", "")),
        info_hash=d.get("info_hash", result.get("info_hash", "")),
        description=_clean(d.get("descr", "")),
    )
    added = str(d.get("added", ""))  # an int now; a numeric string before
    if added.isdigit() and int(added):
        import datetime
        info.date = datetime.datetime.fromtimestamp(int(added)).strftime("%Y-%m-%d")
    if isinstance(files, list):
        for f in files:
            if not isinstance(f, dict):
                continue
            name = f.get("name")
            if isinstance(name, list):
                name = name[0] if name else ""
            elif not isinstance(name, str):
                # [{"name": {"0": "Filelist not found"}, ...}]: no list, not a file.
                continue
            size = f.get("size")
            if isinstance(size, list):
                size = size[0] if size else 0
            if name:
                info.files.append((str(name), _human_size(size)))
    # Apibay exposes no comments endpoint.
    return info, ""


# The Pirate Bay's own category names (its data, shown as the site words them).
_APIBAY_GROUPS = {1: "Audio", 2: "Video", 3: "Applications", 4: "Games", 5: "Porn", 6: "Other"}  # i18n: ignore — The Pirate Bay's category names
_APIBAY_CATEGORIES = {  # i18n: ignore — The Pirate Bay's category names
    101: "Music", 102: "Audio books", 103: "Sound clips", 104: "FLAC", 199: "Other",  # i18n: ignore — The Pirate Bay's category names
    201: "Movies", 202: "Movies DVDR", 203: "Music videos", 204: "Movie clips", 205: "TV shows",  # i18n: ignore — The Pirate Bay's category names
    206: "Handheld", 207: "HD - Movies", 208: "HD - TV shows", 209: "3D", 210: "CAM/TS",  # i18n: ignore — The Pirate Bay's category names
    211: "UHD/4k - Movies", 212: "UHD/4k - TV shows", 299: "Other",  # i18n: ignore — The Pirate Bay's category names
    301: "Windows", 302: "Mac", 303: "UNIX", 304: "Handheld", 305: "IOS (iPad/iPhone)", 306: "Android",  # i18n: ignore — The Pirate Bay's category names
    399: "Other OS",  # i18n: ignore — The Pirate Bay's category names
    401: "PC", 402: "Mac", 403: "PSx", 404: "XBOX360", 405: "Wii", 406: "Handheld",  # i18n: ignore — The Pirate Bay's category names
    407: "IOS (iPad/iPhone)", 408: "Android", 499: "Other",  # i18n: ignore — The Pirate Bay's category names
    501: "Movies", 502: "Movies DVDR", 503: "Pictures", 504: "Games", 505: "HD - Movies",  # i18n: ignore — The Pirate Bay's category names
    506: "Movie clips", 507: "UHD/4k - Movies", 599: "Other",  # i18n: ignore — The Pirate Bay's category names
    601: "E-books", 602: "Comics", 603: "Pictures", 604: "Covers", 605: "Physibles", 699: "Other",  # i18n: ignore — The Pirate Bay's category names
}


def _apibay_category(code) -> str:
    """"Video > HD - Movies" for 207; the code itself when it's unknown."""
    try:
        number = int(code)
    except (TypeError, ValueError):
        return str(code or "")
    group, name = _APIBAY_GROUPS.get(number // 100), _APIBAY_CATEGORIES.get(number)
    if group and name:
        return f"{group} > {name}"
    return group or str(number)


# --------------------------------------------------------------------------- #
# YTS
# --------------------------------------------------------------------------- #
_YTS_NOT_API = N_("YTS answered with a page that is not its API; its address may have moved.")
# A YTS row's name: "Dune (1984) [2160p bluray]".
_YTS_NAME_RE = re.compile(r"^(?P<title>.*?)\s*\((?P<year>\d{4})\)\s*(?:\[[^\]]*\])?\s*$")


def _yts_api(endpoint: str, params: dict):
    """``(data, "")`` from the first YTS API host that answers, else ``(None, reason)``."""
    from torrent_finder.providers.movie_provider import YTS_API_BASES
    from torrent_finder.search_diagnostics import challenge
    reason = ""
    for base in YTS_API_BASES:
        try:
            response = requests.get(base + endpoint, params=params, headers=_UA, timeout=15)
            check = challenge(response)
            if check:
                reason = _BLOCKED.format(source="YTS", check=check)
                continue
            payload = response.json()
        except ValueError:  # first: requests' JSONDecodeError is a RequestException too
            reason = _YTS_NOT_API
            continue
        except Exception as e:
            reason = reason or f"Couldn't reach YTS ({type(e).__name__})."  # i18n: ignore — stable identity, source/tool data or public English value
            continue
        data = payload.get("data") if isinstance(payload, dict) and payload.get("status") == "ok" else None
        if isinstance(data, dict):
            return data, ""
        reason = _YTS_NOT_API
    return None, reason


def _yts_movie(result: dict):
    """``(movie, "")`` for a YTS row, else ``(None, reason)``: by the id the row
    carries, or for older rows by the title and year in its name."""
    movie_id = result.get("yts_id")
    if movie_id:
        data, reason = _yts_api("movie_details.json", {"movie_id": movie_id})
        movie = data.get("movie") if data else None
        if isinstance(movie, dict) and movie.get("id"):
            return movie, ""
        return None, reason or N_("YTS returned no details for this title.")
    name = str(result.get("name", ""))
    match = _YTS_NAME_RE.match(name)
    title = (match["title"] if match else re.sub(r"\s*\[[^\]]*\]\s*$", "", name)).strip()
    year = int(match["year"]) if match else 0
    if not title:
        return None, N_("YTS returned no details for this title.")
    data, reason = _yts_api("list_movies.json", {"query_term": title[:60], "limit": 20})
    if data is None:
        return None, reason
    # Row names are YTS's own title_long, so the title matches exactly; the
    # year tells remakes apart ("Dune" 1984 and 2021).
    wanted = " ".join(title.casefold().split())
    for movie in data.get("movies") or []:
        if (isinstance(movie, dict) and " ".join(str(movie.get("title", "")).casefold().split()) == wanted
                and (not year or movie.get("year") == year)):
            return movie, ""
    return None, N_("YTS returned no details for this title.")


def _fetch_yts(result: dict):
    movie, reason = _yts_movie(result)
    if movie is None:
        return None, reason
    mv = movie
    info = TorrentInfo(
        source="YTS",
        title=mv.get("title_long", result.get("name", "")),
        page_url=result.get("page_url", "") or mv.get("url", ""),
        category=", ".join(mv.get("genres", []) or []),
        date=str(mv.get("year", "")),
        info_hash=str(result.get("info_hash", "")),
        description=_clean(mv.get("summary") or mv.get("description_full") or mv.get("description_intro") or ""),
    )
    wanted_hash = str(result.get("info_hash", "")).lower()
    torrent = next((tr for tr in mv.get("torrents") or []
                    if isinstance(tr, dict) and str(tr.get("hash", "")).lower() == wanted_hash), None)
    if torrent:
        info.seeders = str(torrent.get("seeds", ""))
        info.leechers = str(torrent.get("peers", ""))
        info.size = torrent.get("size") or _human_size(torrent.get("size_bytes"))
    rating = mv.get("rating")
    if rating:
        info.description = f"IMDb rating: {rating}/10\n\n" + info.description  # i18n: ignore — stable identity, source/tool data or public English value
    return info, ""


# --------------------------------------------------------------------------- #
# Embedded-subtitle assessment
# --------------------------------------------------------------------------- #
def _human_size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):  # i18n: ignore — stable identity, source/tool data or public English value
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}"
        n /= 1024


def _locate_local_video(name: str):
    """Find an already-downloaded video for this torrent, for ffprobe: every word
    of its name is in the file's or its folders' names. Fewer in common would
    be another release ("1080p BluRay x264") or another episode."""
    def toks(s):
        return set(re.findall(r"[^\W_]+", s.lower()))
    want = toks(name)
    best, fewest = None, 0
    folder = get_download_dir()
    try:
        for root, _dirs, files in os.walk(folder):
            for fn in files:
                if want and fn.lower().endswith(_VIDEO_EXTS):
                    path = os.path.join(root, fn)
                    words = toks(os.path.relpath(path, folder))
                    if want <= words and (best is None or len(words) < fewest):
                        best, fewest = path, len(words)
    except Exception:
        return None
    return best


def _ffprobe_subtitle_tracks(path: str):
    """Return a list of subtitle-track descriptions, or None if ffprobe failed."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", path],
            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        )
        streams = json.loads(out.stdout or "{}").get("streams", [])
    except (FileNotFoundError, json.JSONDecodeError, subprocess.SubprocessError, OSError):
        return None
    tracks = []
    for s in streams:
        if s.get("codec_type") == "subtitle":
            lang = (s.get("tags", {}) or {}).get("language", "und")
            tracks.append(f"{lang}/{s.get('codec_name', '?')}")
    return tracks


def assess_embedded_subs(result: dict, files: list) -> str:
    """Human-readable verdict on whether subtitles ship with the video.

    ``files`` is a list of (name, size) tuples (from the origin or DHT).
    """
    names = [f[0] for f in files] if files else [result.get("name", "")]
    has_separate = any(n.lower().endswith(_SUB_EXTS) for n in names)
    has_mkv = any(n.lower().endswith(".mkv") for n in names) or result.get("name", "").lower().endswith(".mkv")

    # Definitive check first: ffprobe a downloaded copy if ffmpeg is around.
    local = _locate_local_video(result.get("name", ""))
    if local:
        tracks = _ffprobe_subtitle_tracks(local)
        if tracks is not None:
            if tracks:
                return f"yes — {len(tracks)} embedded track(s): {', '.join(tracks[:6])} (ffprobe)"  # i18n: ignore — stable identity, source/tool data or public English value
            elif has_separate:
                return N_("no embedded tracks, but separate subtitle file(s) present (ffprobe)")
            else:
                return N_("no — no embedded tracks and no separate subs (ffprobe)")

    # Heuristic fallback.
    if has_separate:
        return N_("separate subtitle file(s) present in the torrent")
    tags = result.get("name", "").lower()
    cat = (result.get("category", "") or "").lower()
    sub_signal = any(t in tags for t in (
        "subbed", "softsub", "eng sub", "engsub", "multi-sub", "multisub",  # i18n: ignore — stable identity, source/tool data or public English value
        "dual audio", "dual-audio", "english", "vostfr", "10bit",  # i18n: ignore — stable identity, source/tool data or public English value
    )) or "english-translated" in cat
    if has_mkv and sub_signal:
        return N_("likely embedded — MKV with subtitle/translation tags (heuristic)")
    if has_mkv:
        return N_("uncertain — MKV without separate subs; may be soft-subbed or raw (heuristic)")
    return N_("no subtitle indications found (heuristic)")


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
def fetch_torrent_info(result: dict):
    """Fetch origin details for a result. Returns ``(TorrentInfo | None, reason)``."""
    source = result.get("source", "")
    if source == "Nyaa":
        info, err = _fetch_nyaa(result)
    elif source == "Apibay":
        info, err = _fetch_apibay(result)
    elif source == "YTS":
        info, err = _fetch_yts(result)
    else:
        return None, f"Origin info isn't available for {source or 'this source'}."  # i18n: ignore — stable identity, source/tool data or public English value
    if info is not None:
        info.embedded_subs = assess_embedded_subs(result, info.files)
    return info, err


def info_label(message: str) -> str:
    """Display an origin error or embedded-subtitle verdict; core values stay English."""
    match = re.fullmatch(r"Couldn't reach (Nyaa|PirateBay API|YTS) \((.*)\)\.", message, re.S)  # i18n: ignore — public error
    if match:
        templates = {
            "Nyaa": N_("Couldn't reach Nyaa ({error})."),
            "PirateBay API": N_("Couldn't reach PirateBay API ({error})."),
            "YTS": N_("Couldn't reach YTS ({error})."),
        }
        return t(templates[match[1]], error=match[2])
    match = re.fullmatch(r"Origin info isn't available for (.*)\.", message, re.S)  # i18n: ignore — public error
    if match:
        source = t("this source") if match[1] == "this source" else match[1]  # i18n: ignore — fallback identity
        return t("Origin info isn't available for {source}.", source=source)
    match = re.fullmatch(r"yes — (\d+) embedded track\(s\): (.*) \(ffprobe\)", message, re.S)  # i18n: ignore — verdict identity
    if match:
        return tn("yes — {n} embedded track(s): {tracks} (ffprobe)",
                  "yes — {n} embedded track(s): {tracks} (ffprobe)", int(match[1]), tracks=match[2])
    for template in _TEMPLATES:
        pattern = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.*?)", re.escape(template))
        match = re.fullmatch(pattern, message, re.S)
        if match:
            return t(template, **match.groupdict())
    return t(message)


def description_label(description: str) -> str:
    """Translate the generated rating prefix, preserving the origin's description."""
    match = re.match(r"IMDb rating: (.*?)\/10\n\n", description)  # i18n: ignore — generated prefix
    if match:
        return t("IMDb rating: {rating}/10\n\n", rating=match[1]) + description[match.end():]
    return description
