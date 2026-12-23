"""Finding rare films: RuTracker through Knaben, original titles, the Internet
Archive's free films, and titles The Pirate Bay can't read (2026-12-23, ADR-0037)."""

import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import acquisition, credentials, knaben, open_films, rutracker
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
       "bytes": 1400, "tracker": "RuTracker.org", "details": "https://rutracker.org/forum/viewtopic.php?t=1",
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

    def test_an_ordinary_search_leaves_marked_rows_out(self):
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
        with patch.object(knaben, "search", return_value=[film("Memórias do Cárcere")]) as search, \
             patch.object(rutracker, "_login", side_effect=AssertionError("no login")):
            results = SearchSession([RuTrackerProvider()], ["Memórias do Cárcere"]).run()
        self.assertEqual(len(results), 1)
        self.assertEqual((search.call_args.args[1:], search.call_args.kwargs), ((), {"tracker": "rutracker"}))

    def test_nothing_found_offers_the_site(self):
        from torrent_finder.ui import table
        with patch.object(knaben, "search", return_value=[]):
            results = SearchSession([RuTrackerProvider()], ["Mahjong Horoki"]).run()
        page = rutracker.browser_search_url("Mahjong Horoki")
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
        self.assertEqual((empty.kind, empty.links), ("failed", (rutracker.browser_search_url("Saki"),)))

    def test_the_direct_engine_comes_back_with_one_switch(self):
        self.assertEqual([e.name for e in RuTrackerProvider().engines], ["RuTracker"])
        with patch.object(rutracker, "SITE_BLOCKED", False):
            self.assertEqual([e.name for e in RuTrackerProvider().engines], ["RuTracker", "rutracker.org"])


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
        # isolation.py switches the setting off for other tests; the source says what ships.
        import inspect
        for provider_class, backed in ((MovieProvider, True), (AnimeProvider, True), (MangaProvider, True),
                                       (BookProvider, True), (GameProvider, False), (SoftwareProvider, False),
                                       (MobileProvider, False)):
            with self.subTest(provider=provider_class.__name__):
                self.assertEqual("backs_up_with_rutracker = True" in inspect.getsource(provider_class), backed)
        with patch.object(MovieProvider, "backs_up_with_rutracker", True):
            engine = next(e for e in MovieProvider().engines if e.name == "RuTracker")
        self.assertEqual(engine.mode, "auto")
        with patch.object(knaben, "search", return_value=[]) as search:
            engine.search_fn("Dune")
        self.assertEqual((search.call_args.args, search.call_args.kwargs),
                         (("Dune", (2_000_000, 3_000_000)), {"tracker": "rutracker"}))

    def test_a_shared_copy_of_the_film_is_enough(self):
        _results, backup = self.search("The Deer 1974", on=[film("The.Deer.1974.DVDRip")])
        backup.assert_not_called()

    def test_it_is_asked_when_the_film_is_missing_or_nobody_shares_it(self):
        for on in ([], [film("The.Deer.Hunter.1978.1080p")], [film("The Deer Hunter (BDrip 1080p)")], [film("The.Deer.1974.DVDRip", seeders=0)]):
            with self.subTest(on=[row.name for row in on]):
                results, backup = self.search("The Deer 1974", on=on,
                                              listing=[film("Gavaznha / The Deer [1974, DVDRip]", 2)])
                backup.assert_called_once()
                self.assertEqual(results[0].name, "Gavaznha / The Deer [1974, DVDRip]")


class OriginalTitleTests(unittest.TestCase):
    def search(self, query, found, names=("Memórias do Cárcere",)):
        """Search films where the sources hold *found* {query: rows}; the names' lookup is stubbed."""
        with patch.object(MovieProvider, "looks_up_aliases", True), \
             patch.object(movies, "film_names", return_value=names) as lookup:
            provider = MovieProvider()
            for engine in provider.engines:
                engine.search_fn = lambda q, name=engine.name: list(found.get(q, [])) if name == "Knaben" else []
            return SearchSession([provider], [query]).run(), lookup

    def test_a_film_nobody_lists_is_searched_by_its_original_title(self):
        results, lookup = self.search("Memories of Prison (1984)",
                                      {"Memórias do Cárcere": [film("Memórias do Cárcere (1984) DVDRip")]})
        self.assertEqual([row.name for row in results], ["Memórias do Cárcere (1984) DVDRip"])
        lookup.assert_called_once_with("Memories of Prison 1984", 3)  # the year tells equal titles apart
        self.assertTrue(any("“Memórias do Cárcere”" in notice for notice in results.notices), results.notices)

    def test_rows_without_the_other_name_are_not_listed(self):
        """TMDB's "Record of a Wandering Mahjong Player" listed 52 rows of The Wandering Earth."""
        name = "Record of a Wandering Mahjong Player"
        results, _lookup = self.search("Mahjong Horoki", {name: [film("The.Wandering.Earth.2019.1080p", source="Apibay")]}, (name,))
        self.assertEqual(list(results), [])
        self.assertEqual({d.status for d in results.session.diagnostics if d.engine == "Knaben"}, {"empty"})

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

    def test_the_original_title_comes_first_and_other_alphabets_last(self):
        names, get = self.wikidata("The Deer 1974", Q1=entity([("en", "The Deer")], [("en", "Gavaznha")], ["گوزنها"], [1974]))
        self.assertEqual(names, ("Gavaznha", "گوزنها"))
        self.assertTrue(get.call_args_list[0].kwargs["params"]["srsearch"].startswith("the deer haswbstatement:P31="))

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
            self.assertEqual(movies.film_names("Mahjong Horoki"), ("Majan Horoki", "麻雀放浪記"))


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
        for query in ("麻雀放浪記", "七人の侍 1954", "기생충", "Αγγελόπουλος", "《寄生虫》"):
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
                self.assertIn(sent, get.call_args_list[0].kwargs["params"] if isinstance(
                    get.call_args_list[0].kwargs["params"], str) and sent.isascii() else sent)
                self.assertTrue(get.called)


class OpenFilmTests(unittest.TestCase):
    def search(self, query, *docs):
        with patch.object(open_films.requests, "get", return_value=answer({"response": {"docs": list(docs)}})) as get:
            rows = open_films.search(query)
        return rows, dict(get.call_args.kwargs["params"])["q"] if get.called else ""

    def test_only_films_marked_free_are_asked_for(self):
        rows, asked = self.search("Water Rustlers 1938 1080p", {"identifier": "water_rustlers", "title": "Water Rustlers",
                                                                "year": "1939", "item_size": 1_300_000_000})
        self.assertTrue(asked.startswith('title:"water" AND title:"rustlers" AND mediatype:movies'))
        self.assertIn("licenseurl:*publicdomain* AND NOT year:[1978 TO 2100]", asked)
        row = rows[0]
        self.assertEqual((row.name, row.size, row.source, row.page_url),
                         ("Water Rustlers (1939)", 1_300_000_000, "Internet Archive", "https://archive.org/details/water_rustlers"))

    def test_the_titles_year_counts_and_another_years_film_is_left_out(self):
        docs = [{"identifier": "a", "title": "Dracula (1931)", "year": "2019"}, {"identifier": "b", "title": "Dracula", "year": "1958"}]
        self.assertEqual([row.name for row in self.search("Dracula 1931", *docs)[0]], ["Dracula (1931)"])
        self.assertEqual([row.name for row in self.search("Dracula", *docs)[0]], ["Dracula (1931)", "Dracula (1958)"])
        self.assertEqual(self.search("1080p")[1][:12], 'title:"1080p')
        self.assertEqual(self.search("???"), ([], ""))

    def test_trouble_reported_with_http_200_is_a_failure(self):
        from torrent_finder.search_diagnostics import RequestTrace
        with RequestTrace() as trace, patch.object(open_films.requests, "get", return_value=answer(
                {"error": "[BACKEND_ERROR] Invalid or no response from Elasticsearch"})):
            self.assertEqual(open_films.search("Detour"), [])
        self.assertTrue(trace.failures)

    def url(self, *files):
        with patch.object(open_films.requests, "get", return_value=answer({"result": list(files)})):
            return open_films.film_url("item one")

    def test_the_largest_video_is_the_film(self):
        film_file = {"name": "Detour (1945).mkv", "size": "900", "source": "original", "length": "1:08:00"}
        self.assertEqual(self.url({"name": "Detour_512kb.mp4", "size": "200", "source": "derivative", "length": "4080"}, film_file,
                                  {"name": "trailer.mp4", "size": "20", "source": "original", "length": "120"},
                                  {"name": "Detour.srt", "size": "5000"}, {"name": "x.mp4", "size": "9999", "private": "true"}),
                         "https://archive.org/download/item%20one/Detour%20%281945%29.mkv")
        self.assertIsNone(self.url({"name": "cover.jpg", "size": "10"}))

    def test_an_item_of_several_films_is_left_to_its_page(self):
        self.assertIsNone(self.url({"name": "part1.mp4", "size": "900", "source": "original", "length": "3600"},
                                   {"name": "part2.mp4", "size": "700", "source": "original", "length": "2900"}))

    def test_a_pick_saves_the_film_under_its_listed_name(self):
        row = self.search("Detour", {"identifier": "Detour", "title": "Detour 1/2", "year": "1945"})[0][0]
        adapter = acquisition.for_result(row)
        with patch.object(open_films, "film_url", return_value="https://archive.org/download/Detour/a.MPEG") as resolve, \
             patch("torrent_finder.open_books.download_file", return_value="saved") as download:
            outcome = adapter.batch_item(row, download_dir="films", cancel_event=threading.Event(), set_status=print)
            job = adapter.background_fetch(row, "films")
        self.assertTrue(outcome.saved_direct)
        resolve.assert_called_once_with("Detour")
        self.assertEqual(download.call_args.args[1:], ("films", "Detour 1-2 (1945).mpeg"))
        self.assertEqual(job.provider_slug, "movies")
        self.assertIsNone(adapter.magnet(row))

    def test_the_archives_books_still_download_as_books(self):
        book = SearchResult(name="Dune", info_hash="archive:x:pdf", source="Internet Archive", handle={"ia_item": "x"},
                            extra={"book_ext": "pdf", "book_file": "Dune.pdf"})
        with patch("torrent_finder.open_books.download_url", return_value="u") as resolve:
            self.assertEqual(acquisition.for_result(book)._resolve(book), "u")
        resolve.assert_called_once_with(book)
        self.assertEqual(acquisition.for_result(book).background_fetch(book, "x").provider_slug, "")


if __name__ == "__main__":
    unittest.main()
