"""RuTracker provider: credentialed search of rutracker.org (login + scrape),
or through the user's own Jackett/Prowlarr (Torznab).

A general tracker (software, audio, ebooks, films, rare content). RuTracker
shows Cloudflare's browser check to programs on its login and search pages,
which the app does not get around, so a direct search ends with a link to the
same search, which **o** opens in the browser. A Jackett or Prowlarr feed saved in
Credentials searches RuTracker through that tool instead (ADR-0035): the
direct engine then steps aside. Direct results carry the topic id as a
placeholder ``info_hash`` (see rutracker.resolve_info_hash); bridged rows
carry the real hash, or a download link read at pick time (torznab.py).
"""

# i18n: converted
from torrent_finder import rutracker, torznab
from torrent_finder.i18n import N_, t
from torrent_finder.providers.base import BaseProvider, SearchEngine
from torrent_finder.search_result import SearchResult


class RuTrackerProvider(BaseProvider):
    name = N_("RuTracker")
    slug = "rutracker"
    icon = "🧲"
    categories = []  # not Apibay-based; the engine talks to rutracker.org directly
    search_note = N_("A general tracker: films, series, music, books, software, games. rutracker.org blocks "
                     "programs: search here, then press o to open the same search in your browser. Your own Jackett or "
                     "Prowlarr (Credentials) can search it in the app, when it gets past the block.")
    empty_advice = (("all", N_("Search across providers searches every category's public trackers, "
                               "no login needed.")),)

    supports_subtitles = False
    supports_streaming = False
    supports_episode_picker = False

    def _init_engines(self) -> list[SearchEngine]:
        return [
            SearchEngine("RuTracker", "🧲", self._search_rutracker, enabled=True,  # i18n: ignore — service/engine identity, including external category values
                         available=lambda: not torznab.configured(),
                         description=N_("rutracker.org itself, with your RuTracker login. Not used while a "
                                        "Jackett/Prowlarr feed is saved.")),
            SearchEngine(torznab.SOURCE, "🔌", self._search_torznab, enabled=True,
                         available=torznab.configured, off_hint=self._torznab_hint,
                         description=N_("RuTracker through your own Jackett or Prowlarr, which keeps your "
                                        "RuTracker login: its Torznab feed and API key in Credentials.")),
        ]

    def _torznab_hint(self) -> str:
        if torznab.configured():
            return t("Jackett/Prowlarr is off: turn it on in Filters & engines to search RuTracker through it.")
        return t("RuTracker shows Cloudflare's browser check to programs. To search it here, run Jackett or "
                 "Prowlarr with your RuTracker login and save its Torznab feed in Credentials.")

    def _search_rutracker(self, query: str) -> list[SearchResult]:
        return rutracker.search(query)

    def _search_torznab(self, query: str) -> list[SearchResult]:
        return torznab.search(query)
