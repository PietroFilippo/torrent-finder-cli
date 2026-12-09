"""SolidTorrents, now bitsearch: numeric categories (never 9, adult),
top-level seeders, and an answer without a results list is a failure (live
probes, 2026-12-09)."""

import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.providers import base
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.book_provider import BookProvider
from torrent_finder.providers.game_provider import GameProvider
from torrent_finder.providers.mobile_provider import MobileProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.providers.software_provider import SoftwareProvider
from torrent_finder.search_diagnostics import RequestTrace
from torrent_finder.search_errors import SearchError


def _row(n, category=2, **extra):
    return {"id": f"id{n}", "infohash": f"{n:X}" * 40, "title": f"Dune {n}", "size": 1000 + n,
            "category": category, "seeders": 280, "leechers": 252, "createdAt": "2025-09-06T23:26:52.131Z",
            **extra}


def _reply(payload, status=200, headers=None, text=""):
    reply = Mock(status_code=status, headers=headers or {}, text=text)
    reply.json.return_value = payload
    reply.raise_for_status.side_effect = None if status < 400 else Exception(f"HTTP {status}")
    return reply


class SolidTorrentsApiTests(unittest.TestCase):
    def setUp(self):
        cooldown = patch.object(base, "_SOLIDTORRENTS_COOLDOWN", base.Cooldown("SolidTorrents"))
        cooldown.start()
        self.addCleanup(cooldown.stop)

    def search(self, provider, replies):
        with RequestTrace() as trace, patch.object(base.requests, "get", side_effect=list(replies)) as get:
            try:
                rows = provider._search_solidtorrents("dune")
            except SearchError as error:
                rows = error
        return rows, trace.failures, get

    def test_each_provider_asks_for_its_category_numbers_on_bitsearch(self):
        expected = {MovieProvider: [2, 3], AnimeProvider: [4], SoftwareProvider: [5], MobileProvider: [5],
                    GameProvider: [6], BookProvider: [8]}
        for provider_class, categories in expected.items():
            with self.subTest(provider=provider_class.__name__):
                _, _, get = self.search(provider_class(), [_reply({"success": True, "results": []})] * 2)
                self.assertEqual([call.kwargs["params"]["category"] for call in get.call_args_list], categories)
                self.assertEqual({call.args[0] for call in get.call_args_list}, {"https://bitsearch.to/api/v1/search"})

    def test_adult_is_never_requested_and_its_rows_are_dropped(self):
        provider = MovieProvider()
        provider.solidtorrents_category = "all"  # no mapping: asks without a category
        rows, _, get = self.search(provider, [_reply({"results": [_row(1), _row(2, category=9)]})])
        self.assertNotIn("category", get.call_args.kwargs["params"])
        self.assertEqual([r.name for r in rows], ["Dune 1"])
        for categories in base._SOLIDTORRENTS_CATEGORIES.values():
            self.assertNotIn(9, categories)

    def test_rows_read_top_level_seeders_and_link_bitsearch(self):
        rows, failures, _ = self.search(AnimeProvider(), [_reply({"success": True, "results": [_row(1)]})])
        self.assertEqual(failures, [])
        row = rows[0]
        self.assertEqual((row.seeders, row.leechers, row.size), (280, 252, 1001))
        self.assertEqual(row.info_hash, "1" * 40)
        self.assertEqual(row.page_url, "https://bitsearch.to/torrent/id1")
        self.assertGreater(row.uploaded_at, 0)

    def test_the_older_swarm_shape_still_reads(self):
        old = {"_id": "x", "infohash": "B" * 40, "title": "Old", "swarm": {"seeders": 7, "leechers": 2}}
        rows, _, _ = self.search(AnimeProvider(), [_reply({"results": [old]})])
        self.assertEqual((rows[0].seeders, rows[0].leechers), (7, 2))

    def test_movies_and_tv_rows_are_merged_without_duplicates(self):
        rows, _, _ = self.search(MovieProvider(), [_reply({"results": [_row(1), _row(2)]}),
                                                   _reply({"results": [_row(2, category=3), _row(3, category=3)]})])
        self.assertEqual([r.name for r in rows], ["Dune 1", "Dune 2", "Dune 3"])

    def test_an_answer_without_a_results_list_is_a_failure(self):
        for payload in ({"success": False, "error": "bad"}, ["not", "an", "object"], {"results": None}):
            with self.subTest(payload=payload):
                rows, failures, _ = self.search(AnimeProvider(), [_reply(payload)])
                self.assertEqual(rows, [])
                self.assertEqual(failures, [("error", "SolidTorrents answered without a results list.")])

    def test_a_genuine_empty_answer_is_not_a_failure(self):
        rows, failures, _ = self.search(AnimeProvider(), [_reply({"success": True, "results": []})])
        self.assertEqual((rows, failures), ([], []))

    def test_an_anti_bot_check_is_blocked(self):
        check = _reply({}, 403, {"cf-mitigated": "challenge"}, "<title>Just a moment...</title>")
        error, _, _ = self.search(AnimeProvider(), [check])
        self.assertIsInstance(error, SearchError)
        self.assertEqual(error.status, "blocked")
        self.assertIn("SolidTorrents' Cloudflare browser check", str(error))


if __name__ == "__main__":
    unittest.main()
