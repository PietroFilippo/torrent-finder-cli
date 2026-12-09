"""How search failures are recorded, classified and shown (2026-12-09 audit).

A user's RuTracker searches all read "no results" while Cloudflare blocked
them. The audit after that fix found more ways a failure still read as an empty
answer or lost its source's name: a browser check reported as a network error,
an unreadable answer, rows the app can't read, a source that was never asked,
and an empty screen that blamed nothing, everything or the wrong thing.
Responses are fixtures: nothing here reaches the network.
"""

import io
import re
import threading
import unittest
from unittest.mock import Mock, patch

import readchar
import requests
from rich.console import Console

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import acquisition, fdroid, knaben
from torrent_finder.providers.base import BaseProvider, SearchEngine
from torrent_finder.providers.mobile_provider import MobileProvider
from torrent_finder.result_view import missing_titles_note
from torrent_finder.search_control import SharedResults, search_request
from torrent_finder.search_diagnostics import RequestTrace, record_failure
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession
from torrent_finder.ui import table

CHECK = "<html><head><title>Just a moment...</title></head><body>cf-chl</body></html>"


def row(name="Example", number=1):
    return SearchResult(name=name, info_hash=f"{number:040x}", source="Nyaa")


def page(status, text="", url="https://www.example.org/search?q=x", **headers):
    """A real requests.Response: raise_for_status and json() behave as in the app."""
    response = requests.Response()
    response.status_code, response._content, response.url = status, text.encode("utf-8"), url
    response.headers.update(headers)
    response.encoding = "utf-8"
    return response


def asks(answer):
    """An engine that asks through search_request and raises for an error status, like most do."""
    def fetch(_query):
        if isinstance(answer, Exception):
            try:
                search_request(Mock(side_effect=answer), "https://www.example.org/search")
            except requests.RequestException:
                return []  # swallowed, as many engines do: the trace keeps the reason
        response = search_request(lambda *args, **kwargs: answer, "https://www.example.org/search")
        response.raise_for_status()
        return response.json()
    return fetch


class FixtureProvider(BaseProvider):
    name = "Fixture"
    slug = "anime"
    icon = ""
    categories = []

    def _init_engines(self):
        return []


def search(*engines, queries=("Example",), **run):
    provider = FixtureProvider()
    provider.engines = list(engines)
    return SearchSession([provider], list(queries)).run(**run)


def render(results, width=120, height=30) -> str:
    """The results screen's text with the frame's borders and colours taken out."""
    screen = Console(file=io.StringIO(), width=width, height=height, color_system=None, force_terminal=True)
    with patch.object(table, "console", screen), \
         patch.object(table.readchar, "readkey", side_effect=[readchar.key.ESC]):
        table.interactive_select(results)
    return " ".join(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[║│]", " ", screen.file.getvalue()).split())


class BlockedPageTests(unittest.TestCase):
    def test_a_browser_check_names_the_site_and_outlives_the_http_error(self):
        # Before: "Source returned HTTP 403." was replaced by raise_for_status's
        # "Network or HTTP request failed.", and the site's name was lost.
        for headers, text, check in (({}, CHECK, "Cloudflare"), ({"Server": "ddos-guard"}, "", "DDoS-Guard")):
            with self.subTest(check=check):
                results = search(SearchEngine("Example", "", asks(page(403, text, **headers))))
                diagnostic = results.session.diagnostics[0]
                expected = f"example.org showed {check}'s browser check, which the app can't pass."
                self.assertEqual((diagnostic.status, diagnostic.message), ("blocked", expected))
                self.assertFalse(diagnostic.retryable)
                self.assertEqual(list(results.notices), [expected])  # it names the site: no prefix

    def test_the_check_is_the_reason_even_when_a_later_request_fails(self):
        def fetch(_query):
            search_request(lambda *a, **k: page(403, CHECK), "https://www.example.org/search")
            try:
                search_request(Mock(side_effect=requests.ConnectionError("x")), "https://www.example.org/mirror")
            except requests.RequestException:
                return []
        diagnostic = search(SearchEngine("Example", "", fetch)).session.diagnostics[0]
        self.assertEqual(diagnostic.status, "blocked")

    def test_an_error_status_keeps_its_code(self):
        diagnostic = search(SearchEngine("Example", "", asks(page(503, "Service Unavailable")))).session.diagnostics[0]
        self.assertEqual((diagnostic.status, diagnostic.message), ("error", "Source returned HTTP 503."))

    def test_an_unreadable_answer_is_not_a_network_failure(self):
        # requests.JSONDecodeError is a RequestException too.
        with patch.object(knaben.requests, "get", return_value=page(200, "<html>maintenance</html>")):
            results = search(SearchEngine("Knaben", "", lambda q: knaben.search(q, [6000000])))
        diagnostic = results.session.diagnostics[0]
        self.assertEqual((diagnostic.status, diagnostic.message), ("error", "The source returned an unreadable response."))
        with RequestTrace() as trace:
            record_failure(requests.exceptions.InvalidURL("no host"))  # never sent: still a request failure
            record_failure(requests.ConnectionError("down"))
        self.assertEqual([message for _status, message in trace.failures], ["Network or HTTP request failed."] * 2)

    def test_evidence_never_breaks_a_search(self):
        odd = Mock(status_code=403)  # headers and text that aren't text
        diagnostic = search(SearchEngine("Example", "", lambda q: search_request(lambda *a, **k: odd, "x") and [])
                            ).session.diagnostics[0]
        self.assertEqual((diagnostic.status, diagnostic.message), ("error", "Source returned HTTP 403."))


class UnreadableRowsTests(unittest.TestCase):
    def test_rows_without_a_usable_hash_are_a_failure_not_an_empty_answer(self):
        results = search(SearchEngine("Example", "", lambda q: [{"name": "Example 01"}, {"name": "Example 02"}]))
        diagnostic = results.session.diagnostics[0]
        self.assertEqual(diagnostic.status, "error")
        self.assertTrue(diagnostic.retryable)
        self.assertEqual(list(results.notices), ["Fixture / Example: Example sent rows the app could not read; "
                                                 "its format may have changed."])

    def test_some_readable_rows_are_still_results(self):
        results = search(SearchEngine("Example", "", lambda q: [{"name": "Example 01"}, row("Example 02")]))
        self.assertEqual(results.session.diagnostics[0].status, "results")
        self.assertEqual(search(SearchEngine("Example", "", lambda q: [])).session.diagnostics[0].status, "empty")


class NotSearchedTests(unittest.TestCase):
    def test_f_droid_with_a_typed_tag_was_not_searched(self):
        provider = MobileProvider()
        next(e for e in provider.engines if e.name == "F-Droid").set_mode("on")
        with patch.object(MobileProvider, "_search_knaben", lambda self, q: []), \
             patch.object(MobileProvider, "_search_apibay", lambda self, q: []), \
             patch.object(fdroid, "search", return_value=[]) as fdroid_search:
            results = SearchSession([provider], ["Organic Maps apk"]).run()
        fdroid_search.assert_called_once_with("Organic Maps")
        attempts = {d.query: d for d in results.session.diagnostics if d.engine == "F-Droid"}
        self.assertEqual(attempts["Organic Maps apk"].status, "skipped")
        self.assertIn("F-Droid has no release tags", attempts["Organic Maps apk"].message)
        self.assertEqual(attempts["Organic Maps"].status, "empty")  # that one was asked

    def test_knaben_without_a_category_or_a_query_was_not_searched(self):
        with patch.object(knaben.requests, "get", side_effect=AssertionError("no request")):
            diagnostic = search(SearchEngine("Knaben", "", lambda q: knaben.search(q, []))).session.diagnostics[0]
            with RequestTrace() as trace:
                self.assertEqual(knaben.search("   ", [6000000]), [])
        self.assertEqual((diagnostic.status, diagnostic.message),
                         ("skipped", "Not searched: Knaben has no category for this search."))
        self.assertEqual(trace.skipped, "Not searched: the query is blank.")

    def test_reused_rows_send_no_request_and_are_still_an_answer(self):
        shared = SharedResults(60)
        engine = SearchEngine("Shared", "", lambda q: shared.run(q, lambda _q: []))
        search(engine)
        again = search(engine).session.diagnostics[0]
        self.assertEqual((again.status, again.requests), ("empty", 0))


class EmptyScreenTests(unittest.TestCase):
    def test_some_sources_failed_and_the_rest_found_nothing(self):
        results = search(SearchEngine("Broken", "", asks(requests.ConnectionError("down"))),
                         SearchEngine("Empty", "", lambda q: []))
        outcome = table.empty_search(results)
        self.assertEqual((outcome.kind, outcome.failed), ("partial", 1))
        line = ("Nothing found by the sources that answered; 1 couldn't be searched: "
                "Fixture / Broken: Network or HTTP request failed.")
        self.assertEqual(table.empty_reason_line(outcome), line)
        self.assertEqual(table.unsearched_reason(results), "")  # one source answered
        shown = render(results)
        self.assertIn(line, shown)
        self.assertIn("Search incomplete", shown)
        self.assertNotIn("No results came back", shown)
        self.assertNotIn("search failed", shown.casefold())

    def test_the_reason_names_its_source(self):
        # Before: "No source could be searched, so nothing came back: Source request timed out."
        results = search(SearchEngine("Slow", "", Mock(side_effect=requests.Timeout())))
        self.assertEqual(table.unsearched_reason(results), "Fixture / Slow: Source request timed out.")
        shown = render(results, 80, 24)
        self.assertIn("No source answered, so nothing came back: Fixture / Slow: Source request timed out.", shown)
        self.assertIn("Search failed", shown)

    def test_more_reasons_than_the_line_holds_are_counted(self):
        results = search(*(SearchEngine(name, "", asks(page(code))) for name, code in
                           (("One", 500), ("Two", 502), ("Three", 503))))
        line = table.empty_reason_line(table.empty_search(results))
        self.assertTrue(line.startswith("No source answered, so nothing came back: Fixture / One: Source returned "
                                        "HTTP 500. Fixture / Two: Source returned HTTP 502."), line)
        self.assertTrue(line.endswith("(+1 more: n lists them)"), line)
        self.assertIn("Fixture / Three: Source returned HTTP 503.", render(results, 160, 40))  # still a notice

    def test_a_search_the_user_stopped_did_not_fail(self):
        finish, release = threading.Event(), threading.Event()

        def slow(_query):
            finish.set()  # the user presses Enter: "show what came back"
            release.wait(5)
            return []
        try:
            results = search(SearchEngine("Slow", "", slow), finish_event=finish)
        finally:
            release.set()
        self.assertTrue(results.session.stopped_by_user)
        self.assertEqual(table.empty_search(results).kind, "stopped")
        self.assertEqual(table.unsearched_reason(results), "")
        self.assertEqual(table.results_status(0, 0, 0, 0, 1, frozenset(), stopped=True), "search stopped")
        shown = render(results)
        self.assertIn("You stopped the search before every source answered", shown)
        self.assertNotIn("search failed", shown.casefold())

    def test_a_time_limit_is_still_a_failure(self):
        release = threading.Event()
        try:
            results = search(SearchEngine("Slow", "", lambda q: release.wait(5) and []), timeout=0.3)
        finally:
            release.set()
        self.assertFalse(results.session.stopped_by_user)
        self.assertEqual(table.empty_search(results).kind, "failed")


class MissingTitlesTests(unittest.TestCase):
    def note(self, **answers):
        def fetch(query):
            answer = answers.get(query, [row(f"{query} 1080p", len(query))])
            if isinstance(answer, Exception):
                raise answer
            return answer
        return missing_titles_note(search(SearchEngine("Example", "", fetch), queries=["Alpha", *answers]))

    def test_a_title_that_timed_out_is_not_a_title_without_torrents(self):
        self.assertEqual(self.note(Beta=[]), "No torrents for 1 of 2 titles: Beta")
        self.assertEqual(self.note(Beta=requests.Timeout()), "Couldn't search 1 of 2 titles (timed out): Beta")
        self.assertEqual(self.note(Beta=SearchError("Example is down.")), "Couldn't search 1 of 2 titles: Beta")
        self.assertEqual(self.note(Beta=[], Gamma=requests.Timeout()),
                         "No torrents for 1 of 3 titles: Beta\nCouldn't search 1 of 3 titles (timed out): Gamma")

    def test_each_kind_is_its_own_notice(self):
        def fetch(query):
            if query == "Gamma":
                raise requests.Timeout()
            return [] if query == "Beta" else [row(query)]
        results = search(SearchEngine("Example", "", fetch), queries=["Alpha", "Beta", "Gamma"])
        self.assertEqual(len(missing_titles_note(results).splitlines()), 2)
        # Beta's line, Gamma's line and Gamma's timeout notice: three notices, not two.
        self.assertIn("3 search notices", render(results, 160, 40))


class BatchLinkTests(unittest.TestCase):
    def test_a_failed_lazy_magnet_leaves_its_page_for_the_batch_summary(self):
        row = SearchResult(name="Game", info_hash="fg:1", source="FitGirl", page_url="https://fitgirl.test/game",
                           handle={"fg_post_url": "https://fitgirl.test/game"})
        with patch("torrent_finder.fitgirl.resolve_info_hash", return_value=None):
            outcome = acquisition.for_result(row).batch_item(row, download_dir="", cancel_event=threading.Event(),
                                                             set_status=lambda _status: None)
        self.assertEqual((outcome.ok, outcome.manual_url), (False, "https://fitgirl.test/game"))

    def test_a_resolver_reason_is_printed_and_none_keeps_the_generic_text(self):
        row = SearchResult(name="Game", info_hash="fg:1", source="FitGirl", page_url="https://fitgirl.test/game",
                           handle={"fg_post_url": "https://fitgirl.test/game"})
        for answer, words in ((None, "post layout changed or site unreachable"),
                              (SearchError("FitGirl showed DDoS-Guard's browser check."), "DDoS-Guard")):
            screen = Console(file=io.StringIO(), width=200)
            with self.subTest(words=words), \
                 patch("torrent_finder.fitgirl.resolve_info_hash",
                       **({"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer})), \
                 patch.object(acquisition, "console", screen), patch.object(acquisition.readchar, "readkey"), \
                 patch("torrent_finder.utils.start_esc_listener", return_value=threading.Event()):
                self.assertEqual(acquisition.for_result(row).pick(row).action, "back")
            self.assertIn(words, screen.file.getvalue())


class LooseEndTests(unittest.TestCase):
    """After the four fix branches met (2026-12-09)."""

    def test_a_failed_batch_item_carries_its_reason(self):
        reason = "FitGirl has removed this post (its page is gone)."
        row = {"name": "Hades", "source": "FitGirl", "info_hash": "fitgirl:1",
               "page_url": "https://fitgirl-repacks.site/hades/"}
        adapter = acquisition.for_result(row)
        with patch.object(type(adapter), "_resolve", side_effect=SearchError(reason)):
            outcome = adapter.batch_item(row, download_dir=".", cancel_event=threading.Event(),
                                         set_status=lambda _text: None)
        self.assertFalse(outcome.ok)
        self.assertEqual((outcome.manual_url, outcome.note_label()), (row["page_url"], reason))

    def test_an_alias_lookup_that_failed_says_so(self):
        from torrent_finder.providers.anime_provider import AnimeProvider
        from torrent_finder.resolvers import titles
        limited = SearchError("AniList is rate limiting requests (too many in a short time).")
        with patch.object(AnimeProvider, "_search_nyaa", lambda _self, q, *_rest: []), \
             patch.object(AnimeProvider, "_search_knaben", lambda *_a: []), \
             patch.object(AnimeProvider, "looks_up_aliases", True), \
             patch.object(titles, "known_aliases", lambda catalog, q, limit=3: ()), \
             patch.object(titles, "last_failure", return_value=limited):
            results = SearchSession([AnimeProvider()], ["Hiryuu no Shou"]).run()
        self.assertIn("Couldn't look up other names for “Hiryuu no Shou”: " + str(limited), results.notices)


if __name__ == "__main__":
    unittest.main()
