"""Free films: the Internet Archive's public-domain and openly licensed ones.

Older films are often on no torrent site at all, while the Archive keeps them
for anyone to download, with an interface meant for programs (ADR-0037). The
search covers its film collections, limited to what is marked free to share:

- public domain, unless the film is dated after 1977. The mark is the
  uploader's word, and on newer films it is usually wrong;
- a Creative Commons licence.

The Archive also holds uploads without such a mark, many of them copies nobody
cleared. They are left out here, as in Books; when a search finds nothing, **o**
opens the same search on archive.org.

A pick downloads one video file directly (``acquisition.ArchiveAcquisition``).
"""

# i18n: converted
import re
from urllib.parse import quote, urlencode

import requests

from torrent_finder.i18n import t
from torrent_finder.open_books import ARCHIVE, _ARCHIVE_SEARCH, _UA, _first
from torrent_finder.result_view import split_release_tags, words
from torrent_finder.search_control import search_request
from torrent_finder.search_result import SearchResult

_MAX_FILMS = 25
_FREE_FILMS = ("mediatype:movies AND collection:(feature_films OR silent_films) AND "  # i18n: ignore — query syntax
               "((licenseurl:*publicdomain* AND NOT year:[1978 TO 2100]) OR licenseurl:*licenses*by*)")
_YEAR = re.compile(r"\b(?:18|19|20)\d{2}\b")
_VIDEO = re.compile(r"\.(mkv|mp4|m4v|avi|mpe?g|mov|webm|ogv)$", re.I)


def browser_search_url(query: str) -> str:
    """The same search among all of archive.org's videos, for a browser."""
    title = split_release_tags(query)[0]
    return "https://archive.org/search?" + urlencode({"query": f"{title} AND mediatype:movies"})  # i18n: ignore — query syntax


def search(query: str) -> "list[SearchResult]":
    """Free films whose title holds every word of *query*, most downloaded
    first; a year typed after the title must be the film's, give or take one.
    A failed request raises (a retryable failure)."""
    wanted = words(split_release_tags(query)[0])
    year = int(wanted[-1]) if len(wanted) > 1 and _YEAR.fullmatch(wanted[-1]) else None
    if year:
        wanted = wanted[:-1]
    if not wanted:
        return []
    # words() leaves only letters and digits, so nothing here needs escaping;
    # quotes keep AND, OR and NOT ordinary words.
    terms = " AND ".join(f'title:"{word}"' for word in wanted)
    response = search_request(requests.get, _ARCHIVE_SEARCH, headers=_UA, timeout=15, params=[
        ("q", f"{terms} AND {_FREE_FILMS}"),  # i18n: ignore — query syntax
        ("rows", _MAX_FILMS), ("output", "json"),
        ("sort[]", "downloads desc"),  # i18n: ignore — query syntax
        *(("fl[]", name) for name in ("identifier", "title", "year", "item_size"))])
    response.raise_for_status()
    data = response.json()
    items = (data.get("response") or {}).get("docs") if isinstance(data, dict) else None
    if not isinstance(items, list):  # it reports its own trouble with HTTP 200 too
        from torrent_finder.search_diagnostics import record_failure
        record_failure(message=t("The Internet Archive's response did not contain a film list."))
        return []
    rows = []
    for item in items:
        identifier, title = _first(item.get("identifier")), _first(item.get("title"))
        if not identifier or not title:
            continue
        # Most titles end in the film's year; the field may hold the upload's.
        made = next(iter(_YEAR.findall(title)[-1:]), "") or _first(item.get("year"))[:4]
        if year and made.isdigit() and abs(int(made) - year) > 1:
            continue
        name = title if not made or made in title else f"{title} ({made})"
        size = item.get("item_size")  # the film with its smaller copies: tells equal names apart
        rows.append(SearchResult(name=name, info_hash=f"archive:{identifier}",  # placeholder; the file is fetched directly
                                 size=size if isinstance(size, int) else 0, source=ARCHIVE, page_url=f"https://archive.org/details/{quote(identifier)}",
                                 handle={"ia_item": identifier},
                                 extra={"film_file": re.sub(r"[/\\]", "-", name)}))
    return rows


def _seconds(value) -> float:
    """A file's length: "5059.65" or "1:24:19"; 0 when it isn't given."""
    total = 0.0
    try:
        for part in str(value or "0").split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return 0.0
    return total


def film_url(identifier: str) -> "str | None":
    """The download address of an item's film: its largest video. None when the
    site doesn't answer, or when the item holds several different films or parts,
    where one file would not be what was picked."""
    try:
        response = requests.get(f"https://archive.org/metadata/{quote(identifier)}/files", headers=_UA, timeout=20)
        response.raise_for_status()
        files = response.json().get("result")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    videos = []
    for file in files if isinstance(files, list) else ():
        size = str(file.get("size") or "")
        if _VIDEO.search(str(file.get("name") or "")) and size.isdigit() and str(file.get("private")).lower() != "true":
            videos.append((int(size), file.get("source") == "original", _seconds(file.get("length")), file["name"]))
    if not videos:
        return None
    _size, _original, length, name = max(videos)
    for other_size, original, other_length, _name in videos:
        # The same film in another format runs as long; a trailer is much shorter.
        if original and other_length and length and other_length > length * 0.3 and abs(other_length - length) > length * 0.05:
            return None
    return f"https://archive.org/download/{quote(identifier)}/{quote(name)}"


def file_name(result, url: str) -> str:
    """The name a film is saved under: the listing's, with the file's extension."""
    return f"{result.get('film_file') or 'film'}.{url.rsplit('.', 1)[-1].lower()}"
