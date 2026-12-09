"""Subtitle searches use sources that work."""

import unittest

import isolation  # noqa: F401 — isolate settings before importing the app
from subliminal.extensions import provider_manager

from torrent_finder import subtitles


class SubtitleSourceTests(unittest.TestCase):
    def test_only_working_providers_are_used(self):
        # Podnapisi's domain no longer resolves; TVsubtitles' search.php answers 403.
        self.assertEqual(subtitles.SUBTITLE_PROVIDERS, ["opensubtitlescom", "addic7ed"])
        self.assertTrue(set(subtitles.SUBTITLE_PROVIDERS) <= set(provider_manager.names()))


if __name__ == "__main__":
    unittest.main()
