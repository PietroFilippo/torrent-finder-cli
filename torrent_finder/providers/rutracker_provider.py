"""RuTracker provider: RuTracker's torrents, searched through Knaben's index.

A general tracker (films, series, music, books, software, rare content).
rutracker.org shows Cloudflare's browser check to programs, which the app does
not get around. Knaben, a public meta-index with a documented API, lists
RuTracker's torrents with their hashes, so they are searched there: no login,
and a pick is a plain magnet (ADR-0037). A search that finds nothing offers the
same search on rutracker.org, which **o** opens in the browser.

Jackett/Prowlarr is one more engine while a feed is saved (torznab.py, ADR-0035).
"""

# i18n: converted
from urllib.parse import quote_plus

from torrent_finder import knaben, torznab
from torrent_finder.i18n import N_, t
from torrent_finder.providers.base import BaseProvider, SearchEngine
from torrent_finder.search_result import SearchResult


def browser_search_url(query: str) -> str:
    """The same search on rutracker.org, for a browser, which passes its check."""
    return f"https://rutracker.org/forum/tracker.php?nm={quote_plus(query)}"


class RuTrackerProvider(BaseProvider):
    name = N_("RuTracker")
    slug = "rutracker"
    icon = "🧲"
    categories = []  # not Apibay-based
    broad = True  # it lists every category's torrents
    search_note = N_("A general tracker: films, series, music, books, software, games. No login needed: its torrents "
                     "are searched through Knaben's index. Many names are in Russian; try the original title too.")
    empty_advice = (("all", N_("Search across providers searches every category's public trackers, "
                               "no login needed.")),)

    supports_subtitles = False
    supports_streaming = False
    supports_episode_picker = False

    def _init_engines(self) -> list[SearchEngine]:
        engines = [SearchEngine("RuTracker", "🧲", self._search_rutracker_listing, enabled=True,  # i18n: ignore — service/engine identity, including external category values
                                browse_fn=browser_search_url,
                                description=N_("RuTracker's torrents, from Knaben's index: no login. The few it lists "
                                               "without a hash can only be opened in your browser."))]
        if torznab.configured():
            engines.append(SearchEngine(torznab.SOURCE, "🔌", self._search_torznab, enabled=True,
                                        available=torznab.configured, off_hint=self._torznab_hint,
                                        description=N_("Everything your own Jackett or Prowlarr feed searches: its "
                                                       "Torznab address and API key are in Credentials.")))
        return engines

    def _torznab_hint(self) -> str:
        return t("Jackett/Prowlarr is off: turn it on in Filters & engines to search your feed too.")

    def _search_rutracker_listing(self, query: str) -> list[SearchResult]:
        return knaben.search(query, tracker=knaben.RUTRACKER)  # every category

    def _search_torznab(self, query: str) -> list[SearchResult]:
        return torznab.search(query)
