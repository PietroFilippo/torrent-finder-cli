"""Bugs found by the December 2026 audit of the screens and the command line."""

import io
import os
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

import isolation  # noqa: F401  # redirects saved settings before anything reads them
from isolation import isolate_store

from readchar import key as K
from rich.console import Console

from torrent_finder import i18n, main
from torrent_finder.name_rules import NameRules
from torrent_finder.providers import MANGA_GROUP, get_provider
from torrent_finder.resolvers import topics
from torrent_finder.resolvers.titles import CATALOGS, TitleMatch
from torrent_finder.resolvers.types import CreatorFacet, Entity, Work
from torrent_finder.search_errors import SearchError
from torrent_finder.ui import bookmarks as bookmarks_ui
from torrent_finder.ui import (chrome, combined, creator, discovery, inspector, layout, name_rules, prompts, result_filters, selector, table,
                               theme, titles)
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
        with open(os.devnull, "w") as nothing:
            for output in (io.StringIO(), nothing):  # as with "torrent-finder > file" or a pipe, and "> NUL"
                with self.subTest(output=output), patch("sys.stdout", output):
                    code, errors, loop = self._run("-y", "-q", "dune")
                self.assertEqual(code, 2)
                self.assertIn("needs an interactive terminal", errors)
                loop.assert_not_called()

    def test_a_terminal_starts_the_app(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

            def fileno(self):
                return 1
        with patch("sys.stdout", Terminal()), patch("sys.stdin", Terminal()), \
             patch.object(main.os, "get_terminal_size", return_value=os.terminal_size((80, 24))):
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


def run_inline(fn, _message, cancel=None):
    """_run_cancellable without its thread and spinner."""
    return False, fn()


class Script:
    """Answers arrow_select calls in order: each step names the title it expects and picks a row by value."""

    def __init__(self, *steps):
        self.steps, self.rows = list(steps), []

    def __call__(self, items, **kwargs):
        title = kwargs["title"]() if callable(kwargs["title"]) else kwargs["title"]
        self.rows.append((title, [(item.label, item.toggled) for item in items], kwargs))
        expected, value = self.steps.pop(0)
        assert title.startswith(expected), (title, expected)
        if callable(value):
            value = value(items)
        return None if value is None else next(i for i, item in enumerate(items) if item.value == value)


class AlternateTitleTests(unittest.TestCase):
    def setUp(self):
        isolate_store(self)
        self.match = TitleMatch("anime", "1", Work("Monster", ("MONSTER (TV)", "Monsutaa")))

    def test_adding_a_name_already_listed_ticks_that_name(self):
        def clear(items):
            for item in items[:3]:
                item.toggled = False
            return "add"
        script = Script(("Names", clear), ("Names", "search"))
        with patch.object(titles, "arrow_select", script), \
             patch.object(titles, "get_query_with_shortcut", return_value="monster"):
            self.assertEqual(titles.pick_names(self.match), ["Monster"])

    def flow(self, script, *, search_titles, typed, browse):
        with patch.object(titles, "arrow_select", script), patch.object(titles, "clear_screen"), \
             patch.object(titles, "_run_cancellable", side_effect=run_inline), \
             patch.object(titles, "search_titles", side_effect=search_titles), \
             patch.object(titles, "resolve_names", side_effect=lambda match: match), \
             patch.object(titles, "search_many", return_value=[]) as search, \
             patch.object(titles, "_notice"), \
             patch.object(titles, "get_query_with_shortcut", side_effect=typed):
            result = titles.title_search_flow(get_provider("anime"), None, browse)
        return result, search

    def test_esc_from_the_results_keeps_the_names_added_by_hand(self):
        script = Script(("Alternate", "manual"), ("Names", "add"), ("Names", "search"), ("Names", "search"))
        outcomes = iter(["back", "next"])
        result, search = self.flow(script, search_titles=None, typed=["Dune", "Duna"],
                                   browse=lambda *_a, **_k: next(outcomes))
        self.assertEqual(result, "next")
        self.assertEqual([call.args[1] for call in search.call_args_list], [["Dune", "Duna"]] * 2)

    def test_a_catalog_page_that_fails_returns_to_the_page_before(self):
        pages = iter([([self.match], True), SearchError("AniList did not answer.")])

        def search_titles(_catalog, _query, _page):
            value = next(pages)
            if isinstance(value, Exception):
                return value  # what _run_cancellable hands back for a SearchError
            return value
        script = Script(("Alternate", lambda items: items[0].value), ("Choose work", "next"), ("Choose work", None),
                        ("Alternate", None))
        self.flow(script, search_titles=search_titles, typed=["Monster"], browse=None)
        self.assertEqual(script.rows[2][1][0][0], "Monster")


class DiscoveryTests(unittest.TestCase):
    def test_a_works_page_that_fails_keeps_the_ticked_works(self):
        work = TitleMatch("anime", "1", Work("Saki"), "note")

        def tick_and_next(items):
            items[0].toggled = True
            return "next"
        script = Script(("Matching", tick_and_next), ("Matching", None))
        with patch.object(discovery, "arrow_select", script), \
             patch.object(discovery, "_lookup", side_effect=[([work], True), None]):
            discovery._browse_works(get_provider("anime"), CATALOGS[0], [topics.Topic("tag", "1", "Mahjong")], None, None)
        self.assertEqual(script.rows[1][1][0], ("Saki", True))


class CreatorTests(unittest.TestCase):
    def test_confirming_without_a_tick_stays_in_the_list_and_says_so(self):
        isolate_store(self)
        facet = CreatorFacet("studio", "Studio", search_entities=lambda name: [Entity("1", "Madhouse")],
                             list_works=lambda entity, page: ([Work("Paprika")], False))
        with patch.object(creator, "_run_cancellable", side_effect=run_inline), \
             patch.object(creator, "_name_input", return_value=None) as name_input, \
             patch.object(creator, "_works_select_prompt", side_effect=[("confirm", set()), None]) as picker:
            creator.creator_search_flow(get_provider("anime"), None, facet, None, initial_name="Madhouse")
        self.assertEqual(picker.call_count, 2)
        self.assertIn("Tick at least one title", picker.call_args.kwargs["note"])
        name_input.assert_called_once()


class ReturnToRowTests(unittest.TestCase):
    """A menu that opens again starts on the row it was left on."""

    def setUp(self):
        isolate_store(self)

    def opened_on(self, script) -> list:
        """The label each menu of *script* started on."""
        return [rows[kwargs.get("start_index", 0)][0] for _title, rows, kwargs in script.rows]

    def test_the_main_menu_returns_to_the_provider_that_was_left(self):
        books, anime, madokami = map(get_provider, ("books", "anime", "madokami"))
        seen = []

        def menu(**kwargs):
            seen.append(kwargs["focus"])
            return [books, "__actions__", None, None][len(seen) - 1]
        with patch("sys.argv", ["torrent", "-y"]), patch.object(main, "advise_limited_terminal"), \
             patch.object(main, "check_for_update", return_value=None), patch.object(main, "remove_moved_launchers"), \
             patch.object(main, "consume_update_report", return_value=None), patch.object(main, "console"), \
             patch.object(main, "provider_select_prompt", side_effect=menu), patch.object(main, "clear_screen"), \
             patch.object(main, "_provider_entry", return_value="provider"), \
             patch.object(main, "_quick_actions_flow", return_value=None), patch.object(main, "_goodbye"):
            main._main_loop()
        self.assertEqual(seen, [None, books, "__actions__", "__actions__"])

        for target, title, label in ((books, "Select", "Books"), (anime, "Select", "Anime"),
                                     ("__actions__", "Select", "Quick actions"), (madokami, "Select", "Manga")):
            script = Script((title, None))
            with patch.object(prompts, "arrow_select", script):
                prompts.provider_select_prompt(focus=target)
            self.assertEqual(self.opened_on(script), [label])
        script = Script(("Manga", None), ("Select", None))
        with patch.object(prompts, "arrow_select", script):
            prompts.provider_select_prompt(open_group=MANGA_GROUP, focus=madokami)
        self.assertEqual(self.opened_on(script), ["Madokami", "Manga"])

    def test_the_main_menu_keeps_its_row_when_the_update_row_joins_it(self):
        script = Script(("Select", "__download_dir__"), ("Select", None))

        def opened(items, **kwargs):
            index = script(items, **kwargs)
            kwargs["refresh"]()  # the update check answers while the menu is open
            return index
        with patch.object(prompts, "arrow_select", opened), patch.object(prompts, "download_dir_prompt"):
            prompts.provider_select_prompt(refresh_update=lambda: ({"kind": "git", "behind": 1}, "update"))
        self.assertEqual(self.opened_on(script)[1], "Download folder")

    def test_quick_actions_and_search_options_return_to_the_last_choice(self):
        script = Script(("Quick actions", "stats"), ("Quick actions", None))
        with patch.object(prompts, "arrow_select", script), patch("torrent_finder.ui.stats.stats_page"):
            main._quick_actions_flow(get_provider("anime"))
        self.assertEqual(self.opened_on(script)[1], "Usage stats")

        script = Script(("Search options", "__discover__"), ("Search options", None))
        with patch.object(prompts, "arrow_select", script), \
             patch("torrent_finder.ui.discovery.discovery_flow", return_value="back"):
            self.assertEqual(main._provider_entry(get_provider("anime"), None), "provider")
        self.assertEqual(self.opened_on(script)[1], "Discover by topic / genre")

    def test_settings_lists_return_to_the_edited_row(self):
        script = Script(("Filters", "exclude_keywords"), ("Filters", None))
        with patch.object(combined, "arrow_select", script), \
             patch.object(prompts, "get_query_with_shortcut", return_value="sample"):
            combined.combined_filter_menu(get_provider("all"))
        self.assertIn("exclude", self.opened_on(script)[1])

        script = Script(("Refine", ("sort", "size")), ("Refine", None))
        with patch.object(result_filters, "arrow_select", script):
            self.assertEqual(result_filters.refine_results("", "contains", "relevance"), ("", "contains", "size"))
        self.assertEqual(self.opened_on(script)[1], "Largest size")

        script = Script(("Literal", "phrase"), ("Literal", None))
        with patch.object(name_rules, "arrow_select", script), \
             patch.object(prompts, "get_query_with_shortcut", return_value="x"):
            name_rules.edit_name_rules(NameRules())
        self.assertEqual(self.opened_on(script)[1], "Exact phrase")

    def test_reading_one_notice_returns_to_it(self):
        script = Script(("Search notices", "Knaben: blocked"), ("Search notices", None))
        with patch("torrent_finder.ui.selector.arrow_select", script), \
             patch("torrent_finder.ui.search_diagnostics.read_details"):
            table._show_search_notices("Apibay: timed out\nKnaben: blocked")
        self.assertEqual(self.opened_on(script)[1], "Knaben")

    def test_removing_a_bookmark_stays_near_it_and_opening_one_returns_to_it(self):
        saved = [{"id": str(i), "kind": "search", "name": f"search {i}", "provider": "anime"} for i in range(4)]
        script = Script(("Bookmarks", lambda items: saved[2]), ("search 2", "remove"), ("Bookmarks", None))
        with patch.object(bookmarks_ui, "arrow_select", script), \
             patch.object(bookmarks_ui.bookmarks, "entries", side_effect=lambda: list(saved)), \
             patch.object(bookmarks_ui.bookmarks, "remove", side_effect=lambda _id: saved.pop(2)):
            bookmarks_ui.bookmark_menu()
        self.assertEqual(self.opened_on(script)[2], "search 3")
        script = Script(("Bookmarks", None))
        with patch.object(bookmarks_ui, "arrow_select", script), \
             patch.object(bookmarks_ui.bookmarks, "entries", return_value=saved):
            bookmarks_ui.bookmark_menu(focus="1")
        self.assertEqual(self.opened_on(script), ["search 1"])

    def test_adding_a_topic_does_not_leave_the_cursor_on_removing_it(self):
        topic = topics.Topic("tag", "1", "Mahjong")
        script = Script(("Topics", "add"), ("Choose the intended", topic), ("Topics", None))
        with patch.object(discovery, "arrow_select", script), \
             patch.object(discovery, "_lookup", return_value=[topic]), \
             patch.object(discovery, "get_query_with_shortcut", return_value="mahjong"):
            discovery._choose_topics(CATALOGS[0], [])
        self.assertEqual(self.opened_on(script)[2], "Add topic / keyword")


def table_frames(rows, keys, width=80, height=24, theme_name="citrinitas"):
    """The results table's frames while *keys* are pressed (then Esc), as plain text, and its answer."""
    theme.apply(theme_name)
    screen = Console(file=io.StringIO(), width=width, height=height, color_system="truecolor", force_terminal=True)
    with patch.object(table, "console", screen), \
         patch.object(table.readchar, "readkey", side_effect=[*keys, K.ESC]):
        answer = table.interactive_select(rows)
    frames = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", frame) for frame in screen.file.getvalue().split("\x1b[H")]
    return [frame for frame in frames if frame.strip()], answer


class ResultsTableTests(unittest.TestCase):
    def setUp(self):
        isolate_store(self)

    @staticmethod
    def rows(count):
        return [{"name": f"Release {i:03}", "source": "Knaben", "seeders": 3, "info_hash": f"{i:040x}"} for i in range(count)]

    def test_a_tall_window_fills_its_page_with_results(self):
        frames, _ = table_frames(self.rows(100), [], width=236, height=58)
        shown = re.findall(r"Release (\d{3})", frames[-1])
        self.assertGreater(len(set(shown)), 35)
        self.assertIn("page 1/3", frames[-1])
        frames, answer = table_frames(self.rows(100), [K.RIGHT, K.RIGHT, K.END, K.ENTER], width=236, height=58)
        self.assertEqual(answer, ("one", 99))
        frames, _ = table_frames(self.rows(100), [], width=80, height=24)
        self.assertIn("page 1/5", frames[-1])  # a short window keeps 20 a page and scrolls

    def test_a_name_with_line_breaks_or_escape_codes_takes_one_plain_row(self):
        rows = [{"name": "Dune\nPart\tTwo \x1b[2J\x1b]0;title\x07 [bold]1080p", "source": "Knaben"}, *self.rows(40)]
        frames, _ = table_frames(rows, [K.DOWN], width=60, height=24)
        self.assertRegex(frames[-1], r"\n[^\n]*Dune Part Two")
        self.assertNotIn("\x07", frames[-1])
        self.assertEqual(layout.one_line("Dune\x1b[2J\x1b]0;title\x07 1080p"), "Dune 1080p")  # table_frames drops colour codes itself
        self.assertIn("? keys", frames[-1])

    def test_the_view_line_shows_a_new_sort_after_an_older_message(self):
        with patch.object(table, "refine_results", return_value=("", "contains", "size")):
            theme.apply("citrinitas")
            screen = Console(file=io.StringIO(), width=80, height=24, color_system="truecolor", force_terminal=True)
            with patch.object(table, "console", screen), \
                 patch.object(table.readchar, "readkey", side_effect=["b", "f", K.ESC]):
                table.interactive_select(self.rows(3), on_bookmark=lambda rows: "Bookmarked")
        last = screen.file.getvalue().split("\x1b[H")[-1]
        self.assertIn("Largest size", last)
        self.assertNotIn("Bookmarked", last)


class SearchPromptTests(unittest.TestCase):
    def prompts_after(self, answers, outcome):
        """What each search prompt starts with (the line, the queued titles) when a search ends in *outcome*."""
        isolate_store(self)
        opened = []

        def prompt(*_args, initial="", initial_committed=None, **_kwargs):
            opened.append((initial, initial_committed))
            if len(opened) > len(answers):
                raise KeyboardInterrupt
            return answers[len(opened) - 1]
        with patch("sys.argv", ["torrent", "-y", "-t", "books"]), patch.object(main, "advise_limited_terminal"), \
             patch.object(main, "check_for_update", return_value=None), patch.object(main, "remove_moved_launchers"), \
             patch.object(main, "consume_update_report", return_value=None), patch.object(main, "console"), \
             patch.object(main, "clear_screen"), patch.object(main, "_goodbye"), \
             patch.object(main, "provider_select_prompt", return_value=None), \
             patch.object(main, "get_query_with_shortcut", side_effect=prompt), \
             patch.object(main, "_search_and_browse", return_value=outcome):
            main._main_loop()
        return opened

    def test_a_cancelled_search_puts_its_titles_back_in_the_field(self):
        cancelled = ("back", "[warning] Search cancelled[/warning]")
        self.assertEqual(self.prompts_after([["Dune"]], cancelled)[1], ("Dune", []))
        self.assertEqual(self.prompts_after([["Dune", "Emma"]], cancelled)[1], ("Emma", ["Dune"]))
        # Esc from the results: the search is in RECENT, and the field is empty for the next one.
        self.assertEqual(self.prompts_after([["Dune"]], ("back", None))[1], ("", []))


class BatchCopyTests(unittest.TestCase):
    def test_a_magnet_that_could_not_be_fetched_lists_its_page(self):
        rows = [{"name": "Dune", "source": "Apibay", "info_hash": "a" * 40},
                {"name": "Hades", "source": "FitGirl", "page_url": "https://fitgirl-repacks.site/hades/"},
                {"name": "Vol 1", "source": "Madokami", "mdk_path": "/x.cbz", "page_url": "https://manga.madokami.al/x"}]
        for chosen in ([0, 1, 2], [1]):
            screen = Console(file=io.StringIO(), width=100, color_system=None)
            with self.subTest(chosen=chosen), patch.object(main, "console", screen), patch.object(main, "clear_screen"), \
                 patch.object(main, "_magnet_for", side_effect=lambda row: "magnet:?x" if row["name"] == "Dune" else None), \
                 patch.object(main, "_copy_to_clipboard", return_value=True), patch.object(main, "wait_key"):
                main._batch_copy_magnets(rows, chosen)
            said = screen.file.getvalue()
            self.assertIn("Couldn't fetch the magnet of 1", said)
            self.assertIn("Grab manually: https://fitgirl-repacks.site/hades/", said)
            self.assertNotIn("manga.madokami.al", said)
            self.assertEqual("1 skipped (no magnet link)" in said, len(chosen) == 3)


class InspectorTests(unittest.TestCase):
    def test_recent_searches_with_long_names_keep_their_time(self):
        isolate_store(self)
        from torrent_finder.state import add_history_entry
        for name in ("Naki no Ryuu: Hiryuu no Shou", "The Lord of the Rings", "Dune"):
            add_history_entry(name, "manga")
        with patch.object(inspector, "_when", return_value="11mo ago"), \
             patch.object(inspector, "console", Console(file=io.StringIO(), width=120, height=36)):
            lines = inspector.continue_search({"query": "Dune", "provider": "manga"})
        narrowest = selector._PANE_MIN
        recent = [line.plain for line in lines if "Manga" in line.plain]
        self.assertEqual(len(recent), 2)
        for line in recent:
            self.assertTrue(line.endswith("11mo ago"))
            self.assertLessEqual(len(line), narrowest)


class AnnouncementTests(unittest.TestCase):
    def test_a_message_can_be_said_again_once_it_left_the_screen(self):
        chrome.clear_messages()
        self.addCleanup(chrome.clear_messages)
        chrome.announce("The update waits")
        self.assertEqual(chrome.take_message(), "The update waits")
        chrome.announce("The update waits")  # still on screen: not queued twice
        self.assertEqual(chrome.take_message(), "")
        chrome.announce("The update waits")  # U again, from a screen that no longer shows it
        self.assertEqual(chrome.take_message(), "The update waits")


class PromptTests(unittest.TestCase):
    def test_a_confirmation_is_drawn_again_when_the_window_changes(self):
        screen = Console(file=io.StringIO(), width=100, height=30, color_system="truecolor")
        drawn, redrawn = [], threading.Event()

        def record(_banner, _panel, width=None, **_kwargs):
            drawn.append(width)
            if len(drawn) > 1:
                redrawn.set()
            return True

        def key():
            screen.width = 50
            redrawn.wait(2)
            return "n"
        with patch.object(prompts, "console", screen), patch.object(selector, "_render", record), \
             patch("torrent_finder.ui.display.sys.stdout", io.StringIO()), \
             patch.object(prompts.readchar, "readkey", side_effect=key):
            self.assertFalse(prompts.confirm_prompt("Quit?"))
        self.assertEqual(drawn, [100, 50])

    def test_a_subtitle_path_takes_the_home_folder_and_refuses_a_folder(self):
        isolate_store(self)
        with tempfile.TemporaryDirectory() as home:
            subtitle = os.path.join(home, "episode.srt")
            open(subtitle, "w").close()
            for typed, mode in (("~/episode.srt", "external"), ("~", "auto")):
                with self.subTest(typed=typed), patch.dict(os.environ, {"USERPROFILE": home, "HOME": home}), \
                     patch.object(prompts, "arrow_select", Script(("Subtitle", "external"), ("External", "__type__"))), \
                     patch.object(prompts, "get_query_with_shortcut", return_value=typed), \
                     patch.object(prompts.console, "print"), patch.object(prompts, "wait_key"):
                    chosen = prompts.subtitle_source_prompt()
                self.assertEqual(chosen["mode"], mode)
                if mode == "external":
                    self.assertTrue(os.path.samefile(chosen["path"], subtitle))
