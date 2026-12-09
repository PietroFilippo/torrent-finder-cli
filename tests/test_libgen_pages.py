"""Libgen reads today's pages: rows linked only through get.php, Books+Fiction
topics, and a mirror that serves something other than a search page is a
failure, not "no results" (live probes, 2026-12-09)."""

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import libgen
from torrent_finder.search_diagnostics import RequestTrace
from torrent_finder.search_errors import SearchError

_ADS_MD5 = "92651ea7d95073ba4c8d345285b6bf74"
_GET_MD5 = "0123456789abcdef0123456789abcdef"


def _row(md5, link, title):
    return f"""
<tr>
  <td><a href="edition.php?id=1">{title}</a></td>
  <td>Moore, Alan</td><td>DC</td><td>1987</td><td>English</td><td>0</td>
  <td>40 MB</td><td>pdf</td>
  <td><a href="{link}?md5={md5}">1</a></td>
</tr>"""


_FILES_TAB = ('<ul class="nav nav-tabs "><li class="nav-item"><a class="nav-link active " '
              'href="/index.php?req=x&curtab=f">Files <span class="badge badge-primary">{count}</span></a></li></ul>')
_RESULTS_PAGE = ('<form id="formlibgen"></form>' + _FILES_TAB.format(count=2)
                 + '<table id="tablelibgen">'
                 + _row(_ADS_MD5, "/ads.php", "Watchmen")
                 + _row(_GET_MD5, "/get.php", "Watchmen (Deluxe)")
                 + "</table>")
# A search without hits has no results table, only the Files tab saying 0.
_NO_HITS_PAGE = '<form id="formlibgen"></form>' + _FILES_TAB.format(count=0)
_JUNK_PAGE = "<html><body><h1>502 Bad Gateway</h1></body></html>"


def _response(text="", status=200, headers=None):
    reply = Mock(status_code=status, text=text, headers=headers or {})
    return reply


def _search(replies):
    replies = list(replies)
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    with RequestTrace() as trace, patch.object(libgen.requests, "get", side_effect=get):
        try:
            rows = libgen.search("watchmen")
        except SearchError as error:
            rows = error
    return rows, trace.failures, calls


class LibgenRowsTests(unittest.TestCase):
    def test_rows_linked_only_through_get_php_are_kept(self):
        rows, failures, _ = _search([_response(_RESULTS_PAGE)])
        self.assertEqual([r["lg_md5"] for r in rows], [_ADS_MD5, _GET_MD5])
        self.assertEqual(rows[1].page_url, f"https://libgen.li/ads.php?md5={_GET_MD5}")
        self.assertEqual(failures, [])

    def test_search_asks_for_books_and_fiction(self):
        _, _, calls = _search([_response(_RESULTS_PAGE)])
        params = calls[0][1]["params"]
        self.assertIn(("req", "watchmen"), params)
        self.assertEqual([value for key, value in params if key == "topics[]"], ["l", "f"])


class LibgenPageCheckTests(unittest.TestCase):
    def test_a_search_page_without_hits_is_a_real_empty_answer(self):
        rows, failures, calls = _search([_response(_NO_HITS_PAGE)] * 3)
        self.assertEqual(rows, [])
        self.assertEqual(failures, [])
        self.assertTrue(libgen.is_search_page(_NO_HITS_PAGE))

    def test_pages_that_are_not_search_results_are_a_failure(self):
        rows, failures, _ = _search([_response(_JUNK_PAGE)] * 3)
        self.assertEqual(rows, [])
        self.assertEqual(failures, [("error", "Libgen's mirrors returned pages that aren't search results.")])

    def test_an_anti_bot_check_is_blocked_and_names_the_site(self):
        check = _response("<title>Just a moment...</title>", 403, {"cf-mitigated": "challenge"})
        rows, _, _ = _search([check, requests.ConnectionError("down"), _response(_JUNK_PAGE)])
        self.assertIsInstance(rows, SearchError)
        self.assertEqual(rows.status, "blocked")
        self.assertIn("Libgen", str(rows))
        self.assertIn("Cloudflare", str(rows))
        self.assertIn("can't pass", str(rows))

    def test_a_later_mirror_that_answers_forgets_earlier_failures(self):
        for answer in (_RESULTS_PAGE, _NO_HITS_PAGE):
            with self.subTest(answer=answer[:40]):
                rows, failures, _ = _search([requests.ConnectionError("down"), _response("", 500),
                                             _response(answer)])
                self.assertEqual(failures, [])
                self.assertEqual(len(rows), 2 if answer is _RESULTS_PAGE else 0)

    def test_network_failures_on_every_mirror_stay_recorded(self):
        rows, failures, _ = _search([requests.ConnectionError("down")] * 3)
        self.assertEqual(rows, [])
        self.assertEqual([status for status, _ in failures], ["error"] * 3)


class LibgenDownloadTests(unittest.TestCase):
    def download(self, headers, chunks):
        reply = Mock(status_code=200, headers=headers)
        reply.iter_content.return_value = list(chunks)
        reply.__enter__ = Mock(return_value=reply)
        reply.__exit__ = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as folder, patch.object(libgen.requests, "get", return_value=reply):
            path = libgen.download_file("https://libgen.li/get.php?md5=x", folder, "Watchmen.pdf")
            return path, os.listdir(folder)

    def test_a_web_page_is_not_saved_as_the_book(self):
        path, files = self.download({"Content-Type": "text/html; charset=UTF-8"}, [b"<!DOCTYPE html><html>"])
        self.assertIsNone(path)
        self.assertEqual(files, [])

    def test_the_book_itself_is_saved(self):
        path, files = self.download({"Content-Type": "application/pdf"}, [b"%PDF-1.7 ..."])
        self.assertEqual(os.path.basename(path), "Watchmen.pdf")
        self.assertEqual(files, ["Watchmen.pdf"])


if __name__ == "__main__":
    unittest.main()
