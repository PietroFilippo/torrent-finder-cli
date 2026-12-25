import json
import sys
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import credentials, madokami
from torrent_finder.providers.madokami_provider import MadokamiProvider
from torrent_finder.search_errors import SearchError
from isolation import isolate_store


class CredentialRecoveryTests(unittest.TestCase):
    def setUp(self):
        isolate_store(self)

    def test_legacy_credentials_migrate_without_deleting_source(self):
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory) / "old.json"
            new = Path(directory) / "stable.json"
            data = {"madokami_username": "fixture", "madokami_password": "test-only"}
            old.write_text(json.dumps(data), encoding="utf-8")
            with patch.object(credentials, "_CRED_FILE", new), \
                 patch.object(credentials, "_LEGACY_CRED_PATHS", [str(old)]), \
                 patch.object(credentials, "_file_cache", None):
                self.assertEqual(credentials._load_file(), data)
            self.assertEqual(json.loads(new.read_text()), data)
            self.assertEqual(json.loads(old.read_text()), data)

    def test_cleared_stable_file_does_not_restore_old_passwords(self):
        with tempfile.TemporaryDirectory() as directory:
            old, new = Path(directory) / "old.json", Path(directory) / "stable.json"
            old.write_text('{"madokami_password":"old"}')
            new.write_text('{}')
            with patch.object(credentials, "_CRED_FILE", new), \
                 patch.object(credentials, "_LEGACY_CRED_PATHS", [str(old)]), \
                 patch.object(credentials, "_file_cache", None):
                self.assertEqual(credentials._load_file(), {})

    def test_first_read_and_export_wait_for_another_windows_migration(self):
        from torrent_finder import store

        for read in (credentials._load_file, credentials.export_file_values):
            with self.subTest(read=read.__name__), tempfile.TemporaryDirectory() as directory:
                old, new = Path(directory) / "old.json", Path(directory) / "stable.json"
                old.write_text('{"jimaku_api_key":"old"}', encoding="utf-8")
                saved = {"jimaku_api_key": "new", "tmdb_api_key": "another integration"}

                @contextmanager
                def other_window_finishes(path, timeout):
                    # The other window migrates and saves before we acquire its lock.
                    new.write_text(json.dumps(saved), encoding="utf-8")
                    yield

                with patch.object(credentials, "_CRED_FILE", new), \
                     patch.object(credentials, "_LEGACY_CRED_PATHS", [str(old)]), \
                     patch.object(credentials, "_file_cache", None), \
                     patch.object(store, "_file_lock", side_effect=other_window_finishes) as lock:
                    values = read()
                    key = "jimaku_api_key" if read is credentials._load_file else "JIMAKU_API_KEY"
                    self.assertEqual(values[key], "new")
                    lock.assert_called_once_with(str(new), store.LOCK_TIMEOUT)
                self.assertEqual(json.loads(new.read_text(encoding="utf-8")), saved)

    def test_saving_after_parse_failure_preserves_original_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            original = b'{"madokami_password":"fixture",'
            path.write_bytes(original)
            with patch.object(credentials, "_CRED_FILE", path), \
                 patch.object(credentials, "_file_cache", None):
                self.assertEqual(credentials._load_file(), {})
                self.assertIn("preserved", credentials.storage_problem())
                with self.assertRaises(ValueError):
                    credentials.save_credentials({"TMDB_API_KEY": "fixture"})
            self.assertEqual(path.read_bytes(), original)

    def test_transient_read_error_is_retried(self):
        with patch.object(credentials, "_migrate_legacy_file"), \
             patch.object(credentials, "_transaction", side_effect=nullcontext), \
             patch.object(credentials, "_CRED_FILE") as path, \
             patch.object(credentials, "_file_cache", None), \
             patch.object(credentials, "_read_credentials", side_effect=[PermissionError(), {"x": "fixture"}]):
            path.exists.return_value = True
            self.assertEqual(credentials._load_file(), {})
            self.assertEqual(credentials._load_file(), {"x": "fixture"})

    def test_unreadable_legacy_file_cannot_be_overwritten_by_a_new_store(self):
        with tempfile.TemporaryDirectory() as directory:
            old, new = Path(directory) / "old.json", Path(directory) / "stable.json"
            old.write_text('{broken')
            with patch.object(credentials, "_CRED_FILE", new), \
                 patch.object(credentials, "_LEGACY_CRED_PATHS", [str(old)]), \
                 patch.object(credentials, "_file_cache", None):
                self.assertIn("preserved", credentials.storage_problem())
                with self.assertRaises(OSError):
                    credentials.save_credentials({"MADOKAMI_USERNAME": "fixture"})
            self.assertFalse(new.exists())
            self.assertEqual(old.read_text(), '{broken')

    def test_sessions_refresh_after_credentials_change_and_clear(self):
        first, second = Mock(), Mock()
        first.auth = ("fixture", "first")
        second.auth = ("fixture", "second")
        with patch.object(madokami, "_session", None), \
             patch.object(madokami, "madokami_config", side_effect=[
                 {"username": "fixture", "password": "first"},
                 {"username": "fixture", "password": "second"}, None]), \
             patch.object(madokami.requests, "Session", side_effect=[first, second]):
            self.assertIs(madokami._get_session(), first)
            self.assertIs(madokami._get_session(), second)
            self.assertIsNone(madokami._get_session())
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_a_login_nothing_uses_any_more_leaves_the_file(self):
        saved = {"madokami_username": "fixture", "rutracker_username": "old", "rutracker_password": "old-secret"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stable.json"
            path.write_text(json.dumps(saved))
            with patch.object(credentials, "_CRED_FILE", path), patch.object(credentials, "_file_cache", None), \
                 patch.object(credentials, "_LEGACY_CRED_PATHS", []):
                self.assertEqual(credentials.get_credential("MADOKAMI_USERNAME"), "fixture")
                self.assertEqual(json.loads(path.read_text()), {"madokami_username": "fixture"})
                before = path.stat().st_mtime_ns
                with patch.object(credentials, "_file_cache", None):
                    credentials.get_credential("MADOKAMI_USERNAME")
                self.assertEqual(path.stat().st_mtime_ns, before)  # written once, not at every start
            path.write_text(json.dumps(saved))
            with patch.object(credentials, "_CRED_FILE", path), patch.object(credentials, "_file_cache", None), \
                 patch.object(credentials, "_LEGACY_CRED_PATHS", []), \
                 patch.object(credentials, "_write_file", side_effect=OSError("read-only")):
                self.assertEqual(credentials.get_credential("MADOKAMI_USERNAME"), "fixture")
                self.assertEqual(credentials.storage_problem(), "")

    def test_missing_login_is_carried_into_empty_search_diagnostics(self):
        from torrent_finder import main as app
        provider = MadokamiProvider()
        with patch.object(sys, "argv", ["torrent", "-t", "madokami", "-q", "Saki", "--skip-warning"]), \
             patch.object(app, "get_provider", return_value=provider), \
             patch.object(madokami, "_get_session", return_value=None), \
             patch.object(credentials, "storage_problem", return_value=""), \
             patch.object(app, "browse_results", return_value="back") as browse, \
             patch.object(app, "advise_limited_terminal"), patch.object(app, "clear_screen"), \
             patch.object(app, "console"), patch.object(app, "start_esc_listener"), \
             patch.object(app, "check_for_update", return_value=None), \
             patch.object(app, "consume_update_report", return_value=""), \
             patch.object(app, "history_queries", return_value=[]), \
             patch.object(app, "make_search_screen_renderer") as renderer, \
             patch.object(app, "ProgressScreen"), \
             patch.object(app, "get_query_with_shortcut", side_effect=RuntimeError("reached prompt")):
            with self.assertRaisesRegex(RuntimeError, "reached prompt"):
                app._main_loop()
        results = browse.call_args.args[1]
        self.assertEqual(results, [])
        self.assertEqual(results.session.diagnostics[0].status, "missing_login")
        self.assertIn("Madokami: not logged in", results.notices[0])

    def test_missing_madokami_login_reaches_search_caller(self):
        with patch.object(madokami, "_get_session", return_value=None), \
             patch.object(credentials, "storage_problem", return_value=""):
            with self.assertRaisesRegex(SearchError, "Madokami: not logged in"):
                MadokamiProvider().search("Saki")

    def test_madokami_rejected_login_is_not_empty_results(self):
        session = Mock()
        session.get.return_value.status_code = 401
        session.get.return_value.headers = {"WWW-Authenticate": 'Basic realm="Madokami"'}
        with patch.object(madokami, "_get_session", return_value=session):
            with self.assertRaisesRegex(SearchError, "rejected the login"):
                MadokamiProvider().search("Saki")
