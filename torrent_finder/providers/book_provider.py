"""Book provider — Libgen direct downloads plus public torrent trackers.

Libgen (anonymous, no login — see ``libgen.py``) is the primary engine;
Apibay covers the TPB E-books and Audio books categories for torrent
releases; SolidTorrents' eBook category is available opt-in. Every default
engine works without credentials.
"""

# i18n: converted
from torrent_finder import libgen
from torrent_finder.filters import FilterConfig, FilterPreset
from torrent_finder.i18n import N_
from torrent_finder.providers.base import BaseProvider, SearchEngine
from torrent_finder.resolvers import CreatorFacet, openlibrary
from torrent_finder.result_view import _BOOK_FORMATS, book_title_score
from torrent_finder.search_result import SearchResult


class BookProvider(BaseProvider):
    name = N_("Books")
    slug = "books"
    cli_aliases = ("book",)
    icon = "📖"
    search_note = N_("Books — Libgen (direct download, no login) + public torrent trackers.")
    categories = [601, 102]  # TPB E-books + Audio books
    # Apibay's cat=0 search falsely returns the no-results sentinel for many
    # book titles ("Metamorphosis") that the category-scoped search finds —
    # same quirk the Movies provider works around.
    apibay_fallback_categories = (601, 102)
    knaben_categories = (9_000_000,)  # Books parent category
    torznab_categories = (7000, 3030)  # Books, Audio/Audiobook
    solidtorrents_category = "eBook"
    # Rank by how well a listing matches the requested work. Knaben set to Auto
    # helps when Libgen answers with other books only ("Tomorrow and Tomorrow").
    prefer_title_matches = True
    auto_needs_relevant_rows = True
    # Knaben is skipped only when a row is the requested book itself, not one
    # merely containing its words ("1984" journal issues, another "Name of the Rose").
    relevant_title_score = 3

    # Direct downloads / document torrents — no video features apply, but the
    # file picker does: Apibay book torrents are often bundles ("500 EPUBs",
    # audiobook chapter folders) worth cherry-picking via aria2.
    supports_subtitles = False
    supports_episode_picker = True
    supports_streaming = False

    presets = [
        FilterPreset(N_("EPUB"), FilterConfig(include_keywords=["epub"])),
        FilterPreset(N_("PDF"), FilterConfig(include_keywords=["pdf"])),
        FilterPreset(N_("Kindle (MOBI/AZW3)"), FilterConfig(include_keywords=["mobi", "azw3", "azw"])),
        FilterPreset(N_("Audiobook"), FilterConfig(include_keywords=["audiobook", "m4b", "mp3"])),
        FilterPreset(N_("English"), FilterConfig(include_keywords=["english"])),
    ]

    # Search by creator. OpenLibrary is keyless; works come back ordered by
    # edition count so an author's known books surface first in the picker.
    creator_facets = [
        CreatorFacet(
            key="author", label=N_("Author"), icon="📝",
            search_entities=openlibrary.author_search,
            list_works=openlibrary.author_works,
            note=N_("Find an author's books via OpenLibrary, then search each title."),
        ),
    ]

    def _init_engines(self) -> list[SearchEngine]:
        """Libgen, APIBay and category-scoped Knaben on, Solid manually off."""
        return [
            SearchEngine("Libgen", "📖", self._search_libgen, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine("Apibay", "🏴‍☠️", self._search_apibay, enabled=True),  # i18n: ignore — service/engine identity, including external category values
            SearchEngine(
                "Knaben", "🧭", self._search_knaben,  # i18n: ignore — service/engine identity, including external category values
                enabled=True, emergency_fallback=True,
            ),
            SearchEngine(
                "SolidTorrents", "🔗", self._search_solidtorrents,  # i18n: ignore — service/engine identity, including external category values
                enabled=False,
            ),
        ]

    looks_up_authors = True

    def title_relevance(self, row, query: str, authors: tuple = ()) -> int:
        return book_title_score(row.name, query, authors, row.get("lg_author"))

    def lookup_authors(self, query: str) -> tuple:
        # "Pride and Prejudice epub": Open Library knows the title, not the format.
        title = " ".join(word for word in query.split() if word.casefold().strip(".") not in _BOOK_FORMATS)
        return openlibrary.dominant_author(title or query)

    def _search_libgen(self, query: str) -> list[SearchResult]:
        return libgen.search(query)

    def _sort_results(self, results: list[SearchResult]) -> list[SearchResult]:
        """Libgen rows first (site relevance order), then torrents by seeders.

        The default seeders-descending sort would bury every Libgen row
        (seeders=0, no swarm) under even single-seeder torrent junk.
        """
        direct = [r for r in results if r.source == "Libgen"]
        torrents = [r for r in results if r.source != "Libgen"]
        torrents.sort(key=lambda x: x.seeders, reverse=True)
        return direct + torrents
