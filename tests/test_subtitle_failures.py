"""Subtitle searches use sources that work, and say which failed and why.

subliminal catches every provider error and only logs it. These tests run its
real ProviderPool against fake providers (no network) and check what the user
reads when a source fails, answers with nothing, or finds subtitles.
"""

import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import isolation  # noqa: F401 — isolate settings before importing the app
import requests
from babelfish import Language
from rich.console import Console
from subliminal import core as subliminal_core
from subliminal.exceptions import AuthenticationError, DownloadLimitExceeded, ServiceUnavailable
from subliminal.extensions import provider_manager
from subliminal.providers import Provider
from subliminal.providers.opensubtitlescom import OpenSubtitlesComError
from subliminal.refiners import hash as hash_refiner
from subliminal.subtitle import Subtitle
from subliminal.video import Episode

from torrent_finder import i18n, subtitles

SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"
MOVIE = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
EPISODE = "Some.Show.S01E02.720p.HDTV.x264-GROUP"


class FakeSubtitle(Subtitle):
    def get_matches(self, video):
        return set()


def fake_provider(name, *, found=(), init_error=None, list_error=None, download_error=None,
                  episodes_only=False, seen=None):
    """A subliminal provider entry whose plugin never touches the network."""

    class Fake(Provider):
        languages = frozenset({Language("eng"), Language("por")})

        def initialize(self):
            if init_error:
                raise init_error

        def terminate(self):
            pass

        def list_subtitles(self, video, languages):
            if seen is not None:
                seen.append(dict(video.hashes))
            if list_error:
                raise list_error
            listed = []
            for code in found:
                if Language(code) in languages:
                    subtitle = FakeSubtitle(Language(code), subtitle_id=f"{name}-{code}")
                    subtitle.provider_name = name
                    listed.append(subtitle)
            return listed

        def download_subtitle(self, subtitle):
            if download_error:
                raise download_error
            subtitle.set_content(SRT)

    if episodes_only:
        Fake.video_types = (Episode,)
    return SimpleNamespace(plugin=Fake)


def http_error(status):
    return requests.HTTPError(f"{status} error", response=Mock(status_code=status))


class SubtitleSearchTests(unittest.TestCase):
    def setUp(self):
        previous = i18n.current()
        self.addCleanup(i18n.use, previous)
        i18n.use("en")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.console = Console(file=io.StringIO(), width=400, color_system=None)
        for target, value in (("console", self.console), ("get_download_dir", lambda: self.folder),
                              ("opensubtitles_config", lambda: None), ("addic7ed_config", lambda: None)):
            patcher = patch.object(subtitles, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def search(self, name, providers, languages="eng", video_path=None):
        """Run the subtitle search against fake providers; returns (paths, output)."""
        with patch.object(subliminal_core, "provider_manager", providers), \
             patch.object(hash_refiner, "provider_manager", providers), \
             patch.object(self.console, "input", return_value=languages):
            paths = subtitles.download_subtitles(name, video_path=video_path)
        return paths, self.console.file.getvalue()

    def test_every_source_failing_says_which_and_why(self):
        paths, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", list_error=OpenSubtitlesComError("Bad Request")),
            "addic7ed": fake_provider("addic7ed", list_error=requests.ConnectionError("Name does not resolve")),
        })
        self.assertEqual(paths, [])
        self.assertIn("Couldn't search OpenSubtitles.com (HTTP 400), Addic7ed (unreachable).", output)
        self.assertNotIn("No subtitles found", output)
        self.assertNotIn("file hash", output)

    def test_sources_that_answered_with_nothing_keep_no_subtitles_found(self):
        paths, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom"),
            "addic7ed": fake_provider("addic7ed"),
        })
        self.assertEqual(paths, [])
        self.assertIn("No subtitles found matching that release.", output)
        self.assertIn("search again to match by file hash", output)
        self.assertNotIn("Couldn't", output)

    def test_a_source_that_does_not_cover_movies_is_not_a_failure(self):
        paths, output = self.search(MOVIE, {
            "opensubtitlescom": fake_provider("opensubtitlescom"),
            "addic7ed": fake_provider("addic7ed", episodes_only=True,
                                      list_error=AssertionError("never asked about a movie")),
        })
        self.assertEqual(paths, [])
        self.assertIn("No subtitles found matching that release.", output)
        self.assertNotIn("Couldn't", output)

    def test_a_movie_search_that_failed_blames_the_source_not_the_release(self):
        paths, output = self.search(MOVIE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", list_error=OpenSubtitlesComError("Bad Request")),
            "addic7ed": fake_provider("addic7ed", episodes_only=True),
        })
        self.assertEqual(paths, [])
        self.assertIn("✗ English — no subtitle found.", output)
        self.assertIn("Couldn't search OpenSubtitles.com (HTTP 400).", output)
        self.assertNotIn("Addic7ed", output)
        self.assertNotIn("No subtitles found", output)
        self.assertNotIn("file hash", output)

    def test_found_languages_are_saved_and_the_failure_explains_the_missing_one(self):
        paths, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", found=("eng",)),
            "addic7ed": fake_provider("addic7ed", list_error=requests.ReadTimeout("read timed out")),
        }, languages="eng, por")
        self.assertEqual(len(paths), 1)
        self.assertTrue(os.path.isfile(paths[0]))
        self.assertIn("✓ English", output)
        self.assertIn("✗ Portuguese — no subtitle found.", output)
        self.assertIn("Couldn't search Addic7ed (timed out).", output)
        self.assertIn("Saved to", output)

    def test_a_failure_is_not_mentioned_when_every_language_was_found(self):
        paths, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", found=("eng",)),
            "addic7ed": fake_provider("addic7ed", list_error=requests.ConnectionError()),
        })
        self.assertEqual(len(paths), 1)
        self.assertNotIn("Couldn't", output)

    def test_a_failed_download_is_told_apart_from_a_failed_search(self):
        paths, output = self.search(MOVIE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", found=("eng",),
                                              download_error=DownloadLimitExceeded()),
            "addic7ed": fake_provider("addic7ed", episodes_only=True),
        })
        self.assertEqual(paths, [])
        self.assertIn("Couldn't download from OpenSubtitles.com (download limit reached).", output)
        self.assertNotIn("Couldn't search", output)
        self.assertNotIn("No subtitles found", output)

    def test_a_rejected_login_names_the_source(self):
        _, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", init_error=AuthenticationError("bad password")),
            "addic7ed": fake_provider("addic7ed"),
        })
        self.assertIn("Couldn't search OpenSubtitles.com (login rejected).", output)
        self.assertNotIn("No subtitles found", output)

    def test_the_failure_reads_in_portuguese(self):
        i18n.use("pt-BR")
        _, output = self.search(EPISODE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", list_error=http_error(429)),
            "addic7ed": fake_provider("addic7ed", list_error=requests.ConnectionError()),
        })
        self.assertIn("Não foi possível buscar em OpenSubtitles.com (HTTP 429), Addic7ed (inacessível).", output)

    def test_a_downloaded_video_is_matched_by_its_hash(self):
        video_path = os.path.join(self.folder, f"{MOVIE}.mkv")
        with open(video_path, "wb") as video:
            video.truncate(11 * 1024 * 1024)  # the hash refiner skips files of 10 MB or less
        seen = []
        _, output = self.search(MOVIE, {
            "opensubtitlescom": fake_provider("opensubtitlescom", found=("eng",), seen=seen),
            "addic7ed": fake_provider("addic7ed", episodes_only=True),
        }, video_path=video_path)
        self.assertIn("for accurate sync", output)
        self.assertEqual(seen, [{"opensubtitlescom": hash_refiner.hash_opensubtitles(video_path)}])


class FailureReasonTests(unittest.TestCase):
    def setUp(self):
        previous = i18n.current()
        self.addCleanup(i18n.use, previous)
        i18n.use("en")

    def test_reasons(self):
        def wrapped(cause):
            try:
                try:
                    raise cause
                except requests.RequestException as error:
                    raise OpenSubtitlesComError(str(error)) from error
            except OpenSubtitlesComError as error:
                return error

        cases = [
            (http_error(429), "HTTP 429"),
            (OpenSubtitlesComError("Bad Request"), "HTTP 400"),
            (OpenSubtitlesComError("Too Many Requests"), "HTTP 429"),
            (ServiceUnavailable(), "HTTP 503"),
            (requests.ConnectionError("Failed to resolve 'www.podnapisi.net'"), "unreachable"),
            (requests.ConnectTimeout(), "timed out"),
            (wrapped(requests.ConnectionError("HTTPSConnectionPool(...)")), "unreachable"),
            (AuthenticationError("Cannot authenticate"), "login rejected"),
            (DownloadLimitExceeded(), "download limit reached"),
            (ValueError("odd\n answer"), "odd answer"),
            (ValueError(), "ValueError"),
        ]
        for error, reason in cases:
            with self.subTest(error=repr(error)):
                self.assertEqual(subtitles._failure_reason(error), reason)


class SubtitleSourceTests(unittest.TestCase):
    def test_only_working_providers_are_used(self):
        # Podnapisi's domain no longer resolves; TVsubtitles' search.php answers 403.
        self.assertEqual(subtitles.SUBTITLE_PROVIDERS, ["opensubtitlescom", "addic7ed"])
        self.assertTrue(set(subtitles.SUBTITLE_PROVIDERS) <= set(provider_manager.names()))


if __name__ == "__main__":
    unittest.main()
