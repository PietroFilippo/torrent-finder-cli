"""Titles match however people and releases punctuate them (search audit, 2026-12-22)."""

import unittest

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.result_view import (book_title_score, matches_name, movie_title_score, release_tag_hits,
                                        title_score)


class PunctuationTests(unittest.TestCase):
    def test_the_same_title_punctuated_differently_is_exact(self):
        for name, query in (("Oceans.Eleven.2001.1080p.BluRay.H264.AAC-RARBG", "Ocean's Eleven"),
                            ("Ocean's Eleven (2001) 1080p", "Oceans Eleven"),
                            ("Schindler.s.List.1993.1080p", "Schindlers List"),
                            ("Rick.and.Morty.S01.1080p", "Rick & Morty"),
                            ("Rick & Morty S01 1080p", "Rick and Morty"),
                            ("S.W.A.T.2017.S07E01.1080p", "SWAT"),
                            ("SWAT 2017 S07E01 1080p", "S.W.A.T."),
                            ("Spider-Man 2 (2004) 1080p", "Spiderman 2"),
                            ("SPY.x.FAMILY.S02.1080p.BluRay", "SPY×FAMILY")):
            for score in (title_score, movie_title_score):
                with self.subTest(name=name, query=query, score=score.__name__):
                    self.assertEqual(score(name, query), 3)

    def test_longer_and_different_titles_still_rank_lower(self):
        self.assertEqual(title_score("Spider-Man Homecoming 2017 1080p", "Spiderman"), 2)
        self.assertEqual(title_score("Marvels Agents of S.H.I.E.L.D. S01", "Agents of SHIELD"), 1)
        self.assertEqual(title_score("Oceans Twelve 2004", "Ocean's Eleven"), 0)
        self.assertEqual(title_score("Spidermania 2010", "Spiderman"), 0)

    def test_books(self):
        self.assertEqual(book_title_score("Pride & Prejudice — Austen, Jane [epub, English]", "Pride and Prejudice"), 3)
        self.assertEqual(book_title_score("The Handmaids Tale - Margaret Atwood EPUB", "The Handmaid's Tale"), 3)
        self.assertEqual(book_title_score("The Handmaids Tale - Margaret Atwood EPUB", "The Handmaid's Tale",
                                          ("Margaret Atwood",)), 4)

    def test_site_rows_and_the_table_filter_read_and_as_ampersand(self):
        self.assertTrue(matches_name("Command & Conquer: Remastered Collection", "Command and Conquer"))
        self.assertTrue(matches_name("Command and Conquer Remastered", "Command & Conquer"))
        self.assertFalse(matches_name("Red Alert", "and"))
        self.assertTrue(matches_name("SPY × FAMILY S01", "SPY x FAMILY"))
        self.assertTrue(matches_name("SPY x FAMILY S01", "SPY × FAMILY"))


class TitleYearTests(unittest.TestCase):
    def test_a_year_that_is_part_of_the_title_beats_the_other_film(self):
        self.assertEqual(movie_title_score("Blade Runner 2049 (2017) 1080p", "Blade Runner 2049"), 3)
        self.assertEqual(movie_title_score("Blade Runner (1982) Final Cut 1080p", "Blade Runner 2049"), 2)
        self.assertEqual(movie_title_score("Wonder.Woman.1984.2020.2160p", "Wonder Woman 1984"), 3)


class BracketedTitleTests(unittest.TestCase):
    def test_a_title_in_brackets_is_a_title(self):
        for name, query in (("[SubsPlease] [Oshi no Ko] - 01 (1080p) [ABCD1234].mkv", "Oshi no Ko"),
                            ("[Nekomoe kissaten][Sousou no Frieren][01][1080p]", "Sousou no Frieren"),
                            ("[REC] 2007 1080p BluRay", "[REC]")):
            with self.subTest(name=name):
                self.assertEqual(title_score(name, query), 3)
                self.assertEqual(movie_title_score(name, query), 3)

    def test_a_release_group_is_not_a_title(self):
        self.assertEqual(title_score("[Judas] One Piece - 01 [1080p]", "Judas"), 0)


class TagEquivalenceTests(unittest.TestCase):
    def test_a_typed_4k_or_x265_matches_its_other_names(self):
        self.assertEqual(release_tag_hits("Dune.2021.2160p.WEB.HEVC", "Dune 4k x265"), 2)
        self.assertEqual(release_tag_hits("Dune 4K UHD", "Dune 2160p"), 1)
        self.assertEqual(release_tag_hits("Dune (2021) 1080p x264", "Dune 4k x265"), 0)


if __name__ == "__main__":
    unittest.main()
