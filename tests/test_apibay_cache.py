import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import apibay_cache
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.book_provider import BookProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.result_details import detail_lines
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession
from torrent_finder.ui.table import _source_label, _table_caption, _table_layout


class APIBayCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cache_path_patch = patch.object(
            apibay_cache,
            "CACHE_PATH",
            str(Path(self.temp_dir.name) / "apibay_cache.json"),
        )
        self.cache_path_patch.start()
        self.addCleanup(self.cache_path_patch.stop)
        apibay_cache._reset_for_tests()
        self.addCleanup(apibay_cache._reset_for_tests)

    def test_successful_rows_round_trip_by_provider_and_normalized_query(self):
        row = SearchResult(
            name="Fantastic Mr. Fox",
            info_hash="a" * 40,
            seeders=68,
            leechers=2,
            size=100,
            source="Apibay",
            page_url="https://thepiratebay.org/description.php?id=1",
        )

        apibay_cache.store(
            "movies", "  Fantastic   MR. Fox ", [row], now=1_234.5
        )

        cached = apibay_cache.load("movies", "fantastic mr. fox")

        self.assertEqual([result.name for result in cached], ["Fantastic Mr. Fox"])
        self.assertEqual(cached[0].source, "Apibay")
        self.assertEqual(cached[0].extra["apibay_cached_at"], 1_234.5)
        self.assertEqual(_source_label(cached[0]), "Apibay*")
        caption = _table_caption(
            cached,
            selected_idx=0,
            layout=_table_layout(120, False),
            show_from=False,
            total_pages=1,
            picked=frozenset(),
        )
        self.assertIn("cached last-known-good", caption.plain)
        self.assertEqual(apibay_cache.load("books", "fantastic mr. fox"), [])

    def test_cached_rows_keep_their_dates_in_a_readable_form(self):
        apibay_cache.store("movies", "dune", [SearchResult(name="Dune", info_hash="a" * 40, source="Apibay",
                                                           uploaded_at=1_600_000_000)], now=1_700_000_000.0)
        apibay_cache._reset_for_tests()  # read back from disk
        row = apibay_cache.load("movies", "dune")[0]
        self.assertEqual(row.uploaded_at, 1_600_000_000)
        self.assertEqual(row["fetched_at"], "2023-11-14T22:13:20+00:00")
        details = "\n".join(detail_lines(row))
        self.assertIn("(last-known-good): 2023-11-14T22:13:20+00:00", details)
        self.assertNotIn("1700000000", details)

    def test_a_live_row_replaces_the_cached_copy_of_the_same_torrent(self):
        old = SearchResult(name="Dune 2021", info_hash="a" * 40, seeders=900, source="Apibay",
                           extra={"apibay_cached_at": 1.0})
        live = SearchResult(name="Dune 2021", info_hash="a" * 40, seeders=3, source="Knaben")
        rows = MovieProvider()._filter_search_results([old, live], "Dune", None, None)
        self.assertEqual([(row.source, row.seeders) for row in rows], [("Knaben", 3)])

    def test_a_live_row_from_another_title_or_provider_replaces_it_too(self):
        def rows(cached_first):
            for cached in (cached_first, not cached_first):
                yield [SearchResult(name="Dune 2021", info_hash="a" * 40, seeders=900 if cached else 3, source="Apibay",
                                    extra={"apibay_cached_at": 1.0} if cached else {})]
        for providers, queries in (([MovieProvider()], ["Dune", "Dune 2021"]), ([BookProvider(), MovieProvider()], ["Dune"])):
            for cached_first in (True, False):
                session = SearchSession(providers, queries, combined=len(providers) > 1)
                for task in session.tasks:
                    task.rows = []
                groups = sorted({task.group for task in session.tasks})
                for group, found in zip(groups, rows(cached_first)):
                    next(task for task in session.tasks if task.group == group).rows = found
                with self.subTest(providers=len(providers), cached_first=cached_first):
                    (row,) = session.snapshot()
                    self.assertEqual((row.seeders, row.get("apibay_cached_at")), (3, None))
                    self.assertEqual(len(row["matched_queries" if len(queries) > 1 else "matched_providers"]), 2)

    def test_a_saved_row_a_preferred_preset_ranks_higher_stays(self):
        anime = AnimeProvider()
        anime.preferred_presets = [next(p for p in anime.presets if p.name == "1080p")]
        session = SearchSession([anime, MovieProvider()], ["Dune"], combined=True)
        names = {"anime": ("Dune 1080p", {"apibay_cached_at": 1.0}), "movies": ("Dune", {})}
        for task in session.tasks:
            task.rows = []
        for group, (provider, _query, *_rest) in enumerate(session.groups):
            name, extra = names[provider.slug]
            next(task for task in session.tasks if task.group == group).rows = [
                SearchResult(name=name, info_hash="a" * 40, source="Apibay", extra=dict(extra))]
        (row,) = session.snapshot()
        self.assertEqual((row.name, row["preference_score"]), ("Dune 1080p", 1))

    def test_another_providers_presets_never_decide_for_the_credited_one(self):
        anime, movies = AnimeProvider(), MovieProvider()
        anime.preferred_presets = [next(p for p in anime.presets if p.name == "1080p")]
        movies.preferred_presets = [next(p for p in movies.presets if p.name == "HDR")]
        session = SearchSession([anime, movies], ["Dune", "Dune Part One"], combined=True)
        for task in session.tasks:
            task.rows = []
        for group, (provider, _query, *_rest) in enumerate(session.groups):  # both titles find it in both providers
            next(task for task in session.tasks if task.group == group).rows = [
                SearchResult(name="Dune 1080p" if provider is anime else "Dune HDR", info_hash="a" * 40, source="Knaben")]
        (row,) = session.snapshot()
        self.assertEqual((row.name, row["provider_slug"], row["preference_score"]), ("Dune 1080p", "anime", 1))

    def test_a_damaged_cache_file_never_loses_a_live_answer(self):
        Path(apibay_cache.CACHE_PATH).write_bytes(b'{"version": 1, "entries": {"\xff\xfe')
        self.assertEqual(apibay_cache.load("movies", "dune"), [])
        apibay_cache.store("movies", "dune", [SearchResult(name="Dune", info_hash="a" * 40)])
        self.assertEqual(len(apibay_cache.load("movies", "dune")), 1)

    def test_cache_evicts_the_oldest_successful_query(self):
        with patch.object(apibay_cache, "_MAX_ENTRIES", 2):
            for index, query in enumerate(("one", "two", "three"), start=1):
                apibay_cache.store(
                    "movies",
                    query,
                    [
                        SearchResult(
                            name=query,
                            info_hash=str(index) * 40,
                            source="Apibay",
                        )
                    ],
                    now=float(index),
                )

        self.assertEqual(apibay_cache.load("movies", "one"), [])
        self.assertEqual([r.name for r in apibay_cache.load("movies", "two")], ["two"])
        self.assertEqual(
            [r.name for r in apibay_cache.load("movies", "three")], ["three"]
        )


if __name__ == "__main__":
    unittest.main()
