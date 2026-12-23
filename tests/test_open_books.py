"""Books' open libraries: Project Gutenberg's catalog file and the Internet Archive's library scans."""

import csv
import gzip
import io
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401
import requests

from torrent_finder import open_books
from torrent_finder.acquisition import OpenBookAcquisition, for_result
from torrent_finder.providers.combined_provider import result_identity
from torrent_finder.search_diagnostics import RequestTrace
from torrent_finder.search_errors import SearchError

_BOOKS = [  # Text#, Type, Title, Language, Authors: shaped like the real catalog's rows
    (42671, "Text", "Pride and Prejudice", "en", "Austen, Jane, 1775-1817; Chapman, R. W., 1881-1960 [Editor]"),
    (1342, "Text", "Pride and Prejudice", "en", "Austen, Jane, 1775-1817"),
    (37431, "Text", "Pride and Prejudice, a play", "en", "MacKaye, Steele, Mrs."),
    (26301, "Sound", "Pride and Prejudice", "en", "Austen, Jane, 1775-1817"),
    (55752, "Text", "Dom Casmurro", "pt", "Machado de Assis, 1839-1908"),
    (11, "Text", "Alice's Adventures in Wonderland", "en", "Carroll, Lewis, 1832-1898"),
    (12, "Text", "Histoire d'une grande dame", "fr", "Bibesco, Princesse"),
    (31100, "Text", "The Works of Jane Austen\nA Linked Index", "en", "Austen, Jane, 1775-1817"),
]


def catalog(rows=_BOOKS) -> bytes:
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(["Text#", "Type", "Issued", "Title", "Language", "Authors", "Subjects", "LoCC", "Bookshelves"])
    for number, kind, title, language, authors in rows:
        writer.writerow([number, kind, "1998-06-01", title, language, authors, "", "", ""])
    return gzip.compress(text.getvalue().encode("utf-8"))


def answer(content=b"", json=None, headers=None):
    response = Mock(status_code=200, content=content, headers=headers or {})
    response.raise_for_status.return_value = None
    response.json.return_value = json
    response.iter_content.return_value = [content]
    response.__enter__ = lambda self: self
    response.__exit__ = lambda *_: None
    return response


class GutenbergTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "catalog.csv.gz")
        for name, value in (("CATALOG_PATH", self.path), ("_books", None), ("_loaded_at", 0.0), ("_refresh", None)):
            patcher = patch.object(open_books, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, data, days_old=0.0):
        with open(self.path, "wb") as file:
            file.write(data)
        then = time.time() - days_old * 86400
        os.utime(self.path, (then, then))

    def test_finds_texts_by_title_and_author_closest_first(self):
        self.save(catalog())
        rows = open_books.search_gutenberg("Pride and Prejudice epub")
        self.assertEqual([row.page_url.rsplit("/", 1)[-1] for row in rows], ["1342", "42671", "37431"])
        self.assertEqual(rows[0].name, "Pride and Prejudice — Austen, Jane [epub, English]")
        self.assertEqual([row.name for row in open_books.search_gutenberg("machado casmurro")],
                         ["Dom Casmurro — Machado de Assis [epub, Portuguese]"])
        self.assertEqual(open_books.search_gutenberg("works austen")[0].name,
                         "The Works of Jane Austen: A Linked Index — Austen, Jane [epub, English]")
        for query in ("alices adventures", "Alice’s Adventures in Wonderland", "alice wonderland"):
            self.assertEqual(len(open_books.search_gutenberg(query)), 1, query)
        self.assertEqual(open_books.search_gutenberg("Dune"), [])  # not "d'une"

    def test_the_first_search_downloads_the_catalog_and_keeps_it(self):
        with patch.object(open_books.requests, "get", return_value=answer(catalog())) as get:
            self.assertEqual(len(open_books.search_gutenberg("dom casmurro")), 1)
            open_books._books = None  # a new session reads the saved copy
            self.assertEqual(len(open_books.search_gutenberg("dom casmurro")), 1)
        get.assert_called_once()

    def test_an_old_catalog_answers_at_once_and_is_renewed_behind(self):
        self.save(catalog(_BOOKS[:1]), days_old=8)
        with patch.object(open_books.requests, "get", return_value=answer(catalog())):
            self.assertEqual(open_books.search_gutenberg("casmurro"), [])
            open_books._refresh.join(5)
            self.assertEqual(len(open_books.search_gutenberg("casmurro")), 1)

    def test_a_damaged_catalog_is_downloaded_again(self):
        garbled = catalog()[:20] + b"\xff" * 40 + catalog()[60:]
        for damaged in (catalog()[:60], garbled, b"<html>"):
            with self.subTest(damaged=damaged[:30]), patch.object(open_books, "_books", None), \
                    patch.object(open_books.requests, "get", return_value=answer(catalog())):
                self.save(damaged)
                open_books._loaded_at = 0.0
                self.assertEqual(len(open_books.search_gutenberg("casmurro")), 1)

    def test_no_catalog_is_a_failure_not_an_empty_search(self):
        for reply in (requests.ConnectionError(), [answer(b"<html>busy</html>")]):
            with self.subTest(reply=reply), patch.object(open_books.requests, "get", side_effect=reply), \
                    self.assertRaises(SearchError) as failure:
                open_books.search_gutenberg("casmurro")
            self.assertEqual(failure.exception.status, "error")

    def test_a_search_that_runs_out_of_time_leaves_the_download_running(self):
        def slow(*_args, **_kwargs):
            time.sleep(0.3)
            return answer(catalog())
        with patch.object(open_books.requests, "get", side_effect=slow):
            with patch.object(open_books, "search_stopped", return_value=True), \
                    self.assertRaises(SearchError) as failure:
                open_books.search_gutenberg("casmurro")
            self.assertEqual(failure.exception.status, "timeout")
            self.assertEqual(len(open_books.search_gutenberg("casmurro")), 1)


class ArchiveTests(unittest.TestCase):
    ITEM = {"identifier": "domcasmurro00mach", "title": "Dom Casmurro", "language": "eng", "year": "1906",
            "creator": ["Machado de Assis, 1839-1908", "Someone, Else"], "format": ["EPUB", "Metadata", "Text PDF"]}

    def search(self, json):
        with patch.object(open_books.requests, "get", return_value=answer(json=json)) as get, RequestTrace() as trace:
            rows = open_books.search_archive("Dom Casmurro epub")
        return rows, dict(p for p in get.call_args.kwargs["params"] if p[0] == "q")["q"], trace.failures

    def test_a_scan_gives_a_row_for_each_format(self):
        rows, query, failures = self.search({"response": {"docs": [self.ITEM, {"identifier": "untitled"}]}})
        self.assertEqual([row.name for row in rows], ["Dom Casmurro (1906) — Machado de Assis [pdf, English]",
                                                      "Dom Casmurro (1906) — Machado de Assis [epub, English]"])
        self.assertEqual(len({result_identity(row) for row in rows}), 2)  # neither is dropped as a duplicate
        self.assertEqual(failures, [])
        self.assertNotIn('"epub"', query)

    def test_only_unrestricted_library_scans_are_asked_for(self):
        _rows, query, _failures = self.search({"response": {"docs": []}})
        self.assertIn("NOT access-restricted-item:true", query)
        self.assertIn("collection:(americana OR", query)
        self.assertNotIn("opensource", query)  # community uploads

    def test_an_answer_without_a_list_is_a_failure(self):
        rows, _query, failures = self.search({"error": "busy"})
        self.assertEqual((rows, [status for status, _ in failures]), ([], ["error"]))

    def test_the_file_comes_from_the_item_list_private_files_aside(self):
        files = [{"name": "a_encrypted.pdf", "format": "Text PDF", "private": "true"},
                 {"name": "a b.pdf", "format": "Text PDF"}]
        row = {"ia_item": "item", "book_ext": "pdf"}
        with patch.object(open_books.requests, "get", return_value=answer(json={"result": files})):
            self.assertEqual(open_books.download_url(row), "https://archive.org/download/item/a%20b.pdf")
        with patch.object(open_books.requests, "get", return_value=answer(json=[])):  # an unknown item
            self.assertIsNone(open_books.download_url(row))


class DownloadTests(unittest.TestCase):
    ROW = open_books._row(open_books.GUTENBERG, "gutenberg:55752", "Dom Casmurro", "Machado de Assis", "Portuguese",
                          "epub", "https://www.gutenberg.org/ebooks/55752", {"pg_book": 55752})

    def batch(self, content):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
                patch.object(open_books.requests, "get", return_value=answer(content)) as get:
            outcome = for_result(self.ROW).batch_item(self.ROW, download_dir=folder, cancel_event=None,
                                                      set_status=lambda _text: None)
            return outcome, os.listdir(folder), get.call_args.args[0]

    def test_a_book_is_saved_under_its_title(self):
        self.assertIsInstance(for_result(self.ROW), OpenBookAcquisition)
        outcome, files, url = self.batch(b"PK\x03\x04book")
        self.assertTrue(outcome.saved_direct)
        self.assertEqual(files, ["Dom Casmurro — Machado de Assis.epub"])
        self.assertEqual(url, "https://www.gutenberg.org/ebooks/55752.epub3.images")

    def test_a_slash_in_the_title_does_not_cut_the_file_name(self):
        row = open_books._row(open_books.GUTENBERG, "gutenberg:1", "Les Misérables, v. 3/5: Marius", "Hugo, Victor", "",
                              "epub", "", {"pg_book": 1})
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(open_books.requests, "get", return_value=answer(b"PK\x03\x04book")):
            for_result(row).batch_item(row, download_dir=folder, cancel_event=None, set_status=lambda _text: None)
            self.assertEqual(os.listdir(folder), ["Les Misérables, v. 3-5_ Marius — Hugo, Victor.epub"])

    def test_an_answer_that_is_not_the_book_saves_nothing(self):
        outcome, files, _url = self.batch(b"Too many requests")
        self.assertEqual((outcome.ok, files, outcome.manual_url), (False, [], self.ROW.page_url))


if __name__ == "__main__":
    unittest.main()
