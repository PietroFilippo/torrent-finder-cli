"""Titles are found under the spelling each source uses (user report, 2026-10-04).

"Mahjong Hishoden: Naki no Ryuu" found nothing: Madokami's search fails on the
colon and knows "Hishoden"; Nyaa and Knaben list "Hishouden"; AniList's romaji
is "Mahjong Hishou-den Naki no Ryuu" and its synonym "Naki no Ryuu" is the
short name every source finds. Fixtures copy those live answers.
"""

import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import isolation  # noqa: F401  (keeps the user's settings out of reach)
from torrent_finder import madokami
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.madokami_provider import MadokamiProvider
from torrent_finder.providers.manga_provider import MangaProvider
from torrent_finder.providers.movie_provider import MovieProvider
from torrent_finder.resolvers import titles
from torrent_finder.result_view import (reduced_title, same_spelling, same_title, short_vowel_spelling,
                                        plain_spelling, search_spelling, title_starts_with, undecorated_title)
from torrent_finder.search_result import SearchResult
from torrent_finder.search_session import SearchSession

NAKI = {"title": {"romaji": "Mahjong Hishou-den Naki no Ryuu", "english": "Mahjong Hishoden Naki no Ryuu",
                  "native": "麻雀飛翔伝 哭きの竜"}, "synonyms": ["Weeping Dragon", "Naki no Ryuu", "Ryuu"]}
TATE = {"title": {"romaji": "Tate no Yuusha no Nariagari", "english": "The Rising of the Shield Hero"}, "synonyms": []}
GITS_SPINOFF = {"title": {"romaji": "Koukaku Kidoutai: Stand Alone Complex - Solid State Society 3D",
                          "english": None}, "synonyms": []}


def page(*media):
    return {"Page": {"pageInfo": {"hasNextPage": False}, "media": list(media)}}


class SpellingHelperTests(unittest.TestCase):
    def test_long_vowels_written_short(self):
        for typed, short in (("Shingeki no Kyoujin", "Shingeki no Kyojin"), ("Mahjong Hishouden", "Mahjong Hishoden"),
                             ("Shoujo Shuumatsu Ryokou", "Shojo Shumatsu Ryoko"), ("Toukyou Ghoul", "Tokyo Ghoul"),
                             ("Ookami to Koushinryou", "Okami to Koshinryo"),
                             ("Haunted House", None), ("Are you there", None), ("Taboo Tattoo", None)):
            with self.subTest(typed=typed):
                self.assertEqual(short_vowel_spelling(typed), short)

    def test_names_compare_across_spellings_but_searches_do_not(self):
        self.assertTrue(same_title("Mahjong Hishouden: Naki no Ryuu", "Mahjong Hishou-den Naki no Ryuu"))
        self.assertTrue(same_title("Tate no Yusha no Nariagari", "Tate no Yuusha no Nariagari"))
        self.assertFalse(same_spelling("Mahjong Hishouden Naki no Ryuu", "Mahjong Hishoden: Naki no Ryuu"))
        self.assertTrue(same_spelling("Mahjong Hishoden Naki no Ryuu", "Mahjong Hishoden: Naki no Ryuu"))

    def test_a_typed_prefix_names_the_work_unless_it_is_a_franchise_name(self):
        self.assertTrue(title_starts_with("Mahjong Hishoden Naki no Ryuu", "Mahjong Hishoden"))
        self.assertFalse(title_starts_with("Koukaku Kidoutai: Stand Alone Complex", "Kokaku Kidotai"))
        self.assertFalse(title_starts_with("Mahjong Club", "Mahjong Hishoden"))
        self.assertFalse(title_starts_with("Berserk of Gluttony", "Berserk"))  # one word names too much

    def test_reduced_titles_keep_words_that_cannot_hide_a_long_vowel(self):
        self.assertEqual(reduced_title("Tate no Yusha no Nariagari"), "Tate Nariagari")
        self.assertEqual(reduced_title("Shumatsu no Valkyrie"), "Valkyrie")
        self.assertEqual(reduced_title("Kaguya-sama wa Kokurasetai"), "Kaguya-sama")  # particles go too
        self.assertIsNone(reduced_title("Shojo Shumatsu Ryoko"))
        self.assertIsNone(reduced_title("Koi wa Ame"))  # "Ame" alone is too short to search


    def test_a_catalog_s_year_or_kind_is_not_part_of_the_title(self):
        for typed, undecorated in (("Naki no Ryuu: Hiryuu no Shou (1991)", "Naki no Ryuu: Hiryuu no Shou"),
                                   ("Akira [1988]", "Akira"), ("Akira ( 1988 ) ", "Akira"),
                                   ("Naki no Ryuu Hiryuu no Shou 1991", "Naki no Ryuu Hiryuu no Shou"),
                                   ("Berserk (1997 TV series)", "Berserk"), ("Akira (1988 film)", "Akira"),
                                   ("Monster (manga)", "Monster"), ("Fate/Zero (2011-2012)", "Fate/Zero"),
                                   ("Blade Runner 2049", None), ("1984", None), ("(1991)", None),
                                   ("Akira (1988) Remastered", None), ("Gundam (0079)", None),
                                   ("Steins;Gate 0", None), ("Ghost in the Shell (Arise)", None)):
            with self.subTest(typed=typed):
                self.assertEqual(undecorated_title(typed), undecorated)

    def test_plain_letters_as_release_names_write_them(self):
        for typed, plain in (("Shōjo Shūmatsu Ryokō", "Shoujo Shuumatsu Ryokou"), ("Shôjo", "Shoujo"),
                             ("ŌSAKA", "OUSAKA"), ("Pokémon", "Pokemon"), ("Hôtel Transylvania", "Hotel Transylvania"),
                             ("Kino’s Journey", "Kino's Journey"), ("ＡＫＩＲＡ　２", "AKIRA 2"),
                             ("Ranma ½", None), ("Hunter × Hunter", None), ("Lucky☆Star", None), ("Re:Zero", None)):
            with self.subTest(typed=typed):
                self.assertEqual(plain_spelling(typed), plain)

    def test_letters_of_other_scripts_keep_their_marks(self):
        for typed in ("機動戦士ガンダム", "오징어 게임", "Чёрный ящик", "ポケモン"):
            with self.subTest(typed=typed):
                self.assertIsNone(plain_spelling(typed))
        self.assertEqual(search_spelling("오징어 게임 (2021)"), "오징어 게임")
        self.assertEqual(search_spelling("ガンダム (1979)"), "ガンダム")

    def test_the_search_spelling_does_both(self):
        self.assertEqual(search_spelling("Mahjong Hishōden (1991)"), "Mahjong Hishouden")
        self.assertIsNone(search_spelling("Mahjong Hishouden"))
        # Full-width brackets and digits are read before the year (review, 2026-11-29).
        self.assertEqual(search_spelling("Akira （１９８８）"), "Akira")
        self.assertEqual(search_spelling("Akira (1988) １０８０ｐ"), "Akira 1080p")


class UndatedTitleTests(unittest.TestCase):
    """"Naki no Ryuu: Hiryuu no Shou (1991)" found nothing (user report,
    2026-11-29): Nyaa needs every typed word and its only release, "[Orphan]
    Naki no Ryuu - Hiryuu no Shou (LD)", has no year."""

    def run_search(self, query, answers):
        calls = []

        def search(_self, q, *_rest):
            calls.append(q)
            return list(answers.get(q, []))
        with ExitStack() as stack:
            stack.enter_context(patch.object(AnimeProvider, "_search_nyaa", search))
            stack.enter_context(patch.object(AnimeProvider, "_search_knaben", lambda *_a: []))
            stack.enter_context(patch.object(titles, "known_aliases", lambda catalog, q, limit=3: calls.append(("aliases", q)) or ()))
            stack.enter_context(patch.object(AnimeProvider, "looks_up_aliases", True))
            return SearchSession([AnimeProvider()], [query]).run(), calls

    def test_the_title_is_searched_again_without_the_year(self):
        orphan = "[Orphan] Naki no Ryuu - Hiryuu no Shou (LD)"
        results, calls = self.run_search("Naki no Ryuu: Hiryuu no Shou (1991)",
                                         {"Naki no Ryuu: Hiryuu no Shou": [row(orphan, "b" * 40)]})
        self.assertIn("Naki no Ryuu: Hiryuu no Shou", calls)
        self.assertIn(("aliases", "Naki no Ryuu: Hiryuu no Shou"), calls)  # the catalog has no year either
        self.assertEqual([r.name for r in results], [orphan])
        self.assertIn("Nothing matched “Naki no Ryuu: Hiryuu no Shou (1991)”, so “Naki no Ryuu: Hiryuu no Shou” was searched too.",
                      results.notices)

    def test_the_year_goes_but_long_vowels_are_also_tried_short_without_it(self):
        _results, calls = self.run_search("Hiryuu no Shou (1991)", {})
        self.assertIn("Hiryuu no Shou", calls)
        self.assertIn("Hiryu no Sho", calls)
        self.assertNotIn("Hiryu no Sho (1991)", calls)

    def test_macrons_are_written_as_releases_spell_them_and_a_typed_preset_stays(self):
        _results, calls = self.run_search("Mahjong Hishōden (1991) 1080p", {})
        self.assertIn("Mahjong Hishouden 1080p", calls)
        self.assertIn("Mahjong Hishoden 1080p", calls)
        self.assertIn(("aliases", "Mahjong Hishouden"), calls)

    def test_a_catalog_qualifier_goes(self):
        _results, calls = self.run_search("Berserk (1997 TV series)", {})
        self.assertIn("Berserk", calls)

    def test_extra_spaces_before_a_typed_preset_word_keep_the_title_whole(self):
        calls = []

        def search(_self, q, *_rest):
            calls.append(q)
            return []
        with ExitStack() as stack:
            for method in ("_search_nyaa", "_search_nyaa_in", "_search_apibay", "_search_knaben"):
                stack.enter_context(patch.object(MangaProvider, method, search))
            stack.enter_context(patch.object(madokami, "search", lambda q: calls.append(q) or []))
            stack.enter_context(patch.object(titles, "known_aliases",
                                             lambda catalog, q, limit=3: ("Monster Perfect Edition",) if q == "Monster" else ()))
            stack.enter_context(patch.object(MangaProvider, "looks_up_aliases", True))
            SearchSession([MangaProvider()], ["Monster    (manga) portugues"]).run()
        self.assertIn("Monster portugues", calls)
        self.assertIn("Monster Perfect Edition portugues", calls)


class KnownAliasTests(unittest.TestCase):
    def aliases(self, query, answers):
        searched = []

        def post(_query, variables):
            searched.append(variables["search"])
            return page(*answers.get(variables["search"], ()))
        with patch.object(titles.anilist, "_post", side_effect=post):
            found = titles.known_aliases("manga", query)
        return found, searched

    def test_the_release_spelling_and_short_name_of_the_work(self):
        found, _ = self.aliases("Mahjong Hishoden: Naki no Ryuu", {"Mahjong Hishoden: Naki no Ryuu": [NAKI]})
        self.assertEqual(found, ("Mahjong Hishouden Naki no Ryuu", "Naki no Ryuu"))

    def test_a_typed_series_prefix_finds_the_work(self):
        found, _ = self.aliases("Mahjong Hishoden", {"Mahjong Hishoden": [NAKI]})
        self.assertEqual(found, ("Mahjong Hishouden Naki no Ryuu", "Mahjong Hishoden Naki no Ryuu", "Naki no Ryuu"))

    def test_catalog_spelling_is_reached_through_the_unambiguous_words(self):
        found, searched = self.aliases("Tate no Yusha no Nariagari", {"Tate Nariagari": [TATE]})
        self.assertEqual(searched, ["Tate no Yusha no Nariagari", "Tate Nariagari"])
        self.assertEqual(found, ("Tate no Yuusha no Nariagari", "The Rising of the Shield Hero"))

    def test_only_the_top_match_s_own_titles_may_start_with_the_query(self):
        club = {"title": {"romaji": "Mahjong Club", "english": None}, "synonyms": []}
        self.assertEqual(self.aliases("Mahjong Hishoden", {"Mahjong Hishoden": [club, NAKI]})[0], ())
        listed = {"title": {"romaji": "Naki no Ryuu Gaiden", "english": None}, "synonyms": ["Mahjong Hishoden Gaiden"]}
        self.assertEqual(self.aliases("Mahjong Hishoden", {"Mahjong Hishoden": [listed]})[0], ())

    def test_each_name_is_searched_once(self):
        titan = {"title": {"romaji": "Shingeki no Kyojin", "english": "Attack on Titan"}, "synonyms": ["Shingeki no Kyojin"]}
        found, _ = self.aliases("Shingeki no Kyoujin", {"Shingeki no Kyoujin": [titan]})
        self.assertEqual(found, ("Shingeki no Kyojin", "Attack on Titan"))

    def test_a_franchise_name_is_not_a_spin_off(self):
        self.assertEqual(self.aliases("Kokaku Kidotai", {"Kokaku Kidotai": [GITS_SPINOFF]})[0], ())

    def test_honorific_hyphens_stay(self):
        kaguya = {"title": {"romaji": "Kaguya-sama wa Kokurasetai: Tensai-tachi no Renai Zunousen",
                            "english": "Kaguya-sama: Love is War"}, "synonyms": []}
        found, _ = self.aliases("Kaguya-sama: Love is War", {"Kaguya-sama: Love is War": [kaguya]})
        self.assertEqual(found, ("Kaguya-sama wa Kokurasetai: Tensai-tachi no Renai Zunousen",))


class MadokamiPunctuationTests(unittest.TestCase):
    def test_a_search_with_punctuation_is_retried_without_it(self):
        empty = Mock(status_code=200, text="<table></table>")
        hit = Mock(status_code=200, text='<td><a href="/Manga/N/NA/NAKI/Naki%20no%20Ryuu">x</a></td>')
        session = Mock()
        session.get.side_effect = [empty, hit]
        with patch.object(madokami, "_get_session", return_value=session):
            rows = madokami.search("Mahjong Hishoden: Naki no Ryuu")
        self.assertEqual([r.name for r in rows], ["Naki no Ryuu [series folder]"])
        self.assertEqual([c.kwargs["params"]["q"] for c in session.get.call_args_list],
                         ["Mahjong Hishoden: Naki no Ryuu", "Mahjong Hishoden Naki no Ryuu"])


def row(name, info_hash, source="Nyaa"):
    return SearchResult(name=name, info_hash=info_hash, seeders=1, source=source)


class CombinedNameTests(unittest.TestCase):
    """The user's combined search: Movies & Series, Anime, Manga, Madokami."""

    def run_search(self, query, answers, aliases):
        calls = []

        def engine(label):
            def search(_self, q, *_rest):
                calls.append((label, q))
                return list(answers.get((label, q), []))
            return search

        with ExitStack() as stack:
            for cls, method, label in ((MovieProvider, "_search_apibay", "movies"), (MovieProvider, "_search_knaben", "movies"),
                                       (MovieProvider, "_search_nyaa", "movies"), (AnimeProvider, "_search_nyaa", "anime"),
                                       (AnimeProvider, "_search_knaben", "anime"), (MangaProvider, "_search_nyaa", "manga"),
                                       (MangaProvider, "_search_apibay", "manga"), (MangaProvider, "_search_knaben", "manga")):
                stack.enter_context(patch.object(cls, method, engine(label)))
            stack.enter_context(patch.object(madokami, "search", lambda q: calls.append(("madokami", q))
                                             or list(answers.get(("madokami", q), []))))
            stack.enter_context(patch.object(titles, "known_aliases", lambda catalog, q, limit=3: aliases.get((catalog, q), ())))
            for cls in (AnimeProvider, MangaProvider, MadokamiProvider):
                stack.enter_context(patch.object(cls, "looks_up_aliases", True))
            providers = [MovieProvider(), AnimeProvider(), MangaProvider(), MadokamiProvider()]
            return SearchSession(providers, [query], combined=True).run(), calls

    def test_catalog_names_serve_every_provider_and_releases_go_to_the_specific_one(self):
        orphan = "[Orphan] Mahjong Hishouden Naki no Ryuu (480p)"
        answers = {("anime", "Mahjong Hishouden Naki no Ryuu"): [row(orphan, "a" * 40)],
                   ("movies", "Mahjong Hishouden Naki no Ryuu"): [row(orphan, "a" * 40, "Knaben")],
                   ("madokami", "Naki no Ryuu"): [SearchResult(name="Naki no Ryuu [series folder]", info_hash="madokami:/x",
                                                               source="Madokami", handle={"mdk_path": "/Manga/N/NA/NAKI/Naki no Ryuu"})]}
        aliases = {("manga", "Mahjong Hishoden: Naki no Ryuu"): ("Mahjong Hishouden Naki no Ryuu", "Naki no Ryuu")}
        results, calls = self.run_search("Mahjong Hishoden: Naki no Ryuu", answers, aliases)
        self.assertIn(("movies", "Naki no Ryuu"), calls)  # Movies & Series has no catalog of its own
        by_name = {r.name: r for r in results}
        self.assertEqual(by_name[orphan]["provider_label"], "Anime")
        self.assertEqual(sorted(by_name[orphan]["matched_providers"]), ["anime", "movies"])
        self.assertIn("Naki no Ryuu [series folder]", by_name)

    def test_long_vowels_are_retried_short_for_every_provider(self):
        answers = {("madokami", "Mahjong Hishoden"): [SearchResult(name="Naki no Ryuu [series folder]",
                                                                   info_hash="madokami:/x", source="Madokami",
                                                                   handle={"mdk_path": "/Manga/N/NA/NAKI/Naki no Ryuu"})]}
        results, calls = self.run_search("Mahjong Hishouden", answers, {})
        self.assertIn(("madokami", "Mahjong Hishoden"), calls)
        self.assertIn(("anime", "Mahjong Hishoden"), calls)
        self.assertEqual([r.name for r in results], ["Naki no Ryuu [series folder]"])
        self.assertIn("Nothing matched “Mahjong Hishouden”, so “Mahjong Hishoden” was searched too.", results.notices)


if __name__ == "__main__":
    unittest.main()
