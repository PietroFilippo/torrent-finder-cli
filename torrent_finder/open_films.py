"""Films on the Internet Archive, downloaded directly.

Many older and less known films are on no torrent site while the Archive has
them, with an interface meant for programs (ADR-0037). The search covers its film
collections and its community uploads, where most of the rare ones are. Users
upload those, and the Archive removes what it is asked to, so a film can go.

Community uploads are also where home videos, trailers and clips land. Without a
year typed they count only when their title starts with the searched one and
they are at least 300 MB; a typed year is filter enough.

A pick saves the item's full-quality video, or every part of a film stored in
parts (``acquisition.ArchiveAcquisition``). These files run to tens of gigabytes,
so a dropped connection is resumed.
"""

# i18n: converted
import os
import re
import shutil
import unicodedata
from typing import NamedTuple
from urllib.parse import quote, urlencode

import requests

from torrent_finder.direct_download import Cancelled, Resuming, safe_filename, save_response
from torrent_finder.i18n import t
from torrent_finder.open_books import ARCHIVE, _ARCHIVE_SEARCH, _UA, _first
from torrent_finder.result_view import movie_title_score, split_release_tags
from torrent_finder.search_control import search_request
from torrent_finder.search_result import SearchResult

_ASKED = 100  # most downloaded first; what doesn't fit the title is dropped here
_MAX_FILMS = 25
_FILM_COLLECTIONS = ("feature_films", "silent_films", "short_films")
_CURATED = f"collection:({' OR '.join(_FILM_COLLECTIONS)})"  # i18n: ignore — query syntax
_COMMUNITY = "collection:(opensource_movies OR opensource)"  # i18n: ignore — query syntax
_VIDEOS = "mediatype:movies AND NOT access-restricted-item:true"  # i18n: ignore — query syntax
_YEAR = re.compile(r"\b(?:18|19|20)\d{2}\b")
_VIDEO = re.compile(r"\.(mkv|mp4|m4v|avi|mpe?g|mov|webm|ogv|ts|m2ts)$", re.I)
# The number of a part: "Bluray Part 1.mkv", "CD2", "S01E03", "Episode 4".
_PART = re.compile(r"\b(part|pt|cd|dis[ck]|vol(?:ume)?|episode|ep|s\d+[ ._-]?e|e)[ ._-]*(\d+)", re.I)


class FilmFile(NamedTuple):
    """One video of an item: its own name, address and size in bytes."""
    name: str
    url: str
    size: int


# ── Searching ────────────────────────────────────────────────────────────


def browser_search_url(query: str) -> str:
    """The same search among all of archive.org's videos, for a browser."""
    title = split_release_tags(query)[0]
    return "https://archive.org/search?" + urlencode({"query": f"{title} AND mediatype:movies"})  # i18n: ignore — query syntax


def _term(word: str) -> str:
    """One title word as query syntax. The Archive keeps apostrophes inside
    words, straight or curly, and titles use either or none."""
    if "'" not in word:
        return f'title:"{word}"'
    forms = dict.fromkeys((word, word.replace("'", "’"), word.replace("'", ""), max(word.split("'"), key=len)))
    return "(" + " OR ".join(f'title:"{form}"' for form in forms) + ")"


def _title_words(title: str) -> list:
    """The words to ask for, without accents ("8½" stays: it is indexed so)."""
    folded = "".join(c for c in unicodedata.normalize("NFD", title) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", folded.replace("’", "'").casefold())


def _without_article(title: str) -> str:
    return re.sub(r"^(?:the|an?)\s+(?=\S)", "", title.strip(), flags=re.I)


def search(query: str) -> "list[SearchResult]":
    """The Archive's films called *query*, most downloaded first. A year typed
    after the title must be the film's, give or take one. A failed request
    raises (a retryable failure)."""
    title = split_release_tags(query)[0].strip()
    match = re.search(r"\s\(?((?:18|19|20)\d{2})\)?$", title)
    year = int(match.group(1)) if match else None
    if match:
        title = title[:match.start()].strip()
    wanted = _title_words(title)
    if not wanted:
        return []
    # _title_words() leaves only letters, digits and apostrophes, so nothing here
    # needs escaping; quotes keep AND, OR and NOT ordinary words.
    terms = " AND ".join(map(_term, wanted))
    if year:
        limits = f'({_CURATED} OR {_COMMUNITY}) AND (year:[{year - 1} TO {year + 1}] OR title:"{year}")'  # i18n: ignore — query syntax
    else:
        limits = f"({_CURATED} OR ({_COMMUNITY} AND year:* AND item_size:[300000000 TO 9999999999999]))"  # i18n: ignore — query syntax
    response = search_request(requests.get, _ARCHIVE_SEARCH, headers=_UA, timeout=15, params=[
        ("q", f"{terms} AND {_VIDEOS} AND {limits}"),  # i18n: ignore — query syntax
        ("rows", _ASKED), ("output", "json"),
        ("sort[]", "downloads desc"),  # i18n: ignore — query syntax
        *(("fl[]", name) for name in ("identifier", "title", "year", "item_size", "collection"))])
    response.raise_for_status()
    data = response.json()
    items = (data.get("response") or {}).get("docs") if isinstance(data, dict) else None
    if not isinstance(items, list):  # it reports its own trouble with HTTP 200 too
        from torrent_finder.search_diagnostics import record_failure
        record_failure(message=t("The Internet Archive's response did not contain a film list."))
        return []
    rows = []
    for item in items:
        identifier, listed = _first(item.get("identifier")), _first(item.get("title"))
        if not identifier or not listed:
            continue
        # Most titles end in the film's year; the field may hold the upload's.
        made = next(iter(_YEAR.findall(listed)[-1:]), "") or _first(item.get("year"))[:4]
        if year and made.isdigit() and abs(int(made) - year) > 1:
            continue
        collections = item.get("collection") or []
        curated = set(collections if isinstance(collections, list) else [collections]) & set(_FILM_COLLECTIONS)
        score = movie_title_score(_without_article(listed), _without_article(title))
        if score < (1 if year or curated else 2):
            continue
        name = listed if not made or made in listed else f"{listed} ({made})"
        size = item.get("item_size")  # the film with its smaller copies: tells equal names apart
        rows.append(SearchResult(name=name, info_hash=f"archive:{identifier}",  # placeholder; the file is fetched directly
                                 size=size if isinstance(size, int) else 0, source=ARCHIVE,
                                 page_url=f"https://archive.org/details/{quote(identifier)}",
                                 handle={"ia_item": identifier},
                                 extra={"film_file": re.sub(r"[/\\]", "-", name)}))
    return rows[:_MAX_FILMS]


# ── Downloading ──────────────────────────────────────────────────────────


def _seconds(value) -> float:
    """A file's length: "5059.65" or "1:24:19"; 0 when it isn't given."""
    total = 0.0
    try:
        for part in str(value or "0").split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return 0.0
    return total


def film_files(identifier: str) -> "list[FilmFile] | None":
    """What to download for an item: its largest video, or all the parts of a
    film stored in parts. None when the site doesn't answer, or when the item
    holds several different films, where one would not be what was picked."""
    try:
        response = requests.get(f"https://archive.org/metadata/{quote(identifier)}/files", headers=_UA, timeout=20)
        response.raise_for_status()
        listed = response.json().get("result")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    videos = []
    for file in listed if isinstance(listed, list) else ():
        name, size = str(file.get("name") or ""), str(file.get("size") or "")
        if _VIDEO.search(name) and size.isdigit() and int(size) and str(file.get("private")).lower() != "true":
            videos.append((int(size), file.get("source") == "original", _seconds(file.get("length")), name))
    if not videos:
        return None

    def chosen(size, name):
        return FilmFile(name, f"https://archive.org/download/{quote(identifier)}/{quote(name)}", size)

    size, original, length, name = max(videos)
    skeleton = _PART.sub(r"\1#", name)
    parts = {} if skeleton == name else {
        tuple(int(number) for _word, number in _PART.findall(other)): (other_size, other)
        for other_size, _original, _length, other in sorted(videos) if _PART.sub(r"\1#", other) == skeleton}
    if len(parts) > 1:
        return [chosen(*parts[number]) for number in sorted(parts)]
    for _size, original, other_length, _name in videos:
        # The same film in another format runs as long, within 2% (two films of one item differed
        # by 4%); a trailer is much shorter.
        if original and other_length and length and other_length > length * 0.3 and abs(other_length - length) > length * 0.02:
            return None
    return [chosen(size, name)]


def download(files: "list[FilmFile]", folder: str, name: str, cancel_event=None, progress_cb=None) -> "list[str]":
    """Save *files* and return their paths: one film as *name* with the file's
    extension, parts under their own names in a folder called *name*, where a
    part already there is kept. [] when cancelled or refused, with no unfinished
    file left. Raises DirectDownloadError when the disk can't hold them."""
    from torrent_finder.downloads import DirectDownloadError
    from torrent_finder.utils import format_size
    whole = sum(file.size for file in files)
    if len(files) > 1:
        folder = os.path.join(folder, safe_filename(name))
    saved: "list[str]" = []
    done = 0
    try:
        os.makedirs(folder, exist_ok=True)
        wanted = [(file, os.path.join(folder, safe_filename(file.name))) for file in files]
        have = {path for file, path in wanted
                if len(files) > 1 and os.path.isfile(path) and os.path.getsize(path) == file.size}
        needed, free = sum(file.size for file, path in wanted if path not in have), shutil.disk_usage(folder).free
        if needed > free:
            raise DirectDownloadError(t("Not enough space: this needs {size}, and the download folder has {free} free.",
                                        size=format_size(needed), free=format_size(free)))
        for file, path in wanted:
            if path in have:
                saved.append(path)
            else:
                filename = file.name if len(files) > 1 else f"{name}.{file.name.rsplit('.', 1)[-1].lower()}"
                with Resuming(file.url, _UA, cancel_event) as response:
                    saved.append(save_response(
                        response, folder, filename, cancel_event,
                        (lambda now, _total, before=done: progress_cb(before + now, whole)) if progress_cb else None))
            done += file.size
    except (Cancelled, requests.RequestException, OSError):
        return []
    return saved
