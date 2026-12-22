"""Bugs found by the December 2026 audit of the screens and the command line."""

import io
import re
import unittest
from unittest.mock import patch

import isolation  # noqa: F401  # redirects saved settings before anything reads them
from isolation import isolate_store

from readchar import key as K
from rich.console import Console

from torrent_finder import i18n, main
from torrent_finder.providers import get_provider
from torrent_finder.ui import creator, prompts, selector, theme, titles
from torrent_finder.ui.selector import SelectItem


def frames_of(run, keys, width=80, height=24):
    """The selector frames *run* draws while *keys* are pressed (then Esc), as plain text."""
    drawn = []
    # Truecolor, as Rich caches a style's codes for the first colour system that draws it.
    screen = Console(file=io.StringIO(), width=width, height=height, color_system="truecolor")

    def record(_banner, panel, **_kwargs):
        out = Console(file=io.StringIO(), width=width, height=height, color_system="truecolor", force_terminal=True)
        out.print(panel)
        drawn.append(re.sub(r"\x1b\[[0-9;]*m", "", out.file.getvalue()))
        return True
    with patch.object(selector, "console", screen), patch.object(selector, "_render", record), \
         patch("torrent_finder.ui.display.sys.stdout", io.StringIO()), \
         patch.object(selector.readchar, "readkey", side_effect=[*keys, K.ESC]):
        result = run()
    return drawn, result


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


class SelectorTests(unittest.TestCase):
    def test_paging_shows_every_row(self):
        theme.apply("citrinitas")  # the frame takes four rows off the list
        items = [SelectItem(f"row {i:03}", i, description="Help that takes\nthree rows\nin the frame.") for i in range(120)]
        footer = "A notice.\nAnother notice.\n↑/↓ move  •  Enter choose  •  Esc back"
        for keys in ([K.DOWN] * 30 + [K.PAGE_DOWN] * 3, [K.END] + [K.UP] * 30 + [K.PAGE_UP] * 3):
            frames, _ = frames_of(lambda: selector.arrow_select(items, title="Long", footer=footer), keys)
            pages = [{int(word) for word in re.findall(r"row (\d{3})", frame)} for frame in frames[-4:]]
            with self.subTest(keys=keys[-1]):
                for before, after in zip(pages, pages[1:]):
                    seen = before | after
                    self.assertEqual(seen, set(range(min(seen), max(seen) + 1)), "rows skipped between two pages")
                    self.assertGreater(len(after - before), len(after) // 2, "a page moves most of a page")

    def test_the_cursor_stays_on_its_row_when_an_action_adds_or_removes_rows_above(self):
        items = [SelectItem("Top", "top", is_action=True), SelectItem("Extra", "extra", is_action=True),
                 SelectItem("Toggle", ("look", "plain"), is_action=True), SelectItem("Danger", "danger", is_action=True)]
        extra = items[1]

        def toggle(index, rows):
            if rows[index].value != ("look", "plain"):
                return False
            rows[:] = [row for row in rows if row is not extra] if extra in rows else [rows[0], extra, *rows[1:]]
            return True
        _, chosen = frames_of(lambda: selector.arrow_select(items, start_index=2, on_action=toggle),
                              [K.ENTER, K.ENTER, K.DOWN, K.ENTER])
        self.assertEqual(items[chosen].value, "danger")
        self.assertIn(extra, items)  # both presses reached the toggle, not the row after it


class FooterTests(unittest.TestCase):
    def test_a_sentence_opening_with_a_one_letter_word_is_no_key(self):
        i18n.use("pt-BR")
        for prose in ("A profile with that name already exists.",
                      i18n.t("Catalog identifies works; release availability varies."),
                      i18n.t("[error]The search was not removed:[/error] {error}", error="disk full")):
            with self.subTest(prose=prose):
                footer = theme.parse_footer(prose)
                self.assertEqual((len(footer.context), footer.keys), (1, []))
        keys = theme.parse_footer(i18n.t("Enter add/remove • Esc back • Catalog vocabulary varies")).keys
        self.assertEqual([key.plain.split()[0] for key in keys], ["Enter", "Esc"])
        self.assertEqual(len(theme.parse_footer("P provider: All  •  C run with current filters  •  A stop all").keys), 3)

    def test_the_portuguese_alternate_title_screen_names_its_keys(self):
        i18n.use("pt-BR")
        frames, _ = frames_of(lambda: titles.title_search_flow(get_provider("movies"), None, None), [])
        self.assertIn("Esc", frames[0])


class InterruptTests(unittest.TestCase):
    """Ctrl+C is Back in every nested screen; only the main menu, the search prompt and What's Next quit."""

    def setUp(self):
        isolate_store(self)

    def test_ctrl_c_on_a_notice_goes_back_instead_of_quitting_the_app(self):
        with patch.object(creator.readchar, "readkey", side_effect=KeyboardInterrupt), patch.object(creator, "console"):
            creator._notice("Configure TMDB_API_KEY in Credentials.")

    def test_ctrl_c_after_an_unusable_folder_goes_back(self):
        with patch.object(prompts, "arrow_select", side_effect=lambda items, **_kw: 2), \
             patch.object(prompts, "get_query_with_shortcut", return_value="D:/nowhere"), \
             patch("os.makedirs", side_effect=OSError("no such drive")), patch.object(prompts.console, "print"), \
             patch.object(prompts.readchar, "readkey", side_effect=KeyboardInterrupt):
            prompts.download_dir_prompt()

    def test_an_interrupted_pick_returns_to_the_same_results_view(self):
        views = []

        def table(_results, **kwargs):
            views.append(kwargs["view_state"])
            views[-1].query = "1080p"
            return ("one", 0) if len(views) == 1 else None
        with patch.object(main, "interactive_select", side_effect=table), patch.object(main, "clear_screen"), \
             patch.object(main.acquisition, "for_result", side_effect=KeyboardInterrupt), \
             patch("torrent_finder.qbittorrent.configured", return_value=True):
            self.assertEqual(main.browse_results(get_provider("movies"), [{"name": "Dune"}]), "back")
        self.assertIs(views[0], views[1], "the filter, order, ticks and focus were forgotten")
