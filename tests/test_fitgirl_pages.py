"""FitGirl (behind DDoS-Guard since late 2026): a page that isn't a search page
is a failure, an anti-bot check is blocked, and a post that can't give its
magnet says why (live probes, 2026-12-09)."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import acquisition, fitgirl
from torrent_finder.search_control import SharedResults
from torrent_finder.search_errors import SearchError

_NO_HITS = '<html><body class="search search-no-results custom-background">Nothing Found</body></html>'
_POST = ('<article id="post-7" class="post category-lossless-repack"><h1 class="entry-title">'
         '<a href="https://fitgirl-repacks.site/hades/">Hades</a></h1></article>')
_MAGNET = "magnet:?xt=urn:btih:" + "AB" * 20 + "&dn=Hades"


def _reply(text="", status=200, headers=None):
    reply = Mock(status_code=status, text=text, headers=headers or {})
    reply.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(f"HTTP {status}")
    return reply


class FitGirlSearchPageTests(unittest.TestCase):
    def search(self, reply, query="Hades"):
        session = Mock()
        session.get.return_value = reply
        with patch.object(fitgirl, "_http", return_value=session), patch.object(fitgirl, "_shared", SharedResults(30.0)):
            return fitgirl.search(query), session

    def test_a_search_page_without_posts_is_an_empty_answer(self):
        rows, session = self.search(_reply(_NO_HITS), "Hades")
        self.assertEqual(rows, [])

    def test_a_page_that_is_not_a_search_page_is_a_failure(self):
        with self.assertRaises(SearchError) as caught:
            self.search(_reply("<html><body class='home blog'>Latest repacks</body></html>"))
        self.assertEqual(caught.exception.status, "error")
        self.assertIn("isn't its search results", str(caught.exception))

    def test_a_ddos_guard_check_is_blocked_and_links_the_search(self):
        check = _reply("<title>DDoS-Guard</title>", 403, {"server": "ddos-guard"})
        with self.assertRaises(SearchError) as caught:
            self.search(check, "Baldur's Gate 3")
        error = caught.exception
        self.assertEqual(error.status, "blocked")
        self.assertIn("FitGirl's DDoS-Guard browser check blocked the app", str(error))
        self.assertIn("can't pass", str(error))
        self.assertIn("https://fitgirl-repacks.site/?s=Baldur%27s+Gate+3", str(error))

    def test_posts_are_read_whatever_the_body_says(self):
        rows, _ = self.search(_reply(f"<body>{_POST}</body>"))
        self.assertEqual([r.name for r in rows], ["Hades"])


class FitGirlResolveTests(unittest.TestCase):
    def resolve(self, reply):
        session = Mock()
        if isinstance(reply, Exception):
            session.get.side_effect = reply
        else:
            session.get.return_value = reply
        reasons = []
        with patch.object(fitgirl, "_http", return_value=session):
            return fitgirl.resolve_info_hash("https://fitgirl-repacks.site/hades/", reasons), reasons

    def test_the_magnet_on_the_post_is_the_hash(self):
        self.assertEqual(self.resolve(_reply(f'<a href="{_MAGNET}">magnet</a>')), ("ab" * 20, []))
        self.assertEqual(fitgirl.resolve_info_hash(""), None)

    def test_failures_give_a_precise_reason(self):
        cases = (
            (_reply("<title>Page not found</title>", 404, {"server": "ddos-guard"}),
             "FitGirl has removed this post (its page is gone)."),
            (_reply("<title>DDoS-Guard</title>", 403, {"server": "ddos-guard"}),
             "FitGirl's browser check blocked the app, and the app can't pass it. Open the post in your browser."),
            (_reply("Bad gateway", 502), "FitGirl's site answered with an error; try again later."),
            (requests.ConnectionError("offline"), "Couldn't reach FitGirl's site; try again later."),
        )
        for reply, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.resolve(reply), (None, [reason]))

    def test_a_post_without_a_magnet_keeps_the_general_message(self):
        self.assertEqual(self.resolve(_reply("<p>no links</p>")), (None, []))

    def test_the_pick_shows_the_precise_reason(self):
        pick = acquisition.FitGirlAcquisition()
        row = {"name": "Hades", "fg_post_url": "https://fitgirl-repacks.site/hades/"}
        session = Mock()
        session.get.return_value = _reply("gone", 404)
        with patch.object(fitgirl, "_http", return_value=session):
            self.assertEqual(pick.resolve(row), (None, "FitGirl has removed this post (its page is gone)."))
        # The reason belongs to that pick only: the next one without a reason gets the general message.
        session.get.return_value = _reply("<p>no links</p>")
        with patch.object(fitgirl, "_http", return_value=session):
            self.assertEqual(pick.resolve(row), (None, acquisition.FitGirlAcquisition.error_text))
        self.assertEqual(pick.error_text, acquisition.FitGirlAcquisition.error_text)


if __name__ == "__main__":
    unittest.main()
