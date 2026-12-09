"""The shared download writer refuses a web page where a file was expected,
and a body that doesn't start the way the caller says the file must."""

import os
import tempfile
import unittest

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.direct_download import NotTheFile, save_response


class Reply:
    def __init__(self, chunks, headers=None):
        self.chunks = list(chunks)
        self.headers = headers or {}

    def iter_content(self, chunk_size):
        yield from self.chunks


class SaveResponseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def save(self, reply, name, **kwargs):
        return save_response(reply, self.folder, name, **kwargs)

    def test_an_html_content_type_is_refused_and_nothing_is_left(self):
        with self.assertRaises(NotTheFile) as caught:
            self.save(Reply([b"<p>Login</p>"], {"Content-Type": "text/html; charset=utf-8"}), "book.epub")
        self.assertIsInstance(caught.exception, OSError)  # callers already treat it as "not downloaded"
        self.assertEqual(os.listdir(self.folder), [])

    def test_an_html_body_without_a_type_is_refused(self):
        for start in (b"<!DOCTYPE html>", b"\xef\xbb\xbf  <html lang=en>", b"\r\n<HTML>"):
            with self.subTest(start=start):
                with self.assertRaises(NotTheFile):
                    self.save(Reply([start + b"<body>"], {"Content-Type": "application/octet-stream"}), "a.zip")
        self.assertEqual(os.listdir(self.folder), [])

    def test_a_page_is_saved_when_a_page_was_asked_for(self):
        path = self.save(Reply([b"<html></html>"], {"Content-Type": "text/html"}), "Book.html")
        self.assertTrue(path.endswith("Book.html"))

    def test_files_are_saved_as_before(self):
        path = self.save(Reply([b"PK\x03\x04", b"rest"], {"Content-Type": "application/zip"}), "v01.cbz")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"PK\x03\x04rest")

    def test_starts_with_checks_the_body(self):
        with self.assertRaises(NotTheFile):
            self.save(Reply([b"Hotlinking is not allowed"], {"Content-Type": "text/plain"}), "x.torrent",
                      starts_with=b"d")
        with self.assertRaises(NotTheFile):
            self.save(Reply([]), "empty.torrent", starts_with=b"d")
        self.assertEqual(os.listdir(self.folder), [])
        path = self.save(Reply([b"d8:announce"], {"Content-Type": "application/x-bittorrent"}), "x.torrent",
                         starts_with=b"d")
        self.assertEqual(os.listdir(self.folder), [os.path.basename(path)])


if __name__ == "__main__":
    unittest.main()
