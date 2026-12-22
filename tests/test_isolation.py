"""The shared baseline keeps every test on this computer and independent of the ones before it."""

import os
import unittest
from unittest.mock import patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import credentials, updates


class OfflineTests(unittest.TestCase):
    def test_a_request_to_a_real_source_fails_as_it_does_offline(self):
        with self.assertRaisesRegex(requests.ConnectionError, "stay off the network: apibay.org"):
            requests.get("https://apibay.org/q.php", timeout=1)

    def test_the_update_check_neither_fetches_the_checkout_nor_loads_the_store(self):
        with patch.object(updates.subprocess, "run") as git, patch.object(updates, "load_setting") as setting:
            self.assertIsNone(updates.check_for_update(force=True))
        git.assert_not_called()
        setting.assert_not_called()

    def test_logins_in_the_environment_are_not_used(self):
        self.assertEqual([name for name in credentials._FILE_KEYS if name in os.environ], [])
        self.assertIsNone(credentials.get_credential("MADOKAMI_PASSWORD"))


if __name__ == "__main__":
    unittest.main()
