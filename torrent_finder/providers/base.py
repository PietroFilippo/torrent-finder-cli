"""Abstract base class for torrent search providers."""

# i18n: converted
from abc import ABC

import re
import xml.etree.ElementTree as ET
import unicodedata
from dataclasses import dataclass
from html import unescape
from typing import Callable, Iterator
from urllib.parse import quote, quote_plus, urlencode

import requests

from torrent_finder import apibay_cache, knaben
from torrent_finder.constants import API_URL
from torrent_finder.filters import FilterConfig, FilterPreset, apply_filters, strip_accents
from torrent_finder.i18n import N_, t
from torrent_finder.search_result import SearchResult
from torrent_finder.search_errors import SearchError
from torrent_finder.search_control import Cooldown, SearchInterrupted, search_request
from torrent_finder.search_diagnostics import (
    ACCESS_STATUSES, failure_mark, forget_failures, mark_skipped, record_failure)
from torrent_finder.result_view import _APOSTROPHES, plain_spelling, split_release_tags, title_score

_APIBAY_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}
# One search already costs engines x retries; query expansion multiplies that.
# Keep both bounded so a preset stack stays polite to the indexers.
_MAX_QUERY_EXPANSIONS = 4

_RUTRACKER_BACKUP = N_("RuTracker's torrents in this category, from Knaben's index: no login. Auto asks for them only "
                       "when nothing else matches. Many names are in Russian.")

_FILTER_REASONS = {
    "Name rules": N_("Name rules"),
    "Provider defaults": N_("Provider defaults"),
    "CLI filters": N_("CLI filters"),
    "Shared rules / CLI filters": N_("Shared rules / CLI filters"),
}


# Every provider that searches SolidTorrents shares its rate-limit pause.
_SOLIDTORRENTS_COOLDOWN = Cooldown("SolidTorrents")  # i18n: ignore — service/engine identity, including external category values
# solidtorrents.to redirects to bitsearch.to (and on to bitsearch.eu), same API.
_SOLIDTORRENTS_SITE = "https://bitsearch.to"
_SOLIDTORRENTS_API = _SOLIDTORRENTS_SITE + "/api/v1/search"
# Its numeric categories for each provider's solidtorrents_category (the API
# ignores names): 2 Movies, 3 TV, 4 Anime, 5 Software, 6 Games, 8 Books.
# Movies & Series asks for movies and TV. Unknown names ask without a category.
_SOLIDTORRENTS_CATEGORIES = {
    "Movie": (2, 3),  # i18n: ignore — provider setting values
    "Anime": (4,),  # i18n: ignore — provider setting values
    "Apps": (5,),  # i18n: ignore — provider setting values
    "Game": (6,),  # i18n: ignore — provider setting values
    "eBook": (8,),  # i18n: ignore — provider setting values
}
_SOLIDTORRENTS_ADULT = 9  # never requested; dropped from uncategorized answers

# What may join a title to a typed preset word: "Photoshop for mac", "Berserk em português".
_TYPED_LINKS = {"for", "in", "para", "em", "en"}

_APIBAY_FALLBACK_IGNORED = {
    "a",
    "an",
    "and",
    "at",
    "film",
    "for",
    "in",
    "movie",
    "of",
    "on",
    "or",
    "part",
    "the",
    "to",
}


def filter_reason_label(reason: str) -> str:
    """Display an existing diagnostic reason without changing its stored value."""
    if reason.startswith("Require "):
        name = reason[len("Require "):]
        return t("Require {name}", name=t(name))
    return t(_FILTER_REASONS[reason]) if reason in _FILTER_REASONS else reason


def _apibay_title_case(query: str) -> str:
    """Return a stable title-cased spelling, including all-uppercase input."""
    return " ".join(word.capitalize() for word in query.casefold().split())


def _apibay_reads(query: str) -> bool:
    """Whether APIBay can search *query*. It ignores letters outside the Latin
    and Cyrillic alphabets and answers what is left: "七人の侍 1954" gave any 1954
    film, and an all-Japanese title the day's 100 most popular torrents, which
    looked like results (checked 2026-12-23)."""
    letters = re.findall(r"[^\W\d_]", query)
    return not letters or any(unicodedata.name(letter, "").startswith(("LATIN", "CYRILLIC")) for letter in letters)


def _apibay_fallback_query(query: str) -> str | None:
    """Return one conservative retry for Apibay's brittle phrase search, or
    None for a title in another script, whose words these rules can't read."""
    if re.search(r"[^\W\d_]", re.sub(r"[\x00-\x7f]", "", query)):
        return None
    tokens = re.findall(r"[a-z0-9]+", query.casefold())
    if len(tokens) < 2:
        return None

    normalized = [_APIBAY_NUMBER_WORDS.get(token, token) for token in tokens]
    normalized_query = " ".join(normalized)
    canonical_query = " ".join(tokens)
    if (
        normalized_query != canonical_query
        or canonical_query != query.casefold().strip()
    ):
        return normalized_query

    meaningful = [
        token
        for token in normalized
        if token not in _APIBAY_FALLBACK_IGNORED and not token.isdigit()
    ]
    return max(meaningful, key=len) if meaningful else None


@dataclass
class SearchEngine:
    """A search backend with an On, optional Auto, or Off mode."""
    name: str
    icon: str
    search_fn: Callable[[str], list[dict | SearchResult]]
    enabled: bool = True
    emergency_fallback: bool = False
    explicitly_disabled: bool = False
    page_fn: Callable | None = None
    initial_page: int = 0
    # Advice shown when a whole search finds nothing and this engine had no rows.
    empty_hint: Callable[[str], str] | None = None
    # Advice shown when a whole search finds nothing and this engine was not
    # searched (Off, or unavailable): what it would have covered, how to add it.
    off_hint: Callable[[], str] | None = None
    # False while the engine cannot search (e.g. no login saved): it is then
    # treated as Off for that search, quietly, instead of failing every time.
    available: Callable[[], bool] | None = None
    # Not mentioned anywhere while it can't search (Jackett/Prowlarr, ADR-0037).
    hidden: bool = False
    # Shown in Filters & engines while this engine is highlighted.
    description: str = ""
    # The same search on the source's own site, which **o** opens when nothing
    # was found: the site may hold what the app doesn't list.
    browse_fn: Callable[[str], str] | None = None
    # The app gets only part of the site's listings (RuTracker's, from an index):
    # the link is offered beside results too.
    partial: bool = False

    @property
    def available_modes(self) -> tuple[str, ...]:
        """Modes the UI may offer for this engine."""
        return (
            ("on", "auto", "off")
            if self.emergency_fallback
            else ("on", "off")
        )

    @property
    def mode(self) -> str:
        """Return the explicit user-facing engine mode."""
        if self.enabled:
            return "on"
        if self.emergency_fallback and not self.explicitly_disabled:
            return "auto"
        return "off"

    def set_mode(self, mode: str) -> None:
        """Apply an explicit engine mode while preserving fallback capability."""
        normalized = str(mode).casefold()
        if normalized not in self.available_modes:
            raise ValueError(
                t("Unsupported mode {mode!r} for engine {engine!r}", mode=mode, engine=self.name)
            )
        self.enabled = normalized == "on"
        self.explicitly_disabled = normalized == "off"


class BaseProvider(ABC):
    """Base class that all providers inherit from.

    Each provider defines:
      - name: display label (e.g. "Movies")
      - slug: canonical identity used by persistence and the CLI
      - cli_aliases: optional backwards-compatible CLI spellings
      - icon: emoji (e.g. "🎬")
      - categories: list of apibay numeric category IDs to search
    """

    name: str  # display label, free to change
    slug: str  # immutable identity used for persistence keys (history, stats, settings)
    cli_aliases: tuple[str, ...] = ()  # backwards-compatible -t names; slug is always accepted
    icon: str
    categories: list[int]
    apibay_fallback_categories: tuple[int, ...] = ()
    knaben_categories: tuple[int, ...] = ()
    solidtorrents_category: str = "all"
    nyaa_category: str = "1_2"  # Nyaa "c" filter; e.g. "1_2" anime EngSub, "4_1" live-action EngSub

    # Capabilities — gate UI rows in download_method_prompt.
    # Opt-in: subclasses override to True when applicable.
    supports_subtitles: bool = False
    supports_episode_picker: bool = False
    # Opt-out: True by default; set False for non-video providers (e.g. Manga)
    # to hide the "Stream to VLC" section.
    supports_streaming: bool = True

    default_filters: FilterConfig | None = None
    presets: list[FilterPreset] = []

    # Optional "search by creator" facets (director/studio/author/…). Empty
    # disables the by-creator quick action for this provider. Populated by
    # subclasses with resolvers.CreatorFacet instances.
    creator_facets: list = []
    apibay_cache_enabled: bool = True
    prefer_title_matches: bool = False
    # Auto fallbacks also run when On engines returned
    # rows but none matches the title (title_relevance >= relevant_title_score).
    auto_needs_relevant_rows: bool = False
    relevant_title_score: int = 1
    # Nyaa RSS only holds the latest uploads; look up popular matches too when a
    # short title has no exact row (Anime).
    nyaa_title_discovery: bool = False
    # Look up the requested work's authors for plain searches (Books).
    looks_up_authors: bool = False
    # When a search finds nothing matching the title, search the work's other
    # names from its catalog too (Manga, see lookup_aliases). alias_catalog is
    # the catalog: "anime" and "manga" on AniList, "movies" on TMDB or
    # Wikidata; providers sharing one share its lookups.
    looks_up_aliases: bool = False
    alias_catalog: str = ""
    # The lookup gets the year typed after the title: films share titles.
    aliases_by_year: bool = False
    # Its categories also cover other providers' (Movies & Series sees anime
    # through Knaben's TV category). In a combined search, a release found by a
    # more specific provider too is credited to that one.
    broad: bool = False
    # Slugs of providers that, in a search of both, take credit for a row both
    # find: the owners of a site this provider also searches (Manga · General's
    # Madokami engine). Unlike ``broad`` it changes no other overlap.
    defers_to: tuple[str, ...] = ()
    # Words typed after a title that ask for one of this provider's presets for
    # that search ("Berserk português", "Photoshop mac"): preset name -> words,
    # lowercase and without accents. See typed_split.
    typed_presets: dict = {}
    # Also search RuTracker's listings, as Knaben indexes them, in this
    # provider's Knaben categories: an Auto engine for what the others lack
    # (ADR-0037). Knaben marks these rows unverified, so the providers whose
    # downloads are programs leave this off; the RuTracker row searches it all.
    backs_up_with_rutracker: bool = False
    # Torznab categories (the standard newznab numbers) this provider asks the
    # user's Jackett/Prowlarr feed for, as one more engine that exists only while
    # a feed is saved (torznab.py, ADR-0035). Empty: no such engine.
    torznab_categories: tuple[int, ...] = ()

    # Optional one-line caveat shown when this provider is selected/searched
    # (e.g. Mobile noting it's Android-only). Empty = no note.
    search_note: str = ""
    # When a search finds nothing: (provider slug, advice) pointing at a sibling
    # provider that covers what this one lacks. Left out when that provider was
    # part of the same search. The advice is marked with N_ and drawn with t().
    empty_advice: tuple[tuple[str, str], ...] = ()
    
    def __init__(self):
        from torrent_finder.name_rules import NameRules
        self.name_rules = NameRules()
        self.active_presets: list[FilterPreset] = []
        self.preferred_presets: list[FilterPreset] = []
        self.result_sort = "relevance"
        self.engines: list[SearchEngine] = self._init_engines()
        if self.backs_up_with_rutracker:
            self.engines.append(SearchEngine(
                "RuTracker", "🧲", self._search_rutracker_listing, enabled=False, emergency_fallback=True,  # i18n: ignore — service/engine identity
                browse_fn=knaben.rutracker_search_url, partial=True,
                description=_RUTRACKER_BACKUP))
        if self.torznab_categories:
            from torrent_finder import torznab
            self.engines.append(torznab.category_engine(self.torznab_categories))
        from functools import partial
        for engine in self.engines:
            method = getattr(engine.search_fn, "__name__", "")
            if method == "_search_knaben":
                engine.page_fn = lambda query, page: knaben.search(query, self.knaben_categories, page=page)
                engine.initial_page = 1
            elif method == "_search_rutracker_listing":
                engine.page_fn = lambda query, page: knaben.search(query, self.knaben_categories, page=page,
                                                                   tracker=knaben.RUTRACKER)
                engine.initial_page = 1
            elif method in {"_search_nyaa", "_search_nyaa_raw", "_search_nyaa_other"}:
                # Read the category at call time: profiles can change it later.
                engine.page_fn = partial(self._nyaa_page, method=method)
                # The RSS feed already covers the latest 75 uploads (catalog
                # page 1). Deeper retrieval starts at page 2 in the same order.
                engine.initial_page = 1
            elif method == "_search_apibay" and engine.empty_hint is None:
                engine.empty_hint = self._apibay_empty_hint

    def _init_engines(self) -> list[SearchEngine]:
        """Define available search engines. Override in subclasses to customize."""
        return [
            SearchEngine("Apibay", "🏴‍☠️", self._search_apibay, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine("SolidTorrents", "🔗", self._search_solidtorrents, enabled=True),  # i18n: ignore — service/engine identity, including external category values
        ]

    @property
    def label(self) -> str:
        """Menu label. Icons stay as data (``icon``) but menus show names only."""
        return t(self.name)

    def _apibay_retry_queries(self, query: str) -> Iterator[str]:
        # APIBay's query cache is case-sensitive. Preserve the user's spelling
        # for the first request, then retry the complete normalized phrase in
        # lowercase and title case before degrading it. In particular,
        # FINDING NEMO must be able to become finding nemo.
        normalized = " ".join(query.split())
        yield normalized.casefold()
        yield _apibay_title_case(normalized)
        # Release names rarely carry apostrophes or accents, and APIBay matches
        # them literally: "Ocean's Eleven 2001" found nothing, "oceans eleven
        # 2001" 35 rows (live check, 2026-12-22).
        plain = _APOSTROPHES.sub("", plain_spelling(normalized) or normalized)
        if plain != normalized:
            yield plain.casefold()
        # A preset suffix is not a title token. Keep the complete title for
        # these retries: the longest-word fallback could otherwise search for
        # just "dublado" or "nacional" and return unrelated movies.
        if any(
            normalized.casefold().endswith(f" {term.strip().casefold()}")
            for preset in self.search_presets
            for term in preset.query_terms
            if term.strip()
        ):
            return
        # Likewise a typed preset word ("Gimp portable" must not become
        # "portable"); the bare title is searched as its own expansion.
        if self.typed_split(normalized)[1] is not None:
            return
        fallback = _apibay_fallback_query(plain)
        if fallback:
            yield fallback
            yield _apibay_title_case(fallback)

    def _apibay_empty_hint(self, query: str) -> str:
        """Advice when a search finds nothing: APIBay sometimes answers "No
        results returned" for titles it has (an answer, not a failure), and
        Knaben may list them."""
        knaben = next((engine for engine in self.engines if engine.name == "Knaben"), None)  # i18n: ignore — engine identity
        if knaben is not None and knaben.mode == "off":
            return t("APIBay sometimes answers \"No results returned\" for titles it has. Knaben may list them: "
                     "turn it on in Filters & engines.")
        return t("APIBay sometimes answers \"No results returned\" for titles it has; a later search may find them.")

    def _search_apibay(self, query: str) -> list[SearchResult]:
        """Search APIBay live, then use its last successful rows on empties."""
        def reads(text):  # the title: "七人の侍 1080p" is no more readable for its tag
            return _apibay_reads(split_release_tags(self.typed_split(text)[0])[0])
        if not reads(query):
            query = plain_spelling(query) or query  # full-width "ＡＫＩＲＡ" is "AKIRA"
            if not reads(query):
                mark_skipped(t("Not searched: APIBay reads only Latin and Cyrillic letters. Try the title in those."))
                return []
        try:
            results = self._search_apibay_live(query)
        except SearchInterrupted:  # a slow APIBay used up the time; the attempt still reads as timed out
            cached = apibay_cache.load(self.slug, query) if self.apibay_cache_enabled else []
            if not cached:
                raise
            return cached
        if not self.apibay_cache_enabled:
            return results
        if results:
            apibay_cache.store(self.slug, query, results)
            return results
        return apibay_cache.load(self.slug, query)

    def _search_apibay_live(self, query: str) -> list[SearchResult]:
        """Search Apibay with conservative provider-specific query retries.

        Apibay's phrase matching can return either a no-results sentinel or
        unrelated categories for valid titles. Retry normalized queries only
        after filtering leaves no provider results. Network failures stop the
        retry chain.
        """
        def fetch(
            search_query: str, category: str | int | None = None
        ) -> list[dict] | None:
            # The documented all-category request omits cat. APIBay's cache
            # does not treat that as equivalent to cat=0: during the July
            # 2026 incident, finding nemo&cat=0 returned the empty sentinel
            # while omitting cat returned 100 rows.
            query_params: dict[str, str | int] = {"q": search_query}
            if category is not None:
                query_params["cat"] = category

            # Edge nodes have disagreed on %20 versus "+" space decoding.
            # Keep both deterministic encodings, but do not mutate the query
            # or add random cache keys: that multiplied one search into more
            # than twenty requests without fixing poisoned queries.
            tried: set[str] = set()
            answered = False
            mark = failure_mark()
            for quoter in (quote, quote_plus):
                params = urlencode(query_params, quote_via=quoter)
                if params in tried:
                    continue
                try:
                    response = search_request(requests.get,
                        API_URL,
                        params=params,
                        timeout=45,
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                    response.raise_for_status()
                    data = response.json()
                except (requests.RequestException, ValueError) as error:
                    record_failure(error)
                    # Do not mark a failed encoding as tried. For a one-word
                    # query, the second encoder then provides one transport
                    # retry even though its query string is identical.
                    continue
                tried.add(params)
                if not isinstance(data, list):
                    record_failure(message=t("APIBay returned an invalid results list."))
                    continue
                answered = True
                # One encoding answered: the other's failure doesn't make this
                # answer incomplete (here or after "No results returned" below).
                forget_failures(mark)
                rows = [item for item in data if isinstance(item, dict)]
                if not rows:
                    continue
                if len(rows) == 1 and str(rows[0].get("id")) == "0":
                    # "No results returned": an answer, not a failure, although
                    # APIBay sometimes gives it for titles it has (see
                    # _apibay_empty_hint).
                    continue
                return rows
            if answered:
                forget_failures(mark)
            return [] if answered else None

        wanted = {str(category) for category in self.categories}

        def matching_results(data: list[dict]) -> list[SearchResult]:
            results: list[SearchResult] = []
            for item in data:
                if str(item.get("category", "")) not in wanted:
                    continue
                tid = item.get("id")
                raw_name = item.get("name")
                name = (
                    raw_name
                    if isinstance(raw_name, str) and raw_name
                    else "Unknown"  # i18n: ignore — fallback name is also a search query / saved result
                )
                results.append(SearchResult(
                    # Apibay HTML-escapes quotes in names (&quot;) to keep its
                    # JSON valid — undo that for display.
                    name=unescape(name),
                    info_hash=item.get("info_hash", ""),
                    seeders=item.get("seeders", 0),
                    leechers=item.get("leechers", 0),
                    size=item.get("size", 0),
                    source="Apibay",  # i18n: ignore — service/engine identity, including external category values
                    page_url=(
                        f"https://thepiratebay.org/description.php?id={tid}"
                        if tid
                        else ""
                    ),
                    uploaded_at=item.get("added", 0),
                ))
            return results

        normalized_query = " ".join(query.split())
        if not normalized_query:
            return []

        data = fetch(normalized_query)
        if data is None:
            return []

        results = matching_results(data)
        if results:
            return results

        if self.apibay_fallback_categories:
            # APIBay accepts comma-separated categories (the same form used
            # by TPB indexer clients). One scoped fallback is both broader and
            # gentler on the service than one request per category.
            category_filter = ",".join(
                str(category) for category in self.apibay_fallback_categories
            )
            category_data = fetch(normalized_query, category_filter)
            if category_data is not None:
                results = matching_results(category_data)
            if results:
                return results

        # Dedupe retries by exact string: Apibay treats differently-cased
        # spellings of the same words as distinct queries (see above).
        tried = {normalized_query}
        for fallback in self._apibay_retry_queries(normalized_query):
            if fallback in tried:
                continue
            tried.add(fallback)
            fallback_data = fetch(fallback)
            if fallback_data is None:
                break
            results = matching_results(fallback_data)
            if results:
                break
        return results

    def _search_solidtorrents(self, query: str) -> list[SearchResult]:
        """Search SolidTorrents (now bitsearch) for the query, one request per
        category number of this provider. A rate limit pauses it app-wide for
        its Retry-After (see ``_SOLIDTORRENTS_COOLDOWN``) and is reported.

        The API ignores category names and takes one number per request; the
        adult category is never asked for, and its rows are dropped if a
        search without a category returns them."""
        results: list[SearchResult] = []
        seen: set[str] = set()
        for category in _SOLIDTORRENTS_CATEGORIES.get(self.solidtorrents_category, (None,)):
            try:
                page = self._solidtorrents_page(query, category)
            except SearchError as error:
                if not results:
                    raise
                record_failure(message=str(error))  # keep the categories that answered
                break
            for row in page:
                if row.info_hash not in seen:
                    seen.add(row.info_hash)
                    results.append(row)
        return results

    def _solidtorrents_page(self, query: str, category: int | None) -> list[SearchResult]:
        from torrent_finder.search_diagnostics import challenge
        results: list[SearchResult] = []
        _SOLIDTORRENTS_COOLDOWN.check()
        params: dict[str, str | int] = {"q": query}
        if category is not None:
            params["category"] = category
        try:
            response = search_request(requests.get, _SOLIDTORRENTS_API, params=params, timeout=10)
            _SOLIDTORRENTS_COOLDOWN.note(response)
            check = challenge(response)
            if check:
                raise SearchError(t("SolidTorrents' {check} browser check blocked the app. The app can't pass "
                                    "that check; try again later.", check=check), status="blocked")
            response.raise_for_status()
            data = response.json()
            rows = data.get("results") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                record_failure(message=t("SolidTorrents answered without a results list."))
                return results
            for r in rows:
                if not isinstance(r, dict) or str(r.get("category")) == str(_SOLIDTORRENTS_ADULT):
                    continue
                # Seeders were under "swarm" before; they are top-level now.
                swarm = r.get("swarm") if isinstance(r.get("swarm"), dict) else {}
                rid = r.get("id") or r.get("_id")
                results.append(SearchResult(
                    name=r.get("title") or "Unknown",  # i18n: ignore — fallback name is also a saved result
                    info_hash=str(r.get("infohash") or "").lower(),
                    seeders=r.get("seeders", swarm.get("seeders", 0)),
                    leechers=r.get("leechers", swarm.get("leechers", 0)),
                    size=r.get("size", 0),
                    source="SolidTorrents",  # i18n: ignore — service/engine identity, including external category values
                    page_url=f"{_SOLIDTORRENTS_SITE}/torrent/{rid}" if rid else "",
                    uploaded_at=r.get("createdAt") or 0,
                ))
        except SearchError:
            raise
        except Exception as error:
            record_failure(error)
        return results

    def _search_rutracker_listing(self, query: str) -> list[SearchResult]:
        """RuTracker's torrents in this provider's categories, from Knaben's index."""
        return knaben.search(query, self.knaben_categories, tracker=knaben.RUTRACKER)

    def _search_knaben(self, query: str) -> list[SearchResult]:
        """Search Knaben using this provider's category mapping."""
        return knaben.search(query, self.knaben_categories)

    def _nyaa_page(self, query, page, *, method="_search_nyaa"):
        from torrent_finder import nyaa
        category = {"_search_nyaa_raw": "3_3", "_search_nyaa_other": "3_2"}.get(method, self.nyaa_category)
        return nyaa.search_page(query, category, page)

    def _parse_nyaa_size(self, size_str: str) -> int:
        """Parse a Nyaa size string (e.g. '1.5 GiB') into bytes."""
        size_str = size_str.lower().strip()
        try:
            val, unit = size_str.split(" ", 1)
            num = float(val)
            if "kib" in unit: return int(num * 1024)
            if "mib" in unit: return int(num * 1024**2)
            if "gib" in unit: return int(num * 1024**3)
            if "tib" in unit: return int(num * 1024**4)
            return int(num)
        except Exception:
            return 0

    def _search_nyaa(self, query: str) -> list[SearchResult]:
        """Search Nyaa scoped to ``self.nyaa_category`` (the provider default)."""
        return self._search_nyaa_in(query, self.nyaa_category)

    def _search_nyaa_in(self, query: str, category: str) -> list[SearchResult]:
        """Search the Nyaa.si RSS feed scoped to a specific ``c`` category.

        Split out from ``_search_nyaa`` so one provider can register multiple
        Nyaa engines on different categories (e.g. Manga's English-translated
        ``3_1`` + Raw ``3_3``).
        """
        results: list[SearchResult] = []
        rss_more = True  # unknown until a successful feed response
        try:
            response = search_request(requests.get,
                "https://nyaa.si/",
                params={"page": "rss", "q": query, "c": category},
                timeout=10
            )
            response.raise_for_status()

            root = ET.fromstring(response.text)
            if root.tag != "rss":
                record_failure(message=t("Nyaa returned an unrecognized RSS response."))
            nyaa_ns = "{https://nyaa.si/xmlns/nyaa}"

            for item in root.findall(".//item"):
                title = item.find("title")
                info_hash = item.find(f"{nyaa_ns}infoHash")
                seeders = item.find(f"{nyaa_ns}seeders")
                leechers = item.find(f"{nyaa_ns}leechers")
                size = item.find(f"{nyaa_ns}size")
                guid = item.find("guid")  # permalink to the nyaa.si view page

                if title is not None and info_hash is not None:
                    size_bytes = 0
                    if size is not None and size.text:
                        size_bytes = self._parse_nyaa_size(size.text)

                    results.append(SearchResult(
                        name=title.text,
                        info_hash=info_hash.text.lower(),
                        seeders=seeders.text if seeders is not None else 0,
                        leechers=leechers.text if leechers is not None else 0,
                        size=size_bytes,
                        source="Nyaa",  # i18n: ignore — service/engine identity, including external category values
                        page_url=guid.text if guid is not None and guid.text else "",
                        uploaded_at=item.findtext("pubDate", ""),
                    ))
            rss_more = len(results) >= 75
        except Exception as error:
            record_failure(error)
        # RSS is fixed to the latest 75 uploads and ignores sort parameters.
        # A short title like Saki can be buried by a current unrelated series.
        if self.nyaa_title_discovery and 0 < len(query.split()) <= 2 and not any(
            title_score(row.name, query) == 3 for row in results
        ):
            from torrent_finder.nyaa import discovery_query, popular
            results.extend(popular(discovery_query(query, results), category))
        from torrent_finder.search_session import PageRows
        return PageRows(results, has_more=rss_more)

    def expand_queries(self, query: str) -> list[str]:
        """Return the query spellings a search should fan out over.

        Just the query itself unless an active preset declares ``query_terms``
        (see FilterPreset). Capped at ``_MAX_QUERY_EXPANSIONS`` so stacking
        presets can't multiply one search into a request storm.
        """
        queries = [query]
        # Release names rarely carry a typed preset word: search the title alone too.
        title, typed = self.typed_split(query)
        if typed:
            queries.append(title)
        for preset in self.search_presets:
            for term in getattr(preset, "query_terms", ()):
                candidate = f"{query} {term}".strip()
                if candidate not in queries:
                    queries.append(candidate)
        return queries[:_MAX_QUERY_EXPANSIONS]

    def _required_engine_names(self) -> set[str]:
        """Engine names active presets need forced On for this search only."""
        return {
            name
            for preset in self.search_presets
            for name in getattr(preset, "require_engines", ())
        }

    @property
    def listed_engines(self) -> list[SearchEngine]:
        """The engines to show and search: all but a hidden one that can't search now."""
        return [e for e in self.engines if not e.hidden or e.available is None or e.available()]

    @property
    def effective_engines(self) -> list[SearchEngine]:
        """Primary engines for the current presets, without changing saved modes.
        An engine that cannot search now (no login saved) is left out."""
        required = self._required_engine_names()
        return [e for e in self.engines
                if (e.mode == "on" or e.name in required) and (e.available is None or e.available())]

    def search(
        self, query: str, cli_filters: FilterConfig | None = None, *,
        result_filter: Callable[[SearchResult], bool] | None = None,
        on_results: Callable[[list[SearchResult]], None] | None = None,
    ) -> list[SearchResult]:
        """Search with per-engine diagnostics and a resumable result session."""
        from torrent_finder.search_session import SearchSession
        results = SearchSession([self], [query], cli_filters, result_filter=result_filter).run(
            on_results=on_results)
        # Preserve the public single-search login-error contract. Interactive
        # searches use search_many and retain a diagnostics screen when empty.
        if not results:
            for diagnostic in results.session.diagnostics:
                if diagnostic.status in ACCESS_STATUSES:
                    raise SearchError(diagnostic.message, status=diagnostic.status)
        return results

    def filter_with_reasons(self, rows, cli_filters=None, result_filter=None):
        """Apply ordered filtering stages; counts describe first exclusion only."""
        stages = [("Name rules", lambda values: [r for r in values if self.name_rules.matches(r.name)])]  # i18n: ignore — stable diagnostic value; translate with the display helper
        if self.default_filters:
            stages.append(("Provider defaults", lambda values: apply_filters(values, self.default_filters)))  # i18n: ignore — stable diagnostic value; translate with the display helper
        for preset in self.active_presets:
            stages.append(("Require " + preset.name, lambda values, p=preset: apply_filters(values, p.config)))  # i18n: ignore — stable diagnostic value; translate with the display helper
        if cli_filters:
            stages.append(("CLI filters", lambda values: apply_filters(values, cli_filters)))  # i18n: ignore — stable diagnostic value; translate with the display helper
        if result_filter:
            stages.append(("Shared rules / CLI filters", lambda values: [r for r in values if result_filter(r)]))  # i18n: ignore — stable diagnostic value; translate with the display helper
        removed = []
        for name, apply in stages:
            kept = apply(rows)
            if len(kept) != len(rows):
                removed.append((name, len(rows) - len(kept)))
            rows = kept
        return rows, removed

    def _filter_search_results(self, merged, query, cli_filters, result_filter):
        from datetime import datetime, timezone
        fetched = datetime.now(timezone.utc).isoformat()
        merged = [SearchResult.from_mapping(dict(row)) for row in merged]
        for row in merged:
            row.setdefault("fetched_at", row.get("apibay_cached_at") or fetched)
        merged, _removed = self.filter_with_reasons(merged, cli_filters, result_filter)

        # A saved APIBay row must not hide another source's live one: its
        # seeders are as old as the cache.
        merged = sorted(merged, key=lambda row: bool(row.get("apibay_cached_at")))

        # Prefer the best-matching alias before hash deduplication. Sorting a
        # new list also keeps engine/cache-owned lists and rows untouched.
        if self.preferred_presets:
            merged = sorted(merged, key=self.preference_score, reverse=True)

        # Indexers can give the same hash different names. Filter before
        # deduplicating so a plain title arriving first cannot hide a later
        # release name that supplies the requested language/quality tags.
        seen_hashes: set[str] = set()
        unique: list[SearchResult] = []
        for item in merged:
            info_hash = item.info_hash.lower()
            if info_hash not in seen_hashes:
                seen_hashes.add(info_hash)
                unique.append(item)
        ordered = self.rank_preferences(self._sort_results(unique))
        if self.prefer_title_matches:
            def relevance(row):
                try:
                    return self.title_relevance(row, query)
                except Exception:
                    return 0  # ranked last; the search session notes the failure
            ordered.sort(key=relevance, reverse=True)
        return ordered

    @property
    def search_presets(self) -> list[FilterPreset]:
        """Required and preferred presets can both request bounded extra queries."""
        return self.active_presets + [p for p in self.preferred_presets if p not in self.active_presets]

    def title_relevance(self, row, query: str, authors: tuple = ()) -> int:
        """How well a result matches the searched title (0-3, see title_score);
        Books also use the requested work's *authors* (up to 4). A typed preset
        word is not part of the title."""
        return title_score(row.name, split_release_tags(self.typed_split(query)[0])[0])

    def names_work(self, row, title: str, query: str) -> bool:
        """Whether *row* can be the work searched as *title*, a spelling of the
        typed *query* or the query itself. While no row is, the work's other
        names are searched too (see looks_up_aliases)."""
        return self.title_relevance(row, title) >= 1

    def ends_lookup(self, row) -> bool:
        """Whether a row that names the work makes its other names needless."""
        return True

    def settles(self, row, title: str, query: str) -> bool:
        """Whether a row matching *title*, a spelling of the typed *query* or the
        query itself, is good enough to leave the Auto engines alone."""
        return True

    def lookup_authors(self, query: str) -> tuple:
        """The requested work's authors for a plain search, or () (see looks_up_authors)."""
        return ()

    def lookup_aliases(self, query: str) -> tuple:
        """Other names of the work *query* names, or () (see looks_up_aliases)."""
        if not self.alias_catalog:
            return ()
        from torrent_finder.resolvers.titles import known_aliases
        return known_aliases(self.alias_catalog, query)

    def typed_split(self, query: str):
        """(title, preset) when the query ends in a word from ``typed_presets``
        ("Berserk português" → ("Berserk", Portuguese)), else (query, None).
        A "for" or "em" before that word goes with it: "Photoshop for mac"."""
        words = query.split()
        if len(words) >= 2 and self.typed_presets:
            last = strip_accents(words[-1]).casefold().strip("()[]")
            for name, typed in self.typed_presets.items():
                preset = next((p for p in self.presets if p.name == name), None)
                if preset is not None and last in typed:
                    title = words[:-1]
                    if len(title) > 1 and title[-1].casefold().strip("([") in _TYPED_LINKS:
                        title.pop()
                    return " ".join(title), preset
        return query, None

    def typed_preset(self, query: str):
        """The preset a word typed after the title asks for, applied to this
        search only (see typed_presets); or None."""
        return self.typed_split(query)[1]

    def preference_score(self, row) -> int:
        return sum(bool(apply_filters([row], p.config)) for p in self.preferred_presets
                   if p not in self.active_presets)

    def rank_preferences(self, rows):
        """Stable ranking; unmatched rows remain eligible, requirements never relax."""
        return sorted(rows, key=self.preference_score, reverse=True) if self.preferred_presets else rows

    def filter_summary(self) -> str:
        parts = []
        if self.name_rules.summary():
            parts.append("Names: " + self.name_rules.summary())  # i18n: ignore — stable diagnostic value; translate with the display helper
        if getattr(self, "nyaa_categories", None):
            parts.append("Nyaa: " + self.nyaa_categories[self.nyaa_category])  # i18n: ignore — stable diagnostic value; translate with the display helper
        if self.active_presets:
            parts.append("Require: " + ", ".join(p.name for p in self.active_presets))  # i18n: ignore — stable diagnostic value; translate with the display helper
        if self.preferred_presets:
            parts.append("Prefer: " + ", ".join(p.name for p in self.preferred_presets))  # i18n: ignore — stable diagnostic value; translate with the display helper
        return "; ".join(parts) or "No presets"  # i18n: ignore — stable diagnostic value; translate with the display helper

    def filter_summary_label(self) -> str:
        """Display summary; filter_summary() retains its English sentinel and contract."""
        parts = []
        if self.name_rules.summary():
            parts.append(t("Names: {rules}", rules=self.name_rules.summary_label()))
        if getattr(self, "nyaa_categories", None):
            parts.append(t("Nyaa: {category}", category=t(self.nyaa_categories[self.nyaa_category])))
        if self.active_presets:
            parts.append(t("Require: {names}", names=", ".join(p.label for p in self.active_presets)))
        if self.preferred_presets:
            parts.append(t("Prefer: {names}", names=", ".join(p.label for p in self.preferred_presets)))
        return "; ".join(parts) or t("No presets")

    def _sort_results(self, results: list[SearchResult]) -> list[SearchResult]:
        """Order merged results for display. Default: seeders descending.

        Providers whose primary engine has no swarm stats (e.g. Books' Libgen
        direct downloads, always seeders=0) override this so their main source
        isn't buried under every torrent row.
        """
        results.sort(key=lambda x: x.seeders, reverse=True)
        return results
