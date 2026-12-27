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

from torrent_finder.direct_download import Cancelled, NotTheFile, Resuming, name_limit, safe_filename, save_response
from torrent_finder.i18n import t
from torrent_finder.open_books import ARCHIVE, _ARCHIVE_SEARCH, _UA, _first
from torrent_finder.result_view import media_title, movie_title_score, split_release_tags, split_year, words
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
# A name that says it is a part: "Bluray Part 1", "Film_cd2", "S01E03", "prt.1", "1 of 2", "Film_1935_A".
_PART_WORD = r"(?<![^\W\d_])(?:parte?|prt|pt|cd|dvd|dis[ck]|vol(?:ume)?|episode|ep)[ ._-]*"  # i18n: ignore — file-name match data
_PART = re.compile(_PART_WORD + r"\d|(?<![^\W\d_])(?:s\d{1,2}[ ._-]?)?e\d"
                   r"|\d ?(?:of|de) ?\d|[ _-][a-d]$")
# Which part, in digits or not: "Part II", "S01E1000".
_WHICH = re.compile(_PART_WORD + r"([^\W_]+)|(?<![^\W\d_])s\d{1,2}[ ._-]?e(\d+)")
# What tells the parts of one film apart; not a year, "720p" or "x264".
_NUMBER = re.compile(r"(?<![\dxh])\d{1,3}(?![\dp])|(?<=[ _-])[a-d]$")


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
    """The words to ask for, Latin letters without accents. Other marks are part
    of the letter, and the Archive knows no "コシラ" for "ゴジラ" ("8½" stays too)."""
    plain = {c: unicodedata.normalize("NFD", c)[0] for c in unicodedata.normalize("NFC", title)}
    folded = "".join(plain[c] if plain[c].isascii() else c for c in unicodedata.normalize("NFC", title))
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", folded.replace("’", "'").casefold())


def _without_article(title: str) -> str:
    return re.sub(r"^(?:the|an?)\s+(?=\S)", "", title.strip(), flags=re.I)


def search(query: str) -> "list[SearchResult]":
    """The Archive's films called *query*, best titles first, then most
    downloaded. A year typed after the title must be the film's, give or take one. A failed request
    raises (a retryable failure)."""
    title, year = split_year(split_release_tags(query)[0].strip())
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
    rows = []  # (title score, row)
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier, listed = _first(item.get("identifier")), _first(item.get("title"))
        if not identifier or not listed:
            continue
        # Most titles give the film's year, sometimes with a restoration's; the field may hold the upload's.
        titled = [found for found in _YEAR.findall(listed) if found not in wanted]
        made = _first(item.get("year"))[:4]
        years = [int(found) for found in titled or [made] if found.isdigit()]
        if year and years and all(abs(found - year) > 1 for found in years):
            continue
        collections = item.get("collection") or []
        curated = set(collections if isinstance(collections, list) else [collections]) & set(_FILM_COLLECTIONS)
        score = movie_title_score(_without_article(listed), _without_article(title))
        if score < (1 if year or curated else 2):
            continue
        name = listed if titled or not made else f"{listed} ({made})"
        size = item.get("item_size")  # the film with its smaller copies: tells equal names apart
        rows.append((score, SearchResult(name=name, info_hash=f"archive:{identifier}",  # placeholder; the file is fetched directly
                                 size=size if isinstance(size, int) else 0, source=ARCHIVE,
                                 page_url=f"https://archive.org/details/{quote(identifier)}",
                                 handle={"ia_item": identifier},
                                 extra={"film_file": re.sub(r"[/\\]", "-", name)})))
    rows.sort(key=lambda scored: -scored[0])
    return [row for _score, row in rows[:_MAX_FILMS]]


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
    holds several films or episodes, where one would not be what was picked."""
    try:
        response = requests.get(f"https://archive.org/metadata/{quote(identifier)}/files", headers=_UA, timeout=20)
        response.raise_for_status()
        listed = response.json().get("result")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    videos: dict = {}  # each video once, by its name without the extension: the largest of its formats
    closed = set()  # those the Archive doesn't give out
    for file in listed if isinstance(listed, list) else ():
        if not isinstance(file, dict):
            continue
        name, size = str(file.get("name") or ""), str(file.get("size") or "")
        if _VIDEO.search(name) and size.isdigit() and int(size):
            made_from = file.get("original") if file.get("source") == "derivative" else ""
            stem = os.path.splitext(str(made_from or name))[0].casefold()
            if str(file.get("private")).lower() == "true":
                closed.add(stem)
                continue
            found = (int(size), _seconds(file.get("length")), name)
            videos[stem] = max(videos.get(stem, found), found)
    if not videos:
        return None

    def numbers(stem):
        return [int(number) if number.isdigit() else ord(number) for number in _NUMBER.findall(stem)]

    def chosen(stem):
        size, _length, name = videos[stem]
        return FilmFile(name, f"https://archive.org/download/{quote(identifier)}/{quote(name)}", size)

    timed = all(length for _size, length, _name in videos.values())
    weight = {stem: length if timed else size for stem, (size, length, _name) in videos.items()}
    film = max(videos, key=lambda stem: videos[stem][0])

    def shape(stem):
        return re.sub(r"[ ._-]+", "", _NUMBER.sub("#", stem))

    def title(stem):  # past the year too: "Che (2008) Part One"
        return words(media_title(re.sub(r"(?<=\S)[ ._([-]+(?:18|19|20)\d\d\b", " ", stem.replace("_", " "))))

    def differ(found, stem):  # what both names have, unalike
        return bool(found(stem) and found(film) and found(stem) != found(film))

    def copy_of_film(stem):
        # Another copy runs as long, within 2%, under the same title, or to the second when it is the only
        # other video. Films, volumes and episodes can run as long too, under other titles or numbers.
        apart = abs(weight[stem] - weight[film])
        return (timed and (title(stem) == title(film) and apart <= weight[film] * 0.02 or len(others) == 1 and apart <= 1)
                and not differ(numbers, stem) and not differ(_WHICH.findall, stem))

    parts = [stem for stem in videos if _PART.search(stem) and shape(stem) == shape(film)]
    if parts and any(_PART.search(stem) and shape(stem) == shape(film) for stem in closed - videos.keys()):
        return None  # a part is missing
    # Trailers and extras are much shorter than any part; anything else beside them is a part or film too.
    if len(parts) > 1:
        extras = all(weight[stem] <= min(weight[part] for part in parts) / 2 for stem in videos if stem not in parts)
        return [chosen(stem) for stem in sorted(parts, key=numbers)] if extras else None
    others = [stem for stem in videos if stem != film and weight[stem] > weight[film] * 0.3]
    if not all(map(copy_of_film, others)):
        return None
    return [chosen(film)]


def _part_names(files: "list[FilmFile]", folder: str) -> "list[str]":
    """A name of its own for each part: the Archive's, with its folders when only
    they differ ("Disc 1/VIDEO.mkv"), or numbered when too long to stay apart."""
    limit = name_limit(folder)
    for named in (lambda number, name: name, lambda number, name: name.replace("/", " - "),
                  lambda number, name: f"{number}. {name.rsplit('/', 1)[-1]}"):
        names = [safe_filename(named(number, file.name), limit=limit) for number, file in enumerate(files, 1)]
        if len({name.casefold() for name in names}) == len(names):
            break
    return names


def download(files: "list[FilmFile]", folder: str, name: str, cancel_event=None, progress_cb=None) -> "list[str]":
    """Save *files* and return their paths: one film as *name* with the file's
    extension, parts under their own names in a folder called *name*, where a
    part already there is kept. [] when cancelled or refused, with no unfinished
    file left. Raises DirectDownloadError when the disk can't hold or save them."""
    from torrent_finder.downloads import DirectDownloadError
    from torrent_finder.utils import format_size
    whole = sum(file.size for file in files)
    if len(files) > 1:
        folder = os.path.join(folder, safe_filename(name, limit=100))  # Windows paths end at 260
    saved: "list[str]" = []
    done = 0
    try:
        os.makedirs(folder, exist_ok=True)
        wanted = [(file, os.path.join(folder, own)) for file, own in zip(files, _part_names(files, folder))]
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
                filename = os.path.basename(path) if len(files) > 1 else f"{name}.{file.name.rsplit('.', 1)[-1].lower()}"
                with Resuming(file.url, _UA, cancel_event, size=file.size) as response:
                    saved.append(save_response(
                        response, folder, filename, cancel_event,
                        (lambda now, _total, before=done: progress_cb(before + now, whole)) if progress_cb else None))
            done += file.size
    except (Cancelled, requests.RequestException, NotTheFile):
        return []
    except OSError as error:  # a disk that filled up meanwhile, a folder it may not write to
        raise DirectDownloadError(error.strerror or str(error)) from error
    return saved
