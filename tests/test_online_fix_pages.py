"""Online-Fix: a Cloudflare check on search is blocked (no "press r" advice),
the homepage warm-up never fails a working search, and a hotlink page is
never saved as the .torrent (live report, 2026-12-09)."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import online_fix
from torrent_finder.search_diagnostics import RequestTrace
from torrent_finder.search_errors import SearchError

_EMPTY_SEARCH = '<form id="fullsearch"></form><aside>sidebar</aside>'


def _reply(text="", status=200, headers=None):
    return Mock(status_code=status, text=text, headers=headers or {})


class OnlineFixSearchAccessTests(unittest.TestCase):
    def setUp(self):
        for target, value in (("_last_search", 0.0), ("_recent", {}), ("_anon_session", None)):
            patcher = patch.object(online_fix, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        waits = patch.object(online_fix, "search_wait", return_value=True)
        waits.start()
        self.addCleanup(waits.stop)

    def search(self, replies):
        session = Mock(headers={})
        session.get.side_effect = list(replies)
        with RequestTrace() as trace, patch.object(online_fix.requests, "Session", return_value=session):
            try:
                rows = online_fix.search("Raft")
            except SearchError as error:
                rows = error
        return rows, trace.failures

    def test_a_cloudflare_check_on_search_is_blocked_without_retry_advice(self):
        check = _reply("<title>Just a moment...</title>", 403, {"cf-mitigated": "challenge"})
        error, _ = self.search([_reply("home"), check])
        self.assertIsInstance(error, SearchError)
        self.assertEqual(error.status, "blocked")
        self.assertIn("Online-Fix's Cloudflare browser check blocked the app", str(error))
        self.assertNotIn("Press r", str(error))
        self.assertIn("story=Raft", str(error))

    def test_other_http_errors_keep_the_retry_advice(self):
        error, _ = self.search([_reply("home"), _reply("oops", 500)])
        self.assertIsNone(error.status)
        self.assertIn("Press r to retry", str(error))

    def test_a_failed_homepage_warm_up_does_not_fail_the_search(self):
        for warm_up in (_reply("<title>Just a moment...</title>", 403, {"cf-mitigated": "challenge"}),
                        requests.ConnectionError("reset")):
            with self.subTest(warm_up=type(warm_up).__name__):
                online_fix._anon_session = None
                online_fix._recent.clear()
                rows, failures = self.search([warm_up, _reply(_EMPTY_SEARCH)])
                self.assertEqual(rows, [])
                self.assertEqual(failures, [])


class OnlineFixTorrentFileTests(unittest.TestCase):
    def download(self, headers, body):
        reply = MagicMock(status_code=200, headers=headers)
        reply.iter_content.return_value = [body]
        reply.__enter__.return_value = reply
        session = Mock()
        session.get.return_value = reply
        with tempfile.TemporaryDirectory() as folder, patch.object(online_fix, "_anon_http", return_value=session):
            path = online_fix.download_torrent_file("https://uploads.online-fix.me:2053/torrents/X/X.torrent",
                                                    folder, "X.torrent")
            return path, os.listdir(folder)

    def test_a_hotlink_page_is_not_saved_as_the_torrent(self):
        for headers, body in (({"Content-Type": "text/html"}, b"<html>Hotlinking is forbidden</html>"),
                              ({"Content-Type": "application/octet-stream"}, b"Forbidden")):
            with self.subTest(body=body):
                self.assertEqual(self.download(headers, body), (None, []))

    def test_a_torrent_is_saved(self):
        path, files = self.download({"Content-Type": "application/x-bittorrent"}, b"d8:announce3:urle")
        self.assertEqual(files, ["X.torrent"])
        self.assertTrue(path.endswith("X.torrent"))


if __name__ == "__main__":
    unittest.main()
