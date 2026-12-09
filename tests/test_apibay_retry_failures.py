"""APIBay: when one encoding answers, the other's failure is forgotten, and a
search that finds nothing explains APIBay's false "No results returned"."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.providers.game_provider import GameProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.search_diagnostics import RequestTrace

_ROW = {"id": "18", "name": "Elden Ring", "info_hash": "8" * 40, "seeders": "8", "leechers": "1",
        "size": "80", "category": "401", "added": "1652877231"}
_NO_RESULTS = [{"id": "0", "name": "No results returned", "info_hash": "0" * 40, "category": "0"}]


def _reply(payload):
    reply = Mock(status_code=200, headers={})
    reply.raise_for_status.return_value = None
    reply.json.return_value = payload
    return reply


class ApibayEncodingRetryTests(unittest.TestCase):
    def search(self, replies, query="elden"):
        provider = GameProvider()
        provider.apibay_cache_enabled = False
        provider.apibay_fallback_categories = ()
        with RequestTrace() as trace, \
                patch("torrent_finder.providers.base.requests.get", side_effect=list(replies)), \
                patch.object(provider, "_apibay_retry_queries", return_value=iter(())):
            rows = provider._search_apibay(query)
        return rows, trace.failures

    def test_the_transport_retry_answering_forgets_the_first_failure(self):
        rows, failures = self.search([requests.ConnectionError("reset"), _reply([_ROW])])
        self.assertEqual([r.name for r in rows], ["Elden Ring"])
        self.assertEqual(failures, [])

    def test_an_invalid_list_then_an_answer_is_not_a_failure(self):
        rows, failures = self.search([_reply({"error": "x"}), _reply([_ROW])], query="elden ring")
        self.assertEqual(len(rows), 1)
        self.assertEqual(failures, [])

    def test_no_results_then_a_failed_retry_is_an_empty_answer(self):
        rows, failures = self.search([_reply(_NO_RESULTS), requests.ConnectionError("reset")], query="elden ring")
        self.assertEqual((rows, failures), ([], []))

    def test_both_encodings_failing_stays_a_failure(self):
        rows, failures = self.search([requests.ConnectionError("reset")] * 2)
        self.assertEqual(rows, [])
        self.assertTrue(failures)
        self.assertEqual({status for status, _ in failures}, {"error"})


class ApibayEmptyHintTests(unittest.TestCase):
    def apibay(self, provider):
        return next(engine for engine in provider.engines if engine.name == "Apibay")

    def test_every_apibay_engine_explains_a_false_no_results(self):
        provider = MovieProvider()
        hint = self.apibay(provider).empty_hint("dune")
        self.assertIn('"No results returned"', hint)
        self.assertIn("a later search", hint)  # Knaben is searched already (On or Auto)

    def test_with_knaben_off_the_hint_points_to_it(self):
        provider = MovieProvider()
        next(engine for engine in provider.engines if engine.name == "Knaben").set_mode("off")
        self.assertIn("Knaben may list them", self.apibay(provider).empty_hint("dune"))


if __name__ == "__main__":
    unittest.main()
