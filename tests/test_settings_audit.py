"""Saved settings, credentials, updates and launchers in awkward but real states."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from isolation import isolate_store, restart_store
from rich.console import Console
from torrent_finder import bookmarks, credentials, launcher_alias, settings_backup, state, stats, store, updates
from torrent_finder.providers import PROVIDERS
from torrent_finder.ui import storage


def temporary_folder(case) -> Path:
    directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(directory.cleanup)
    return Path(directory.name)


class HalfEmojiTests(unittest.TestCase):
    """A site's cut-off title can hold half of an emoji, which UTF-8 cannot write."""

    def test_it_does_not_block_every_later_save(self):
        path = isolate_store(self)
        stats.record_search("movies", "dune \ud83d", [])
        store.flush()
        state.commit_setting("language", "en")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["stats"]["top_queries"], {"dune \ud83d": 1})
        self.assertEqual(saved["settings"], {"language": "en"})

    def test_it_survives_a_bookmark_a_profile_and_a_backup(self):
        isolate_store(self)
        provider = next(p for p in PROVIDERS if p.slug == "movies")
        bookmarks.save_search(provider, "dune \ud83d")
        state.add_history_entry("dune \ud83d", "all", search_profile={"shared": {"include_keywords": ["\ud83d"]}})
        store.flush()
        restart_store()
        self.assertEqual(bookmarks.entries()[0]["name"], "dune \ud83d")
        target = temporary_folder(self) / "backup.json"
        settings_backup.export_settings(target, history=True)
        self.assertEqual(settings_backup.read_backup(target)["history"], state.load_history())


class StartFreshInTwoWindowsTests(unittest.TestCase):
    def test_the_file_another_window_started_fresh_is_kept(self):
        path = isolate_store(self)
        path.write_text("{damaged", encoding="utf-8")
        self.assertTrue(store.problem().damaged)
        path.write_text('{"bookmarks": ["other window"]}', encoding="utf-8")
        with self.assertRaises(store.SaveError):
            store.set_aside_unreadable()
        self.assertIsNone(store.problem())
        self.assertEqual(store.read(), {"bookmarks": ["other window"]})
        self.assertEqual([entry.name for entry in path.parent.glob("*unreadable*")], [])

    def test_the_startup_prompt_says_the_other_window_repaired_it(self):
        path = isolate_store(self)
        path.write_text("{damaged", encoding="utf-8")
        screen = Console(file=io.StringIO(), width=100)

        def start_fresh(items, **_kwargs):
            path.write_text("{}", encoding="utf-8")
            return next(i for i, item in enumerate(items) if item.value == "aside")
        with patch.object(storage, "arrow_select", side_effect=start_fresh), patch.object(storage, "console", screen), \
                patch.object(storage, "wait_key") as waited:
            storage.storage_problem_prompt()
        waited.assert_called_once()
        self.assertIn("Another window already repaired", screen.file.getvalue())


class WrongKindsOfValueTests(unittest.TestCase):
    """A hand-edited or foreign settings file never stops the app or a screen."""

    def test_the_app_starts_and_keeps_the_provider_choices_it_can_read(self):
        for broken in ({"engines": None}, {"active_presets": None}, {"preferred_presets": 3},
                       {"explicitly_disabled_engines": [["Apibay"]]}, {"name_rules": "x"},
                       {"name_rules": {"newer_rule": "x"}}, {"nyaa_category": []}):
            with self.subTest(broken=broken):
                isolate_store(self, {"providers": {"movies": {"result_sort": "seeds", **broken}}})
                provider = type(next(p for p in PROVIDERS if p.slug == "movies"))()
                state.load_state([provider])
                self.assertEqual(provider.result_sort, "seeds")
        for providers in (None, ["movies"], {"movies": "on"}):
            with self.subTest(providers=providers):
                isolate_store(self, {"providers": providers})
                state.load_state([type(next(p for p in PROVIDERS if p.slug == "movies"))()])

    def test_history_screens_and_new_searches_skip_odd_entries(self):
        good = {"query": "dune", "provider": "movies", "timestamp": "2026-10-03T12:00:00+00:00", "presets": []}
        isolate_store(self, {"history": ["text", {"query": 5, "provider": "movies"},
                                         {"query": "x", "provider": ["movies"]}, good]})
        state.load_state([])
        self.assertEqual(state.load_history(), [good])
        self.assertEqual(state.history_queries("movies"), ["dune"])
        self.assertEqual(state.creator_history("movies", "director"), [])
        self.assertEqual(list(state.history_notes("movies")), ["dune"])
        state.add_history_entry("alien", "movies")
        self.assertEqual(state.history_queries("movies"), ["alien", "dune"])

    def test_a_history_import_merges_into_odd_entries(self):
        imported = {"history": [{"query": "dune", "provider": "movies", "timestamp": "2026-10-03T12:00:00+00:00"}]}
        for history in (None, [{"query": 5}, {"query": "x", "provider": []}, {"kind": "creator", "name": 5}]):
            with self.subTest(history=history):
                isolate_store(self, {"history": history})
                store.commit(settings_backup.import_change(imported, "merge"))
                self.assertEqual(state.history_queries("movies"), ["dune"])

    def test_the_stats_screen_skips_odd_counters(self):
        from torrent_finder.ui import stats as screen
        for saved in ([1], {"top_queries": None, "searches_by_provider": 3, "total_runtime_s": None},
                      {"top_queries": {"dune": "many", "alien": 2}, "picked_count": "x", "session_count": "x"}):
            with self.subTest(saved=saved):
                isolate_store(self, {"stats": saved})
                screen._build_items(stats.get_all_stats())
                self.assertIn("0 sessions", screen.header_status(stats.get_all_stats()))

    def test_export_reads_past_a_malformed_section(self):
        isolate_store(self, {"settings": ["x"], "providers": None})
        target = temporary_folder(self) / "backup.json"
        settings_backup.export_settings(target)
        self.assertEqual(settings_backup.read_backup(target), {"providers": {}, "settings": {}})


class KnabenAutoBackupTests(unittest.TestCase):
    def test_an_auto_chosen_on_one_computer_stays_auto_on_a_new_one(self):
        isolate_store(self)
        provider = type(next(p for p in PROVIDERS if p.slug == "movies"))()
        engine = next(e for e in provider.engines if e.name == "Knaben")
        engine.set_mode("auto")
        state.save_state([provider])
        target = temporary_folder(self) / "backup.json"
        settings_backup.export_settings(target)
        for mode in ("merge", "replace"):
            with self.subTest(mode=mode):
                isolate_store(self)
                data = settings_backup.read_backup(target)
                _, preview = settings_backup.prepare_import(data, mode)
                self.assertNotIn("knaben_on_by_default", " ".join(preview))
                store.commit(settings_backup.import_change(data, mode))
                engine.set_mode("on")
                state.reload_state([provider])
                self.assertEqual(engine.mode, "auto")


class CredentialFileTests(unittest.TestCase):
    def setUp(self):
        self.path = temporary_folder(self) / "credentials.json"
        for name, value in (("_CRED_FILE", self.path), ("_file_cache", None)):
            patcher = patch.object(credentials, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for key in credentials._FILE_KEYS:
            os.environ.pop(key, None)

    def test_a_login_saved_or_cleared_in_another_window_is_used(self):
        self.assertIsNone(credentials.jimaku_api_key())
        self.path.write_text('{"jimaku_api_key": "fixture"}', encoding="utf-8")
        self.assertEqual(credentials.jimaku_api_key(), "fixture")
        self.path.write_text("{}", encoding="utf-8")
        self.assertIsNone(credentials.jimaku_api_key())

    def test_a_file_damaged_later_is_reported_without_losing_this_sessions_logins(self):
        self.path.write_text('{"jimaku_api_key": "fixture"}', encoding="utf-8")
        self.assertEqual(credentials.jimaku_api_key(), "fixture")
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(credentials.jimaku_api_key(), "fixture")
        self.assertIn("preserved", credentials.storage_problem())

    def test_saving_waits_out_a_program_that_briefly_holds_the_file(self):
        replace, held = os.replace, [PermissionError(13, "in use")]

        def busy_once(source, target):
            if held:
                raise held.pop()
            replace(source, target)

        with patch("os.replace", side_effect=busy_once):
            credentials.save_credentials({"JIMAKU_API_KEY": "fixture"})
        self.assertEqual(credentials.jimaku_api_key(), "fixture")

    def test_an_export_with_a_hand_typed_number_can_be_imported(self):
        self.path.write_text('{"jimaku_api_key": "fixture", "opensubtitles_password": 12345}', encoding="utf-8")
        target = self.path.with_name("backup.json")
        settings_backup.export_credentials(target)
        self.assertEqual(settings_backup.read_backup(target, credentials=True), {"JIMAKU_API_KEY": "fixture"})


class InstallKindTests(unittest.TestCase):
    def kind(self, package: Path) -> str:
        package.mkdir(parents=True)
        with patch.object(updates, "_REPO_DIR", str(package)):
            return isolation.INSTALL_KIND()

    def test_an_install_inside_someone_elses_repository_is_not_a_checkout(self):
        # "git" would offer that repository's commits and run git pull in it.
        folder = temporary_folder(self)
        subprocess.run(["git", "init", "-q", str(folder)], check=True, capture_output=True)
        self.assertNotEqual(self.kind(folder / ".venv" / "Lib" / "site-packages" / "torrent_finder"), "git")
        self.assertEqual(self.kind(folder / "torrent_finder"), "git")


class InstallerCommandTests(unittest.TestCase):
    def run_command(self, *command):
        lines = []
        code = updates._stream(list(command), io.StringIO(), lines.append)
        return code, lines

    def test_installer_commands_run_with_english_messages(self):
        # git's "Bereits aktuell." read as an update, and restarted the app into the same version.
        with patch.dict(os.environ, {"LANGUAGE": "de"}):
            code, lines = self.run_command(sys.executable, "-c", "import os; print(os.environ['LANGUAGE'])")
        self.assertEqual((code, lines), (0, ["en"]))

    @unittest.skipUnless(os.name == "nt", "batch files are Windows'")
    def test_a_pipx_that_is_a_batch_shim_runs(self):
        folder = temporary_folder(self)
        (folder / "pipx.bat").write_text("@echo off\necho shim %*\n", encoding="ascii")
        with patch.dict(os.environ, {"PATH": str(folder) + os.pathsep + os.environ["PATH"]}):
            self.assertEqual(self.run_command("pipx", "upgrade"), (0, ["shim upgrade"]))


class UpdateCheckDateTests(unittest.TestCase):
    def test_a_check_dated_in_the_future_does_not_stop_later_checks(self):
        isolate_store(self, {"settings": {"last_update_check": 2_000_000_000}})
        with patch.object(updates.time, "time", return_value=1_800_000_000):
            self.assertTrue(updates._due(False))
            state.save_setting("last_update_check", 1_800_000_000 - 60)
            self.assertFalse(updates._due(False))


@unittest.skipUnless(os.name == "nt", "runs a batch file")
class AccentedLauncherTests(unittest.TestCase):
    def test_the_quick_command_starts_the_app_from_an_accented_folder(self):
        for folder_name in ("José 100% & cia", "日本"):
            with self.subTest(folder=folder_name):
                folder = temporary_folder(self)
                home = folder / folder_name
                home.mkdir()
                (home / "app.py").write_text(
                    "import os, sys\nprint(ascii([os.getcwd(), *sys.argv[1:]]))\nsys.exit(7)\n", encoding="ascii")
                (home / "app.cmd").write_text(f'@"{sys.executable}" app.py %*\n', encoding="ascii")
                target = launcher_alias.LaunchTarget((str(home / "app.cmd"),), cwd=str(home))
                launcher = folder / "tf.cmd"
                with launcher.open("w", encoding="utf-8", newline="") as stream:
                    stream.write(launcher_alias._render_launcher(target, "win32"))
                result = subprocess.run(["cmd", "/d", "/c", str(launcher), "-q", "dune two"], capture_output=True)
                self.assertEqual(result.stdout.decode("ascii").strip(), ascii([str(home), "-q", "dune two"]),
                                 result.stderr)
                self.assertEqual(result.returncode, 7)


class SubtitleFileNameTests(unittest.TestCase):
    def test_a_release_name_windows_cannot_store_still_saves_the_subtitle(self):
        # "Dune: Part Two" left an empty file named "Dune"; "What If...?" failed.
        from babelfish import Language
        from subliminal.subtitle import Subtitle
        from torrent_finder import subtitles
        for name, saved in (("Dune: Part Two 2024 1080p", "Dune_ Part Two 2024 1080p.en.srt"),
                            ("What If...? S01E01 1080p", "What If..._ S01E01 1080p.en.srt"),
                            ("The.Matrix.1999.1080p-GROUP", "The.Matrix.1999.1080p-GROUP.en.srt")):
            with self.subTest(name=name):
                folder = temporary_folder(self)
                subtitle = Subtitle(Language("eng"), "1")
                subtitle.set_content(b"1\n00:00:01,000 --> 00:00:02,000\nHello\n")
                with patch.object(subtitles, "_fetch_best", return_value=([subtitle], [], [])), \
                     patch.object(subtitles, "get_download_dir", return_value=str(folder)), \
                     patch.object(subtitles, "opensubtitles_config", return_value=None), \
                     patch.object(subtitles, "addic7ed_config", return_value=None), \
                     patch.object(subtitles, "console") as console:
                    console.input.return_value = "eng"
                    paths = subtitles.download_subtitles(name)
                self.assertEqual(paths, [str(folder / saved)])
                self.assertEqual([entry.name for entry in folder.iterdir()], [saved])
                self.assertIn("Hello", (folder / saved).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
