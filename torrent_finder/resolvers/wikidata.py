"""Wikidata resolver — keyless Movies & Series director + studio fallback.

Used when no TMDB key is configured (TMDB gives richer data when a key is set;
`resolvers/movies.py` does the dispatch). Queries the public Wikidata Query
Service (SPARQL, no key — but a descriptive User-Agent is required by policy).
Lower coverage/quality than TMDB, but needs no account.

Director = films/series whose director (P57) is the person.
Studio   = films whose production company (P272) is the company.
A film's other names (``film_names``) come from Wikidata's ordinary API instead:
its search finds the title in any language in about a second, where the query
service took over twenty.
Both eager (one capped SPARQL query, newest first: a longer filmography says
so); the name search filters to real directors/companies via FILTER EXISTS so
it doesn't surface random same-named items. A failed query raises a
CatalogError saying why.
"""

# i18n: converted

import re

import requests

from torrent_finder.resolvers.failures import BAD_RESPONSE, CatalogError, WorkList, from_exception
from torrent_finder.resolvers.types import Entity, Work

_SPARQL = "https://query.wikidata.org/sparql"
SERVICE = "Wikidata"  # i18n: ignore — service/engine identity, including external category values
_UA = "torrent-finder-cli/1.0 (creator search; https://github.com/PietroFilippo/movie-finder-cli)"  # i18n: ignore — service query/protocol, never interface text
_WORKS_LIMIT = 300
_QID_RE = re.compile(r"Q\d+")

# mwapi EntitySearch finds candidates by name; FILTER EXISTS keeps only those
# that actually directed a film (P57) / produced one (P272).
_SEARCH_Q = """
SELECT ?item ?itemLabel ?desc WHERE {
  SERVICE wikibase:mwapi {
    bd:serviceParam wikibase:endpoint "www.wikidata.org" .
    bd:serviceParam wikibase:api "EntitySearch" .
    bd:serviceParam mwapi:search "__SEARCH__" .
    bd:serviceParam mwapi:language "en" .
    ?item wikibase:apiOutputItem mwapi:item .
  }
  FILTER EXISTS { ?f wdt:__PROP__ ?item . }
  ?item rdfs:label ?itemLabel . FILTER(LANG(?itemLabel) = "en")
  OPTIONAL { ?item schema:description ?desc . FILTER(LANG(?desc) = "en") }
}
LIMIT 10
"""  # i18n: ignore — service query/protocol, never interface text

_WORKS_Q = """
SELECT ?film ?label (MIN(?yr) AS ?year) WHERE {
  ?film wdt:__PROP__ wd:__QID__ .
  ?film rdfs:label ?label . FILTER(LANG(?label) = "en")
  OPTIONAL { ?film wdt:P577 ?date . BIND(YEAR(?date) AS ?yr) }
}
GROUP BY ?film ?label
ORDER BY DESC(?year)
LIMIT __LIMIT__
"""  # i18n: ignore — service query/protocol, never interface text


def _query(query: str) -> dict:
    """Run a SPARQL query and return its JSON; raise CatalogError saying why not."""
    try:
        resp = requests.get(
            _SPARQL,
            params={"query": query, "format": "json"},
            headers={"Accept": "application/sparql-results+json", "User-Agent": _UA},
            timeout=20,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as error:
        raise from_exception(SERVICE, error) from error
    if not isinstance(payload, dict):
        raise CatalogError(SERVICE, BAD_RESPONSE)
    return payload


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _search(name: str, prop: str) -> "list[Entity]":
    data = _query(_SEARCH_Q.replace("__SEARCH__", _esc(name)).replace("__PROP__", prop))
    out: list[Entity] = []
    seen: set = set()
    for b in (data.get("results") or {}).get("bindings") or []:
        qid = (b.get("item") or {}).get("value", "").rsplit("/", 1)[-1]
        if not qid or qid in seen:
            continue
        seen.add(qid)
        out.append(Entity(
            id=qid,
            name=(b.get("itemLabel") or {}).get("value") or qid,
            detail=(b.get("desc") or {}).get("value", ""),
        ))
    return out


def _works(entity: Entity, prop: str) -> "tuple[list[Work], bool]":
    if not _QID_RE.fullmatch(entity.id or ""):
        return [], False
    # One row past the limit tells a filmography of exactly 300 from a longer one.
    query = (_WORKS_Q.replace("__PROP__", prop)
             .replace("__QID__", entity.id)
             .replace("__LIMIT__", str(_WORKS_LIMIT + 1)))
    data = _query(query)
    bindings = (data.get("results") or {}).get("bindings") or []
    capped = len(bindings) > _WORKS_LIMIT
    bindings = bindings[:_WORKS_LIMIT]
    works = WorkList(service=SERVICE, read=len(bindings), capped=capped, newest=True)
    for b in bindings:
        label = (b.get("label") or {}).get("value")
        if not label:
            continue
        yr = (b.get("year") or {}).get("value", "")
        year = int(yr) if yr.lstrip("-").isdigit() else None
        works.append(Work(title=label, alt_titles=(), year=year,
                         subtitle=str(year) if year else ""))
    return works, False


# --- A film's or series' other names ----------------------------------------

_API = "https://www.wikidata.org/w/api.php"
# Film, feature, silent, television, short and documentary film, animated film and
# feature, anime film; television series, miniseries and series episode.
_SCREEN_WORKS = "|".join(f"P31={kind}" for kind in (
    "Q11424", "Q24869", "Q226730", "Q506240", "Q24862", "Q93204", "Q202866", "Q29168811", "Q20650540",
    "Q5398426", "Q1259759", "Q21191270"))
_FILM_CANDIDATES = 6
_ENGLISH = ("en", "mul", "en-gb", "en-us")  # "mul" is Wikidata's name for every language


def _api(**params) -> dict:
    """One answer of Wikidata's API; raise CatalogError saying why not."""
    try:
        resp = requests.get(_API, params={**params, "format": "json"}, headers={"User-Agent": _UA}, timeout=10)
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as error:
        raise from_exception(SERVICE, error) from error
    if not isinstance(payload, dict) or "error" in payload:
        raise CatalogError(SERVICE, BAD_RESPONSE)
    return payload


def _claims(entity: dict, prop: str) -> list:
    """The values of one property, without its "unknown" and "none" ones."""
    snaks = [claim.get("mainsnak") or {} for claim in (entity.get("claims") or {}).get(prop) or []]
    return [snak["datavalue"]["value"] for snak in snaks if (snak.get("datavalue") or {}).get("value")]


def film_names(title: str, year: "int | None" = None, limit: int = 3) -> "tuple[str, ...]":
    """Other names of a film or series (see ``movies.film_names``). It counts
    when one of its names, in any language, is *title*, and *year*, if given, is
    a release year, give or take one. () when Wikidata knows no such film.
    """
    from torrent_finder.result_view import other_names, same_title
    # Only words: a colon or a quote would be search syntax.
    text = " ".join(re.sub(r"[^\w'\s]|_", " ", title.replace("’", "'")).casefold().split())
    if not text:
        return ()
    found = _api(action="query", list="search", srlimit=_FILM_CANDIDATES, srprop="",
                 srsearch=f"{text} haswbstatement:{_SCREEN_WORKS}")  # i18n: ignore — query syntax
    ids = [row["title"] for row in (found.get("query") or {}).get("search") or [] if _QID_RE.fullmatch(row.get("title", ""))]
    if not ids:
        return ()
    entities = _api(action="wbgetentities", ids="|".join(ids), props="labels|aliases|claims").get("entities") or {}
    nickname: "tuple[str, ...]" = ()
    for entity in (entities.get(qid) or {} for qid in ids):
        labels = {code: label["value"] for code, label in (entity.get("labels") or {}).items()}
        aliases = {code: [alias["value"] for alias in rows] for code, rows in (entity.get("aliases") or {}).items()}
        # A few titles carry a page section: "麻雀放浪記#映画 麻雀放浪記".
        originals = [value["text"].split("#")[0].strip() for value in _claims(entity, "P1476") if value.get("text")]
        by_title = any(same_title(name, title) for name in (*originals, *labels.values()))
        if not by_title and (nickname or not any(same_title(name, title) for rows in aliases.values() for name in rows)):
            continue
        years = {int(value["time"][1:5]) for value in _claims(entity, "P577") if value.get("time", "")[1:5].isdigit()}
        if year and years and not any(abs(year - released) <= 1 for released in years):
            continue
        english = [labels[code] for code in _ENGLISH if code in labels]
        english += [name for code in _ENGLISH for name in aliases.get(code, ())]
        names = other_names([*originals, *english], title, limit)
        if by_title:
            return names
        nickname = names  # "Money Heist" is also what some call its Korean remake
    return nickname


# --- Facet entry points (mirror the tmdb resolver's signatures) -------------

def person_search(name: str) -> "list[Entity] | None":
    return _search(name, "P57")


def director_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _works(entity, "P57")


def company_search(name: str) -> "list[Entity] | None":
    return _search(name, "P272")


def company_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _works(entity, "P272")


# --- Games (P178 developer, P123 publisher) — same generic helpers ----------

def developer_search(name: str) -> "list[Entity] | None":
    return _search(name, "P178")


def developer_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _works(entity, "P178")


def publisher_search(name: str) -> "list[Entity] | None":
    return _search(name, "P123")


def publisher_works(entity: Entity, page: int = 1) -> "tuple[list[Work], bool]":
    if page != 1:
        return [], False
    return _works(entity, "P123")
