"""Keep tests away from the user's saved settings; not a test module itself.

Importing this module redirects saved settings, credentials, the Apibay cache
and the default download folder to a temporary directory for the whole run.
Test discovery imports every test module before any test runs, so one import
protects the full suite; each module that reaches persistence imports it too,
so running it alone is safe.

It also starts every test, under unittest or pytest alike, from one
appearance: the Simple design with the default painting, the Windows
Terminal profile out of reach, and no full-screen view left open after it.
Every test also runs in English, whatever the machine's language or
``TORRENT_FINDER_LANG`` say, and starts with no Madokami rows shared from an
earlier test's search. The shell's terminal variables (``NO_COLOR``, ``TERM``
and the like) are cleared, so every machine draws the same frames.

No test reaches the network: a request to anything but this computer fails as
it does offline, and the update check knows no install to check.
Credentials set as environment variables are cleared too.
"""

import atexit
import functools
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

# The shell's terminal settings change what Rich draws (NO_COLOR drops the
# colours tests assert, TERM=dumb leaves a capture empty). Clear them before
# any console exists; tests of those settings set them themselves.
_TERMINAL_VARIABLES = ("NO_COLOR", "FORCE_COLOR", "TERM", "COLORTERM", "TTY_COMPATIBLE", "TTY_INTERACTIVE",
                       "COLUMNS", "LINES")
for _name in _TERMINAL_VARIABLES:
    os.environ.pop(_name, None)

import requests

from torrent_finder import apibay_cache, constants, credentials, madokami, open_books, store, updates
from torrent_finder.search_control import SharedResults

# A virus scanner may still hold a file a test just wrote; Windows then keeps the
# folder until the scan ends. That is no test failure: leave it to the system.
tempfile.TemporaryDirectory = functools.partial(tempfile.TemporaryDirectory, ignore_cleanup_errors=True)

_RUN_DIRECTORY = tempfile.mkdtemp(prefix="torrent-finder-tests-")
atexit.register(shutil.rmtree, _RUN_DIRECTORY, ignore_errors=True)
store.STATE_PATH = os.path.join(_RUN_DIRECTORY, "filter_state.json")
store.LEGACY_STATE_PATHS = []
store._atexit_registered = True  # never save leftover test changes at exit
store.SAVE_DELAY = None  # no background saves racing a later test; tests flush explicitly
credentials._CRED_FILE = Path(_RUN_DIRECTORY) / "credentials.json"
credentials._LEGACY_CRED_PATHS = []
credentials._file_cache = None
apibay_cache.CACHE_PATH = os.path.join(_RUN_DIRECTORY, "apibay_cache.json")
open_books.CATALOG_PATH = os.path.join(_RUN_DIRECTORY, "gutenberg_catalog.csv.gz")
constants.DOWNLOADS_DIR = os.path.join(_RUN_DIRECTORY, "downloads")
# The environment wins over the credential file: with real logins there, tests
# would search with them. Tests of these variables set them themselves.
for _name in (*credentials._FILE_KEYS, "TORRENT_FINDER_THEME", "TORRENT_SKIP_WARNING"):
    os.environ.pop(_name, None)

# A stub that misses its engine must not send the search to the real source.
_send = requests.adapters.HTTPAdapter.send
_refused: list[str] = []


def _send_locally(self, request, *args, **kwargs):
    host = urlsplit(request.url).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        _refused.append(host)
        raise requests.ConnectionError(f"tests stay off the network: {host}", request=request)
    return _send(self, request, *args, **kwargs)


requests.adapters.HTTPAdapter.send = _send_locally
# A startup test that leaves the update check on starts a thread that outlives
# it: this one ends without fetching the user's checkout or loading the store,
# which by then is the next test's.
INSTALL_KIND = updates.install_kind  # the real one, for the test of it
updates.install_kind = lambda: "unknown"

# Books searches look up the requested work's author on Open Library, and Manga
# searches that find nothing look up other titles on AniList (films on TMDB or
# Wikidata); tests that cover
# them switch these back on with a stubbed lookup.
from torrent_finder.providers.anime_provider import AnimeProvider  # noqa: E402
from torrent_finder.providers.book_provider import BookProvider  # noqa: E402
from torrent_finder.providers.madokami_provider import MadokamiProvider  # noqa: E402
from torrent_finder.providers.manga_provider import MangaProvider  # noqa: E402
from torrent_finder.providers.movie_provider import MovieProvider  # noqa: E402
BookProvider.looks_up_authors = False
# Books' open libraries answer nothing unless a test stubs them (test_open_books
# covers them directly), so no Books search downloads Gutenberg's catalog. The
# same goes for the Internet Archive's films (test_open_films).
BookProvider._search_gutenberg = BookProvider._search_archive = lambda self, query: []
MovieProvider._search_archive = lambda self, query: []
MangaProvider.looks_up_aliases = False
AnimeProvider.looks_up_aliases = False
MadokamiProvider.looks_up_aliases = False
MovieProvider.looks_up_aliases = False
# Nor does a test expect the Auto engine that asks RuTracker's listings; its own tests turn it on.
ASKS_RUTRACKER = {name for name, provider in vars().copy().items() if getattr(provider, "backs_up_with_rutracker", False)}
for _provider in (AnimeProvider, BookProvider, MangaProvider, MovieProvider):
    _provider.backs_up_with_rutracker = False

# Rich takes a console that writes to a file on Windows for the legacy console
# and draws it one column narrower; terminals (Windows Terminal, and CI's
# Linux) use the full width, so tests do too, on every platform.
import rich.console  # noqa: E402
import rich.style  # noqa: E402

rich.console.detect_legacy_windows = lambda: False

# Rich keeps a style's escape codes from its first use, in the colours that
# console had: a test of true colour passed or failed by what ran before it.
_make_ansi_codes = rich.style.Style._make_ansi_codes


def _ansi_codes_for_this_console(self, color_system):
    codes = _make_ansi_codes(self, color_system)
    self._ansi = None
    return codes


rich.style.Style._make_ansi_codes = _ansi_codes_for_this_console

# Athanor is the app's default design, but most layout tests describe the
# Simple design's frames, and tests that start the app apply its startup
# appearance: every test starts and ends on this baseline. Tests of Athanor
# or of the Windows Terminal profile opt in themselves.
from torrent_finder import i18n, paintings, security, terminal_profile  # noqa: E402
from torrent_finder.ui import appearance, display, theme  # noqa: E402
from torrent_finder.ui import downloads as downloads_ui  # noqa: E402

# The app's own default, kept for the test that checks it; the baseline below
# turns background downloads off for the suite.
SHIPPED_BACKGROUND_DEFAULT = downloads_ui.DEFAULT_ENABLED

BASELINE = ("quiet", "bar", "comfortable")
# The real language probes, for the tests of the probes themselves; every test sees English ones.
SYSTEM_PROBES = {"system_language": i18n.system_language, "system_region": i18n.system_region}


def _english_system(environ=None, platform=None) -> str:
    return "en-US"


def restore_baseline() -> None:
    palette, focus, density = theme.current()
    if (palette.key, focus, density) != BASELINE:
        theme.apply(BASELINE[0], focus=BASELINE[1], density=BASELINE[2])
    appearance._session["painting"] = paintings.DEFAULT
    appearance._session["placement"] = paintings.DEFAULT_PLACEMENT
    appearance._session["companion"] = ""
    # Most tests describe downloads that hold the screen (the default before
    # v0.12); tests of background downloads turn the setting on themselves.
    downloads_ui.DEFAULT_ENABLED = False
    appearance._session["fonts"] = appearance.DEFAULT_FONTS
    appearance._session["colours"] = appearance.DEFAULT_COLOURS
    appearance._session["profile"] = appearance.DEFAULT_PROFILE
    # The suite asserts English text, also on a Portuguese machine or with the variable set.
    os.environ.pop(i18n.ENV, None)
    i18n.use("en")
    i18n._session["source"] = "system"
    security._exposure["state"] = None  # no network check ran yet, whatever an earlier test's one found


def _stayed_offline() -> None:
    hosts = sorted(set(_refused))
    _refused.clear()
    if hosts:
        raise AssertionError(f"the test asked the network for {', '.join(hosts)}: a stub missed")


def _screens_closed() -> None:
    left_open = display.depth()
    display._views.clear()
    if left_open:
        raise AssertionError(f"{left_open} full-screen view(s) left open")


_run = unittest.TestCase.run


def _run_from_baseline(self, result=None):
    restore_baseline()
    self.addCleanup(_stayed_offline)
    self.addCleanup(_screens_closed)  # runs after the test's own cleanups, reported like them
    # The real Windows Terminal folder and the Store Python's cmd calls stay out of reach.
    with patch.object(terminal_profile, "supported", lambda environ=None: False), \
         patch.object(terminal_profile, "_package_family", lambda: ""), \
         patch.object(i18n, "system_language", _english_system), \
         patch.object(i18n, "system_region", _english_system),          patch.object(madokami, "_shared", SharedResults(madokami._shared.seconds)):
        try:
            return _run(self, result)
        finally:
            restore_baseline()


if not getattr(unittest.TestCase.run, "from_baseline", False):  # once, even if imported twice
    _run_from_baseline.from_baseline = True
    unittest.TestCase.run = _run_from_baseline
restore_baseline()


def isolate_store(case, data=None, path=None) -> Path:
    """Give one test a fresh store backed by its own settings file; undone on cleanup.

    *data*, when given, is written as the saved file before the first read.
    *path* places that file in a directory the test already owns.
    """
    if path is None:
        # A virus scanner may still hold the settings file just written: Windows then
        # keeps it until the scan ends, so the folder can't go yet. Leave it to the OS.
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        case.addCleanup(directory.cleanup)
        path = Path(directory.name) / "filter_state.json"
    if data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    for name, value in (("STATE_PATH", str(path)), ("LEGACY_STATE_PATHS", []),
                        ("_cache", None), ("_pending", []), ("_signature", None),
                        ("_problem", None), ("_save_scheduled", False)):
        patcher = patch.object(store, name, value)
        patcher.start()
        case.addCleanup(patcher.stop)
    return path


def restart_store() -> None:
    """Forget the in-memory view, like a new app session reading the same file."""
    store._cache, store._signature, store._problem = None, None, None
    store._pending.clear()
