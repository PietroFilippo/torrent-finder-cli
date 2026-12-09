"""AniList GraphQL resolver — anime director/studio + manga writer lookups.

Keyless public API (https://anilist.co/graphiql). The creator lookups raise a
CatalogError saying why a request failed (rate limit, timeout, …), so a failure
never reads as "nothing found"; ``_post`` keeps the quiet None-on-failure form
for the title and topic catalogs.

AniList allows 30 requests a minute at the moment (``X-RateLimit-Limit``), and
a studio lookup can use 13. After a 429 every request fails at once until the
wait AniList asked for has passed, so retrying doesn't extend the block.

Roles come back as free-text strings on the staff↔media edge ("Director",
"Chief Director", "Animation Director", "Story", "Story & Art", …). For anime we
keep only the *show* director roles (dropping animation/sound/art/episode/…); for
manga we keep the writer/author roles (Story, Story & Art, Original Creator) and
drop the pure "Art" credit.
"""

# i18n: converted
import math
import threading
import time

import requests

from torrent_finder.i18n import t
from torrent_finder.resolvers.failures import (BAD_RESPONSE, RATE_LIMITED, CatalogError, WorkList,
                                               from_exception)
from torrent_finder.resolvers.types import Entity, Work

_API = "https://graphql.anilist.co"
SERVICE = "AniList"  # i18n: ignore — service/engine identity, including external category values
MAX_PAGES = 12  # 50 credits a page: the newest 600 credits of a staff member or studio
_cooldown = {"until": 0.0, "limit": None}  # after a 429: no requests before "until"
_last = threading.local()  # the failure behind this thread's last _post() None

# Roles whose name contains "director" but which are NOT the show's director.
_DIRECTOR_ROLE_EXCLUDE = (
    "animation", "sound", "art", "episode", "assistant",
    "photography", "technical", "recording",
)

# Manga writer/author roles. Substring match keeps "Story", "Story & Art" and
# "Original Creator"/"Original Story"; the pure "Art" credit (artist) is dropped.
_WRITER_ROLE_INCLUDE = ("story", "original creator", "original story")  # i18n: ignore — literal service or release-name match data


def _rate_limit(error: Exception) -> "int | None":
    """AniList's requests-a-minute allowance from a failed answer's headers."""
    response = getattr(error, "response", None)
    value = str((getattr(response, "headers", None) or {}).get("X-RateLimit-Limit") or "")
    return int(value) if value.isdigit() else None


def _query(query: str, variables: dict) -> dict:
    """POST a GraphQL query and return its ``data``; raise CatalogError saying why not."""
    wait = _cooldown["until"] - time.time()
    if wait > 0:
        raise CatalogError(SERVICE, RATE_LIMITED, status_code=429,
                           retry_after=max(1, math.ceil(wait)), limit=_cooldown["limit"])
    try:
        resp = requests.post(
            _API,
            json={"query": query, "variables": variables},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=12,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as error:
        failure = from_exception(SERVICE, error, limit=_rate_limit(error))
        if failure.reason == RATE_LIMITED:
            _cooldown.update(until=time.time() + (failure.retry_after or 60), limit=failure.limit)
        raise failure from error
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise CatalogError(SERVICE, BAD_RESPONSE)
    return data


def _post(query: str, variables: dict) -> dict | None:
    """POST a GraphQL query; return the ``data`` object or None on failure.

    ``last_error()`` then says why, for the calling thread.
    """
    _last.error = None
    try:
        return _query(query, variables)
    except CatalogError as error:
        _last.error = error
        return None


def last_error() -> "CatalogError | None":
    """Why this thread's last ``_post`` returned None (None after a success)."""
    return getattr(_last, "error", None)


def _paginate_edges(query: str, base_vars: dict, extract, max_pages: int = MAX_PAGES):
    """Page through an AniList connection: ``(edges, stopped, capped)``.

    ``extract(data)`` returns the connection dict (``{pageInfo, edges}``) for one
    page, or None. Stops at the last page or ``max_pages``, whichever comes
    first. Prolific staff/studios have many 50-edge pages of credits, and
    staffMedia mixes every role — so a director's older *directed* works only
    surface once we read past the recent (and non-director) credits.

    A failed first page raises its CatalogError. A later page's failure is
    returned as ``stopped`` with the edges read so far, and ``capped`` is True
    when ``max_pages`` ended the reading while AniList had more pages.
    """
    edges: list = []
    for page in range(1, max_pages + 1):
        try:
            data = _query(query, {**base_vars, "page": page})
        except CatalogError as error:
            if page == 1:
                raise
            return edges, error, False
        conn = extract(data)
        if not conn:
            break
        edges.extend(conn.get("edges") or [])
        if not (conn.get("pageInfo") or {}).get("hasNextPage"):
            break
    else:
        return edges, None, True
    return edges, None, False


def _is_director_role(role: str) -> bool:
    r = (role or "").lower()
    if "director" not in r:
        return False
    return not any(bad in r for bad in _DIRECTOR_ROLE_EXCLUDE)


def _is_writer_role(role: str) -> bool:
    r = (role or "").lower()
    return any(good in r for good in _WRITER_ROLE_INCLUDE)


def _node_to_work(node: dict, role: str = "") -> Work:
    """Build a Work from a media node, using romaji as primary + english as alt."""
    title = node.get("title") or {}
    romaji = title.get("romaji")
    english = title.get("english")
    primary = romaji or english or "Unknown"  # i18n: ignore — fallback name is also a search query / saved result

    alts: list[str] = []
    for cand in (english, romaji):
        if cand and cand != primary and cand not in alts:
            alts.append(cand)

    year = (node.get("startDate") or {}).get("year")
    fmt = node.get("format") or ""
    sub_bits = [str(year)] if year else []
    if fmt:
        sub_bits.append(fmt)

    return Work(
        title=primary,
        alt_titles=tuple(alts),
        year=year,
        subtitle=" · ".join(sub_bits),
        role=role,
    )


# --- Director ---------------------------------------------------------------

_STAFF_SEARCH_Q = """
query ($search: String) {
  Page(perPage: 10) {
    staff(search: $search) {
      id
      name { full native }
      primaryOccupations
      staffMedia(perPage: 4, sort: POPULARITY_DESC) {
        edges { node { title { romaji english } } }
      }
    }
  }
}
"""  # i18n: ignore — service query/protocol, never interface text

_STAFF_MEDIA_Q = """
query ($id: Int, $page: Int, $type: MediaType) {
  Staff(id: $id) {
    staffMedia(type: $type, page: $page, perPage: 50, sort: START_DATE_DESC) {
      pageInfo { hasNextPage }
      edges {
        staffRole
        node { id title { romaji english native } startDate { year } format }
      }
    }
  }
}
"""  # i18n: ignore — service query/protocol, never interface text


def staff_search(name: str) -> "list[Entity]":
    """Resolve a person name to candidate staff entities (for disambiguation).

    Raises CatalogError when AniList fails (the caller shows why); [] when
    there's genuinely no matching staff.
    """
    data = _query(_STAFF_SEARCH_Q, {"search": name})
    out: list[Entity] = []
    for staff in (data.get("Page") or {}).get("staff") or []:
        nm = staff.get("name") or {}
        full = nm.get("full") or nm.get("native") or "Unknown"  # i18n: ignore — fallback name is also a search query / saved result
        occ = ", ".join((staff.get("primaryOccupations") or [])[:2])
        known: list[str] = []
        # A person often holds several roles on one title (director + writer + …),
        # which shows up as duplicate edges — dedupe so the hint lists 3 distinct.
        for edge in (staff.get("staffMedia") or {}).get("edges") or []:
            titles = (edge.get("node") or {}).get("title") or {}
            tt = titles.get("romaji") or titles.get("english")
            if tt and tt not in known:
                known.append(tt)
            if len(known) >= 3:
                break
        bits = []
        if occ:
            bits.append(occ)
        if known:
            bits.append(t("known for {works}", works=", ".join(known)))
        out.append(Entity(id=str(staff.get("id")), name=full, detail=" · ".join(bits)))
    return out


def _staff_works(entity: Entity, media_type: str, role_ok) -> WorkList:
    """List a person's media of ``media_type`` (ANIME/MANGA) whose role passes
    ``role_ok``. Paginated and deduped by media id; the WorkList says when a
    failed page or the page cap left credits unread."""
    edges, stopped, capped = _paginate_edges(
        _STAFF_MEDIA_Q, {"id": int(entity.id), "type": media_type},
        lambda d: (d.get("Staff") or {}).get("staffMedia"),
    )
    seen: set = set()
    works = WorkList(service=SERVICE, read=len(edges), stopped=stopped, capped=capped, newest=True)
    for edge in edges:
        role = edge.get("staffRole") or ""
        if not role_ok(role):
            continue
        node = edge.get("node") or {}
        nid = node.get("id")
        if nid in seen:
            continue
        seen.add(nid)
        works.append(_node_to_work(node, role))
    return works


def director_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """List a person's anime where they hold a show-director role.

    AniList facets fetch the whole (internally capped) filmography eagerly, so
    there's never a second page — returns ``(works, has_more=False)``. Raises
    CatalogError when the first page fails.
    """
    if page != 1:
        return [], False
    return _staff_works(entity, "ANIME", _is_director_role), False


def manga_writer_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """List a person's manga where they're the writer/author (Story / Story & Art
    / Original Creator). Eager, single page — returns ``(works, False)``."""
    if page != 1:
        return [], False
    return _staff_works(entity, "MANGA", _is_writer_role), False


# --- Studio -----------------------------------------------------------------

_STUDIO_SEARCH_Q = """
query ($search: String) {
  Page(perPage: 10) {
    studios(search: $search) {
      id
      name
      isAnimationStudio
      media(perPage: 4, sort: POPULARITY_DESC) {
        nodes { title { romaji english } }
      }
    }
  }
}
"""  # i18n: ignore — service query/protocol, never interface text

_STUDIO_MEDIA_Q = """
query ($id: Int, $page: Int) {
  Studio(id: $id) {
    media(page: $page, perPage: 50, sort: START_DATE_DESC) {
      pageInfo { hasNextPage }
      edges {
        isMainStudio
        node { id title { romaji english native } startDate { year } format }
      }
    }
  }
}
"""  # i18n: ignore — service query/protocol, never interface text


def studio_search(name: str) -> "list[Entity]":
    """Resolve a studio name to candidate studio entities (for disambiguation).

    Raises CatalogError when AniList fails; [] when no studio matches.
    """
    data = _query(_STUDIO_SEARCH_Q, {"search": name})
    out: list[Entity] = []
    for st in (data.get("Page") or {}).get("studios") or []:
        kind = t("Animation studio") if st.get("isAnimationStudio") else t("Studio")
        known: list[str] = []
        for node in (st.get("media") or {}).get("nodes") or []:
            titles = node.get("title") or {}
            tt = titles.get("romaji") or titles.get("english")
            if tt and tt not in known:
                known.append(tt)
            if len(known) >= 3:
                break
        detail = t("{kind} · known for {works}", kind=kind, works=", ".join(known)) if known else kind
        out.append(Entity(id=str(st.get("id")), name=st.get("name") or "Unknown", detail=detail))  # i18n: ignore — fallback name is also a search query / saved result
    return out


def studio_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    """List a studio's anime (main-studio credits preferred). Eager, single page
    — returns ``(works, has_more=False)``; raises CatalogError when the first
    page fails."""
    if page != 1:
        return [], False
    edges, stopped, capped = _paginate_edges(
        _STUDIO_MEDIA_Q, {"id": int(entity.id)},
        lambda d: (d.get("Studio") or {}).get("media"),
    )
    # Prefer titles where this studio was the main animator; fall back to all
    # credits if none are flagged main (keeps small/young studios usable).
    main = [e for e in edges if e.get("isMainStudio")]
    use = main or edges
    seen: set = set()
    works = WorkList(service=SERVICE, read=len(edges), stopped=stopped, capped=capped, newest=True)
    for edge in use:
        node = edge.get("node") or {}
        nid = node.get("id")
        if nid in seen:
            continue
        seen.add(nid)
        works.append(_node_to_work(node))
    return works, False
