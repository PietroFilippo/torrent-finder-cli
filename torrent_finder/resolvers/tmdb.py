"""TMDB resolver — Movies & Series director + studio lookups.

Needs a free **TMDB v3 API key** (`TMDB_API_KEY`, via the Credentials menu or
env). The creator lookups raise a CatalogError saying why a request failed — a
rejected key reads as such, not as "service unavailable" — and ``_get`` keeps
the quiet None-on-failure form for the title and topic catalogs.

Director = eager (TMDB returns a person's whole filmography in one call).
Studio  = network-paged (TMDB discover is 20/page with a total_pages count).
"""

# i18n: converted
import concurrent.futures
import re

import requests

from torrent_finder import credentials
from torrent_finder.i18n import t, tn
from torrent_finder.resolvers.failures import BAD_RESPONSE, MISSING_KEY, CatalogError, from_exception
from torrent_finder.resolvers.types import Entity, Work

_API = "https://api.themoviedb.org/3"
SERVICE = "TMDB"  # i18n: ignore — service/engine identity, including external category values


def _fetch(path: str, params: dict | None = None) -> dict:
    """GET a TMDB endpoint with the configured key; raise CatalogError saying why not."""
    key = credentials.get_credential("TMDB_API_KEY")
    if not key:
        raise CatalogError(SERVICE, MISSING_KEY)
    query = {"api_key": key}
    if params:
        query.update(params)
    try:
        resp = requests.get(f"{_API}{path}", params=query, timeout=12,
                            headers={"Accept": "application/json"})
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as error:
        raise from_exception(SERVICE, error, keyed=True) from error
    if not isinstance(payload, dict):
        raise CatalogError(SERVICE, BAD_RESPONSE)
    return payload


def _get(path: str, params: dict | None = None) -> dict | None:
    """GET a TMDB endpoint with the configured key; None on failure/missing key."""
    try:
        return _fetch(path, params)
    except CatalogError:
        return None


def _credit_to_work(item: dict) -> Work:
    """Build a Work from a TMDB movie/tv record. English title primary, original
    title as alt (for torrent matching); ``media_type`` picks movie vs tv fields."""
    if item.get("media_type") == "tv":
        title, orig = item.get("name"), item.get("original_name")
        date, kind = item.get("first_air_date") or "", "TV"
    else:
        title, orig = item.get("title"), item.get("original_title")
        date, kind = item.get("release_date") or "", t("Movie")

    primary = title or orig or "Unknown"  # i18n: ignore — fallback name is also a search query / saved result
    alts: list[str] = []
    for cand in (orig, title):
        if cand and cand != primary and cand not in alts:
            alts.append(cand)

    year = int(date[:4]) if date[:4].isdigit() else None
    sub_bits = [str(year)] if year else []
    sub_bits.append(kind)

    return Work(title=primary, alt_titles=tuple(alts), year=year,
                subtitle=" · ".join(sub_bits), role=item.get("job") or "")


# --- A film's or series' other names ------------------------------------------

def film_names(title: str, year: "int | None" = None, limit: int = 3) -> "tuple[str, ...]":
    """The original title of the film or series called *title* (released in
    *year*, give or take one), and, when that isn't in Latin letters, the names
    in them that TMDB lists. () when TMDB knows no such film."""
    from torrent_finder.result_view import other_names, same_title
    data = _fetch("/search/multi", {"query": title, "include_adult": "false"})
    for item in data.get("results") or []:
        if item.get("media_type") not in {"movie", "tv"}:
            continue
        work = _credit_to_work(item)
        if not any(same_title(name, title) for name in (work.title, *work.alt_titles)):
            continue
        if year and work.year and abs(work.year - year) > 1:
            continue
        original = item.get("original_title") or item.get("original_name") or ""
        names = [original, work.title]
        if not re.search(r"[A-Za-z]", original):
            try:
                more = _fetch(f"/{item['media_type']}/{item['id']}/alternative_titles")
            except CatalogError:
                more = {}  # the original title is known already
            names += [row.get("title") or "" for row in more.get("titles") or more.get("results") or []
                      if re.search(r"[A-Za-z]", row.get("title") or "")]
        return other_names(names, title, limit)
    return ()


# --- Director (person) ------------------------------------------------------

def person_search(name: str) -> "list[Entity]":
    """Resolve a person name to candidate people (for disambiguation).

    Raises CatalogError when TMDB fails; [] when nobody matches.
    """
    data = _fetch("/search/person", {"query": name, "include_adult": "false"})
    out: list[Entity] = []
    for p in (data.get("results") or [])[:10]:
        pid = p.get("id")
        if pid is None:
            continue
        dept = p.get("known_for_department") or ""
        known: list[str] = []
        for kf in p.get("known_for") or []:
            title = kf.get("title") or kf.get("name")
            if title and title not in known:
                known.append(title)
            if len(known) >= 3:
                break
        bits = []
        if dept:
            bits.append(dept)
        if known:
            bits.append(t("known for {works}", works=", ".join(known)))
        out.append(Entity(id=str(pid), name=p.get("name") or "Unknown", detail=" · ".join(bits)))  # i18n: ignore — fallback name is also a search query / saved result
    return out


def director_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """A person's films & shows where they're credited as Director (movies + TV,
    via combined_credits). Eager — returns everything, ``has_more=False``.
    Raises CatalogError when TMDB fails."""
    if page != 1:
        return [], False
    data = _fetch(f"/person/{int(entity.id)}/combined_credits")
    seen: set = set()
    works: list[Work] = []
    for c in data.get("crew") or []:
        if (c.get("job") or "") != "Director":
            continue
        key = (c.get("media_type"), c.get("id"))
        if c.get("id") is None or key in seen:
            continue
        seen.add(key)
        works.append(_credit_to_work(c))
    works.sort(key=lambda w: w.year or 0, reverse=True)  # most recent first
    return works, False


# --- Studio (company) -------------------------------------------------------

def company_search(name: str) -> "list[Entity]":
    """Resolve a studio/company name to candidates, ranked by film count.

    TMDB often has duplicate company entries with identical names — one populated,
    one a near-empty stub — which are indistinguishable by name alone. So enrich
    each with its film count (one discover call apiece, concurrent), drop the
    empty ones, rank by count, and label it. A count that couldn't be fetched
    keeps its company (labelled so, after the counted ones) — only a counted
    zero drops one. Raises CatalogError when the search itself fails.
    """
    data = _fetch("/search/company", {"query": name})
    candidates = [c for c in (data.get("results") or []) if c.get("id") is not None][:10]
    if not candidates:
        return []

    def _film_count(cid: int) -> "int | None":
        try:
            d = _fetch("/discover/movie", {"with_companies": cid, "page": 1})
        except CatalogError:
            return None
        count = d.get("total_results")
        return count if isinstance(count, int) else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidates))) as ex:
        counts = list(ex.map(lambda c: _film_count(c["id"]), candidates))

    ranked = sorted(((c, n) for c, n in zip(candidates, counts) if n != 0),
                    key=lambda pair: (pair[1] is None, -(pair[1] or 0)))
    return [
        Entity(id=str(co["id"]), name=co.get("name") or "Unknown",  # i18n: ignore — fallback name is also a search query / saved result
               detail=tn("{n} film", "{n} films", n) if n is not None else t("film count unavailable"))
        for co, n in ranked
    ]


def company_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """Films from a company, most-popular first. Network-paged (20/page).
    Raises CatalogError when TMDB fails."""
    data = _fetch("/discover/movie", {
        "with_companies": int(entity.id),
        "sort_by": "popularity.desc",
        "include_adult": "false",
        "page": page,
    })
    works =[_credit_to_work({**m, "media_type": "movie"}) for m in (data.get("results") or [])]
    has_more = page < (data.get("total_pages") or 1)
    return works, has_more


def test_api_key(key: str) -> "tuple[bool | None, str]":
    """Validate a TMDB v3 key. (True, msg) ok · (False, msg) rejected ·
    (None, msg) couldn't verify."""
    try:
        resp = requests.get(f"{_API}/authentication", params={"api_key": key}, timeout=10)
    except requests.RequestException as exc:
        return None, t("couldn't reach TMDB ({error})", error=exc)
    if resp.status_code == 200:
        try:
            if (resp.json() or {}).get("success"):
                return True, t("key valid")
        except ValueError:
            pass
        return None, t("unexpected response")
    if resp.status_code == 401:
        return False, t("invalid API key")
    return None, t("unexpected response ({status})", status=resp.status_code)
