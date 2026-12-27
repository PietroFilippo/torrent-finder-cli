"""Finding rare films: RuTracker through Knaben, original titles, the Internet
Archive's free films, and titles The Pirate Bay can't read (2026-12-23, ADR-0037)."""

import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import acquisition, credentials, knaben, open_films
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.book_provider import BookProvider
from torrent_finder.providers.game_provider import GameProvider
from torrent_finder.providers.manga_provider import MangaProvider
from torrent_finder.providers.mobile_provider import MobileProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.providers.rutracker_provider import RuTrackerProvider
from torrent_finder.providers.software_provider import SoftwareProvider
from torrent_finder.resolvers import movies, tmdb, wikidata
from torrent_finder.resolvers.failures import CatalogError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession


def answer(payload, status=200):
    page = Mock(status_code=status, headers={}, text="", url="https://api.example/")
    page.json.return_value = payload
    page.raise_for_status.side_effect = requests.HTTPError(response=page) if status >= 400 else None
    return page


def film(name, number=1, seeders=5, source="Knaben"):
    return SearchResult(name=name, info_hash=f"{number:040x}", seeders=seeders, source=source)


HIT = {"title": "Мемуары / Memórias do Cárcere [1984, DVDRip]", "hash": "A" * 40, "seeders": 4, "peers": 1,
       "bytes": 1400, "tracker": "RuTracker.org", "trackerId": "rutracker", "details": "https://rutracker.org/forum/viewtopic.php?t=1",
       "magnetUrl": f"magnet:?xt=urn:btih:{'A' * 40}&tr=http%3A%2F%2Fbt4.t-ru.org%2Fann%3Fmagnet&tr=javascript:x"}


class KnabenTrackerTests(unittest.TestCase):
    def search(self, *args, hits=(HIT,), **kwargs):
        with patch.object(knaben.requests, "get", return_value=answer({"hits": list(hits)})) as get:
            rows = knaben.search(*args, **kwargs)
        return rows, parse_qs(urlsplit(get.call_args.args[0]).query, keep_blank_values=True)

    def test_one_trackers_listings_include_the_rows_knaben_marks(self):
        rows, asked = self.search("Memórias do Cárcere", tracker=knaben.RUTRACKER)
        self.assertEqual((asked["t"], "unsafe" in asked, "c" in asked), (["rutracker"], True, False))
        self.assertEqual(rows[0]["knaben_tracker"], "RuTracker.org")

    def test_a_listing_without_a_hash_is_only_a_page(self):
        bare = {**HIT, "hash": None, "magnetUrl": None, "title": "Arşın mal alan [1945, SATRip]"}
        rows, _asked = self.search("Arşın mal alan", tracker=knaben.RUTRACKER, hits=(bare, HIT))
        self.assertEqual([(row.info_hash, bool(row.get("page_only"))) for row in rows], [("a" * 40, False), ("", True)])
        self.assertEqual(len(self.search("Arşın mal alan", (2_000_000,), hits=(bare, HIT))[0]), 1)

    def test_only_rutrackers_own_rows_and_pages_count(self):
        other = {**HIT, "trackerId": "1337x", "hash": "C" * 40}
        elsewhere = {**HIT, "hash": None, "details": "https://rutracker.example/topic"}
        rows, _asked = self.search("x", tracker=knaben.RUTRACKER, hits=(other, elsewhere, {**HIT, "hash": None, "details": "https://[bad"}))
        self.assertEqual(list(rows), [])

    def test_an_ordinary_search_asks_for_no_marked_rows(self):
        rows, asked = self.search("Dune", (2_000_000,))
        self.assertEqual((asked["c"], "unsafe" in asked, "t" in asked), (["2000000"], False, False))
        self.assertIsNone(rows[0].get("trackers"))

    def test_the_magnet_asks_rutrackers_own_tracker_first(self):
        rows, _asked = self.search("x", tracker=knaben.RUTRACKER)
        self.assertEqual(rows[0]["trackers"], ["http://bt4.t-ru.org/ann?magnet"])  # and nothing that isn't one
        magnet = acquisition.magnet_for(rows[0])
        self.assertEqual(parse_qs(urlsplit(magnet).query)["tr"][0], "http://bt4.t-ru.org/ann?magnet")
        self.assertEqual(acquisition.for_result(rows[0]).pick(rows[0]).magnet, magnet)
        self.assertNotIn("t-ru.org", acquisition.magnet_for(film("Other")))


class RuTrackerTests(unittest.TestCase):
    def test_it_searches_every_category_without_a_login(self):
        with patch.object(knaben, "search", return_value=[film("Memórias do Cárcere")]) as search:
            results = SearchSession([RuTrackerProvider()], ["Memórias do Cárcere"]).run()
        self.assertEqual(len(results), 1)
        self.assertEqual((search.call_args.args[1:], search.call_args.kwargs), ((), {"tracker": "rutracker"}))

    def test_results_offer_the_site_too_since_the_index_is_partial(self):
        """Knaben had about six in ten of RuTracker's film torrents (2026-12-25), and can't say which are missing."""
        import io
        import readchar
        from rich.console import Console
        from torrent_finder.ui import table
        with patch.object(knaben, "search", return_value=[film("Memórias do Cárcere")]):
            results = SearchSession([RuTrackerProvider()], ["Memórias do Cárcere", "Akira"]).run()
        links = tuple(knaben.rutracker_search_url(title) for title in ("Memórias do Cárcere", "Akira"))
        self.assertEqual(table.site_links(results), links)
        self.assertEqual(table.empty_search(results), table.EmptySearch())
        for width, height in ((144, 36), (80, 24)):
            with self.subTest(size=(width, height)):
                screen = Console(file=io.StringIO(), width=width, height=height, color_system=None, force_terminal=True)
                with patch.object(table, "console", screen), \
                     patch.object(table, "open_in_browser", return_value=True) as browser, \
                     patch.object(table.readchar, "readkey", side_effect=["o", "o", readchar.key.ESC]):
                    table.interactive_select(results)
                self.assertEqual([call.args[0] for call in browser.call_args_list], list(links))
                self.assertIn("o more on rutracker.org", screen.file.getvalue())

    def test_nothing_found_offers_the_site(self):
        from torrent_finder.ui import table
        with patch.object(knaben, "search", return_value=[]):
            results = SearchSession([RuTrackerProvider()], ["Mahjong Horoki"]).run()
        page = knaben.rutracker_search_url("Mahjong Horoki")
        self.assertEqual(table.empty_search(results), table.EmptySearch(links=(page,)))
        self.assertIn("o opens it on rutracker.org", table.empty_reason_line(table.empty_search(results)))
        self.assertTrue(any(page in notice for notice in results.notices))

    def test_the_films_own_page_is_offered_when_only_its_hash_is_missing(self):
        from torrent_finder.ui import table
        def bare(year, topic):
            return SearchResult(name=f"Arşın mal alan [{year}, SATRip]", info_hash="", source="Knaben",
                                page_url=f"https://rutracker.org/forum/viewtopic.php?t={topic}", extra={"page_only": True})
        with patch.object(MovieProvider, "backs_up_with_rutracker", True), \
             patch.object(knaben, "search", side_effect=lambda *a, tracker="", **k: [bare(1965, 1), bare(1945, 2)] if tracker else []), \
             patch.object(MovieProvider, "_search_apibay", return_value=[]), \
             patch.object(MovieProvider, "_search_nyaa", return_value=[]):
            results = SearchSession([MovieProvider()], ["Arşın mal alan 1945"]).run()
        self.assertEqual(list(results), [])
        empty = table.empty_search(results)
        self.assertEqual((empty.kind, empty.links[0]), ("", "https://rutracker.org/forum/viewtopic.php?t=2"))
        self.assertEqual(len(empty.links), 2)  # then archive.org's search
        self.assertTrue(any("lists “Arşın mal alan [1945, SATRip]”" in notice for notice in results.notices))

    def test_knaben_failing_is_a_failure_and_the_site_is_still_offered(self):
        from torrent_finder.ui import table
        with patch.object(knaben.requests, "get", side_effect=requests.ConnectionError("down")):
            results = SearchSession([RuTrackerProvider()], ["Saki"]).run()
        empty = table.empty_search(results)
        self.assertEqual((empty.kind, empty.links), ("failed", (knaben.rutracker_search_url("Saki"),)))


class BackupEngineTests(unittest.TestCase):
    def search(self, query, on=(), listing=(), provider_class=MovieProvider):
        with patch.object(provider_class, "backs_up_with_rutracker", True):
            provider = provider_class()
        for engine in provider.engines:
            engine.search_fn = Mock(return_value=list(on) if engine.name == "Knaben" else [])
        backup = next(e for e in provider.engines if e.name == "RuTracker")
        backup.search_fn = Mock(return_value=list(listing))
        return SearchSession([provider], [query]).run(), backup.search_fn

    def test_it_is_auto_and_only_where_downloads_are_not_programs(self):
        self.assertEqual(isolation.ASKS_RUTRACKER, {"AnimeProvider", "BookProvider", "MangaProvider", "MovieProvider"})
        self.assertFalse(any(p.backs_up_with_rutracker for p in (GameProvider, SoftwareProvider, MobileProvider)))
        with patch.object(MovieProvider, "backs_up_with_rutracker", True):
            engine = next(e for e in MovieProvider().engines if e.name == "RuTracker")
        self.assertEqual(engine.mode, "auto")
        with patch.object(knaben, "search", return_value=[]) as search:
            engine.search_fn("Dune")
        self.assertEqual((search.call_args.args, search.call_args.kwargs),
                         (("Dune", (2_000_000, 3_000_000)), {"tracker": "rutracker"}))

    def test_a_shared_copy_of_the_film_is_enough(self):
        from torrent_finder.ui import table
        results, backup = self.search("The Deer 1974", on=[film("The.Deer.1974.DVDRip")])
        backup.assert_not_called()
        self.assertEqual(table.site_links(results), ())  # RuTracker wasn't needed: no link either

    def test_a_film_nobody_has_opens_on_both_sites(self):
        from torrent_finder.ui import table
        results, _backup = self.search("The Deer 1974")
        self.assertEqual(table.site_links(results), (open_films.browser_search_url("The Deer 1974"),
                                                     knaben.rutracker_search_url("The Deer 1974")))

    def test_it_is_asked_when_the_film_is_missing_or_nobody_shares_it(self):
        for on in ([], [film("The.Deer.Hunter.1978.1080p")], [film("The Deer Hunter (BDrip 1080p)")], [film("The.Deer.1974.DVDRip", seeders=0)]):
            with self.subTest(on=[row.name for row in on]):
                results, backup = self.search("The Deer 1974", on=on,
                                              listing=[film("Gavaznha / The Deer [1974, DVDRip]", 2)])
                backup.assert_called_once()
                self.assertEqual(results[0].name, "Gavaznha / The Deer [1974, DVDRip]")


    def test_manga_asks_it_when_the_other_rows_are_other_works(self):
        found = film("Silver Spoon Vol 01", 2)
        results, backup = self.search("Silver Spoon", on=[film("Wonder Woman - The Silver Age")], listing=[found],
                                      provider_class=MangaProvider)
        backup.assert_called_once()
        self.assertIn(found.name, [row.name for row in results])

    def test_the_typed_year_counts_under_another_spelling_too(self):
        with patch.object(MovieProvider, "looks_up_aliases", True), patch.object(movies, "film_names", return_value=("Gavaznha",)):
            results, backup = self.search("The Deer 1974", on=[film("Gavaznha (2010)", 1, 900)], listing=[film("Gavaznha (1974)", 2, 3)])
        self.assertIn("Gavaznha", [call.args[0] for call in backup.call_args_list])  # 2010's film is no answer
        self.assertEqual(results[0].name, "Gavaznha (1974)")

    def test_the_film_of_the_typed_year_comes_first(self):
        rows = [film("The Deer Hunter (BDrip 1080p)", 1, 900), film("The Deer (Gavaznha) 1974", 2, 3)]
        self.assertEqual(self.search("The Deer 1974", on=rows)[0][0].name, rows[1].name)

    def test_beside_results_the_link_is_the_search_not_one_page(self):
        from torrent_finder.ui import table
        page = SearchResult(name="The Deer (1974)", info_hash="", source="Knaben", page_url="https://rutracker.org/forum/viewtopic.php?t=2",
                            extra={"page_only": True})
        results, _backup = self.search("The Deer 1974", on=[film("The.Deer.Hunter.1978.1080p")], listing=[page])
        self.assertEqual(table.site_links(results), (knaben.rutracker_search_url("The Deer 1974"),))


class OriginalTitleTests(unittest.TestCase):
    def search(self, query, found, names=("Memórias do Cárcere",), source="Knaben"):
        """Search films where *source* holds *found* {query: rows}; the names' lookup is stubbed."""
        with patch.object(MovieProvider, "looks_up_aliases", True), \
             patch.object(movies, "film_names", return_value=names) as lookup:
            provider = MovieProvider()
            for engine in provider.engines:
                engine.search_fn = lambda q, name=engine.name: list(found.get(q, [])) if name == source else []
            return SearchSession([provider], [query] if isinstance(query, str) else query).run(), lookup

    def test_a_film_nobody_lists_is_searched_by_its_original_title(self):
        results, lookup = self.search("Memories of Prison (1984)",
                                      {"Memórias do Cárcere": [film("Memórias do Cárcere (1984) DVDRip")]})
        self.assertEqual([row.name for row in results], ["Memórias do Cárcere (1984) DVDRip"])
        lookup.assert_called_once_with("Memories of Prison 1984", 3)  # the year tells equal titles apart
        self.assertTrue(any("“Memórias do Cárcere”" in notice for notice in results.notices), results.notices)

    def test_rows_without_the_other_name_are_not_listed(self):
        """TMDB's "Record of a Wandering Mahjong Player" listed 52 rows of The Wandering Earth."""
        name = "Record of a Wandering Mahjong Player"
        results, _lookup = self.search("Mahjong Horoki", {name: [film("The.Wandering.Earth.2019.1080p", source="Apibay")]}, (name,), "Apibay")
        self.assertEqual(list(results), [])
        self.assertEqual({d.status for d in results.session.diagnostics if d.engine == "Apibay"}, {"empty"})

    def test_the_archives_copy_does_not_stop_the_search_for_a_torrent(self):
        copy = SearchResult(name="Memories of Prison (1984)", info_hash="archive:x", source="Internet Archive")
        results, lookup = self.search("Memories of Prison 1984", {"Memories of Prison 1984": [copy],
                                                                  "Memórias do Cárcere": [film("Memórias do Cárcere (1984)")]})
        self.assertTrue(lookup.called)
        self.assertEqual({row.source for row in results}, {"Internet Archive", "Knaben"})
        self.assertTrue(any(notice.startswith("Only the Internet Archive has") for notice in results.notices), results.notices)
        self.assertFalse(any("Nothing matched" in notice for notice in results.notices))

    def test_films_of_two_years_keep_their_own_names(self):
        with patch.object(movies, "film_names") as names:
            names.side_effect = lambda title, _limit: ("Spoorloos",) if title.endswith("1988") else ()
            with patch.object(MovieProvider, "looks_up_aliases", True):
                provider = MovieProvider()
                for engine in provider.engines:
                    engine.search_fn = lambda q, name=engine.name: [film("Spoorloos (1988)")] if (name, q) == ("Knaben", "Spoorloos") else []
                results = SearchSession([provider], ["The Vanishing 1993", "The Vanishing 1988"]).run()
        self.assertEqual(results[0]["matched_queries"], ["The Vanishing 1988"])

    def test_a_film_and_its_remake_share_an_original_title(self):
        old, new = film("La Belle et la Bête (1946)", 1), film("La Belle et la Bête (2014)", 2)
        titles = ["Beauty and the Beast 1946", "Beauty and the Beast 2014"]
        for typed in (titles, titles[::-1]):
            with self.subTest(first=typed[0]), patch.object(MovieProvider, "looks_up_aliases", True), \
                 patch.object(MovieProvider, "backs_up_with_rutracker", True), \
                 patch.object(movies, "film_names", return_value=("La Belle et la Bête",)):
                provider = MovieProvider()
                for engine in provider.engines:
                    rows = {"Knaben": [old], "RuTracker": [new]}.get(engine.name, [])
                    engine.search_fn = lambda q, rows=rows: rows if q == "La Belle et la Bête" else []
                results = SearchSession([provider], typed).run()
                self.assertEqual({row.name: row["matched_queries"] for row in results},
                                 {old.name: [titles[0]], new.name: [titles[1]]})

    def test_the_original_title_is_searched_whatever_the_other_spellings(self):
        results, _lookup = self.search("Seven Samurai 1954", {"七人の侍": [film("七人の侍 (1954)")]},
                                       ("七人の侍", "Os Sete Samurais", "Les Sept Samouraïs"))
        self.assertEqual([row.name for row in results], ["七人の侍 (1954)"])

    def test_the_archives_films_of_another_year_stay_out_of_a_retry(self):
        other = SearchResult(name="Drive (2011)", info_hash="archive:x", source="Internet Archive", extra={"film_file": "Drive (2011)"})
        results, _lookup = self.search("Drive 2002", {"Drive": [other]}, (), "Internet Archive")
        self.assertEqual(list(results), [])

    def test_a_book_found_by_its_second_author_stays(self):
        """The Archive matches every author; its rows name the first."""
        book = SearchResult(name="Principia mathematica (1910) — Whitehead, Alfred North [pdf, English]", info_hash="archive:p:pdf",
                            source="Internet Archive", extra={"book_ext": "pdf"})
        provider = BookProvider()
        for engine in provider.engines:
            engine.search_fn = lambda q, name=engine.name: [book] if (name, q) == ("Internet Archive", "Principia Mathematica Russell") else []
        self.assertEqual(len(SearchSession([provider], ["Principia Mathematica Russell 1910"]).run()), 1)

    def test_a_spelling_that_was_typed_too_answers_both_titles(self):
        for typed in (["Drive", "Drive 2002"], ["Drive 2002", "Drive"]):
            with self.subTest(typed=typed), patch.object(MovieProvider, "backs_up_with_rutracker", True):
                provider = MovieProvider()
                for engine in provider.engines:
                    rows = {"Knaben": [film("Drive (2011)", 1)], "RuTracker": [film("Drive (2002)", 2)]}.get(engine.name, [])
                    engine.search_fn = lambda q, rows=rows: rows if q == "Drive" else []
                results = SearchSession([provider], typed).run()
                self.assertEqual({row.name: sorted(row["matched_queries"]) for row in results},
                                 {"Drive (2011)": ["Drive"], "Drive (2002)": ["Drive", "Drive 2002"]})

    def test_a_number_in_the_title_is_not_its_year(self):
        provider = MovieProvider()
        for query, name, right in (("2001 A Space Odyssey 1968", "2001 A Space Odyssey (2010)", False),
                                   ("2001 A Space Odyssey 1968", "2001.A.Space.Odyssey.1968.1080p", True),
                                   ("1917 2019", "1917.2019.1080p", True), ("Blade Runner 2049", "Blade Runner 2049 (2017)", True)):
            with self.subTest(query=query, name=name):
                self.assertEqual(provider.names_work(film(name), query, query), right)

    def test_another_years_film_does_not_count_as_found(self):
        other = film("The.Deer.Hunter.1978.1080p")
        self.assertTrue(self.search("The Deer 1974", {"The Deer 1974": [other]}, ("Gavaznha",))[1].called)
        self.assertFalse(self.search("The Deer", {"The Deer": [other]}, ("Gavaznha",))[1].called)
        self.assertFalse(self.search("Dune 2021", {"Dune 2021": [film("Dune.2021.1080p")]})[1].called)

    def test_empty_searches_link_the_typed_title_once(self):
        from torrent_finder.ui import table
        results, _lookup = self.search("Memories of Prison", {})
        self.assertEqual(table.empty_search(results).links, (open_films.browser_search_url("Memories of Prison"),))


def entity(labels=(), aliases=(), original=(), years=()):
    claim = lambda value: {"mainsnak": {"datavalue": {"value": value}}}
    return {"labels": {code: {"value": name} for code, name in labels},
            "aliases": {code: [{"value": name}] for code, name in aliases},
            "claims": {"P1476": [claim({"text": name}) for name in original] + [{"mainsnak": {"snaktype": "somevalue"}}],
                       "P577": [claim({"time": f"+{year}-01-01T00:00:00Z"}) for year in years]}}


class FilmNamesTests(unittest.TestCase):
    def wikidata(self, query, **entities):
        pages = [answer({"query": {"search": [{"title": qid} for qid in entities]}}), answer({"entities": entities})]
        with patch.object(credentials, "get_credential", return_value=None), \
             patch.object(wikidata.requests, "get", side_effect=pages) as get:
            return movies.film_names(query), get

    def test_the_original_title_comes_first(self):
        names, get = self.wikidata("The Deer 1974", Q1=entity([("en", "The Deer")], [("en", "Gavaznha")], ["گوزنها"], [1974]))
        self.assertEqual(names, ("گوزنها", "Gavaznha"))
        self.assertTrue(get.call_args_list[0].kwargs["params"]["srsearch"].startswith("the deer haswbstatement:P31="))

    def test_the_original_title_is_kept_among_many_others(self):
        found = {"results": [{"media_type": "movie", "id": 1, "title": "Seven Samurai", "original_title": "七人の侍", "release_date": "1954-04-26"}]}
        others = {"titles": [{"title": name} for name in ("Os Sete Samurais", "Les Sept Samouraïs", "I sette samurai")]}
        for more, names in ((others, ("七人の侍", "Os Sete Samurais", "Les Sept Samouraïs")), (CatalogError("TMDB", "down"), ("七人の侍",))):
            with self.subTest(names=names), patch.object(tmdb, "_fetch", side_effect=[found, more]):
                self.assertEqual(tmdb.film_names("Seven Samurai", 1954), names)

    def test_the_typed_year_picks_the_film(self):
        films = dict(Q1=entity([("en", "The Deer")], (), ["Olen"], [2010]),
                     Q2=entity([("en", "The Deer")], (), ["Gavaznha"], [1974]))
        self.assertEqual(self.wikidata("The Deer 1975", **films)[0], ("Gavaznha",))  # give or take one
        self.assertEqual(self.wikidata("The Deer 1990", **films)[0], ())

    def test_a_title_beats_a_nickname(self):
        films = dict(Q1=entity([("en", "Money Heist: Korea")], [("en", "Money Heist")]),
                     Q2=entity([("en", "Money Heist")], (), ["La casa de papel"]))
        self.assertEqual(self.wikidata("Money Heist", **films)[0], ("La casa de papel",))

    def test_search_syntax_is_left_out_and_a_section_mark_dropped(self):
        names, get = self.wikidata('Umon: "Hell’s" -Windmill', Q1=entity([("en", "Umon: Hell's Windmill")], (), ["右門#映画 右門"]))
        self.assertTrue(get.call_args_list[0].kwargs["params"]["srsearch"].startswith("umon hell's windmill has"))
        self.assertEqual(names, ("右門",))

    def test_unknown_films_and_failures_are_told_apart(self):
        with patch.object(credentials, "get_credential", return_value=None):
            with patch.object(wikidata.requests, "get", return_value=answer({"query": {"search": []}})) as get:
                self.assertEqual(movies.film_names("Nothing"), ())
                self.assertEqual(get.call_count, 1)
            with patch.object(wikidata.requests, "get", return_value=answer({}, 429)), self.assertRaises(CatalogError):
                movies.film_names("Nothing")

    def test_tmdb_goes_first_with_a_key_and_wikidata_covers_for_it(self):
        found = {"results": [{"media_type": "person", "name": "Joe Zero"},
                             {"media_type": "movie", "id": 7, "title": "Joe Zero", "original_title": "Zézero",
                              "release_date": "1974-01-01"}]}
        with patch.object(credentials, "get_credential", return_value="key"), \
             patch.object(wikidata, "film_names", return_value=("Other",)) as backup:
            with patch.object(tmdb.requests, "get", return_value=answer(found)):
                self.assertEqual(movies.film_names("Joe Zero 1974"), ("Zézero",))
                backup.assert_not_called()
                self.assertEqual(movies.film_names("Joe Zero 1999"), ("Other",))
            with patch.object(tmdb.requests, "get", side_effect=requests.ConnectionError("down")):
                self.assertEqual(movies.film_names("Joe Zero"), ("Other",))

    def test_tmdb_gives_the_latin_spellings_of_a_title_in_another_alphabet(self):
        pages = [answer({"results": [{"media_type": "movie", "id": 7, "title": "Mahjong Horoki",
                                      "original_title": "麻雀放浪記", "release_date": "1984-10-10"}]}),
                 answer({"titles": [{"title": "Majan Horoki"}, {"title": "麻雀放浪記 リマスター"}]})]
        with patch.object(credentials, "get_credential", return_value="key"), \
             patch.object(tmdb.requests, "get", side_effect=pages):
            self.assertEqual(movies.film_names("Mahjong Horoki"), ("麻雀放浪記", "Majan Horoki"))


class PirateBayLettersTests(unittest.TestCase):
    """It ignores other alphabets: a Japanese title "found" the day's top 100."""

    def search(self, query):
        top = [{"id": "1", "name": "The Odyssey (2026)", "info_hash": "b" * 40, "category": "201", "seeders": "9"}]
        provider = MovieProvider()
        provider.engines = [e for e in provider.engines if e.name == "Apibay"]
        with patch("torrent_finder.providers.base.requests.get", return_value=answer(top)) as get, \
             patch("torrent_finder.providers.base.apibay_cache.store"), \
             patch("torrent_finder.providers.base.apibay_cache.load", return_value=[]) as saved, \
             patch("torrent_finder.providers.movie_provider._fetch_yts_movies", return_value=[]):
            results = SearchSession([provider], [query]).run()
        return results, get, saved

    def test_titles_it_cannot_read_are_not_sent(self):
        for query in ("麻雀放浪記", "七人の侍 1954", "七人の侍 1080p", "기생충 pt-br", "기생충", "Αγγελόπουλος", "《寄生虫》"):
            with self.subTest(query=query):
                results, get, saved = self.search(query)
                self.assertEqual(list(results), [])
                get.assert_not_called()
                saved.assert_not_called()  # it may hold those top lists from before
                self.assertEqual(results.session.diagnostics[0].status, "skipped")
                self.assertIn("Latin and Cyrillic", results.session.diagnostics[0].message)

    def test_every_other_title_is(self):
        for query, sent in (("Сталкер", "Сталкер"), ("Amélie", "Amélie"), ("1984", "1984"), ("ＡＫＩＲＡ", "AKIRA"),
                            ("Seven Samurai 七人の侍", "Seven Samurai 七人の侍")):
            with self.subTest(query=query):
                _results, get, _saved = self.search(query)
                self.assertEqual(parse_qs(get.call_args_list[0].kwargs["params"])["q"], [sent])


class OpenFilmTests(unittest.TestCase):
    def search(self, query, *docs):
        with patch.object(open_films.requests, "get", return_value=answer({"response": {"docs": list(docs)}})) as get:
            rows = open_films.search(query)
        return rows, dict(get.call_args.kwargs["params"])["q"] if get.called else ""

    def item(self, title, year="", collection="opensource_movies", **fields):
        return {"identifier": title.split()[0], "title": title, "year": year, "collection": [collection, "fav-someone"], **fields}

    def test_curated_films_and_community_uploads_are_asked_for(self):
        rows, asked = self.search("Water Rustlers 1080p", {"identifier": "water_rustlers", "title": "Water Rustlers",
                                                           "year": "1939", "item_size": 1_300_000_000})
        self.assertTrue(asked.startswith('title:"water" AND title:"rustlers" AND mediatype:movies'), asked)
        self.assertIn("NOT access-restricted-item:true", asked)
        self.assertIn("collection:(feature_films OR silent_films OR short_films)", asked)
        self.assertIn("(collection:(opensource_movies OR opensource) AND year:* AND item_size:[300000000", asked)
        self.assertEqual((rows[0].name, rows[0].size, rows[0].source, rows[0].page_url),
                         ("Water Rustlers (1939)", 1_300_000_000, "Internet Archive", "https://archive.org/details/water_rustlers"))

    def test_the_typed_year_must_be_the_films(self):
        docs = [self.item("Dracula (1931)", "2019"), self.item("Dracula", "1958"), self.item("Count Dracula", "1931")]
        rows, asked = self.search("Dracula (1931)", *docs)
        self.assertEqual([row.name for row in rows], ["Dracula (1931)", "Count Dracula (1931)"])
        self.assertIn('(year:[1930 TO 1932] OR title:"1931")', asked)
        self.assertNotIn("item_size", asked)  # a short film with its year is no clip

    def test_without_a_year_an_uploads_title_must_start_with_the_searched_one(self):
        docs = [self.item("The Drive (2002)"), self.item("Drive (2011)"), self.item("US Army Drive to Arrive PSA", "2004"),
                self.item("Midnight Drive", "1950", "feature_films")]
        self.assertEqual([row.name for row in self.search("Drive", *docs)[0]],
                         ["The Drive (2002)", "Drive (2011)", "Midnight Drive (1950)"])

    def test_a_year_is_told_from_a_number_in_the_title(self):
        for query, item in (("1917 2019", self.item("1917", "2019")), ("Death Race 2000", self.item("Death Race 2000 1975", "1975")),
                            ("Blade Runner 2049", self.item("Blade Runner 2049 (2017)", "2017")),
                            ("Stephen King's It 1990", self.item("Stephen King's IT! (1990) [2023 Restoration]", "1990"))):
            with self.subTest(query=query):
                self.assertEqual(len(self.search(query, item)[0]), 1)
        self.assertEqual(self.search("1917 2019", self.item("1917", "2019"))[0][0].name, "1917 (2019)")

    def test_exact_titles_are_not_crowded_out_by_popular_ones(self):
        docs = [self.item(f"Rachel{n} and the Stranger", "1948", "feature_films") for n in range(30)] + [self.item("The Stranger (1964)")]
        rows = self.search("The Stranger", *docs)[0]
        self.assertEqual((len(rows), rows[0].name), (25, "The Stranger (1964)"))

    def test_apostrophes_and_symbols_are_asked_for_as_titles_write_them(self):
        self.assertTrue(self.search("Eight Hours Don’t Make a Day")[1].startswith(
            'title:"eight" AND title:"hours" AND (title:"don\'t" OR title:"don’t" OR title:"dont" OR title:"don") AND title:"make"'))
        self.assertTrue(self.search("8½")[1].startswith('title:"8½" AND'))
        self.assertTrue(self.search("Memórias")[1].startswith('title:"memorias" AND'))
        self.assertTrue(self.search("ゴジラ")[1].startswith('title:"ゴジラ" AND'))  # its marks aren't accents: "コシラ" found nothing
        self.assertTrue(self.search("Последний")[1].startswith('title:"последний" AND'))
        self.assertEqual(self.search("???"), ([], ""))

    def test_trouble_reported_with_http_200_is_a_failure(self):
        from torrent_finder.search_diagnostics import RequestTrace
        with RequestTrace() as trace, patch.object(open_films.requests, "get", return_value=answer(
                {"error": "[BACKEND_ERROR] Invalid or no response from Elasticsearch"})):
            self.assertEqual(open_films.search("Detour"), [])
        self.assertTrue(trace.failures)

    def files(self, *listed):
        with patch.object(open_films.requests, "get", return_value=answer({"result": list(listed)})):
            return open_films.film_files("item one")

    def video(self, name, size, length, source="original"):
        return {"name": name, "size": str(size), "source": source, "length": str(length)}

    def test_the_largest_video_is_the_film(self):
        found = self.files(self.video("Detour_512kb.mp4", 200, 4080, "derivative"), self.video("Detour (1945).mkv", 900, "1:08:00"),
                           self.video("trailer.mp4", 20, 120), {"name": "Detour.srt", "size": "5000"},
                           {"name": "x.mp4", "size": "9999", "private": "true"})
        self.assertEqual(found, [("Detour (1945).mkv", "https://archive.org/download/item%20one/Detour%20%281945%29.mkv", 900)])
        self.assertIsNone(self.files({"name": "cover.jpg", "size": "10"}))

    def test_every_part_is_downloaded_in_order(self):
        found = self.files(*(self.video(f"Satantango (1994) Bluray Part {n}.mkv", 900 + n, 3000 * n) for n in (10, 2, 1)),
                           self.video("Satantango (1994) Bluray Part 1.mp4", 90, 3000, "derivative"))
        self.assertEqual([file.name for file in found], [f"Satantango (1994) Bluray Part {n}.mkv" for n in (1, 2, 10)])

    def test_parts_are_recognised_however_they_are_named(self):
        """Real items the app saved half of, or left to their page (council, 2026-12-26)."""
        for first, second in (("Shield_for_Murder_1954_part_1.mp4", "Shield_for_Murder_1954_part_2.mp4"),
                              ("Great_God_Gold_1935_A.mkv", "Great_God_Gold_1935_B.mkv"), ("A Fita Branca prt.1.avi", "A Fita Branca prt.2.avi"),
                              ("Film cd1.avi", "Film CD2.mkv"), ("Film 1of2.avi", "Film 2of2.avi"), ("Disc 1/VIDEO.mkv", "Disc 2/VIDEO.mkv"),
                              ("Show S01E12.mkv", "Show S02E01.mkv")):
            with self.subTest(first=first):
                found = self.files(self.video(second, 910, 2113), self.video(first, 900, 2100), self.video("trailer.mp4", 9, 90),
                                   {**self.video(first.rsplit(".", 1)[0] + "_512kb.mp4", 300, 2100, "derivative"), "original": first})
                self.assertEqual([file.name for file in found], [first, second])

    def test_an_item_of_several_films_is_left_to_its_page(self):
        for videos in ((("1. Green Snake.mp4", 5934), ("2. Dragon Inn.mp4", 6173)),
                       (("Alpha Part 1.mkv", 3000), ("Alpha Part 2.mkv", 3000), ("Bravo.mkv", 5400)),
                       (("Getter Robo - 01.mkv", 1313), ("Getter Robo - 02.mkv", 1313)),  # episodes run alike
                       (("Alpha.mkv", ""), ("Bravo.mkv", "")),
                       (("Banned Vol. I.mp4", 3626), ("Banned Vol. II.mp4", 3598)),  # these two are real items too
                       (("Aadmi (1968) Hindi.mp4", 9922), ("Bahu Begum (1967) Hindi.mp4", 9929)),
                       (("Film Part 1.mkv", 5400), ("Film Part 2.mkv", 1200), ("Interview.mkv", 900)),
                       (("Che (2008) Part One.mkv", 8066), ("Che (2008) Part Two.mkv", 8123)),
                       tuple((f"Show S01E{1000 + n}.mp4", 1400) for n in range(3)),
                       (*((f"The Invisible Man, Episode {n} (1984).mp4", 1600) for n in range(1, 6)), ("Episode 6, Final (1984).mp4", 1600)),
                       tuple((f"MythBusters - {chr(97 + n) * 5}.mp4", 2951) for n in range(20))):
            with self.subTest(videos=videos[:2]):
                self.assertIsNone(self.files(None, *(self.video(name, 900, length) for name, length in videos)))

    def test_a_film_with_a_part_the_archive_keeps_private_is_left_to_its_page(self):
        closed = {**self.video("Film 2of3.mp4", 900, 3000), "private": "true"}
        self.assertIsNone(self.files(self.video("Film 1of3.mp4", 900, 3000), closed, self.video("Film 3of3.mp4", 900, 3000)))
        self.assertIsNone(self.files(self.video("Film 1of3.mp4", 900, 3000), closed))

    def test_of_a_films_copies_the_largest_is_saved(self):
        for other in ("Jennifer_1978_1080p_AAC.mkv", "Nice Girl (1978)_799743347445.mp4"):  # one film's two titles
            with self.subTest(other=other):
                found = self.files(self.video(other, 6801, 5413), self.video("Jennifer.1978.1080p.DTS.x264.mkv", 7772, 5413.4))
                self.assertEqual([file.size for file in found], [7772])

    def test_a_pick_saves_the_film_under_its_listed_name(self):
        row = self.search("Detour", self.item("Detour 1/2", "1945"))[0][0]
        adapter = acquisition.for_result(row)
        found = [open_films.FilmFile("a.MKV", "https://archive.org/download/Detour/a.MKV", 3)]
        with patch.object(open_films, "film_files", return_value=found) as resolve, \
             patch.object(open_films, "download", return_value=["saved"]) as download:
            outcome = adapter.batch_item(row, download_dir="films", cancel_event=threading.Event(), set_status=print)
            job = adapter.background_fetch(row, "films")
            self.assertEqual(job.fetch(threading.Event(), None, None), ["saved"])
        self.assertTrue(outcome.saved_direct)
        resolve.assert_called_with("Detour")
        self.assertEqual(download.call_args.args[:3], (found, "films", "Detour 1-2 (1945)"))
        self.assertEqual(job.provider_slug, "movies")
        self.assertIsNone(adapter.magnet(row))

    def test_the_archives_books_still_download_as_books(self):
        book = SearchResult(name="Dune", info_hash="archive:x:pdf", source="Internet Archive", handle={"ia_item": "x"},
                            extra={"book_ext": "pdf", "book_file": "Dune.pdf"})
        with patch("torrent_finder.open_books.download_url", return_value="u") as resolve:
            self.assertEqual(acquisition.for_result(book)._resolve(book), "u")
        resolve.assert_called_once_with(book)
        self.assertEqual(acquisition.for_result(book).background_fetch(book, "x").provider_slug, "")


class FilmServer:
    """archive.org for one file: each connection ends after *drops* bytes."""

    def __init__(self, body, drops=(), etag='"1"', refuse=(), headers=None):
        self.body, self.drops, self.etag, self.refuse, self.asked = body, list(drops), etag, list(refuse), []
        self.headers = headers or {}  # replaces what an honest server says; None leaves one out

    def get(self, url, headers=None, timeout=None, stream=False):
        start = int(headers["Range"][6:-1]) if "Range" in headers else 0
        self.asked.append(start)
        page = Mock(status_code=206 if "Range" in headers else 200, url=url)
        if self.refuse and "Range" in headers:
            page.status_code = self.refuse.pop(0)
        rest = self.body[start:]
        page.headers = {"Content-Length": str(len(rest)), "ETag": self.etag,
                        "Content-Range": f"bytes {start}-{len(self.body) - 1}/{len(self.body)}", **self.headers}
        page.headers = {name: value for name, value in page.headers.items() if value is not None}
        page.raise_for_status.side_effect = None
        sent = rest[:self.drops.pop(0)] if self.drops else rest

        def content(_size):
            if sent:
                yield sent
            if len(sent) < len(rest) and len(self.asked) % 2:  # some drops raise, others just end
                raise requests.exceptions.ChunkedEncodingError("dropped")
        page.iter_content.side_effect = content
        return page


class FilmDownloadTests(unittest.TestCase):
    BODY = bytes(range(256)) * 40

    def download(self, server, names=("film.MKV",), cancel=None, free=10 ** 12, folder=None):
        folder = folder or tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        files = [open_films.FilmFile(name, f"https://archive.org/{name}", len(self.BODY)) for name in names]
        self.progress = []
        with patch("torrent_finder.direct_download.requests.get", side_effect=server.get), \
             patch("torrent_finder.direct_download.time.sleep"), \
             patch.object(open_films.shutil, "disk_usage", return_value=Mock(free=free)):
            saved = open_films.download(files, folder, "Detour (1945)", cancel, lambda *seen: self.progress.append(seen))
        left = sorted(os.path.relpath(os.path.join(root, name), folder).replace(os.sep, "/")
                      for root, _dirs, found in os.walk(folder) for name in found)
        return saved, left

    def test_a_dropped_connection_goes_on_where_it_stopped(self):
        server = FilmServer(self.BODY, drops=(1000, 500, 0))
        saved, left = self.download(server)
        self.assertEqual(server.asked, [0, 1000, 1500, 1500])
        self.assertEqual(left, ["Detour (1945).mkv"])
        with open(saved[0], "rb") as file:
            self.assertEqual(file.read(), self.BODY)

    def test_it_gives_up_after_enough_failures_and_leaves_nothing(self):
        server = FilmServer(self.BODY, drops=(1000,), refuse=[503] * 50)
        self.assertEqual(self.download(server), ([], []))
        self.assertEqual(len(server.asked), 1 + 9)

    def test_a_changed_file_is_not_glued_together(self):
        server = FilmServer(self.BODY, drops=(1000,), refuse=[200])
        self.assertEqual(self.download(server), ([], []))
        self.assertEqual(len(server.asked), 2)

    def test_only_a_file_of_the_listed_size_is_saved(self):
        """A short answer without its length counted as the whole film (council, 2026-12-26)."""
        body = self.BODY
        saved, _left = self.download(FilmServer(body, drops=(0, 1000), headers={"Content-Length": None}))
        with open(saved[0], "rb") as file:
            self.assertEqual(file.read(), body)
        for server in (FilmServer(body, headers={"Content-Length": "3"}), FilmServer(body + b"x", headers={"Content-Length": None}),
                       FilmServer(body, drops=(1000,), headers={"Content-Range": f"bytes 1000-{len(body)}/{len(body) + 1}"})):
            self.assertEqual(self.download(server), ([], []))

    def test_a_disk_that_fills_up_is_named_as_the_reason(self):
        import errno
        from torrent_finder.downloads import DirectDownloadError
        with patch.object(open_films, "save_response", side_effect=OSError(errno.ENOSPC, "No space left on device")), \
             self.assertRaisesRegex(DirectDownloadError, "No space left"):
            self.download(FilmServer(self.BODY))

    def test_cancelling_while_it_waits_stops_at_once(self):
        cancel = threading.Event()
        server = FilmServer(self.BODY, drops=(1000,))
        with patch.object(cancel, "wait", side_effect=lambda _seconds: cancel.set() or True):
            self.assertEqual(self.download(server, cancel=cancel), ([], []))
        self.assertEqual(server.asked, [0])

    def test_parts_share_a_folder_and_one_progress(self):
        saved, left = self.download(FilmServer(self.BODY), names=("F Part 1.mkv", "F Part 2.mkv"))
        self.assertEqual(left, ["Detour (1945)/F Part 1.mkv", "Detour (1945)/F Part 2.mkv"])
        self.assertEqual(len(saved), 2)
        self.assertEqual(self.progress[-1], (2 * len(self.BODY), 2 * len(self.BODY)))

    def test_an_interrupted_film_in_parts_gets_only_what_is_missing(self):
        """Parts told apart by their folder, or by the end of a long name, counted as one another (council, 2026-12-26)."""
        for names in (("Disc 1/VIDEO.mkv", "Disc 2/VIDEO.mkv"), (f"{'x' * 230} 1.mkv", f"{'x' * 230} 2.mkv")):
            with self.subTest(names=names[0][-12:]):
                folder = tempfile.mkdtemp()
                saved, left = self.download(FilmServer(self.BODY), names=names, folder=folder)
                self.assertEqual((len(set(saved)), len(left)), (2, 2))
                os.remove(saved[1])
                server = FilmServer(self.BODY)
                self.assertEqual(self.download(server, names=names, folder=folder), (saved, left))
                self.assertEqual(len(server.asked), 1)

    def test_a_film_that_does_not_fit_says_so_before_it_starts(self):
        from torrent_finder.downloads import DirectDownloadError
        server = FilmServer(self.BODY)
        with self.assertRaisesRegex(DirectDownloadError, "Not enough space"):
            self.download(server, free=100)
        self.assertEqual(server.asked, [])


if __name__ == "__main__":
    unittest.main()
