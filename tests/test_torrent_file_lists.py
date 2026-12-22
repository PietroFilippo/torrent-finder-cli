"""Torrent file lists: names in UTF-8, stream addresses, seasons and subtitles."""
import unittest
from unittest.mock import patch

import isolation  # noqa: F401
from torrent_finder import downloader, torrent_meta
from torrent_finder.torrent_meta import TorrentFile, TorrentMetadata, match_subtitles_for, sort_episodes
from torrent_finder.torrent_session import TorrentSession

HASH = "ab" * 20


def files(*names):
    return [TorrentFile(i, name, 100) for i, name in enumerate(names, 1)]


class NameTests(unittest.TestCase):
    def test_utf8_names_win_like_in_aria2c_and_webtorrent(self):
        """Older Chinese and Japanese torrents name files in GBK or Shift-JIS and add a UTF-8 copy."""
        meta = torrent_meta._metadata_from_torrent_dict({b"info": {
            b"name": "动画".encode("gbk"), b"name.utf-8": "动画".encode(),
            b"files": [{b"length": 5, b"path": ["第1集.mkv".encode("gbk")], b"path.utf-8": ["第1集.mkv".encode()]}]}})
        self.assertEqual((meta.name, meta.files[0].name), ("动画", "第1集.mkv"))


if __name__ == "__main__":
    unittest.main()
