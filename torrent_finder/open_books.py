"""Free books: Project Gutenberg, and the Internet Archive's library scans.

Both are open libraries with interfaces meant for programs, no login and no
browser check, so they keep working where shadow libraries come and go
(ADR-0036). Neither has current commercial books.

**Project Gutenberg** (about 78,000 proofread public-domain texts) asks
programs not to crawl its site and publishes its whole catalog as one file a
week instead. The app keeps that file (6 MB) and searches it on this machine;
only a picked book's EPUB is requested.

**Internet Archive**: its search API, limited to books scanned from partner
libraries that anyone may download. Lending copies are left out, and so are
the community uploads, which hold copies nobody checked the rights of. Each
scan gives one row per format: the PDF shows the pages, the EPUB is
machine-read text.

A pick downloads the file directly (``acquisition.OpenBookAcquisition``).
"""

# i18n: converted
import csv
import gzip
import io
import os
import re
import threading
import time
import zlib
from typing import NamedTuple
from urllib.parse import quote

import requests

from torrent_finder.constants import machine_state_path
from torrent_finder.direct_download import Cancelled, save_response
from torrent_finder.i18n import t
from torrent_finder.result_view import _BOOK_FORMATS, words
from torrent_finder.search_control import search_request, search_stopped
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult

GUTENBERG = "Project Gutenberg"  # i18n: ignore — source identity
ARCHIVE = "Internet Archive"  # i18n: ignore — source identity

_UA = {"User-Agent": "torrent-finder-cli"}  # the Archive asks programs to name themselves
_MAX_BOOKS = 30
_MAX_SCANS = 15  # two rows each, PDF and EPUB

CATALOG_PATH = machine_state_path("gutenberg_catalog.csv.gz")
_CATALOG_URL = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
_CATALOG_DAYS = 7  # Gutenberg rebuilds it weekly

_ARCHIVE_SEARCH = "https://archive.org/advancedsearch.php"
_LIBRARY_SCANS = ("mediatype:texts AND NOT access-restricted-item:true AND "  # i18n: ignore — query syntax
                  "collection:(americana OR toronto OR europeanlibraries OR internetarchivebooks)")
_PDF_FORMATS = ("Text PDF", "Image Container PDF", "Additional Text PDF")  # i18n: ignore — the Archive's names

# How each format starts: anything else is an error page, not the book.
_MAGIC = {"epub": b"PK", "pdf": b"%PDF"}

# Language names as the other book rows write them, so the English preset works.
_LANGUAGES = {code: name for codes, name in (
    ("en eng", "English"), ("fr fre fra", "French"), ("de ger deu", "German"), ("es spa", "Spanish"),  # i18n: ignore — listing data
    ("pt por", "Portuguese"), ("it ita", "Italian"), ("nl dut nld", "Dutch"), ("fi fin", "Finnish"),  # i18n: ignore — listing data
    ("sv swe", "Swedish"), ("da dan", "Danish"), ("no nor", "Norwegian"), ("hu hun", "Hungarian"),  # i18n: ignore — listing data
    ("pl pol", "Polish"), ("cs cze ces", "Czech"), ("ru rus", "Russian"), ("el gre ell", "Greek"),  # i18n: ignore — listing data
    ("la lat", "Latin"), ("grc", "Ancient Greek"), ("zh chi zho", "Chinese"), ("ja jpn", "Japanese"),  # i18n: ignore — listing data
    ("eo epo", "Esperanto"), ("ca cat", "Catalan"), ("tl tgl", "Tagalog"), ("he heb", "Hebrew"),  # i18n: ignore — listing data
    ("ar ara", "Arabic"), ("tr tur", "Turkish"),  # i18n: ignore — listing data
) for code in codes.split()}


# What a damaged catalog, or a page served in its place, raises.
_UNREADABLE = (OSError, EOFError, ValueError, csv.Error, zlib.error)


class _Book(NamedTuple):
    number: int
    title: str
    author: str
    language: str
    words: str  # title and author, folded: " pride and prejudice austen jane "


_lock = threading.Lock()
_books: "list[_Book] | None" = None
_loaded_at = 0.0  # when the catalog in memory was fetched
_refresh: "threading.Thread | None" = None


def _first(value) -> str:
    """One text from an Archive field, which may be missing, a value or a list."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return " ".join(str(value or "").split())


def _author(name: str) -> str:
    """"Austen, Jane" from a library heading, "Austen, Jane, 1775-1817"."""
    parts = [part.strip() for part in re.sub(r"\s*[\[(].*", "", name).split(",")]
    return ", ".join([parts[0], *(part for part in parts[1:2] if part and not re.search(r"\d", part))])


def _language(code: str) -> str:
    return _LANGUAGES.get(code.casefold(), code)


_POSSESSIVE = re.compile(r"(\w+)['’]s\b", re.I)


def _haystack(text: str) -> str:
    """The words of *text*, one space around each, for the catalog search. "Alice's"
    is findable as "alice" and as "alices"; French "d'une" is not "dune"."""
    if "'" in text or "’" in text:
        text += "".join(f" {owner}s" for owner in _POSSESSIVE.findall(text))
    # Most titles are plain ASCII, where the quick way finds the same words.
    found = re.findall(r"[^\W_]+", text.casefold()) if text.isascii() else words(text)
    return f" {' '.join(found)} "


def _query_words(query: str) -> tuple:
    """The title and author words of *query*: "Dune epub" asks for "Dune"."""
    found = words(query)
    return tuple(word for word in found if word not in _BOOK_FORMATS) or found


def _row(source, key, title, author, language, extension, page_url, handle) -> SearchResult:
    name = f"{title} — {author}" if author else title
    details = ", ".join(filter(None, (extension, language)))
    return SearchResult(name=f"{name} [{details}]", info_hash=key,  # placeholder; no torrent exists
                        source=source, page_url=page_url, handle=handle,
                        extra={"book_ext": extension, "book_author": author,
                               # A slash would cut the name: "v. 3/5: Marius" was saved as "5_ Marius".
                               "book_file": re.sub(r"[/\\]", "-", name) + f".{extension}"})


# ── Project Gutenberg ────────────────────────────────────────────────────


def _parse_catalog(data: bytes) -> "list[_Book]":
    """The catalog's texts; raises one of ``_UNREADABLE`` when *data* isn't the catalog."""
    books = []
    with gzip.open(io.BytesIO(data), "rt", encoding="utf-8", newline="") as file:
        rows = csv.reader(file)
        header = next(rows, [])
        columns = [header.index(name) for name in ("Text#", "Type", "Title", "Language", "Authors")]  # i18n: ignore — CSV columns
        for row in rows:
            if len(row) < len(header):
                continue
            number, kind, title, language, authors = (row[column] for column in columns)
            title = ": ".join(" ".join(line.split()) for line in title.splitlines() if line.strip())
            if kind != "Text" or not number.isdigit() or not title:
                continue
            author = _author(authors.split(";")[0])
            books.append(_Book(int(number), title, author, _language(language.split(";")[0].strip()),
                               _haystack(f"{title} {author}")))
    if not books:
        raise ValueError("no books in the catalog")  # i18n: ignore — caught by the callers
    return books


def _load_saved() -> None:
    """Read the saved catalog into memory; a missing or damaged one is just not loaded."""
    global _books, _loaded_at
    try:
        saved_at = os.path.getmtime(CATALOG_PATH)
        with open(CATALOG_PATH, "rb") as file:
            books = _parse_catalog(file.read())
    except _UNREADABLE:
        return
    _books, _loaded_at = books, saved_at


def _fetch_catalog() -> None:
    """Download the catalog, use it and save it. On failure an older one stays in use."""
    global _books, _loaded_at
    try:
        response = requests.get(_CATALOG_URL, headers=_UA, timeout=(10, 30))
        response.raise_for_status()
        books = _parse_catalog(response.content)
    except (requests.RequestException, *_UNREADABLE):
        return
    with _lock:
        _books, _loaded_at = books, time.time()
    temporary = f"{CATALOG_PATH}.{os.getpid()}.tmp"
    try:
        os.makedirs(os.path.dirname(CATALOG_PATH), exist_ok=True)
        with open(temporary, "wb") as file:
            file.write(response.content)
        os.replace(temporary, CATALOG_PATH)
    except OSError:  # it still serves this session from memory
        try:
            os.remove(temporary)
        except OSError:
            pass


def _catalog() -> "list[_Book]":
    """The catalog, downloaded first when there is none. An old one is used at
    once and renewed in the background for the next search."""
    global _refresh
    with _lock:
        if _books is None:
            _load_saved()
        if time.time() - _loaded_at > _CATALOG_DAYS * 86400 and not (_refresh and _refresh.is_alive()):
            _refresh = threading.Thread(target=_fetch_catalog, name="gutenberg-catalog", daemon=True)
            _refresh.start()
        books, refresh = _books, _refresh
    if books is not None:
        return books
    while refresh.is_alive():
        if search_stopped():  # the download goes on, so the next search has it
            raise SearchError(t("Still getting Project Gutenberg's catalog (6 MB, once a week). "
                                "Press r in a moment to search it."), status="timeout")
        refresh.join(0.1)
    if _books is None:
        raise SearchError(t("Couldn't download Project Gutenberg's catalog. Press r to try again."), status="error")
    return _books


def search_gutenberg(query: str) -> "list[SearchResult]":
    """Gutenberg texts whose title and author hold every word of *query*, closest titles first."""
    wanted = _query_words(query)
    if not wanted:
        return []
    found = [book for book in _catalog() if all(f" {word} " in book.words for word in wanted)]
    # Titles that begin with the query, the shortest first; of equal ones the
    # lower number is usually the well-known edition.
    start = f" {' '.join(wanted)} "
    found.sort(key=lambda book: (not book.words.startswith(start), len(book.words), book.number))
    return [_row(GUTENBERG, f"gutenberg:{book.number}", book.title, book.author, book.language, "epub",
                 f"https://www.gutenberg.org/ebooks/{book.number}", {"pg_book": book.number})
            for book in found[:_MAX_BOOKS]]


# ── Internet Archive ─────────────────────────────────────────────────────


def search_archive(query: str) -> "list[SearchResult]":
    """Downloadable library scans matching *query*, most downloaded first. A
    failed request raises (a retryable failure)."""
    wanted = _query_words(query)
    if not wanted:
        return []
    # words() leaves only letters and digits, so nothing here needs escaping;
    # quotes keep AND, OR and NOT ordinary words.
    terms = " AND ".join(f'(title:"{word}" OR creator:"{word}")' for word in wanted)
    response = search_request(requests.get, _ARCHIVE_SEARCH, headers=_UA, timeout=15, params=[
        ("q", f"{terms} AND {_LIBRARY_SCANS}"),  # i18n: ignore — query syntax
        ("rows", _MAX_SCANS), ("output", "json"),
        ("sort[]", "downloads desc"),  # i18n: ignore — query syntax
        *(("fl[]", name) for name in ("identifier", "title", "creator", "language", "format", "year", "volume"))])
    response.raise_for_status()
    data = response.json()
    items = (data.get("response") or {}).get("docs") if isinstance(data, dict) else None
    if not isinstance(items, list):
        from torrent_finder.search_diagnostics import record_failure
        record_failure(message=t("The Internet Archive's response did not contain a book list."))
        return []
    rows = []
    for item in items:
        identifier, title = _first(item.get("identifier")), _first(item.get("title"))
        if not identifier or not title:
            continue
        # Editions and volumes share a title: the year and volume tell them apart.
        volume, year = _first(item.get("volume")), _first(item.get("year"))
        edition = ", ".join(filter(None, (f"v. {volume}" if volume.isdigit() else "", year)))
        formats = item.get("format") or []
        formats = formats if isinstance(formats, list) else [formats]
        page = f"https://archive.org/details/{quote(identifier)}"
        for extension, present in (("pdf", any(kind in formats for kind in _PDF_FORMATS)), ("epub", "EPUB" in formats)):
            if present:
                rows.append(_row(ARCHIVE, f"archive:{identifier}:{extension}",
                                 f"{title} ({edition})" if edition else title, _author(_first(item.get("creator"))),
                                 _language(_first(item.get("language"))), extension,
                                 f"{page}#{extension}",  # a listing's identity is its page: one per format
                                 {"ia_item": identifier}))
    return rows


def _archive_file(identifier: str, extension: str) -> "str | None":
    """The download address of a scan's PDF or EPUB, from the item's file list."""
    try:
        response = requests.get(f"https://archive.org/metadata/{quote(identifier)}/files", headers=_UA, timeout=20)
        response.raise_for_status()
        files = response.json().get("result")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    formats = _PDF_FORMATS if extension == "pdf" else ("EPUB",)
    for kind in formats:
        for file in files if isinstance(files, list) else ():
            if file.get("format") == kind and file.get("name") and str(file.get("private")).lower() != "true":
                return f"https://archive.org/download/{quote(identifier)}/{quote(file['name'])}"
    return None


# ── Downloading ──────────────────────────────────────────────────────────


def download_url(result) -> "str | None":
    """Where a picked row's file is, or None when the site doesn't say."""
    if result.get("pg_book"):
        return f"https://www.gutenberg.org/ebooks/{int(result['pg_book'])}.epub3.images"
    identifier = result.get("ia_item") or ""
    return _archive_file(identifier, result.get("book_ext") or "pdf") if identifier else None


def download_file(url: str, dest_dir: str, filename: str, cancel_event=None, progress_cb=None) -> "str | None":
    """Save one book in *dest_dir* as *filename*; the saved path, or None with
    nothing saved (cancelled, a failed request, or an answer that isn't the book)."""
    try:
        os.makedirs(dest_dir, exist_ok=True)
        with requests.get(url, headers=_UA, timeout=60, stream=True) as response:
            if response.status_code != 200:
                return None
            return save_response(response, dest_dir, filename, cancel_event, progress_cb,
                                 starts_with=_MAGIC.get(filename.rsplit(".", 1)[-1], b""))
    except (Cancelled, requests.RequestException, OSError):
        return None
