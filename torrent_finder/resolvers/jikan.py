"""Jikan (MyAnimeList) resolver — manga serialization magazine lookups.

Keyless public API (https://docs.api.jikan.moe). Used for the Manga provider's
"Magazine" facet: a Japanese serialization magazine (Weekly Shōnen Jump, etc.)
resolves to the manga it serialized, which are then searched on the torrent
backends. A failed request raises a CatalogError saying why.

Jikan rate-limits (~3 req/s, 60/min), so the works lookup paginates gently and
caps the page count — magazines like Shōnen Jump have hundreds of entries, and a
top-by-popularity slice is plenty for a picker.
"""

# i18n: converted
import time

import requests

from torrent_finder.i18n import t, tn
from torrent_finder.resolvers.failures import BAD_RESPONSE, CatalogError, WorkList, from_exception
from torrent_finder.resolvers.types import Entity, Work

_API = "https://api.jikan.moe/v4"
SERVICE = "Jikan (MyAnimeList)"  # i18n: ignore — service/engine identity, including external category values
_PAGES_PER_CHUNK = 4    # Jikan serves 25/page; 4 pages ≈ 100 titles per "load more"
_PAGE_DELAY_S = 0.2     # spacing between page requests (Jikan ~3 req/s limit)
_TIMEOUT = (4, 12)      # connect, read: an unreachable Jikan fails in seconds
_RETRY_STATUSES = (502, 504)  # the free tier's passing gateway errors


def _fetch(path: str, params: dict | None = None, retries: int = 2) -> dict:
    """GET a Jikan endpoint and return its JSON; raise CatalogError saying why not.

    Retries only a 502/504 answer — Jikan's free tier returns those now and
    then, and a short retry usually clears them. A timeout or an unreachable
    host is not retried: it would only make the wait longer.
    """
    for attempt in range(retries + 1):
        try:
            resp = requests.get(
                f"{_API}{path}",
                params=params or {},
                headers={"Accept": "application/json"},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as error:
            failure = from_exception(SERVICE, error)
            if failure.status_code in _RETRY_STATUSES and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise failure from error
        if not isinstance(payload, dict):
            raise CatalogError(SERVICE, BAD_RESPONSE)
        return payload
    raise CatalogError(SERVICE, BAD_RESPONSE)  # not reached: the last attempt returns or raises


def _get(path: str, params: dict | None = None, retries: int = 2) -> dict | None:
    """GET a Jikan endpoint; return the parsed JSON or None on failure."""
    try:
        return _fetch(path, params, retries)
    except CatalogError:
        return None


def magazine_search(name: str) -> "list[Entity]":
    """Resolve a magazine name to candidate magazines (for disambiguation).

    Raises CatalogError when Jikan fails (its manga/magazine endpoints
    intermittently 502/504) so the caller says why instead of "no match";
    [] when there's genuinely no matching magazine.
    """
    data = _fetch("/magazines", {"q": name, "limit": 10})
    out: list[Entity] = []
    for mag in data.get("data") or []:
        mid = mag.get("mal_id")
        if mid is None:
            continue
        count = mag.get("count")
        detail = tn("{n} manga", "{n} manga", count) if count else t("Serialization magazine")
        out.append(Entity(id=str(mid), name=mag.get("name") or "Unknown", detail=detail))  # i18n: ignore — fallback name is also a search query / saved result
    return out


def _manga_to_work(manga: dict) -> Work:
    """Build a Work from a Jikan manga entry, English title as primary."""
    title = manga.get("title")
    english = manga.get("title_english")
    primary = english or title or "Unknown"  # i18n: ignore — fallback name is also a search query / saved result

    alts: list[str] = []
    for cand in (title, english):
        if cand and cand != primary and cand not in alts:
            alts.append(cand)

    frm = ((manga.get("published") or {}).get("prop") or {}).get("from") or {}
    year = frm.get("year")
    mtype = manga.get("type") or ""
    sub_bits = [str(year)] if year else []
    if mtype:
        sub_bits.append(mtype)

    return Work(title=primary, alt_titles=tuple(alts), year=year, subtitle=" · ".join(sub_bits))


def magazine_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """Return one chunk of a magazine's manga (popularity-ordered) + whether more
    remain.

    A "page" here is ``_PAGES_PER_CHUNK`` Jikan pages (×25 ≈ 100 titles), so each
    load-more step pulls a chunk. Pass page=1, 2, 3, … for successive chunks.
    Returns ``(works, has_more)``; ``has_more`` is False once the magazine's last
    Jikan page is reached. A failed first page raises its CatalogError; a later
    one ends the list there (``has_more`` False, so no Jikan page is skipped)
    and the WorkList says why it is short.
    """
    seen: set = set()
    works = WorkList(service=SERVICE)
    has_more = False
    start = (page - 1) * _PAGES_PER_CHUNK + 1
    for jp in range(start, start + _PAGES_PER_CHUNK):
        try:
            data = _fetch("/manga", {
                "magazines": int(entity.id),
                "order_by": "members",
                "sort": "desc",
                "page": jp,
                "limit": 25,
            })
        except CatalogError as error:
            if jp == start:
                raise
            works.stopped, has_more = error, False
            break
        works.read += len(data.get("data") or [])
        for manga in data.get("data") or []:
            mid = manga.get("mal_id")
            if mid in seen:
                continue
            seen.add(mid)
            works.append(_manga_to_work(manga))
        has_more = bool((data.get("pagination") or {}).get("has_next_page"))
        if not has_more:
            break
        if jp < start + _PAGES_PER_CHUNK - 1:
            time.sleep(_PAGE_DELAY_S)
    return works, has_more
