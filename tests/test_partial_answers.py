"""Rows already received survive a follow-up request that fails or runs out of
time (search audit, 2026-12-22)."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import apibay_cache, fitgirl
from torrent_finder.providers import base
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.search_control import SearchInterrupted
from torrent_finder.search_diagnostics import RequestTrace, record_interruption
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession


def reply(text="", payload=None, status=200, headers=None):
    response = Mock(status_code=status, text=text, headers=headers or {}, url="https://example.test/")
    response.json.return_value = payload
    response.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(response=response)
    return response


def out_of_time(*_args, **_kwargs):
    record_interruption(True)  # as search_request does when the budget is spent
    raise SearchInterrupted()


def answers(*steps):
    """A search_request that gives each step in turn: a reply, or a call."""
    queue = list(steps)

    def send(*_args, **_kwargs):
        step = queue.pop(0)
        return step if isinstance(step, Mock) else step()
    return send


class PartialAnswerTests(unittest.TestCase):
    def test_apibay_out_of_time_still_shows_its_last_good_rows(self):
        kept = SearchResult(name="Dune 2021", info_hash="a" * 40, source="Apibay")
        provider = MovieProvider()
        for engine in provider.engines:
            engine.set_mode("on" if engine.name == "Apibay" else "off")
        with patch.object(apibay_cache, "load", return_value=[kept]), \
                patch.object(base, "search_request", out_of_time):
            results = SearchSession([provider], ["Dune"]).run()
        self.assertEqual([row.name for row in results], ["Dune 2021"])
        self.assertEqual(results.session.diagnostics[0].status, "timeout")  # and r retries it

    def test_nyaa_keeps_the_feed_when_the_popular_lookup_runs_out_of_time(self):
        feed = reply('<rss xmlns:nyaa="https://nyaa.si/xmlns/nyaa"><channel><item><title>[X] Saki Zenkoku-hen - 01</title>'
                     f'<nyaa:infoHash>{"b" * 40}</nyaa:infoHash></item></channel></rss>')
        with RequestTrace() as trace, patch.object(base, "search_request", answers(feed)), \
                patch("torrent_finder.nyaa.search_request", out_of_time):
            rows = AnimeProvider()._search_nyaa("Saki")
        self.assertEqual(len(rows), 1)
        self.assertEqual([status for status, _message in trace.failures], ["timeout"])

    def test_fitgirl_keeps_page_one_when_page_two_runs_out_of_time(self):
        page = reply('<body class="search search-results"><article id="post-1" class="category-lossless-repack">'
                     '<h1 class="entry-title"><a href="https://fitgirl-repacks.site/dune/">Dune</a></h1></article>'
                     '<a class="next page-numbers" href="#">Older</a>')
        with patch.object(fitgirl, "search_request", answers(page, out_of_time)):
            self.assertEqual([row.name for row in fitgirl._search_once("Dune", ("Dune",))], ["Dune"])

    def test_solidtorrents_keeps_its_films_when_the_series_request_is_rate_limited(self):
        film = {"id": "x", "infohash": "C" * 40, "title": "Dune 2021", "category": 2}
        provider = MovieProvider()
        with RequestTrace() as trace, \
                patch.object(base, "_SOLIDTORRENTS_COOLDOWN", base.Cooldown("SolidTorrents")), \
                patch.object(base, "search_request", answers(reply(payload={"results": [film]}),
                                                             reply(status=429, headers={"Retry-After": "30"}))):
            rows = provider._search_solidtorrents("dune")
        self.assertEqual([row.name for row in rows], ["Dune 2021"])
        self.assertIn("slow down", trace.failures[-1][1])


if __name__ == "__main__":
    unittest.main()
