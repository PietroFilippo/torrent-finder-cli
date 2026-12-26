"""Category-scoped client for the Knaben torrent meta-index API (v2).

Knaben asks API clients to use v2: its GET searches can be cached by the edge
server, where v1's POST bodies could not, and serving API bandwidth strained the
site. The request keeps v1's results (checked on 12 query/page pairs in October
2026: same totals, rows and order). It searches titles, sorted by seeders, 50
rows a page, with unsafe and adult rows hidden (v2's defaults). The ``dead`` flag
keeps zero-seed rows, which v1 returned and v2 otherwise hides.
"""

from __future__ import annotations

# i18n: converted
import re
from html import unescape
from typing import Iterable
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit

import requests

from torrent_finder.i18n import t
from torrent_finder.search_result import SearchResult
from torrent_finder.search_control import search_request


API_URL = "https://api.knaben.org/v2/search"
_MAX_RESULTS = 50
_MAX_TRACKERS = 5
# 40-hex BitTorrent v1 hashes only: magnets here are built as urn:btih, which
# a 64-character (v2) hash would make unusable.
_INFO_HASH = re.compile(r"[0-9a-fA-F]{40}\Z")


RUTRACKER = "rutracker"  # Knaben's id for RuTracker.org


def rutracker_search_url(query: str) -> str:
    """The same search on rutracker.org, for a browser: the site refuses
    programs, and Knaben lists about six in ten of its torrents."""
    return f"https://rutracker.org/forum/tracker.php?nm={quote_plus(query)}"


def _announce_urls(magnet) -> list[str]:
    """The trackers a row's magnet names. RuTracker's torrents are announced on
    its own, which the app's usual trackers don't cover."""
    if not isinstance(magnet, str):
        return []
    urls = [value for key, value in parse_qsl(urlsplit(magnet).query) if key == "tr"]
    return [url for url in dict.fromkeys(urls) if re.match(r"(?:https?|udp)://[\w.-]+", url)][:_MAX_TRACKERS]


def search(query: str, categories: Iterable[int] = (), *, page: int = 1, tracker: str = "") -> list[SearchResult]:
    """Return safety-filtered, hash-bearing rows for a provider-scoped query.

    *tracker* asks for one tracker's listings only (``RUTRACKER``), in every
    category when *categories* is empty. Knaben marks all of RuTracker's rows
    "unsafe" (checked 2026-12-23, with virus scores like those of the rows it
    shows), so that search asks for them; without a tracker they stay hidden,
    since other trackers' marked rows include fakes. Its listings without a
    hash, about one in ten, come last as ``page_only`` rows: nothing to download,
    but the search can name their page when it finds nothing else.

    A blank query or no usable category sends no request and reads as not
    searched (search_diagnostics.mark_skipped), not as an empty answer."""
    from torrent_finder.search_diagnostics import mark_skipped
    normalized_query = " ".join(query.split())
    if not normalized_query:
        mark_skipped(t("Not searched: the query is blank."))
        return []

    try:
        category_ids = [int(category) for category in categories]
    except (TypeError, ValueError):
        category_ids = []
    if not category_ids and not tracker:
        mark_skipped(t("Not searched: Knaben has no category for this search."))
        return []
    params = {
        "q": normalized_query,
        "sf": "title",
        "o": "seeders",
        "d": "desc",
        **({"c": ",".join(str(category) for category in category_ids)} if category_ids else {}),
        **({"t": tracker} if tracker else {}),
        "s": _MAX_RESULTS,
        "f": (max(1, page) - 1) * _MAX_RESULTS,
    }
    try:
        # Flags take no value; "dead" keeps zero-seed rows visible.
        response = search_request(requests.get,
            f"{API_URL}?{urlencode(params)}&dead{'&unsafe' if tracker else ''}",
            timeout=15,
            headers={"User-Agent": "torrent-finder-cli"},
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        from torrent_finder.search_diagnostics import record_failure
        record_failure(error)
        return []

    hits = payload.get("hits") if isinstance(payload, dict) else None
    if not isinstance(hits, list):
        from torrent_finder.search_diagnostics import record_failure
        record_failure(message=t("The source response did not contain a results list."))
        return []

    results: list[SearchResult] = []
    pages: list[SearchResult] = []
    seen: set[tuple[str, str]] = set()
    for row in hits:
        if not isinstance(row, dict) or tracker and row.get("trackerId", tracker) != tracker:
            continue
        raw_hash = row.get("hash")
        info_hash = str(raw_hash or "").strip().lower()
        if not _INFO_HASH.fullmatch(info_hash):
            if tracker and str(row.get("details") or "").startswith("https://rutracker.org/") and isinstance(row.get("title"), str):
                pages.append(SearchResult(name=unescape(row["title"]), info_hash="", source="Knaben",  # i18n: ignore — source identity
                                          page_url=row["details"], extra={"page_only": True}))
            continue

        raw_title = row.get("title")
        title = (
            unescape(raw_title)
            if isinstance(raw_title, str) and raw_title
            else "Unknown"  # i18n: ignore — persisted result name
        )
        # Trackers name one torrent differently; only one name may carry the
        # language or quality a filter needs, so providers merge them after it.
        if (info_hash, title) in seen:
            continue
        seen.add((info_hash, title))
        result = SearchResult(
            name=title,
            info_hash=info_hash,
            seeders=row.get("seeders", 0),
            leechers=row.get("peers", 0),
            size=row.get("bytes", 0),
            source="Knaben",  # i18n: ignore — source identity
            page_url=(
                row.get("details")
                if (
                    isinstance(row.get("details"), str)
                    and row["details"].startswith(("https://", "http://"))
                )
                else ""
            ),
            # The tracker's own upload time (compared with Nyaa's and The Pirate
            # Bay's, 2026-12-22); lastSeen is when Knaben last checked.
            uploaded_at=row.get("date") or 0,
        )
        result.extra.update(
            {
                "knaben_tracker": row.get("tracker") or "",
                "knaben_category": row.get("category") or "",
                "knaben_last_seen": row.get("lastSeen") or "",
                "knaben_virus_detection": row.get("virusDetection"),
            }
        )
        if tracker and (trackers := _announce_urls(row.get("magnetUrl"))):
            result.extra["trackers"] = trackers
        results.append(result)

    from torrent_finder.search_session import PageRows
    return PageRows(results + pages, has_more=len(hits) >= _MAX_RESULTS)
