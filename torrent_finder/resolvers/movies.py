"""Movies & Series creator resolver — dispatches per request.

Uses TMDB (richer data) when a ``TMDB_API_KEY`` is configured, otherwise the
keyless Wikidata fallback. This keeps the Movies & Series director/studio facets
**always available** — a TMDB key is an optional quality upgrade, not a gate.

The key is stable within a single creator flow (the Credentials menu isn't
reachable mid-flow), so ``search`` and ``works`` for one journey always hit the
same backend — the Entity id produced by one is consumed by the same one.
"""

# i18n: converted

import re

from torrent_finder import credentials
from torrent_finder.resolvers import tmdb, wikidata
from torrent_finder.resolvers.failures import CatalogError


def _use_tmdb() -> bool:
    return bool(credentials.get_credential("TMDB_API_KEY"))


def film_names(query: str, limit: int = 3) -> "tuple[str, ...]":
    """Other names of the film or series *query* names, original title first:
    "Memories of Prison 1984" → ("Memórias do Cárcere", …).

    Rare films are often shared only under their original title. A year typed
    after the title tells films with the same title apart. TMDB, when its key is
    saved, knows more obscure films; what it lacks, or a failure there, goes to
    Wikidata. () when neither knows the film; a CatalogError when neither answered.
    """
    match = re.search(r"\s\(?((?:19|20)\d{2})\)?$", query)
    title, year = (query[:match.start()].strip(), int(match.group(1))) if match else (query, None)
    if _use_tmdb():
        try:
            if names := tmdb.film_names(title, year, limit):
                return names
        except CatalogError:
            pass  # Wikidata may still know it
    return wikidata.film_names(title, year, limit)


def director_search(name):
    return tmdb.person_search(name) if _use_tmdb() else wikidata.person_search(name)


def director_works(entity, page=1):
    return (tmdb.director_works(entity, page) if _use_tmdb()
            else wikidata.director_works(entity, page))


def studio_search(name):
    return tmdb.company_search(name) if _use_tmdb() else wikidata.company_search(name)


def studio_works(entity, page=1):
    return (tmdb.company_works(entity, page) if _use_tmdb()
            else wikidata.company_works(entity, page))
