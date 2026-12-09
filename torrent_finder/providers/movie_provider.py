"""Movie torrent provider — searches video/movie categories."""

# i18n: converted
from typing import Iterator

import requests

from torrent_finder.filters import FilterConfig, FilterPreset
from torrent_finder.i18n import N_
from torrent_finder.language_tags import has_brazilian_audio, has_portuguese_subtitles
from torrent_finder.providers.base import _MAX_QUERY_EXPANSIONS, BaseProvider, SearchEngine
from torrent_finder.result_view import movie_title_score, split_release_tags
from torrent_finder.search_result import SearchResult
from torrent_finder.search_control import search_request
from torrent_finder.resolvers import CreatorFacet, movies


_YTS_API_URLS = (
    "https://movies-api.accel.li/api/v2/list_movies.json",
    "https://yts.gg/api/v2/list_movies.json",
)

def _fetch_yts_movies(query: str) -> list[dict]:
    for api_url in _YTS_API_URLS:
        try:
            response = search_request(requests.get,
                api_url,
                params={"query_term": query, "limit": 50},
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            movies = data.get("movies") if isinstance(data, dict) else None
            if (
                isinstance(payload, dict)
                and payload.get("status") == "ok"
                and isinstance(movies, list)
            ):
                return movies
        except (requests.RequestException, ValueError):
            continue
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
    broad = True  # Knaben's TV category includes anime

    supports_subtitles = True
    supports_episode_picker = True

    presets = [
        FilterPreset(N_("720p"), FilterConfig(quality=["720p"])),
        FilterPreset(N_("1080p"), FilterConfig(quality=["1080p"])),
        FilterPreset(N_("4K / 2160p"), FilterConfig(quality=["2160p", "4k"])),
        FilterPreset(N_("With Subtitles"), FilterConfig(include_keywords=["sub", "srt"])),
        FilterPreset(N_("x265 / HEVC"), FilterConfig(include_keywords=["x265", "hevc"])),
        FilterPreset(N_("HDR"), FilterConfig(include_keywords=["hdr", "dolby vision", "dv"])),  # i18n: ignore — literal service or release-name match data
        FilterPreset(N_("Remux"), FilterConfig(include_keywords=["remux"])),
        FilterPreset(N_("Trusted Uploaders"), FilterConfig(include_keywords=[
            "yify", "yts", "rarbg", "fgt", "sparks", "evo",
            "qxr", "tgx", "anoxmous", "etrg", "mkvcage", "galaxy",
        ])),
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

    def expand_queries(self, query: str) -> list[str]:
        """Also search the bare title when release tags were typed with it:
        sources often find nothing for "Finding Nemo pt-br" or "... 1080p"."""
        queries = super().expand_queries(query)
        title, tags = split_release_tags(query)
        if tags and title not in queries:
            queries.insert(1, title)
        return queries[:_MAX_QUERY_EXPANSIONS]

    def _init_engines(self) -> list[SearchEngine]:
        """APIBay, Nyaa and Knaben on, noisier engines manually off."""
        return [
            SearchEngine("Apibay", "🏴‍☠️", self._search_apibay, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine(
                "Knaben", "🧭", self._search_knaben,  # i18n: ignore — service/engine identity, including external category values
                enabled=True, emergency_fallback=True,
            ),
            SearchEngine("Nyaa", "🍙", self._search_nyaa, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine("YTS", "🎥", self._search_yts, enabled=False),
            SearchEngine(
                "SolidTorrents", "🔗", self._search_solidtorrents,  # i18n: ignore — service/engine identity, including external category values
                enabled=False,
            ),
        ]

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
                ))
        return results

    def _apibay_retry_queries(self, query: str) -> Iterator[str]:
        yield from super()._apibay_retry_queries(query)

        query_key = " ".join(query.casefold().split())
        for movie in _fetch_yts_movies(query):
            title = str(movie.get("title", "")).strip()
            if " ".join(title.casefold().split()) != query_key:
                continue
            year = movie.get("year")
            if year:
                yield f"{query.strip()} {year}"
            return
