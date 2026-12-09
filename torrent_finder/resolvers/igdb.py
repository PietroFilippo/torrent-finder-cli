"""IGDB resolver — Games developer + publisher lookups (the quality upgrade).

Used when Twitch/IGDB credentials are configured (`IGDB_CLIENT_ID` +
`IGDB_CLIENT_SECRET`); `resolvers/games.py` falls back to keyless Wikidata
otherwise. IGDB needs a Twitch app: register at dev.twitch.tv → use the Client
ID/Secret here. Auth is a Twitch app access token (cached, ~60-day life); queries
are POSTed in IGDB's apicalypse language.

Developer vs publisher are kept separate via the `involved_companies` table's
`developer` / `publisher` booleans (a company can be both, on different games),
which a plain `/games` filter can't distinguish.

The creator lookups raise a CatalogError saying why a request failed (rejected
credentials, rate limit, …); ``_post`` and ``_get_token`` keep the quiet
None-on-failure form for the other callers.
"""

# i18n: converted
import time

import requests

from torrent_finder import credentials
from torrent_finder.i18n import t
from torrent_finder.resolvers.failures import (BAD_RESPONSE, MISSING_KEY, REJECTED_KEY, CatalogError,
                                               WorkList, from_exception)
from torrent_finder.resolvers.types import Entity, Work

_OAUTH = "https://id.twitch.tv/oauth2/token"
_API = "https://api.igdb.com/v4"
SERVICE = "IGDB"  # i18n: ignore — service/engine identity, including external category values
_LIMIT = 500  # IGDB's max page size
_token_cache = {"token": None, "exp": 0.0, "cid": None}


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _token(client_id: str | None = None, client_secret: str | None = None) -> str:
    """Twitch app access token, cached until ~1 min before expiry; raise
    CatalogError saying why there is none (Twitch answers a wrong Client ID
    with 400 and a wrong secret with 403)."""
    cid = client_id or credentials.get_credential("IGDB_CLIENT_ID")
    csec = client_secret or credentials.get_credential("IGDB_CLIENT_SECRET")
    if not cid or not csec:
        raise CatalogError(SERVICE, MISSING_KEY)
    now = time.time()
    if _token_cache["token"] and _token_cache["cid"] == cid and now < _token_cache["exp"]:
        return _token_cache["token"]
    try:
        resp = requests.post(_OAUTH, params={
            "client_id": cid, "client_secret": csec, "grant_type": "client_credentials",
        }, timeout=12)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as error:
        failure = from_exception(SERVICE, error, keyed=True)
        if failure.status_code == 400:
            failure = CatalogError(SERVICE, REJECTED_KEY, status_code=400)
        raise failure from error
    tok = data.get("access_token") if isinstance(data, dict) else None
    if not tok:
        raise CatalogError(SERVICE, BAD_RESPONSE)
    _token_cache.update(token=tok, cid=cid, exp=now + max(0, int(data.get("expires_in", 0))) - 60)
    return tok


def _get_token(client_id: str | None = None, client_secret: str | None = None) -> str | None:
    """Twitch app access token, cached until ~1 min before expiry; None on failure."""
    try:
        return _token(client_id, client_secret)
    except CatalogError:
        return None


def _request(endpoint: str, body: str, _retry: bool = True) -> list:
    """POST an apicalypse query and return the JSON list; raise CatalogError saying why not."""
    tok = _token()
    cid = credentials.get_credential("IGDB_CLIENT_ID")
    try:
        resp = requests.post(
            f"{_API}/{endpoint}", data=body.encode("utf-8"),
            headers={"Client-ID": cid, "Authorization": f"Bearer {tok}", "Accept": "application/json"},  # i18n: ignore — service query/protocol, never interface text
            timeout=12,
        )
        if resp.status_code == 401 and _retry:  # token went stale — refresh once
            _token_cache["token"] = None
            return _request(endpoint, body, _retry=False)
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as error:
        raise from_exception(SERVICE, error, keyed=True) from error
    if not isinstance(data, list):
        raise CatalogError(SERVICE, BAD_RESPONSE)
    return data


def _post(endpoint: str, body: str, _retry: bool = True) -> list | None:
    """POST an apicalypse query; return the JSON list or None on failure."""
    try:
        return _request(endpoint, body, _retry)
    except CatalogError:
        return None


def company_search(name: str) -> "list[Entity]":
    """Resolve a company name to candidates. Raises CatalogError when IGDB fails.

    IGDB's `search` clause returns nothing on /companies, so match the name with
    a case-insensitive ``where name ~ *"…"*`` and rank client-side (exact, then
    prefix, then shortest) since `where` has no relevance ordering.
    """
    data = _request("companies", f'fields id,name; where name ~ *"{_esc(name)}"*; limit 50;')  # i18n: ignore — service query/protocol, never interface text
    low = name.lower()

    def _rank(c):
        n = (c.get("name") or "").lower()
        return (0 if n == low else 1 if n.startswith(low) else 2, len(n))

    data.sort(key=_rank)
    out: list[Entity] = []
    for c in data[:10]:
        cid = c.get("id")
        if cid is None:
            continue
        out.append(Entity(id=str(cid), name=c.get("name") or "Unknown", detail=t("Game company")))  # i18n: ignore — fallback name is also a search query / saved result
    return out


def _company_games(entity: Entity, role: str) -> "tuple[list[Work], bool]":
    """Games where the company holds ``role`` (developer/publisher) — two-step via
    involved_companies so the role boolean is checked on the same record.
    Raises CatalogError when either step fails; a company with more than one
    page of credits gets a WorkList that says only the first page was read."""
    inv = _request("involved_companies",
                   f"fields game; where company = {int(entity.id)} & {role} = true; limit {_LIMIT};")  # i18n: ignore — service query/protocol, never interface text
    ids = list(dict.fromkeys(r.get("game") for r in inv if r.get("game")))
    if not ids:
        return [], False
    ids_csv = ",".join(str(i) for i in ids[:_LIMIT])
    games = _request("games",
                     f"fields name,first_release_date; where id = ({ids_csv}); "
                     f"sort total_rating_count desc; limit {_LIMIT};")  # i18n: ignore — service query/protocol, never interface text
    works = WorkList(service=SERVICE, read=len(inv), capped=len(inv) >= _LIMIT)
    for g in games:
        name = g.get("name")
        if not name:
            continue
        ts = g.get("first_release_date")
        year = time.gmtime(ts).tm_year if ts else None
        works.append(Work(title=name, alt_titles=(), year=year, subtitle=str(year) if year else ""))
    return works, False


def developer_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _company_games(entity, "developer")


def publisher_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _company_games(entity, "publisher")


def test_credentials(client_id: str, client_secret: str) -> "tuple[bool | None, str]":
    """Validate Twitch/IGDB creds: get a token, then a trivial IGDB query."""
    tok = _get_token(client_id, client_secret)
    if not tok:
        return False, t("couldn't get a Twitch token — check Client ID and Secret")
    try:
        resp = requests.post(f"{_API}/games", data=b"fields id; limit 1;", headers={
            "Client-ID": client_id, "Authorization": f"Bearer {tok}", "Accept": "application/json",  # i18n: ignore — service query/protocol, never interface text
        }, timeout=10)
    except requests.RequestException as exc:
        return None, t("couldn't reach IGDB ({error})", error=exc)
    if resp.status_code == 200:
        return True, t("IGDB credentials valid")
    if resp.status_code in (401, 403):
        return False, t("rejected by IGDB (Client-ID / token mismatch)")
    return None, t("unexpected response ({status})", status=resp.status_code)
