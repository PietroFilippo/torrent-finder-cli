"""RuTracker says why it can't search, and stops repeating logins that can't work."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import rutracker
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.base import SearchEngine
from torrent_finder.providers.rutracker_provider import RuTrackerProvider
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession

# What rutracker.org/forum/login.php returned to a script in October 2026.
CHALLENGE = "<html><head><title>Just a moment...</title></head><body>cf-chl ... challenge-platform</body></html>"


class Page:
    def __init__(self, text="", status=200, headers=None, url="https://rutracker.org/forum/login.php"):
        self.text, self.status_code, self.headers, self.url = text, status, headers or {}, url
        self.encoding = "utf-8"


def login_with(page=None, cookies=None, error=None):
    session = Mock()
    session.cookies.get_dict.return_value = cookies or {}
    session.post.side_effect = error if error else (lambda *a, **k: page)
    with patch.object(rutracker.requests, "Session", return_value=session):
        return rutracker._login("user", "secret")


class LoginOutcomeTests(unittest.TestCase):
    def test_each_login_response_is_told_apart(self):
        cases = {
            "ok": dict(page=Page("<html>index</html>"), cookies={"bb_session": "1"}),
            "blocked": dict(page=Page(CHALLENGE, 403)),
            "captcha": dict(page=Page('<form><input name="cap_sid"></form>')),
            "rejected": dict(page=Page('<form><input name="login_username"></form>')),
            "unexpected": dict(page=Page("<html>Server error</html>", 500)),
            "unreachable": dict(error=requests.ConnectionError("down")),
        }
        for reason, response in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(login_with(**response)[1], reason)
        header_only = Page("<html></html>", 403, headers={"cf-mitigated": "challenge"})
        self.assertEqual(login_with(page=header_only)[1], "blocked")
        normal_page_with_script = Page('<form><input name="login_username"></form> challenge-platform', 200)
        self.assertEqual(login_with(page=normal_page_with_script)[1], "rejected")

    def test_credentials_menu_says_when_nothing_was_tested(self):
        with patch.object(rutracker, "_login", return_value=(None, "blocked")):
            ok, message = rutracker.test_credentials("user", "secret")
        self.assertIsNone(ok)
        self.assertIn("credentials not tested", message)


class LoginBackoffTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_session", None), ("_session_credentials", None), ("_blocked_until", 0.0),
                            ("_failed_login", "")):
            patcher = patch.object(rutracker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = patch.object(rutracker, "rutracker_config",
                                   return_value={"username": "user", "password": "secret"}).start()
        self.addCleanup(patch.stopall)

    def test_cloudflare_block_is_not_retried_for_a_while(self):
        with patch.object(rutracker, "_login", return_value=(None, "blocked")) as login:
            for _ in range(3):  # e.g. three queries of one search
                with self.assertRaises(SearchError) as caught:
                    rutracker._get_session()
                self.assertEqual(caught.exception.status, "blocked")
                self.assertIn("not a password problem", str(caught.exception))
            self.assertEqual(login.call_count, 1)
            rutracker._blocked_until = 0.0  # the pause is over
            with self.assertRaises(SearchError):
                rutracker._get_session()
            self.assertEqual(login.call_count, 2)

    def test_rejected_credentials_wait_until_they_change(self):
        with patch.object(rutracker, "_login", side_effect=[(None, "rejected"), (Mock(), "ok")]) as login:
            for _ in range(2):
                with self.assertRaises(SearchError) as caught:
                    rutracker._get_session()
                self.assertEqual(caught.exception.status, "rejected_login")
            self.assertEqual(login.call_count, 1)  # repeating a bad password invites RuTracker's captcha
            self.config.return_value = {"username": "user", "password": "fixed"}
            self.assertIsNotNone(rutracker._get_session())
            self.assertEqual(login.call_count, 2)

    def test_a_challenge_on_search_is_reported_as_blocked(self):
        session = Mock()
        session.get.return_value = Page(CHALLENGE, 403, url="https://rutracker.org/forum/tracker.php")
        rutracker._session, rutracker._session_credentials = session, ("user", "secret")
        with self.assertRaises(SearchError) as caught:
            rutracker.search("Saki")
        self.assertEqual(caught.exception.status, "blocked")
        self.assertGreater(rutracker._blocked_until, 0)


class FixtureAnime(AnimeProvider):
    def _init_engines(self):
        return [SearchEngine("Nyaa", "", lambda query: [SearchResult(name="Saki 01", info_hash="a" * 40,
                                                                         source="Nyaa")])]


class SiteProvider(RuTrackerProvider):
    """Asks rutracker.org itself, as the hidden direct engine does (rutracker.SITE_BLOCKED)."""

    def _init_engines(self):
        return [SearchEngine("RuTracker", "", self._search_rutracker)]


class BlockedInSearchTests(unittest.TestCase):
    def test_blocked_rutracker_is_explained_and_other_results_stay(self):
        blocked = rutracker._login_error("blocked")
        with patch.object(rutracker, "_get_session", side_effect=blocked):
            results = SearchSession([SiteProvider(), FixtureAnime()], ["Saki"], combined=True).run()
        self.assertEqual([r.name for r in results], ["Saki 01"])
        diagnostic = next(d for d in results.session.diagnostics if d.engine == "RuTracker")
        self.assertEqual(diagnostic.status, "blocked")
        self.assertFalse(diagnostic.retryable)  # r can't pass a browser check
        # The notice adds a link to the same search, which a browser can open (2026-12-09).
        self.assertIn(f"{blocked} Search it in your browser: {rutracker.browser_search_url('Saki')}",
                      results.notices)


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
        blocked = rutracker._login_error("blocked")
        with patch.object(rutracker, "_get_session", side_effect=blocked):
            results = SearchSession(list(providers), ["Mahjong"], combined=len(providers) > 1).run()
        return results, f"{blocked} Search it in your browser: {rutracker.browser_search_url('Mahjong')}"

    def test_a_search_no_source_could_run_says_so(self):
        from torrent_finder.ui import table
        results, reason = self.search(SiteProvider())
        self.assertEqual(table.empty_search(results),
                         table.EmptySearch("failed", (reason,), 1, (rutracker.browser_search_url("Mahjong"),)))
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

    def without_login(self, *queries, problem=""):
        with patch.object(rutracker, "rutracker_config", return_value=None), \
                patch.object(rutracker, "storage_problem", return_value=problem), \
                patch.multiple(rutracker, _session=None, _session_credentials=None, _blocked_until=0.0, _failed_login=""), \
                patch.object(rutracker, "_login") as login:
            results = SearchSession([SiteProvider()], list(queries)).run()
        login.assert_not_called()
        return results

    def test_no_login_is_needed(self):
        results = self.without_login("Saki")
        self.assertNotIn("Add your username", " ".join(results.notices))  # a login wouldn't get past the check
        opened, shown = self.press(results, "o")
        self.assertEqual(opened, ["https://rutracker.org/forum/tracker.php?nm=Saki"])
        self.assertIn("o open in your browser", shown)
        self.assertIn("Opened in your browser.", shown)
        self.assertIn("Could not open the browser", self.press(results, "o", opens=False)[1])

    def test_unreadable_saved_logins_are_named_and_the_link_stays(self):
        results = self.without_login("Saki", problem="Saved credentials can't be read.")
        self.assertIn("Saved credentials can't be read.", " ".join(results.notices))
        self.assertEqual(len(self.press(results, "o")[0]), 1)

    def test_each_press_opens_the_next_title(self):
        opened, shown = self.press(self.without_login("Saki", "Akagi"), "o", "o", "o")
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


RESULTS_PAGE = ('<table class="forumline tablesorter" id="tor-tbl"><tbody>'
                '<tr id="trs-tr-111"><td><a data-topic_id="111" class="med tLink tt-text bold">Saki 01</a></td>'
                '<td class="tor-size" data-ts_text="1400"></td><td><b class="seedmed">5</b></td>'
                '<td class="leechmed">1</td></tr></tbody></table>')
EMPTY_RESULTS_PAGE = '<table class="forumline tablesorter" id="tor-tbl"><tbody></tbody></table>'


class LoggedIn(unittest.TestCase):
    """A saved login and a live session whose next page is *page*."""

    def setUp(self):
        for name, value in (("_session", None), ("_session_credentials", ("user", "secret")),
                            ("_blocked_until", 0.0), ("_failed_login", "")):
            patcher = patch.object(rutracker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        config = patch.object(rutracker, "rutracker_config", return_value={"username": "user", "password": "secret"})
        config.start()
        self.addCleanup(config.stop)
        self.session = Mock()
        rutracker._session = self.session

    def answer(self, text, status=200, url="https://rutracker.org/forum/tracker.php?nm=Saki", **headers):
        self.session.get.return_value = Page(text, status, headers=headers, url=url)


class SearchPageTests(LoggedIn):
    """2026-12-09 audit: a page that isn't a results page read as "no results"."""

    def search(self):
        with self.assertRaises(SearchError) as caught:
            rutracker.search("Saki")
        return caught.exception

    def test_rows_and_a_real_empty_results_page(self):
        self.answer(RESULTS_PAGE)
        self.assertEqual([(row.name, row["rt_topic_id"]) for row in rutracker.search("Saki")], [("Saki 01", "111")])
        self.answer(EMPTY_RESULTS_PAGE)
        self.assertEqual(rutracker.search("Saki"), [])  # the table is there: nothing matched

    def test_a_page_without_the_results_table_is_not_an_empty_search(self):
        self.answer("<html><body>Технические работы</body></html>")
        error = self.search()
        self.assertEqual(error.status, "error")
        self.assertIn("RuTracker returned a page the app can't read", str(error))
        self.assertIs(rutracker._session, self.session)  # nothing says the login ended

    def test_the_login_form_instead_of_results_is_an_expired_login(self):
        self.answer('<form action="login.php"><input name="login_username"></form>')
        error = self.search()
        self.assertEqual(error.status, "login_error")
        self.assertIn("ended the login session", str(error))
        self.assertIsNone(rutracker._session)  # the next search logs in again

    def test_a_refusal_without_a_browser_check_is_not_a_login_problem(self):
        self.answer("<html>Forbidden</html>", 403)
        error = self.search()
        self.assertEqual(error.status, "blocked")
        self.assertIn("refused the app access to its search (HTTP 403)", str(error))
        self.assertNotIn("login session", str(error))
        self.assertIn(rutracker.browser_search_url("Saki"), str(error))
        self.answer("<html>Server error</html>", 502)
        self.assertEqual(str(self.search()), "Source returned HTTP 502.")


class TopicResolveTests(LoggedIn):
    """2026-12-09 audit: every failed pick read "login expired or topic unavailable"."""

    TOPIC = "https://rutracker.org/forum/viewtopic.php?t=111"

    def resolve(self):
        with self.assertRaises(SearchError) as caught:
            rutracker.resolve_info_hash("111")
        return caught.exception

    def test_a_magnet_on_the_topic_page(self):
        self.answer('<a href="magnet:?xt=urn:btih:' + "A" * 40 + '">magnet</a>', url=self.TOPIC)
        self.assertEqual(rutracker.resolve_info_hash("111"), "a" * 40)
        self.assertIsNone(rutracker.resolve_info_hash(""))

    def test_a_blocked_login_says_so_and_links_the_topic(self):
        rutracker._session = None
        with patch.object(rutracker, "_login", return_value=(None, "blocked")) as login:
            first, again = self.resolve(), self.resolve()
        self.assertEqual(login.call_count, 1)  # the pause holds for picks too
        for error in (first, again):
            self.assertEqual(error.status, "blocked")
            self.assertIn("Cloudflare browser check", str(error))
            self.assertIn(f"Open the topic in your browser: {self.TOPIC}", str(error))
            self.assertNotIn("login expired", str(error))

    def test_a_challenge_on_the_topic_page_starts_the_pause(self):
        self.answer(CHALLENGE, 403, url=self.TOPIC)
        error = self.resolve()
        self.assertEqual(error.status, "blocked")
        self.assertGreater(rutracker._blocked_until, 0)
        self.assertIn(self.TOPIC, str(error))

    def test_other_failures_name_themselves(self):
        cases = (
            (dict(text="<html>Forbidden</html>", status=403), "refused the app access to this topic"),
            (dict(text="<html>Not found</html>", status=404), "no longer has topic 111"),
            (dict(text="<html>Oops</html>", status=500), "HTTP 500"),
            (dict(text="<html>Тема не найдена</html>"), "has no magnet link"),
        )
        for page, words in cases:
            with self.subTest(words=words):
                self.answer(url=self.TOPIC, **page)
                self.assertIn(words, str(self.resolve()))
        self.session.get.side_effect = requests.ConnectionError("down")
        self.assertIn("could not be reached", str(self.resolve()))

    def test_a_login_that_keeps_expiring_is_not_retried_forever(self):
        self.answer("<form>login</form>", url="https://rutracker.org/forum/login.php")
        with patch.object(rutracker, "_login", return_value=(self.session, "ok")) as login:
            error = self.resolve()
        self.assertEqual(login.call_count, 1)
        self.assertEqual(error.status, "login_error")
        self.assertIn("kept sending the app to its login page", str(error))

    def test_the_pick_prints_the_reason_and_a_batch_keeps_the_topic_link(self):
        import io
        import threading

        from rich.console import Console
        from torrent_finder import acquisition
        row = SearchResult(name="Saki 01", info_hash="111", source="RuTracker", page_url=self.TOPIC,
                           handle={"rt_topic_id": "111"})
        self.answer(CHALLENGE, 403, url=self.TOPIC)
        screen = Console(file=io.StringIO(), width=300)
        with patch.object(acquisition, "console", screen), patch.object(acquisition, "wait_key"), \
             patch("torrent_finder.utils.start_esc_listener", return_value=threading.Event()):
            self.assertEqual(acquisition.for_result(row).pick(row).action, "back")
        shown = " ".join(screen.file.getvalue().split())
        self.assertIn("Cloudflare browser check", shown)
        self.assertNotIn("login expired", shown)
        outcome = acquisition.for_result(row).batch_item(row, download_dir="", cancel_event=threading.Event(),
                                                         set_status=lambda _status: None)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.manual_url, self.TOPIC)  # "Grab manually" in the batch summary
        self.assertIsNone(acquisition.magnet_for(row))  # copy-magnets stays quiet


if __name__ == "__main__":
    unittest.main()
