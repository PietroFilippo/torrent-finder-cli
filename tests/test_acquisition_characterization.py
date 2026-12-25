import importlib
import unittest
from unittest.mock import patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.search_result import SearchResult
from isolation import isolate_store


class MagnetForContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = importlib.import_module("torrent_finder.main")

    def setUp(self):
        isolate_store(self)

    def test_magnet_for_direct_hash_result_builds_magnet(self):
        magnet = self.main._magnet_for(
            {
                "name": "Direct Result",
                "info_hash": "a" * 40,
                "source": "Apibay",
            }
        )

        self.assertIsNotNone(magnet)
        self.assertTrue(magnet.startswith("magnet:?xt=urn:btih:" + "a" * 40))
        self.assertIn("&dn=Direct%20Result&", magnet)

    def test_magnet_for_non_magnet_sources_returns_none(self):
        self.assertIsNone(
            self.main._magnet_for({"name": "Online", "source": "Online-Fix"})
        )
        self.assertIsNone(
            self.main._magnet_for({"name": "Manga", "source": "Madokami"})
        )

    def test_an_old_rutracker_row_never_becomes_a_magnet_of_its_topic_number(self):
        from torrent_finder import acquisition
        row = SearchResult(name="Ru Result", info_hash="123", source="RuTracker", handle={"rt_topic_id": "987"},
                           page_url="https://rutracker.org/forum/viewtopic.php?t=987")
        magnet, reason = acquisition.for_result(row).magnet_or_reason(row)
        self.assertIsNone(magnet)
        self.assertIn("open its page: https://rutracker.org/forum/viewtopic.php?t=987", reason)
        self.assertIsNone(self.main._magnet_for(row))
        row.info_hash = "b" * 40  # fetched while the login worked
        self.assertIn("btih:" + "b" * 40, self.main._magnet_for(row))

    def test_magnet_for_fitgirl_resolves_lazy_hash_from_post_url(self):
        resolved = "c" * 40
        with patch("torrent_finder.fitgirl.resolve_info_hash", return_value=resolved) as resolve:
            magnet = self.main._magnet_for(
                {
                    "name": "FitGirl Result",
                    "info_hash": "fitgirl-1",
                    "source": "FitGirl",
                    "fg_post_url": "https://fitgirl.example/post",
                }
            )

        # The list collects a precise reason when there is no hash (see fitgirl.resolve_info_hash).
        resolve.assert_called_once_with("https://fitgirl.example/post", [])
        self.assertTrue(magnet.startswith("magnet:?xt=urn:btih:" + resolved))
        self.assertIn("&dn=FitGirl%20Result&", magnet)


if __name__ == "__main__":
    unittest.main()
