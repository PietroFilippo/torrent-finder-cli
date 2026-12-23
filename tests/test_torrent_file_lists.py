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


class StreamAddressTests(unittest.TestCase):
    def address(self, metadata):
        session = TorrentSession({"name": "Movie"}, f"magnet:?xt=urn:btih:{HASH}")
        session._files_meta = metadata
        with patch.object(downloader, "_cli_command", return_value=["webtorrent"]), \
                patch.object(downloader, "_stream_port", return_value=8080), \
                patch.object(downloader, "_print_stream_header"), patch.object(downloader, "_clear_terminal"), \
                patch.object(downloader, "_reset_terminal_title"), patch.object(downloader.time, "sleep"), \
                patch.object(downloader, "_run_stream", return_value=(0, "none")) as run:
            downloader.stream_with_webtorrent(session)
        return run.call_args.args[1]

    def test_one_file_inside_a_folder_is_served_under_the_folder(self):
        base = f"http://127.0.0.1:8080/webtorrent/{HASH}/"
        self.assertEqual(self.address(TorrentMetadata("Movie [1080p]", files("Movie.mkv"))),
                         base + "Movie%20%5B1080p%5D/Movie.mkv")
        self.assertEqual(self.address(TorrentMetadata("Movie.mkv", files("Movie.mkv"))), base + "Movie.mkv")


class SeasonTests(unittest.TestCase):
    def names(self, found):
        return [item.name for item in found]

    def test_a_pack_with_several_seasons_plays_season_by_season(self):
        listed = files("S02/Show.S02E01.mkv", "S01/Show.S01E02.mkv", "S00/Show.S00E01.mkv", "S01/Show.S01E01.mkv")
        self.assertEqual(self.names(sort_episodes(listed)),
                         ["S01/Show.S01E01.mkv", "S01/Show.S01E02.mkv", "S02/Show.S02E01.mkv", "S00/Show.S00E01.mkv"])
        folders = files("Season 2/01.mkv", "Season 1/02.mkv", "Season 1/01.mkv")
        self.assertEqual(self.names(sort_episodes(folders)), ["Season 1/01.mkv", "Season 1/02.mkv", "Season 2/01.mkv"])

    def test_another_seasons_subtitle_is_not_attached(self):
        listed = files("Show.S01E01.mkv", "Show.S01E01.srt", "Show.S02E01.mkv", "Show.S02E01.en.srt")
        self.assertEqual(self.names(match_subtitles_for("Show.S01E01.mkv", listed)), ["Show.S01E01.srt"])
        folders = files("Season 1/01.mkv", "Season 1/01.srt", "Season 2/01.mkv", "Season 2/01.srt", "Season 2/01.en.srt")
        self.assertEqual(self.names(match_subtitles_for("Season 1/01.mkv", folders)), ["Season 1/01.srt"])
        self.assertEqual(self.names(match_subtitles_for("Season 2/01.mkv", folders)),
                         ["Season 2/01.en.srt", "Season 2/01.srt"])
        plain = files("[G] Show - 01.mkv", "Subs/01.ass")
        self.assertEqual(self.names(match_subtitles_for("[G] Show - 01.mkv", plain)), ["Subs/01.ass"])


if __name__ == "__main__":
    unittest.main()
