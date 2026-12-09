"""YTS: an answer that isn't its API is a failure, a genuine "no movies" is
not, and the YTS lookup inside an Apibay attempt never fails Apibay
(live probes, 2026-12-09: yts.gg redirects to yts.pw)."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.providers import movie_provider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.search_diagnostics import RequestTrace

_NOT_API = "YTS answered with a page that is not its API; its address may have moved."
_MOVIE = {"id": 3175, "title": "Dune", "year": 1984, "title_long": "Dune (1984)",
          "url": "https://yts.pw/movies/dune-1984",
          "torrents": [{"hash": "A" * 40, "quality": "2160p", "type": "bluray", "seeds": 9, "peers": 1,
                        "size_bytes": 1000, "date_uploaded_unix": 1700000000}]}


def _json(payload, status=200):
    reply = Mock(status_code=status, headers={})
    reply.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(f"HTTP {status}")
    reply.json.return_value = payload
    return reply


def _html_page():
    reply = Mock(status_code=200, headers={"Content-Type": "text/html"})
    reply.raise_for_status.return_value = None
    # As requests raises it: a RequestException and a ValueError at once.
    reply.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
    return reply


def _search(replies):
    with RequestTrace() as trace, patch.object(movie_provider.requests, "get", side_effect=list(replies)) as get:
        rows = MovieProvider()._search_yts("dune")
    return rows, trace.failures, get


class YtsSearchTests(unittest.TestCase):
    def test_hosts_are_the_current_api_then_yts_pw(self):
        self.assertEqual(movie_provider.YTS_API_BASES,
                         ("https://movies-api.accel.li/api/v2/", "https://yts.pw/api/v2/"))
        _, _, get = _search([_html_page(), _html_page()])
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         ["https://movies-api.accel.li/api/v2/list_movies.json",
                          "https://yts.pw/api/v2/list_movies.json"])

    def test_a_page_that_is_not_the_api_is_a_failure(self):
        for second in (_html_page(), _json({"status": "error", "status_message": "x"})):
            with self.subTest(second=second):
                rows, failures, _ = _search([_json({"status": "error"}), second])
                self.assertEqual(rows, [])
                self.assertEqual(failures, [("error", _NOT_API)])

    def test_a_genuine_empty_answer_is_not_a_failure_and_stops(self):
        empty = {"status": "ok", "status_message": "Query was successful",
                 "data": {"movie_count": 0, "limit": 50, "page_number": 1}}
        rows, failures, get = _search([_json(empty)])
        self.assertEqual((rows, failures, get.call_count), ([], [], 1))

    def test_the_second_host_answering_forgets_the_first_failure(self):
        rows, failures, _ = _search([requests.ConnectionError("down"),
                                     _json({"status": "ok", "data": {"movie_count": 1, "movies": [_MOVIE]}})])
        self.assertEqual(failures, [])
        self.assertEqual([r.info_hash for r in rows], ["a" * 40])

    def test_rows_carry_the_movie_id_for_the_info_screen(self):
        rows, _, _ = _search([_json({"status": "ok", "data": {"movie_count": 1, "movies": [_MOVIE]}})])
        self.assertEqual(rows[0].name, "Dune (1984) [2160p bluray]")
        self.assertEqual(rows[0]["yts_id"], 3175)


class YtsInsideApibayTests(unittest.TestCase):
    def test_yts_failures_are_not_recorded_as_apibay_failures(self):
        provider = MovieProvider()
        with RequestTrace() as trace, \
                patch.object(movie_provider.requests, "get", side_effect=[_html_page(), _html_page()]), \
                patch("torrent_finder.providers.base.BaseProvider._apibay_retry_queries", return_value=iter(())):
            retries = list(provider._apibay_retry_queries("dune"))
        self.assertEqual(retries, [])
        self.assertEqual(trace.failures, [])

    def test_the_lookup_still_adds_the_release_year(self):
        provider = MovieProvider()
        payload = {"status": "ok", "data": {"movie_count": 1, "movies": [_MOVIE]}}
        with RequestTrace() as trace, \
                patch.object(movie_provider.requests, "get", return_value=_json(payload)), \
                patch("torrent_finder.providers.base.BaseProvider._apibay_retry_queries", return_value=iter(())):
            retries = list(provider._apibay_retry_queries("Dune"))
        self.assertEqual(retries, ["Dune 1984"])
        self.assertEqual(trace.failures, [])


if __name__ == "__main__":
    unittest.main()
