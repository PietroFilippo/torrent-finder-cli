"""Movie torrent provider — searches video/movie categories."""

# i18n: converted
import re
from typing import Iterator

import requests

from torrent_finder import open_books, open_films
from torrent_finder.filters import FilterConfig, FilterPreset, whole_words
from torrent_finder.i18n import N_, t
from torrent_finder.language_tags import has_brazilian_audio, has_portuguese_subtitles
from torrent_finder.providers.base import _MAX_QUERY_EXPANSIONS, BaseProvider, SearchEngine
from torrent_finder.result_view import movie_title_score, split_release_tags
from torrent_finder.search_diagnostics import failure_mark, forget_failures, record_failure
from torrent_finder.search_result import SearchResult
from torrent_finder.search_control import SharedResults, search_request
from torrent_finder.resolvers import CreatorFacet, movies


# The YTS API (v2), current host first. yts.gg now redirects to yts.pw, whose
# answers announce the move to movies-api.accel.li. torrent_info uses these too.
YTS_API_BASES = (
    "https://movies-api.accel.li/api/v2/",
    "https://yts.pw/api/v2/",
)


# "Dune 1080p" is also searched as "Dune", the same search on archive.org: asked once.
_archive_films = SharedResults(30.0)
_YEARS = re.compile(r"\b(?:19|20)\d{2}\b")


def yts_movies(payload) -> list[dict] | None:
    """The movie list of a YTS API answer: [] for a genuine "no movies"
    (``status: ok``, ``movie_count: 0`` and no list), None when *payload*
    isn't a successful API answer at all."""
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    found = data.get("movies")
    if isinstance(found, list):
        return found
    if found is None and data.get("movie_count") == 0:
        return []
    return None


def _fetch_yts_movies(query: str) -> list[dict]:
    """Movies YTS lists for *query*, asking the next host only when one fails.

    A network or HTTP failure is recorded as it happens; an answer that isn't
    the API (an HTML page, ``status`` other than "ok") is recorded once every
    host has failed. A host that answers forgets the earlier hosts' failures.
    """
    mark = failure_mark()
    not_api = False
    for base in YTS_API_BASES:
        try:
            response = search_request(requests.get,
                base + "list_movies.json",
                params={"query_term": query, "limit": 50},
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            response.raise_for_status()
            payload = response.json()
        except ValueError:  # first: requests' JSONDecodeError is a RequestException too
            not_api = True
            continue
        except requests.RequestException:
            continue  # recorded by search_request, or an HTTP status observed there
        found = yts_movies(payload)
        if found is None:
            not_api = True
            continue
        forget_failures(mark)
        return found
    if not_api:
        record_failure(message=t("YTS answered with a page that is not its API; its address may have moved."))
    return []


class MovieProvider(BaseProvider):
    name = N_("Movies & Series")
    slug = "movies"
    cli_aliases = ("movie",)
    icon = "🎬"
    # Movies, DVD movies, TV, HD movies/TV, and 3D movies.
    categories = [201, 202, 205, 207, 208, 209]
    # Apibay's cat=0 search can falsely return no results for movie titles.
    # Restore the category requests used before commit 5d895da9 as fallback.
    apibay_fallback_categories = (201, 207)
    # Knaben's normalized TV + Movies parent categories.
    knaben_categories = (2_000_000, 3_000_000)
    torznab_categories = (2000, 5000)  # Movies, TV
    solidtorrents_category = "Movie"  # i18n: ignore — service/engine identity, including external category values
    nyaa_category = "4_1"  # Live Action - English-translated (J-dramas, Asian films/TV)
    # Rank the requested film above sequels, remakes and franchise bundles.
    prefer_title_matches = True
    # Rare films: ask RuTracker's listings when nothing alive has the title, and
    # search the original title when nothing has the typed one.
    backs_up_with_rutracker = True
    auto_needs_relevant_rows = True
    looks_up_aliases = True
    alias_catalog = "movies"
    aliases_by_year = True
    broad = True  # Knaben's TV category includes anime

    supports_subtitles = True
    supports_episode_picker = True

    presets = [
        FilterPreset(N_("720p"), FilterConfig(quality=["720p"])),
        FilterPreset(N_("1080p"), FilterConfig(quality=["1080p"])),
        FilterPreset(N_("4K / 2160p"), FilterConfig(quality=["2160p", "4k"])),
        FilterPreset(N_("With Subtitles"), FilterConfig(
            include_regex=whole_words(r"[a-z]{0,6}subs", r"(?:e|m|multi|eng)?sub(?:bed|titles?|titled)?", "srt"))),
        FilterPreset(N_("x265 / HEVC"), FilterConfig(include_keywords=["x265", "hevc"], include_regex=r"h[ ._-]?265")),
        FilterPreset(N_("HDR"), FilterConfig(
            include_regex=whole_words(r"hdr(?:10)?(?:\+|p|plus)?", r"dolby[ ._-]?vision", "dovi", "dv"))),  # i18n: ignore — release-name match data
        FilterPreset(N_("Remux"), FilterConfig(include_keywords=["remux"])),
        FilterPreset(N_("Trusted Uploaders"), FilterConfig(include_keywords=[
            "yify", "yts", "rarbg", "fgt", "sparks",
            "qxr", "tgx", "anoxmous", "etrg", "mkvcage", "galaxyrg", "galaxytv",
        ], include_regex=whole_words("evo"))),
        FilterPreset(
            N_("Dublado (PT-BR)"),
            FilterConfig(name_predicate=has_brazilian_audio),
            query_terms=("pt-br", "dublado"),
            require_engines=("Knaben", "SolidTorrents"),  # i18n: ignore — service/engine identity, including external category values
            description=(
                N_("Explicit PT-BR audio tags only; generic Portuguese/subtitles do not qualify. "
                "Also searches pt-br/dublado with Knaben + SolidTorrents, even if saved Off.")
            ),
        ),
        FilterPreset(
            N_("Legendado (PT subs)"),
            FilterConfig(name_predicate=has_portuguese_subtitles),
            query_terms=("legendado",),
            require_engines=("Knaben", "SolidTorrents"),  # i18n: ignore — service/engine identity, including external category values
            description=(
                N_("Portuguese subtitle tags; audio language alone is not enough. "
                "Also searches legendado with Knaben + SolidTorrents, even if saved Off.")
            ),
        ),
    ]

    # Search by creator. Always available: uses the keyless Wikidata fallback by
    # default, and richer TMDB data when a TMDB_API_KEY is configured (see
    # resolvers/movies.py). Director = films + TV; Studio = a company's films.
    creator_facets = [
        CreatorFacet(
            key="director", label=N_("Director"), icon="🎬",
            search_entities=movies.director_search,
            list_works=movies.director_works,
            note=N_("Find a director's films & shows, then search each title. "
                 "Add a TMDB key (Credentials) for richer results."),
        ),
        CreatorFacet(
            key="studio", label=N_("Studio"), icon="🏢",
            search_entities=movies.studio_search,
            list_works=movies.studio_works,
            note=N_("Find a studio/company's films, then search each title. "
                 "Add a TMDB key (Credentials) for richer results."),
        ),
    ]

    def title_relevance(self, row, query: str, authors: tuple = ()) -> int:
        return movie_title_score(row.name, query)

    def names_work(self, row, title: str, query: str) -> bool:
        """A title match. With a year typed, the row's year must be that one, give
        or take one, and a row without a year must be the exact title: neither the
        1978 "The Deer Hunter" nor "The Deer Hunter 1080p" is "The Deer 1974". Of
        several typed years the last is the release: "2001 A Space Odyssey 1968"."""
        score = self.title_relevance(row, title)
        *titled, typed = map(int, _YEARS.findall(query) or [0])
        listed = [year for year in map(int, _YEARS.findall(row.name)) if year not in titled]
        if not typed or not listed:
            return score >= (3 if typed else 1)
        return score >= 1 and any(abs(typed - year) <= 1 for year in listed)

    def settles(self, row, title: str, query: str) -> bool:
        """The right film, with someone sharing it. The Archive's copy doesn't
        count: a torrent of it is worth asking RuTracker for."""
        return self.names_work(row, title, query) and row.seeders > 0

    def ends_lookup(self, row) -> bool:
        return row.source != open_books.ARCHIVE  # likewise for a torrent under the original title

    def expand_queries(self, query: str) -> list[str]:
        """Also search the bare title when release tags were typed with it:
        sources often find nothing for "Finding Nemo pt-br" or "... 1080p"."""
        queries = super().expand_queries(query)
        title, tags = split_release_tags(query)
        if tags and title not in queries:
            queries.insert(1, title)
        return queries[:_MAX_QUERY_EXPANSIONS]

    def _init_engines(self) -> list[SearchEngine]:
        """APIBay, Nyaa, Knaben and the Internet Archive on, noisier engines manually off."""
        return [
            SearchEngine("Apibay", "🏴‍☠️", self._search_apibay, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine(
                "Knaben", "🧭", self._search_knaben,  # i18n: ignore — service/engine identity, including external category values
                enabled=True, emergency_fallback=True,
            ),
            SearchEngine("Nyaa", "🍙", self._search_nyaa, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine(open_books.ARCHIVE, "🏺", self._search_archive, enabled=True,
                         browse_fn=open_films.browser_search_url,
                         description=N_("Films on archive.org, from its film collections and its users' uploads. "
                                        "They download directly, often as large full-quality files.")),
            SearchEngine("YTS", "🎥", self._search_yts, enabled=False),
            SearchEngine(
                "SolidTorrents", "🔗", self._search_solidtorrents,  # i18n: ignore — service/engine identity, including external category values
                enabled=False,
            ),
        ]

    def _search_archive(self, query: str) -> list[SearchResult]:
        return _archive_films.run(split_release_tags(query)[0], open_films.search)

    def _search_yts(self, query: str) -> list[SearchResult]:
        """Search the current YTS API, falling back to its prior API host."""
        results: list[SearchResult] = []
        for movie in _fetch_yts_movies(query):
            title = movie.get("title_long", "Unknown")
            for torrent in movie.get("torrents") or []:
                quality = torrent.get("quality", "")
                torrent_type = torrent.get("type", "")
                results.append(SearchResult(
                    name=f"{title} [{quality} {torrent_type}]",
                    info_hash=torrent.get("hash", "").lower(),
                    seeders=torrent.get("seeds", 0),
                    leechers=torrent.get("peers", 0),
                    size=torrent.get("size_bytes", 0),
                    source="YTS",
                    page_url=movie.get("url", ""),
                    uploaded_at=torrent.get("date_uploaded_unix", 0),
                    # The info screen asks YTS for this movie by id; the
                    # row's name ("Dune (1984) [2160p bluray]") finds nothing.
                    extra={"yts_id": movie.get("id")} if movie.get("id") else {},
                ))
        return results

    def _apibay_retry_queries(self, query: str) -> Iterator[str]:
        yield from super()._apibay_retry_queries(query)

        query_key = " ".join(query.casefold().split())
        # This lookup runs inside Apibay's attempt: YTS being down or moved
        # must not make Apibay's answer look failed.
        mark = failure_mark()
        found = _fetch_yts_movies(query)
        forget_failures(mark)
        for movie in found:
            title = str(movie.get("title", "")).strip()
            if " ".join(title.casefold().split()) != query_key:
                continue
            year = movie.get("year")
            if year:
                yield f"{query.strip()} {year}"
            return
