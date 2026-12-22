"""aria2c helpers leave no process behind and no damaged file, even when
``aria2c`` is a launcher whose child does the work (pip, Scoop, Chocolatey)."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401
from torrent_finder import downloader, torrent_meta
from torrent_finder.torrent_meta import TorrentFile, TorrentMetadata

MAGNET = "magnet:?xt=urn:btih:" + "ab" * 20
_WORKER = ("import sys, time\n"
           "while True:\n"
           "    open(sys.argv[1], 'a').write('x'); time.sleep(0.05)\n")
_LAUNCHER = "import subprocess, sys; subprocess.call([sys.executable, '-c', sys.argv[1], sys.argv[2]])"


class Aria2ChildrenTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.beat = os.path.join(folder.name, "beat")
        with open(self.beat, "w"):
            pass

    def size(self):
        return os.path.getsize(self.beat)

    def test_cancelling_the_file_list_stops_the_launchers_child_too(self):
        real = subprocess.Popen
        started = []

        def launcher(command, **kwargs):
            if command[0] != "aria2c":
                return real(command, **kwargs)  # taskkill
            started.append(real([sys.executable, "-c", _LAUNCHER, _WORKER, self.beat], **kwargs))
            return started[-1]
        cancel = threading.Event()

        def cancel_once_working():
            deadline = time.monotonic() + 20
            while not self.size() and time.monotonic() < deadline:
                time.sleep(0.05)
            cancel.set()
        threading.Thread(target=cancel_once_working, daemon=True).start()
        with patch.object(torrent_meta, "has_aria2", return_value=True), \
                patch.object(subprocess, "Popen", side_effect=launcher):
            self.assertIsNone(torrent_meta.fetch_file_list(MAGNET, timeout=30, cancel_event=cancel))
        self.assertIsNotNone(started[0].poll())
        time.sleep(0.3)
        before = self.size()
        self.assertGreater(before, 0)
        time.sleep(0.5)
        self.assertEqual(self.size(), before, "the launcher's child is still running")

    def test_subtitles_from_a_stalled_fetch_are_not_used(self):
        """aria2c gives up without peers (--bt-stop-timeout) and leaves files with holes."""
        meta = TorrentMetadata("Show", [TorrentFile(1, "e1.mkv", 9), TorrentFile(2, "e1.srt", 9)])

        def stalled(command, **_kwargs):
            folder = os.path.join(command[command.index("-d") + 1], "Show")
            os.mkdir(folder)
            with open(os.path.join(folder, "e1.srt"), "wb") as file:
                file.write(bytes(9))
            return Mock(poll=Mock(return_value=7), returncode=7)
        with patch.object(downloader, "has_aria2", return_value=True), \
                patch.object(downloader.subprocess, "Popen", side_effect=stalled), \
                patch.object(downloader.subprocess, "run", side_effect=stalled):
            self.assertEqual(downloader._fetch_torrent_subs(MAGNET, meta, [2]), {})


if __name__ == "__main__":
    unittest.main()
