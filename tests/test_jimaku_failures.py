"""Jimaku says when it couldn't be reached, not that no series matched."""

import io
import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401 — isolate settings before importing the app
import requests
from rich.console import Console

from torrent_finder import i18n, jimaku

ENTRY = {"id": 7, "english_name": "Spy x Family"}


def answer(status=200, body=None):
    response = Mock(status_code=status)
    if isinstance(body, Exception):
        response.json.side_effect = body
    else:
        response.json.return_value = body
    return response


class JimakuFailureTests(unittest.TestCase):
    def setUp(self):
        previous = i18n.current()
        self.addCleanup(i18n.use, previous)
        i18n.use("en")
        self.console = Console(file=io.StringIO(), width=400, color_system=None)
        for target, value in (("console", self.console), ("jimaku_api_key", lambda: "key")):
            patcher = patch.object(jimaku, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_search(self, *responses):
        """Search with Jimaku answering *responses* in turn; returns (result, output)."""
        with patch.object(jimaku.requests, "get", side_effect=list(responses)) as get:
            result = jimaku.search_and_download("[Group] Spy x Family - 12 [1080p].mkv")
        self.assertEqual(get.call_count, len(responses))
        return result, self.console.file.getvalue()

    def test_a_failed_series_search_says_why(self):
        cases = [
            (answer(429), "HTTP 429"),
            (answer(503), "HTTP 503"),
            (answer(403), "HTTP 403"),
            (requests.ConnectionError("Failed to resolve 'jimaku.cc'"), "unreachable"),
            (requests.ReadTimeout(), "timed out"),
            (answer(200, ValueError("not JSON")), "unexpected response"),
            (answer(200, {"error": "nope"}), "unexpected response"),
        ]
        for response, reason in cases:
            with self.subTest(reason=reason):
                self.console.file = io.StringIO()
                result, output = self.run_search(response)
                self.assertIsNone(result)
                self.assertIn(f"Jimaku couldn't be reached ({reason}) — trying subliminal instead.", output)
                self.assertNotIn("No Jimaku series matched", output)

    def test_a_rejected_key_is_not_reported_as_no_match(self):
        result, output = self.run_search(answer(401))
        self.assertIsNone(result)
        self.assertIn("Jimaku rejected the API key (401) — check it in Credentials. Trying subliminal instead.", output)
        self.assertNotIn("No Jimaku series matched", output)
        self.assertNotIn("couldn't be reached", output)

    def test_an_empty_answer_is_still_no_match(self):
        result, output = self.run_search(answer(200, []))
        self.assertIsNone(result)
        self.assertIn("No Jimaku series matched — trying subliminal instead.", output)
        self.assertNotIn("couldn't be reached", output)

    def test_a_failed_file_listing_says_why(self):
        result, output = self.run_search(answer(200, [ENTRY]), answer(500))
        self.assertIsNone(result)
        self.assertIn("Jimaku couldn't be reached (HTTP 500) — trying subliminal instead.", output)
        self.assertNotIn("no downloadable files", output)

    def test_a_series_without_files_is_still_reported_as_such(self):
        result, output = self.run_search(answer(200, [ENTRY]), answer(200, [{"name": "notes"}, "junk"]))
        self.assertIsNone(result)
        self.assertIn("That series has no downloadable files — trying subliminal instead.", output)
        self.assertNotIn("couldn't be reached", output)

    def test_the_failure_reads_in_portuguese(self):
        i18n.use("pt-BR")
        _, output = self.run_search(requests.ConnectionError())
        self.assertIn("Não foi possível acessar o Jimaku (inacessível) — tentando subliminal.", output)


if __name__ == "__main__":
    unittest.main()
