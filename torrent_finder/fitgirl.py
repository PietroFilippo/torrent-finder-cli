"""FitGirl Repacks search client — anonymous HTML scrape (no login, no API).

fitgirl-repacks.site is the official home of FitGirl's game repacks — heavily
compressed installers distributed via **public magnet links**. Fake "FitGirl"
uploads on public trackers are a known malware vector, so the official site is
the one trustworthy source; that's the point of this dedicated client.

Everything is public (no login). The site sits behind DDoS-Guard (``server:
ddos-guard``), which lets the app through at the time of writing; when it
shows its browser check instead, which a script can't pass, the search is
reported as *blocked* rather than as "no results". This module is the
simplest of the dedicated site clients:

  1. search the WordPress listing (``/?s=<query>``) for repack posts — title,
     post URL and repack size come straight from the search excerpt; the numeric
     post id is a placeholder ``info_hash`` so a search costs one request (two
     when a second results page exists),
  2. resolve the real magnet lazily from the post page when a result is picked
     (``resolve_info_hash``) — the first magnet on the page is the current
     release (older-version torrents further down are ignored).

Like the other site clients this is HTML scraping and inherently fragile: a
site theme change will need updates here. The markup keyed on is WordPress
boilerplate (``<article id="post-N" class="… category-lossless-repack …">``,
``<h1 class="entry-title">``), which has been stable for years.
"""

import re
import threading
from html import unescape
from urllib.parse import quote_plus

import requests

# i18n: converted

from torrent_finder.i18n import N_, t
from torrent_finder.search_diagnostics import challenge
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_control import SearchInterrupted, SharedResults, search_request
from torrent_finder.result_view import game_title_query, matches_name, number_variant, possessive_variant

_BASE = "https://fitgirl-repacks.site"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}  # i18n: ignore — HTTP header

_session: requests.Session | None = None
_session_lock = threading.Lock()

_ARTICLE_RE = re.compile(r"<article\b.*?</article>", re.S)
_POST_ID_RE = re.compile(r'id="post-(\d+)"')
_TITLE_RE = re.compile(r'<h1 class="entry-title"><a href="([^"]+)"[^>]*>(.*?)</a>', re.S)
# Excerpts carry "Repack Size: from 55.7 GB [Selective Download]" — the number
# after an optional "from" is the (approximate) download size.
_SIZE_RE = re.compile(r"Repack Size:\s*(?:from\s*)?([\d.,]+)\s*([KMGT]B)", re.I)
# "Older" pagination link at the bottom of a results page → a second page exists.
_NEXT_PAGE_RE = re.compile(r'class="next page-numbers"')
_MAGNET_RE = re.compile(r"magnet:\?xt=urn:btih:([A-Fa-f0-9]{40})")
_TAG_RE = re.compile(r"<[^>]+>")
# WordPress marks a search page in the body classes, with hits or without:
# <body class="search search-results …"> / "search search-no-results …".
_SEARCH_BODY_RE = re.compile(r'<body\b[^>]*\bclass="[^"]*\bsearch-(?:results|no-results)\b')

_UNIT_BYTES = {"KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def _strip_tags(html: str) -> str:
    return unescape(_TAG_RE.sub("", html)).strip()


def _http() -> requests.Session:
    """Cached anonymous session (the site needs no cookies, but reusing one
    connection keeps the two-page search fast)."""
    global _session
    with _session_lock:
        if _session is None:
            s = requests.Session()
            s.headers.update(_UA)
            _session = s
        return _session


def _parse_size(article: str) -> str:
    """Approximate repack size in bytes (as a string), '0' when the excerpt
    doesn't carry one. Sizes are 'from X GB' for selective downloads, so this is
    a floor, not an exact figure."""
    m = _SIZE_RE.search(article)
    if not m:
        return "0"
    try:
        num = float(m.group(1).replace(",", ""))
    except ValueError:
        return "0"
    return str(int(num * _UNIT_BYTES.get(m.group(2).upper(), 1)))


def _parse_page(html: str, results: list[SearchResult], seen: set[str], wanted: tuple[str, ...] = ("",)) -> None:
    """Append one search page's repack posts matching a *wanted* title to
    ``results`` (dedup on post id).

    Only ``category-lossless-repack`` articles are repacks — the search also
    returns site news / digest posts (``category-uncategorized`` etc.), which
    have no torrent and are skipped.
    """
    for article in _ARTICLE_RE.findall(html):
        if "category-lossless-repack" not in article:
            continue
        pid_m = _POST_ID_RE.search(article)
        title_m = _TITLE_RE.search(article)
        if not (pid_m and title_m):
            continue
        post_id = pid_m.group(1)
        if post_id in seen:
            continue
        seen.add(post_id)
        url = title_m.group(1)
        name = _strip_tags(title_m.group(2)) or "Unknown"  # i18n: ignore — matched and persisted result name
        if not any(matches_name(name, title) for title in wanted):
            continue
        published = None
        for tag in re.findall(r'<time\b[^>]*>', article):
            if re.search(r'class="[^"]*\bpublished\b', tag):
                published = re.search(r'datetime="([^"]+)"', tag)
                break
        results.append(SearchResult(
            name=name,
            # "fitgirl-" prefix keeps the placeholder from colliding with other
            # engines' numeric placeholders (Online-Fix post ids) in the merged
            # Games results, where dedupe is by info_hash.
            info_hash=f"fitgirl-{post_id}",
            seeders=0,          # the listing carries no swarm stats
            leechers=0,
            size=_parse_size(article),
            source="FitGirl",  # i18n: ignore — source identity
            page_url=url,
            handle={"fg_post_url": url},      # explicit handle for the magnet resolver
            uploaded_at=published.group(1) if published else 0,
        ))


# Both game providers search FitGirl; one request set serves the same query.
_shared = SharedResults(30.0)


def search(query: str) -> list[SearchResult]:
    """Search fitgirl-repacks.site. Returns SearchResult rows with a placeholder
    ``info_hash`` (resolve the real one with ``resolve_info_hash`` on select).
    No login needed. A failed first request raises (a retryable failure).

    Source/platform words are dropped first ("Cyberpunk 2077 fitgirl"): post
    titles never contain them. When nothing matches, at most two other spellings
    are tried: the final number in its other form ("Civilization VI" →
    "Civilization 6", "Grand Theft Auto 5" → "Grand Theft Auto V"), then without
    possessive endings ("Baldurs Gate 3" → "Baldur Gate 3", which the site
    matches to "Baldur’s Gate 3"; rows must still match the title). Spelled-out
    numbers ("Dying Light Two") are left to the search session's digit retry.
    """
    title = game_title_query(query)
    return _shared.run(title, _search_with_fallback)


def _search_with_fallback(title: str) -> list[SearchResult]:
    rows = _search_once(title, (title,))
    number = number_variant(title)
    if not rows and number:
        rows = _search_once(number, (number,))
    stem = possessive_variant(title)
    if not rows and stem:
        rows = _search_once(stem, (title, number) if number else (title,))
    return rows


def _search_once(query: str, wanted: tuple[str, ...]) -> list[SearchResult]:
    """One WordPress search, keeping posts that match a *wanted* title. It
    paginates at 10 posts, so when page 1 is full and links a next page, page 2
    is fetched too (capped there — 20 is plenty)."""
    session = _http()
    results: list[SearchResult] = []
    seen: set[str] = set()
    r = search_request(session.get, f"{_BASE}/", params={"s": query}, timeout=30)
    _check_search_page(r, query)
    _parse_page(r.text, results, seen, wanted)
    if _NEXT_PAGE_RE.search(r.text):
        try:
            r2 = search_request(session.get, f"{_BASE}/page/2/", params={"s": query}, timeout=30)
            _parse_page(r2.text, results, seen, wanted)
        except (requests.RequestException, SearchInterrupted):
            pass  # keep what page 1 yielded
    return results


def _check_search_page(r, query: str) -> None:
    """Raise ``SearchError`` unless *r* is a search page: "blocked" for an
    anti-bot check, an error for an HTTP error or another page without posts
    (a page with posts is read whatever its markup)."""
    check = challenge(r)
    if check:
        page = f"{_BASE}/?s={quote_plus(query)}"
        raise SearchError(t("{site}'s {check} browser check blocked the app. The app can't pass that check; "
                            "try again later, or search in your browser: {url}",
                            site="FitGirl",  # i18n: ignore — source identity
                            check=check, url=page), status="blocked", browse_url=page)
    r.raise_for_status()  # an error page is a failure, not "no posts"
    if not _SEARCH_BODY_RE.search(r.text) and not _ARTICLE_RE.search(r.text):
        raise SearchError(t("FitGirl answered with a page that isn't its search results; try again later."),
                          status="error")


def resolve_info_hash(post_url: str, reasons: list | None = None) -> str | None:
    """Fetch a repack post and pull out its info hash (search excerpts carry no
    magnet). The first magnet on the page is the current release — Cyberpunk-style
    posts keep older-version torrents further down, which are ignored. Returns a
    40-char lowercase hex hash, or None.

    When there is no hash and *reasons* is a list, a precise reason is appended
    to it when one is known (a removed post, a browser check, an HTTP error,
    no connection): an English message marked with N_, shown with t()."""
    def failed(reason: str) -> None:
        if reasons is not None:
            reasons.append(reason)
        return None

    if not post_url:
        return None
    try:
        r = _http().get(post_url, timeout=25)
    except requests.RequestException:
        return failed(N_("Couldn't reach FitGirl's site; try again later."))
    if challenge(r):
        return failed(N_("FitGirl's browser check blocked the app, and the app can't pass it. "
                         "Open the post in your browser."))
    if r.status_code == 404:
        return failed(N_("FitGirl has removed this post (its page is gone)."))
    if r.status_code != 200:
        return failed(N_("FitGirl's site answered with an error; try again later."))
    m = _MAGNET_RE.search(r.text)
    return m.group(1).lower() if m else None
