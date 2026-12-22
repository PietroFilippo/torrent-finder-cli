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
from torrent_finder import bookmarks, credentials, launcher_alias, settings_backup, state, stats, store, updates
from torrent_finder.providers import PROVIDERS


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


if __name__ == "__main__":
    unittest.main()
