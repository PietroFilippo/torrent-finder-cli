"""Credential fixes from the 2026-10-04 final review."""

import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote_to_bytes

import isolation  # noqa: F401  (redirects the credential file to a temporary folder)
from torrent_finder import credentials, madokami, store
from torrent_finder.search_errors import SearchError


class MadokamiAuthTests(unittest.TestCase):
    def test_non_latin1_passwords_do_not_crash_verification(self):
        response = Mock(status_code=200)
        with patch.object(madokami.requests, "get", return_value=response) as get:
            self.assertEqual(madokami.test_credentials("user", "senha€"), (True, "Login successful"))
        self.assertEqual(get.call_args.kwargs["auth"], (b"user", "senha€".encode("utf-8")))


class CredentialScreenTests(unittest.TestCase):
    def test_portuguese_characters_survive_special_keys(self):
        from torrent_finder.ui import credentials as screen
        from torrent_finder.credential_registry import CREDENTIAL_REGISTRY
        meta = CREDENTIAL_REGISTRY[0]
        text = "aàbáâãçéêíóôõú"
        keys = list(text) + [screen.readchar.key.F1] + [screen.readchar.key.ENTER] * (len(meta.fields) + 1)
        with patch.object(screen, "_render"), \
             patch.object(screen.readchar, "readkey", side_effect=keys):
            result = screen._credentials_form(meta, {})
        self.assertEqual(result[meta.fields[0].env_key], text)

    def test_a_verifier_error_is_reported_not_raised(self):
        from torrent_finder.ui import credentials as screen
        meta = Mock()
        meta.display_name.return_value = "Madokami"
        meta.effective_values.return_value = {"MADOKAMI_USERNAME": "u", "MADOKAMI_PASSWORD": "p"}
        meta.missing_required.return_value = []
        meta.verify.side_effect = UnicodeEncodeError("latin-1", "€", 0, 1, "ordinal not in range")
        with patch.object(screen, "console") as console, patch.object(screen.readchar, "readkey"), \
             patch.object(screen, "save_credentials", create=True), \
             patch.object(screen, "arrow_select", return_value=None, create=True):
            try:
                screen._finalize_credentials_save(meta, {"MADOKAMI_PASSWORD": "p"})
            except UnicodeEncodeError:
                self.fail("a verifier error escaped the credentials screen")
        printed = " ".join(str(call.args[0]) for call in console.print.call_args_list if call.args)
        self.assertIn("Couldn't verify (UnicodeEncodeError)", printed)


class CredentialFileLockTests(unittest.TestCase):
    def test_saves_wait_for_another_window_holding_the_file(self):
        held, release = threading.Event(), threading.Event()

        def other_window():
            with store._file_lock(str(credentials._CRED_FILE), 5):
                held.set()
                release.wait(5)
        thread = threading.Thread(target=other_window)
        thread.start()
        try:
            self.assertTrue(held.wait(5))
            with patch.object(store, "LOCK_TIMEOUT", 0.2), self.assertRaises(store.SaveError):
                credentials.save_credentials({"MADOKAMI_USERNAME": "someone"})
        finally:
            release.set()
            thread.join(5)


if __name__ == "__main__":
    unittest.main()
