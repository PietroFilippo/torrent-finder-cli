"""Catalog identification and alternate names, separate from release search."""

# i18n: converted
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import re
import threading
import unicodedata

from torrent_finder import credentials
from torrent_finder.i18n import N_, t
from torrent_finder.resolvers import anilist, tmdb, igdb, movies, openlibrary
from torrent_finder.resolvers.failures import UNREACHABLE, CatalogError
from torrent_finder.resolvers.types import Work
from torrent_finder.search_errors import SearchError

MAX_ALIASES = 6
MAX_CATALOG_PAGES = 3
PAGE_SIZE = 12


def distinct_names(names):
    """Each name once, ignoring case, spacing and Unicode compatibility forms.
    Full-width letters become ASCII; others stay, since NFKC would search
    "Ranma ½" as "Ranma 1⁄2", which no release is called."""
    from torrent_finder.result_view import _FULL_WIDTH
    out, seen = [], set()
    for value in names:
        if not isinstance(value, str):
            continue
        value = " ".join(unicodedata.normalize("NFC", value).translate(_FULL_WIDTH).split())
        key = unicodedata.normalize("NFKC", value).casefold()
        if value and key not in seen:
            out.append(value)
            seen.add(key)
    return out


@dataclass(frozen=True)
class TitleMatch:
    catalog: str
    id: str
    work: Work
    note: str = ""


@dataclass(frozen=True)
class Catalog:
    key: str
    label: str
    slugs: tuple[str, ...]
    credential_keys: tuple[str, ...] = ()

    def missing_credentials(self):
        return tuple(k for k in self.credential_keys if not credentials.get_credential(k))


CATALOGS = (
    Catalog("anime", N_("Anime · AniList"), ("anime", "rutracker")),
    Catalog("manga", N_("Manga · AniList"), ("manga", "madokami", "rutracker")),
    Catalog("movies", N_("Movies / Series · TMDB"), ("movies", "rutracker"), ("TMDB_API_KEY",)),
    Catalog("games", N_("Games · IGDB"), ("games", "fitgirl", "online-fix", "rutracker"), ("IGDB_CLIENT_ID", "IGDB_CLIENT_SECRET")),
    Catalog("books", N_("Books · Open Library"), ("books", "rutracker")),
)


def catalogs_for(provider):
    slugs = ({p.slug for p in provider.children if p.slug in provider.selected_slugs}
             if getattr(provider, "is_combined", False) else {provider.slug})
    return [catalog for catalog in CATALOGS if slugs.intersection(catalog.slugs)]


_MEDIA_SEARCH = """
query ($search: String, $type: MediaType, $page: Int) {
  Page(page: $page, perPage: 12) {
    pageInfo { hasNextPage }
    media(search: $search, type: $type, sort: SEARCH_MATCH, isAdult: false) {
      id title { romaji english native } synonyms startDate { year } format
    }
  }
}
"""  # i18n: ignore — service query/protocol, never interface text


def _with_names(work, names):
    names = distinct_names((work.title, *work.alt_titles, *names))
    return replace(work, title=names[0], alt_titles=tuple(names[1:40]))


# Honorific suffixes keep their hyphen in release names ("Kaguya-sama").
_JOINED_HYPHEN = re.compile(r"(?<=[A-Za-z])-(?!(?:sama|kun|chan|san|senpai|sempai|sensei|dono|tan|tachi)\b)"
                            r"(?=[A-Za-z])", re.I)


_alias_lookup = threading.local()  # this thread's last known_aliases() failure


def find_aliases(key, query, limit=3):
    """``known_aliases`` with its failure: ``(names, failure)``.

    ``failure`` is the CatalogError that ended the lookup (a SearchError whose
    text says why: "AniList is rate limiting requests …"), or None when
    AniList answered every request made. The lookup stops at the first failed
    request: trying more spellings against a failing or rate-limited AniList
    would only spend more of its 30 requests a minute. Films and series
    (*key* "movies") are looked up by ``movies.film_names`` instead.
    """
    if key == "movies":
        try:
            return movies.film_names(query, limit), None
        except CatalogError as failure:
            return (), failure
    from torrent_finder.result_view import reduced_title, same_title, short_vowel_spelling, title_starts_with
    for search in dict.fromkeys(filter(None, (query, short_vowel_spelling(query), reduced_title(query)))):
        data = anilist._post(_MEDIA_SEARCH, {"search": search, "type": key.upper(), "page": 1})
        if not isinstance(data, dict):
            return (), anilist.last_error() or CatalogError(anilist.SERVICE, UNREACHABLE)
        nodes = (data.get("Page") or {}).get("media") or []
        for index, node in enumerate(nodes):  # one page; names must match exactly
            title = node.get("title") or {}
            names = [name for name in (title.get("romaji"), title.get("english"), title.get("native"),
                                       *(node.get("synonyms") or [])) if isinstance(name, str)]
            exact = any(same_title(name, query) for name in names)
            prefix = index == 0 and any(isinstance(name, str) and title_starts_with(name, query)
                                        for name in (title.get("romaji"), title.get("english")))
            if exact or prefix:
                return _alias_names(title, node.get("synonyms") or [], query, limit), None
    return (), None


def known_aliases(key, query, limit=3):
    """Other names of the work a query names, for a search that found nothing
    under the typed name: "Yokohama Shopping Log" → ("Yokohama Kaidashi Kikou",),
    "Mahjong Hishoden: Naki no Ryuu" → ("Mahjong Hishouden Naki no Ryuu",
    "Naki no Ryuu"). AniList for anime and manga; TMDB or Wikidata for films
    and series.

    On AniList, up to three requests: the query as typed, with long vowels written short,
    then without the words that may hide a long vowel (AniList matches its own
    spelling only: "Yusha" doesn't find "Yuusha"). A work counts when one of the
    first matches lists the query as a title or synonym (ignoring long vowels
    and hyphens), or when the top match's title starts with the query (at least
    two words). () when nothing qualifies or the catalog fails; a failure stops
    the lookup at once, and ``last_failure()`` then says why.
    """
    names, failure = find_aliases(key, query, limit)
    _alias_lookup.failure = failure
    return names


def last_failure():
    """Why this thread's last ``known_aliases`` call found nothing because
    the catalog failed: the CatalogError, or None when it answered."""
    return getattr(_alias_lookup, "failure", None)


def _alias_names(title, synonyms, query, limit):
    """Search names for a matched work: the romaji title as releases write it
    ("Hishou-den" → "Hishouden"), the English title, and synonyms that are part
    of the romaji title, the short names people use ("Naki no Ryuu")."""
    from torrent_finder.result_view import contains_title, same_spelling, words
    romaji = _JOINED_HYPHEN.sub("", title.get("romaji") or "")
    candidates = [romaji, title.get("english") or ""]
    candidates += [synonym for synonym in synonyms if isinstance(synonym, str) and len(words(synonym)) >= 2
                   and romaji and contains_title(romaji, synonym)]
    names = []
    for name in candidates:
        # Another spelling of the typed name counts: "Hishouden" for "Hishoden".
        if (name and re.search(r"[A-Za-z]", name) and not same_spelling(name, query)
                and not any(same_spelling(name, kept) for kept in names)):
            names.append(name)
    return tuple(names[:limit])


def search_titles(catalog, query, page=1):
    """One user-requested page; unavailable catalogs are never an empty match."""
    if page < 1 or page > MAX_CATALOG_PAGES:
        raise ValueError(t("Catalog page outside the bounded range"))
    missing = catalog.missing_credentials()
    if missing:
        raise SearchError(t("Configure {credentials} in Credentials to use this catalog.", credentials=", ".join(missing)))
    key = catalog.key
    if key in {"anime", "manga"}:
        data = anilist._post(_MEDIA_SEARCH, {"search": query, "type": key.upper(), "page": page})
        if data is None or not isinstance(data.get("Page"), dict):
            raise SearchError(t("AniList is unavailable or rejected this request. Try again later."))
        result = data["Page"]
        matches = []
        for node in result.get("media") or []:
            if not node.get("id"):
                continue
            work = _with_names(anilist._node_to_work(node),
                               [(node.get("title") or {}).get("native"), *(node.get("synonyms") or [])])
            matches.append(TitleMatch(key, str(node["id"]), work))
        return matches, bool((result.get("pageInfo") or {}).get("hasNextPage")) and page < MAX_CATALOG_PAGES
    if key == "movies":
        data = tmdb._get("/search/multi", {"query": query, "page": page, "include_adult": "false"})
        if data is None:
            raise SearchError(t("TMDB request failed. Check Credentials or try again later."))
        matches = [TitleMatch(key, f"{row['media_type']}/{row['id']}", tmdb._credit_to_work(row))
                   for row in data.get("results", []) if row.get("media_type") in {"movie", "tv"} and row.get("id")]
        return matches, page < min(MAX_CATALOG_PAGES, data.get("total_pages", 1))
    if key == "games":
        data = igdb._post("games", f'search "{igdb._esc(query)}"; fields name,alternative_names.name,first_release_date,platforms.name,version_title; limit {PAGE_SIZE}; offset {(page - 1) * PAGE_SIZE};')  # i18n: ignore — service query/protocol, never interface text
        if data is None:
            raise SearchError(t("IGDB request failed. Check Credentials or try again later."))
        matches = []
        for row in data:
            if not row.get("id") or not row.get("name"):
                continue
            stamp = row.get("first_release_date")
            year = datetime.fromtimestamp(stamp, timezone.utc).year if isinstance(stamp, (int, float)) else None
            detail = " · ".join(filter(None, [str(year or ""), row.get("version_title", ""),
                                             ", ".join(p.get("name", "") for p in row.get("platforms", []))]))
            work = _with_names(Work(row["name"], year=year, subtitle=detail),
                               [a.get("name") for a in row.get("alternative_names", [])])
            matches.append(TitleMatch(key, str(row["id"]), work))
        return matches, len(data) == PAGE_SIZE and page < MAX_CATALOG_PAGES
    if key == "books":
        data = openlibrary._get("/search.json", {"title": query, "page": page, "limit": PAGE_SIZE,
            "fields": "key,title,first_publish_year,author_name"})
        if data is None:
            raise SearchError(t("Open Library request failed. Try again later."))
        matches = []
        for row in data.get("docs", []):
            if not re.fullmatch(r"/works/OL\d+W", row.get("key", "")) or not row.get("title"):
                continue
            year = row.get("first_publish_year")
            detail = " · ".join(filter(None, [str(year or ""), ", ".join(row.get("author_name", [])[:3])]))
            matches.append(TitleMatch(key, row["key"], Work(row["title"], year=year, subtitle=detail,
                                                            authors=tuple(row.get("author_name", [])[:3]))))
        total = data.get("numFound", data.get("num_found", 0))
        return matches, page * PAGE_SIZE < total and page < MAX_CATALOG_PAGES
    raise ValueError(t("Unknown title catalog"))


def resolve_names(match):
    """Fetch extra names only for the chosen work, never all candidates."""
    if match.catalog == "movies":
        data = tmdb._get(f"/{match.id}/alternative_titles")
        if data is None:
            return replace(match, note=t("Alternative titles could not be fetched; primary/original names are still available."))
        rows = data.get("titles", data.get("results", []))
        # Keep Portuguese/English names accessible ahead of dozens of others.
        rows = sorted(rows, key=lambda r: r.get("iso_3166_1") not in {"BR", "PT", "US", "GB"})
        return replace(match, work=_with_names(match.work, [r.get("title") for r in rows]))
    if match.catalog == "books":
        data = openlibrary._get(match.id + ".json")
        if data is None:
            return replace(match, note=t("Additional names could not be fetched; the catalog title is still available."))
        return replace(match, work=_with_names(match.work, data.get("alternative_titles") or []))
    return match
