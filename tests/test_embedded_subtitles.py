"""The info screen's embedded-subtitle verdict reads this torrent's own video."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import isolation  # noqa: F401
from torrent_finder import torrent_info


class EmbeddedSubtitleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        patcher = patch.object(torrent_info, "get_download_dir", return_value=self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add(self, *parts):
        path = os.path.join(self.folder, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb"):
            pass
        return path

    def test_another_video_with_the_same_release_words_is_not_this_one(self):
        self.add("Heat 1995 1080p BluRay x264.mkv")
        self.add("[Group] Show - 02 (1080p).mkv")
        self.assertIsNone(torrent_info._locate_local_video("Alien 1979 1080p BluRay x264"))
        self.assertIsNone(torrent_info._locate_local_video("[Group] Show - 01 (1080p)"))

    def test_the_downloaded_copy_is_found_by_file_or_folder_name(self):
        film = self.add("Alien.1979.1080p.BluRay.x264.mkv")
        self.assertEqual(torrent_info._locate_local_video("Alien 1979 1080p BluRay x264"), film)
        episode = self.add("Show S01 [Group]", "ep1.mkv")
        self.assertEqual(torrent_info._locate_local_video("[Group] Show S01"), episode)

    def test_track_titles_in_other_scripts_do_not_break_the_screen(self):
        """ffprobe writes UTF-8; Windows' own code page can't read every byte of it."""
        output = '{"streams": [{"codec_type": "subtitle", "codec_name": "ass", "tags": {"title": "あし", "language": "jpn"}}]}'
        real = subprocess.run

        def ffprobe(_command, **kwargs):
            if kwargs.get("text") and "encoding" not in kwargs:
                kwargs["encoding"] = "cp1252"  # what Western Windows uses, on any test machine
            return real([sys.executable, "-c", f"import sys; sys.stdout.buffer.write({output.encode()!r})"], **kwargs)
        with patch.object(torrent_info.subprocess, "run", side_effect=ffprobe):
            self.assertEqual(torrent_info._ffprobe_subtitle_tracks("x.mkv"), ["jpn/ass"])


if __name__ == "__main__":
    unittest.main()
