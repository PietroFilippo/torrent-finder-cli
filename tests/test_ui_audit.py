"""Bugs found by the December 2026 audit of the screens and the command line."""

import io
import unittest
from unittest.mock import patch

import isolation  # noqa: F401  # redirects saved settings before anything reads them
from isolation import isolate_store

from torrent_finder import main


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        isolate_store(self)

    def _run(self, *argv):
        """main() with *argv* and no terminal of its own: (exit code, stderr, the loop's mock)."""
        errors = io.StringIO()
        with patch("sys.argv", ["torrent-finder", *argv]), patch("sys.stderr", errors), \
             patch("torrent_finder.ui.keyboard.install"), patch.object(main, "_speak_argparse"), \
             patch.object(main, "_opened_in_profile_tab", return_value=False), \
             patch.object(main, "record_session_start"), patch.object(main, "add_runtime_seconds"), \
             patch.object(main, "_main_loop") as loop:
            try:
                main.main()
                code = 0
            except SystemExit as stopped:
                code = stopped.code
        return code, errors.getvalue(), loop

    def test_redirected_output_is_refused_with_one_line_instead_of_a_traceback(self):
        with patch("sys.stdout", io.StringIO()):  # as with "torrent-finder > file" or a pipe
            code, errors, loop = self._run("-y", "-q", "dune")
        self.assertEqual(code, 2)
        self.assertIn("needs an interactive terminal", errors)
        loop.assert_not_called()

    def test_a_terminal_starts_the_app(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True
        with patch("sys.stdout", Terminal()), patch("sys.stdin", Terminal()):
            code, _errors, loop = self._run("-y")
        self.assertEqual(code, 0)
        loop.assert_called_once()

    def _start(self, *argv):
        """_start_session with *argv*: what it wrote to stderr and its exit code (None when it started)."""
        errors = io.StringIO()
        with patch("sys.argv", ["torrent-finder", "-y", *argv]), patch("sys.stderr", errors), \
             patch.object(main, "check_for_update", return_value=None), patch.object(main, "advise_limited_terminal"), \
             patch.object(main, "remove_moved_launchers"), patch.object(main, "consume_update_report", return_value=None), \
             patch.object(main, "console"):
            try:
                main._start_session()
            except SystemExit as stopped:
                return errors.getvalue(), stopped.code
        return errors.getvalue(), None

    def test_creator_flags_that_cannot_work_are_errors_not_a_cleared_warning(self):
        for argv, said in ((("-t", "anime", "--by", "developer", "--name", "x"), "director, studio"),
                           (("-t", "anime", "--by", "director"), "--by requires --name"),
                           (("-t", "anime", "--by", "director", "--name", "  "), "--by requires --name"),
                           (("-t", "all", "--by", "director", "--name", "x"), "available: none"),
                           (("-t", "anime", "--name", "Hayao Miyazaki"), "--name requires --by")):
            with self.subTest(argv=argv):
                errors, code = self._start(*argv)
                self.assertEqual(code, 2)
                self.assertIn(said, errors)

    def test_creator_flags_that_work_start_the_lookup(self):
        self.assertEqual(self._start("-t", "anime", "--by", "director", "--name", "Hayao Miyazaki"), ("", None))
