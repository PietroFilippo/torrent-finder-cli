"""A site that refuses the app: the search says why, and o opens it in the browser."""

import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.base import SearchEngine
from torrent_finder.providers.rutracker_provider import browser_search_url
from torrent_finder.providers.rutracker_provider import RuTrackerProvider
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession

BLOCKED = "RuTracker's Cloudflare browser check blocked the app."


class FixtureAnime(AnimeProvider):
    def _init_engines(self):
        return [SearchEngine("Nyaa", "", lambda query: [SearchResult(name="Saki 01", info_hash="a" * 40,
                                                                         source="Nyaa")])]


def refused(query):
    raise SearchError(f"{BLOCKED} Search it in your browser: {browser_search_url(query)}", status="blocked",
                      browse_url=browser_search_url(query))


class SiteProvider(RuTrackerProvider):
    """A site whose every search meets a browser check."""

    def _init_engines(self):
        return [SearchEngine("RuTracker", "", refused)]


class BlockedInSearchTests(unittest.TestCase):
    def test_a_refusal_is_explained_and_other_results_stay(self):
        results = SearchSession([SiteProvider(), FixtureAnime()], ["Saki"], combined=True).run()
        self.assertEqual([r.name for r in results], ["Saki 01"])
        diagnostic = next(d for d in results.session.diagnostics if d.engine == "RuTracker")
        self.assertEqual(diagnostic.status, "blocked")
        self.assertFalse(diagnostic.retryable)  # r can't pass a browser check
        self.assertIn(f"{BLOCKED} Search it in your browser: {browser_search_url('Saki')}", results.notices)

    def test_the_link_holds_exactly_what_was_typed(self):
        self.assertIn("nm=Mahjong+H%C5%8Dr%C5%8Dki", browser_search_url("Mahjong Hōrōki"))


class ChallengeTests(unittest.TestCase):
    def test_browser_checks_are_told_apart_from_ordinary_pages(self):
        from torrent_finder.search_diagnostics import challenge
        page = lambda code, text="", **headers: Mock(status_code=code, text=text, headers=headers)
        self.assertEqual(challenge(page(403, "<title>Just a moment...</title>")), "Cloudflare")
        self.assertEqual(challenge(page(200, "", **{"cf-mitigated": "challenge"})), "Cloudflare")
        self.assertEqual(challenge(page(403, "", server="ddos-guard")), "DDoS-Guard")
        self.assertEqual(challenge(page(503, "Checking your browser - DDoS-Guard")), "DDoS-Guard")
        # Ordinary pages from those networks carry their scripts too.
        self.assertEqual(challenge(page(200, "cf-chl Just a moment", server="cloudflare")), "")
        self.assertEqual(challenge(page(200, "", server="ddos-guard")), "")
        self.assertEqual(challenge(page(404, "Not found", server="ddos-guard")), "")


class EmptyBecauseBlockedTests(unittest.TestCase):
    """User report, 2026-12-09: every RuTracker search showed "no results". Its
    Cloudflare check blocked the login, but the screen led with "No results came
    back" and, under 28 rows, never showed the reason."""

    def search(self, *providers):
        results = SearchSession(list(providers), ["Mahjong"], combined=len(providers) > 1).run()
        return results, f"{BLOCKED} Search it in your browser: {browser_search_url('Mahjong')}"

    def test_a_search_no_source_could_run_says_so(self):
        from torrent_finder.ui import table
        results, reason = self.search(SiteProvider())
        self.assertEqual(table.empty_search(results),
                         table.EmptySearch("failed", (reason,), 1, (browser_search_url("Mahjong"),)))
        self.assertEqual(table.results_status(0, 0, 0, 0, 1, frozenset(), failed=True), "search failed")

    def test_nothing_found_by_a_source_that_answered_is_still_no_results(self):
        from torrent_finder.ui import table

        class EmptyAnime(AnimeProvider):
            def _init_engines(self):
                return [SearchEngine("Nyaa", "", lambda query: [])]
        results, _reason = self.search(SiteProvider(), EmptyAnime())
        self.assertEqual(table.empty_search(results).kind, "partial")  # Nyaa answered: nothing is there
        self.assertEqual(table.empty_search([]), table.EmptySearch())  # no session, no diagnosis

    def test_the_reason_leads_the_empty_table_in_any_window(self):
        import io
        import re

        import readchar
        from rich.console import Console
        from torrent_finder.ui import table
        results, reason = self.search(SiteProvider())
        for width, height in ((144, 36), (120, 26), (80, 24)):
            with self.subTest(size=(width, height)):
                screen = Console(file=io.StringIO(), width=width, height=height, color_system=None,
                                 force_terminal=True)
                with patch.object(table, "console", screen), \
                     patch.object(table.readchar, "readkey", side_effect=[readchar.key.ESC]):
                    table.interactive_select(results)
                shown = " ".join(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[║│]", " ", screen.file.getvalue()).split())
                # "answered", not "could be searched": a timeout reads the same way (2026-12-09 audit).
                self.assertIn("No source answered, so nothing came back", shown)
                self.assertIn(" ".join(reason.split()[:8]), shown)  # the reason itself, wrapped or not
                self.assertNotIn("No results came back", shown)
                self.assertIn("Search failed", shown)


class OpenInBrowserTests(unittest.TestCase):
    """o on the empty results opens the search a site refused the app (2026-12-23)."""

    def press(self, results, *keys, opens=True):
        import io
        import readchar
        from rich.console import Console
        from torrent_finder.ui import table
        screen = Console(file=io.StringIO(), width=120, height=30, color_system=None, force_terminal=True)
        with patch.object(table, "console", screen), \
                patch.object(table, "open_in_browser", return_value=opens) as browser, \
                patch.object(table.readchar, "readkey", side_effect=[*keys, readchar.key.ESC]):
            table.interactive_select(results)
        return [call.args[0] for call in browser.call_args_list], screen.file.getvalue()

    def refused(self, *queries):
        return SearchSession([SiteProvider()], list(queries)).run()

    def test_o_opens_the_refused_search(self):
        results = self.refused("Saki")
        opened, shown = self.press(results, "o")
        self.assertEqual(opened, ["https://rutracker.org/forum/tracker.php?nm=Saki"])
        self.assertIn("o open in your browser", shown)
        self.assertIn("Opened in your browser.", shown)
        self.assertIn("Could not open the browser", self.press(results, "o", opens=False)[1])

    def test_each_press_opens_the_next_title(self):
        opened, shown = self.press(self.refused("Saki", "Akagi"), "o", "o", "o")
        self.assertEqual([url.rsplit("=", 1)[1] for url in opened], ["Saki", "Akagi", "Saki"])
        self.assertIn("Opened search 2 of 2", shown)

    def test_there_is_no_key_where_nothing_was_refused(self):
        session = SearchSession([FixtureAnime()], ["Saki"])
        opened, shown = self.press(session.run(), "o")
        self.assertEqual(opened, [])
        self.assertNotIn("open in your browser", shown)

    def test_only_web_pages_are_opened(self):
        from torrent_finder.utils import open_in_browser
        with patch("webbrowser.open", return_value=True) as browser:
            self.assertFalse(open_in_browser("file:///C:/Windows"))
            browser.assert_not_called()
            self.assertTrue(open_in_browser("https://rutracker.org/"))


if __name__ == "__main__":
    unittest.main()
