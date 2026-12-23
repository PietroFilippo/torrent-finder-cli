"""Picking some files of a torrent never removes what an earlier pick downloaded."""
import os
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401
from torrent_finder import downloader, downloads, torrent_meta
from torrent_finder.torrent_meta import TorrentFile, TorrentMetadata

HASH = "ab" * 20
MAGNET = f"magnet:?xt=urn:btih:{HASH}"


def control(bits: int) -> bytes:
    """An aria2c control file for 3 files of 10 bytes in 8-byte pieces (4 pieces)."""
    return (b"\0\1" + bytes(4) + (20).to_bytes(4, "big") + bytes.fromhex(HASH) + (8).to_bytes(4, "big")
            + (30).to_bytes(8, "big") + bytes(8) + (1).to_bytes(4, "big") + bytes([bits]) + bytes(4))


class PickedFilesTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = root.name
        metadata = TorrentMetadata("Show", [TorrentFile(i, f"ep{i}.mkv", 10) for i in (1, 2, 3)], piece_length=8)
        for patcher in (patch.dict(torrent_meta._known, {HASH: metadata}, clear=True),
                        patch.object(torrent_meta, "_picked", set())):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.mkdir(os.path.join(self.folder, "Show"))

    def write(self, index):
        with open(self.path(index), "wb") as file:
            file.write(b"x" * 10)

    def path(self, index):
        return os.path.join(self.folder, "Show", f"ep{index}.mkv")

    def write_control(self, bits):
        with open(os.path.join(self.folder, "Show.aria2"), "wb") as file:
            file.write(control(bits))

    def finish_ep3(self):
        """What aria2c leaves after picking episode 3 with episode 1 there: part of 2."""
        self.write(2)
        self.write(3)
        self.write_control(0b11110000)

    def assert_only_the_neighbour_went(self):
        self.assertEqual([os.path.exists(self.path(i)) for i in (1, 2, 3)], [True, False, True])
        # Episode 2 is bytes 10-19: pieces 1 and 2 must download again.
        with open(os.path.join(self.folder, "Show.aria2"), "rb") as file:
            self.assertEqual(file.read(), control(0b10010000))

    def test_foreground_keeps_the_earlier_episode(self):
        self.write(1)

        def run(command, *_args):
            self.assertFalse([part for part in command if "remove-unselected" in part])
            self.finish_ep3()
            return 0
        with patch.object(downloader.shutil, "which", return_value="aria2c"), \
                patch.object(downloader, "prepare_download_dir", return_value=self.folder), \
                patch.object(downloader, "_run_download", side_effect=run):
            self.assertTrue(downloader.download_with_aria2(MAGNET, [3]))
        self.assert_only_the_neighbour_went()

    def test_background_keeps_the_earlier_episode(self):
        self.write(1)
        engine = Mock(log_path="", proc=None)
        engine.add_uri.return_value = "1"
        manager = downloads.JobManager(engine)
        self.addCleanup(manager.shutdown)
        with patch.object(downloads, "prepare_download_dir", return_value=self.folder), \
                patch.object(manager, "_start_workers"), patch.object(downloads.stats, "record_method_complete"):
            job = manager.enqueue_aria2("Show", MAGNET, [3], source="s", provider_slug="p", method="m")
            self.finish_ep3()
            manager._finish(job.id)
        self.assertEqual(manager.snapshot()[0].state, "done")
        self.assert_only_the_neighbour_went()

    def test_two_picks_queued_before_either_file_exists_keep_both(self):
        engine = Mock(log_path="", proc=None)
        engine.add_uri.side_effect = ["1", "2"]
        manager = downloads.JobManager(engine)
        self.addCleanup(manager.shutdown)
        with patch.object(downloads, "prepare_download_dir", return_value=self.folder), \
                patch.object(manager, "_start_workers"), patch.object(downloads.stats, "record_method_complete"):
            first, second = (manager.enqueue_aria2("Show", MAGNET, [pick], source="s", provider_slug="p", method="m")
                             for pick in (1, 3))
            self.write(1)
            manager._finish(first.id)
            manager.remove(first.id)  # cleared from the list: still a file the user picked
            self.finish_ep3()
            manager._finish(second.id)
        self.assert_only_the_neighbour_went()

    def test_names_that_lead_out_of_the_torrents_folder_are_never_touched(self):
        outside = os.path.join(self.folder, "notes.txt")
        names = ["..\\notes.txt", "../notes.txt", outside]
        torrent_meta._known[HASH] = TorrentMetadata(
            "Show", [TorrentFile(1, "ep1.mkv", 10), *(TorrentFile(i, name, 10) for i, name in enumerate(names, 2))],
            piece_length=8)
        cleanup = torrent_meta.unpicked_cleanup(MAGNET, self.folder, [1])
        self.write(1)
        with open(outside, "w") as file:
            file.write("mine")
        with patch.object(torrent_meta, "_forget_pieces", return_value=True):
            cleanup()
        self.assertTrue(os.path.exists(outside))

    def test_a_file_another_torrent_of_the_same_name_brought_is_kept(self):
        other = "cd" * 20
        torrent_meta._known[other] = TorrentMetadata("Show", [TorrentFile(1, "ep2.mkv", 10)], piece_length=8)
        for select in ([1], None):  # that file, or all of the other torrent
            with self.subTest(select=select), patch.object(torrent_meta, "_picked", set()), \
                    patch.object(torrent_meta, "_forget_pieces", return_value=True):
                cleanup = torrent_meta.unpicked_cleanup(MAGNET, self.folder, [1])
                torrent_meta.unpicked_cleanup(f"magnet:?xt=urn:btih:{other}", self.folder, select)
                self.write(2)
                cleanup()
                self.assertTrue(os.path.exists(self.path(2)))
                os.remove(self.path(2))

    def test_a_link_in_the_torrents_folder_is_not_followed(self):
        elsewhere = os.path.join(self.folder, "Mine")
        os.mkdir(elsewhere)
        link = os.path.join(self.folder, "Show", "extra")
        if os.name == "nt":  # a junction needs no special rights, unlike a symbolic link
            subprocess.run(["cmd", "/c", "mklink", "/J", link, elsewhere], check=True, capture_output=True)
        else:
            os.symlink(elsewhere, link)
        torrent_meta._known[HASH] = TorrentMetadata(
            "Show", [TorrentFile(1, "ep1.mkv", 10), TorrentFile(2, "extra/notes.txt", 10)], piece_length=8)
        cleanup = torrent_meta.unpicked_cleanup(MAGNET, self.folder, [1])
        with open(os.path.join(elsewhere, "notes.txt"), "w") as file:
            file.write("mine")
        with patch.object(torrent_meta, "_forget_pieces", return_value=True):
            cleanup()
        self.assertTrue(os.path.exists(os.path.join(elsewhere, "notes.txt")))

    def test_nothing_is_removed_when_the_control_file_is_not_understood(self):
        cleanup = torrent_meta.unpicked_cleanup(MAGNET, self.folder, [3])
        self.finish_ep3()
        with open(os.path.join(self.folder, "Show.aria2"), "wb") as file:
            file.write(b"something else")
        cleanup()
        self.assertTrue(os.path.exists(self.path(2)))


if __name__ == "__main__":
    unittest.main()
