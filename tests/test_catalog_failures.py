"""Catalog outages, rate limits and short lists never read as "nothing found".

Covers the creator resolvers (AniList, Jikan, Wikidata, Open Library, TMDB,
IGDB), the creator screens that show their failures, the alias lookup that
stops at the first failure, and the startup public-IP check. Every HTTP call
is mocked.
"""

import io
import json
import time
import unittest
import warnings
from unittest.mock import Mock, patch

warnings.filterwarnings("ignore", module=".*requests.*")
warnings.filterwarnings("ignore", message=".*urllib3.*")

import isolation  # noqa: F401  # redirected settings and the shared test baseline
import requests
from rich.console import Console

from torrent_finder import i18n, security
from torrent_finder.resolvers import anilist, igdb, jikan, openlibrary, titles, tmdb, wikidata
from torrent_finder.resolvers.failures import (BAD_RESPONSE, MISSING_KEY, RATE_LIMITED, REFUSED,
                                               REJECTED_KEY, SERVER, TIMEOUT, UNREACHABLE, CatalogError,
                                               WorkList, from_exception, incomplete_note, retry_after)
from torrent_finder.resolvers.types import CreatorFacet, Entity, Work
from torrent_finder.search_errors import SearchError
from torrent_finder.ui import creator, discovery


def response(status, payload=None, headers=None, text=None):
    """A real requests.Response, so raise_for_status and json behave as live."""
    resp = requests.Response()
    resp.status_code = status
    resp.reason = "Status"
    resp.url = "https://catalog.invalid/"
    resp.encoding = "utf-8"
    resp.headers.update(headers or {})
    if text is not None:
        resp._content = text.encode("utf-8")
    else:
        resp._content = json.dumps(payload if payload is not None else {}).encode("utf-8")
    return resp


def http_error(status, headers=None):
    return requests.HTTPError(response=response(status, headers=headers))


ENTITY = Entity(id="11", name="Satoshi Kon")


def reset_anilist(test):
    anilist._cooldown.update(until=0.0, limit=None)
    anilist._last.error = None
    test.addCleanup(anilist._cooldown.update, until=0.0, limit=None)
    test.addCleanup(setattr, anilist._last, "error", None)


class ReasonTests(unittest.TestCase):
    def test_each_failure_gets_its_own_reason(self):
        cases = (
            (requests.ConnectTimeout("slow"), TIMEOUT),
            (requests.ReadTimeout("slow"), TIMEOUT),
            (requests.ConnectionError("down"), UNREACHABLE),
            (http_error(429), RATE_LIMITED),
            (http_error(503), SERVER),
            (http_error(404), REFUSED),
            (http_error(401), REFUSED),  # a keyless service: not a credentials problem
            (ValueError("not json"), BAD_RESPONSE),
        )
        for error, reason in cases:
            with self.subTest(error=error):
                self.assertEqual(from_exception("Service", error).reason, reason)
        self.assertEqual(from_exception("TMDB", http_error(401), keyed=True).reason, REJECTED_KEY)

    def test_rate_limit_wait_comes_from_retry_after_or_the_reset_time(self):
        self.assertEqual(retry_after(response(429, headers={"Retry-After": "42"})), 42)
        reset = str(int(time.time()) + 30)
        self.assertIn(retry_after(response(429, headers={"X-RateLimit-Reset": reset})), (29, 30))
        self.assertIsNone(retry_after(response(429)))

    def test_messages_say_why(self):
        self.assertEqual(str(CatalogError("AniList", RATE_LIMITED, retry_after=42, limit=30)),
                         "AniList is rate limiting requests (too many in a short time). Try again in 42 seconds. "
                         "It allows 30 requests a minute.")
        self.assertEqual(str(CatalogError("Jikan", RATE_LIMITED)),
                         "Jikan is rate limiting requests (too many in a short time). Try again in a minute.")
        self.assertEqual(str(CatalogError("TMDB", REJECTED_KEY, status_code=401)),
                         "TMDB rejected the configured credentials. Check them in Credentials.")
        self.assertEqual(str(CatalogError("Wikidata", SERVER, status_code=503)),
                         "Wikidata is having trouble (HTTP 503). Try again in a bit.")
        self.assertIsInstance(CatalogError("X", TIMEOUT), SearchError)

    def test_messages_are_translated(self):
        i18n.use("pt-BR")
        self.addCleanup(i18n.use, "en")
        self.assertEqual(str(CatalogError("AniList", RATE_LIMITED, retry_after=1)),
                         "AniList está limitando as requisições (muitas em pouco tempo). Tente de novo em 1 segundo.")
        note = incomplete_note(WorkList(service="AniList", read=600, capped=True, newest=True))
        self.assertEqual(note, "Apenas as 600 entradas mais recentes foram lidas; AniList lista mais, "
                               "então podem faltar títulos antigos.")


class AniListTests(unittest.TestCase):
    def setUp(self):
        reset_anilist(self)

    @staticmethod
    def page(edges, more):
        return {"Studio": {"media": {"pageInfo": {"hasNextPage": more}, "edges": edges}}}

    @staticmethod
    def edge(n):
        return {"isMainStudio": True, "node": {"id": n, "title": {"romaji": f"Work {n}"}, "startDate": {"year": 2000}}}

    def test_a_429_is_rate_limiting_and_later_requests_wait_without_asking(self):
        limited = response(429, {"errors": [{"message": "Too Many Requests.", "status": 429}], "data": None},
                           {"Retry-After": "42", "X-RateLimit-Limit": "30", "X-RateLimit-Remaining": "0"})
        with patch.object(anilist.requests, "post", return_value=limited) as post:
            with self.assertRaises(CatalogError) as first:
                anilist.studio_search("Madhouse")
            with self.assertRaises(CatalogError) as second:
                anilist.staff_search("Satoshi Kon")
        self.assertEqual(post.call_count, 1)  # the second lookup didn't add to the block
        for caught in (first, second):
            self.assertEqual(caught.exception.reason, RATE_LIMITED)
            self.assertIn("It allows 30 requests a minute.", str(caught.exception))
        self.assertIn("Try again in 42 seconds.", str(first.exception))

    def test_a_failed_first_page_raises_instead_of_an_empty_list(self):
        with patch.object(anilist.requests, "post", side_effect=requests.ConnectionError("down")):
            with self.assertRaises(CatalogError) as caught:
                anilist.studio_works(ENTITY)
        self.assertEqual(caught.exception.reason, UNREACHABLE)

    def test_a_later_page_failing_returns_the_read_part_and_says_so(self):
        pages = [self.page([self.edge(1), self.edge(2)], True), CatalogError("AniList", RATE_LIMITED)]
        with patch.object(anilist, "_query", side_effect=pages):
            works, more = anilist.studio_works(ENTITY)
        self.assertEqual(([w.title for w in works], more), (["Work 1", "Work 2"], False))
        self.assertEqual(incomplete_note(works),
                         "List incomplete: AniList began rate limiting after 2 entries, so some titles are missing. "
                         "Reopen the list in a minute to try again.")

    def test_the_page_cap_says_older_credits_were_not_read(self):
        pages = [self.page([self.edge(n)], True) for n in range(anilist.MAX_PAGES)]
        with patch.object(anilist, "_query", side_effect=pages) as query:
            works, _ = anilist.studio_works(ENTITY)
        self.assertEqual(query.call_count, anilist.MAX_PAGES)
        self.assertEqual(incomplete_note(works),
                         "Only the newest 12 entries were read; AniList lists more, so older titles may be missing.")

    def test_a_whole_list_has_no_note(self):
        with patch.object(anilist, "_query", return_value=self.page([self.edge(1)], False)):
            works, _ = anilist.studio_works(ENTITY)
        self.assertEqual(incomplete_note(works), "")

    def test_the_director_filter_counts_every_credit_read(self):
        staff = {"Staff": {"staffMedia": {"pageInfo": {"hasNextPage": True}, "edges": [
            {"staffRole": "Director", "node": {"id": 1, "title": {"romaji": "Paprika"}}},
            {"staffRole": "Animation Director", "node": {"id": 2, "title": {"romaji": "Other"}}}]}}}
        with patch.object(anilist, "_query", side_effect=[staff, CatalogError("AniList", TIMEOUT)]):
            works, _ = anilist.director_works(ENTITY)
        self.assertEqual([w.title for w in works], ["Paprika"])
        self.assertIn("stopped answering after 2 entries", incomplete_note(works))

    def test_post_stays_quiet_and_keeps_the_reason(self):
        with patch.object(anilist.requests, "post", return_value=response(500)):
            self.assertIsNone(anilist._post("{ x }", {}))
        self.assertEqual(anilist.last_error().reason, SERVER)


class JikanTests(unittest.TestCase):
    def setUp(self):
        sleep = patch.object(jikan.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_an_unreachable_jikan_fails_once_with_a_short_connect_timeout(self):
        with patch.object(jikan.requests, "get", side_effect=requests.ConnectTimeout("slow")) as get:
            with self.assertRaises(CatalogError) as caught:
                jikan.magazine_search("Jump")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.kwargs["timeout"], (4, 12))
        self.assertEqual(caught.exception.reason, TIMEOUT)
        self.sleep.assert_not_called()

    def test_only_gateway_errors_are_retried(self):
        answers = [response(502), response(504), response(200, {"data": [{"mal_id": 1, "name": "Jump"}]})]
        with patch.object(jikan.requests, "get", side_effect=answers) as get:
            found = jikan.magazine_search("Jump")
        self.assertEqual(([e.name for e in found], get.call_count), (["Jump"], 3))
        with patch.object(jikan.requests, "get", return_value=response(429)) as get:
            with self.assertRaises(CatalogError) as caught:
                jikan.magazine_search("Jump")
        self.assertEqual((get.call_count, caught.exception.reason), (1, RATE_LIMITED))

    def test_a_later_page_failing_ends_the_list_there(self):
        page = {"data": [{"mal_id": 1, "title": "One Piece"}], "pagination": {"has_next_page": True}}
        with patch.object(jikan, "_fetch", side_effect=[page, CatalogError("Jikan (MyAnimeList)", RATE_LIMITED)]):
            works, more = jikan.magazine_works(Entity("83", "Weekly Shounen Jump"))
        self.assertEqual(([w.title for w in works], more), (["One Piece"], False))  # no Jikan page skipped
        self.assertIn("began rate limiting after 1 entry", incomplete_note(works))

    def test_a_failed_first_page_raises(self):
        with patch.object(jikan, "_fetch", side_effect=CatalogError("Jikan (MyAnimeList)", SERVER, status_code=503)):
            with self.assertRaises(CatalogError):
                jikan.magazine_works(Entity("83", "Weekly Shounen Jump"), page=2)


class WikidataTests(unittest.TestCase):
    @staticmethod
    def rows(n):
        return {"results": {"bindings": [{"label": {"value": f"Film {i}"}, "year": {"value": str(2000 - i)}}
                                         for i in range(n)]}}

    def test_a_filmography_past_the_limit_says_only_the_newest_were_read(self):
        with patch.object(wikidata, "_query", return_value=self.rows(wikidata._WORKS_LIMIT + 1)) as query:
            works, _ = wikidata.director_works(Entity("Q1", "Someone"))
        self.assertIn(f"LIMIT {wikidata._WORKS_LIMIT + 1}", query.call_args.args[0])
        self.assertEqual(len(works), wikidata._WORKS_LIMIT)
        self.assertEqual(incomplete_note(works), "Only the newest 300 entries were read; Wikidata lists more, "
                                                 "so older titles may be missing.")
        with patch.object(wikidata, "_query", return_value=self.rows(wikidata._WORKS_LIMIT)):
            works, _ = wikidata.director_works(Entity("Q1", "Someone"))
        self.assertEqual(incomplete_note(works), "")

    def test_a_failed_query_raises(self):
        with patch.object(wikidata.requests, "get", return_value=response(429, headers={"Retry-After": "5"})):
            with self.assertRaises(CatalogError) as caught:
                wikidata.company_works(Entity("Q2", "Studio"))
        self.assertEqual((caught.exception.reason, caught.exception.retry_after), (RATE_LIMITED, 5))
        with patch.object(wikidata.requests, "get", side_effect=requests.ConnectionError("down")):
            with self.assertRaises(CatalogError):
                wikidata.person_search("Someone")


class OpenLibraryTests(unittest.TestCase):
    def test_a_failed_works_page_raises_but_the_quiet_helper_stays_quiet(self):
        with patch.object(openlibrary.requests, "get", side_effect=requests.ReadTimeout("slow")):
            with self.assertRaises(CatalogError) as caught:
                openlibrary.author_works(Entity("OL1A", "Umberto Eco"))
            self.assertIsNone(openlibrary._get("/search.json"))
        self.assertEqual(caught.exception.reason, TIMEOUT)


class TmdbTests(unittest.TestCase):
    def setUp(self):
        key = patch.object(tmdb.credentials, "get_credential", return_value="key")
        key.start()
        self.addCleanup(key.stop)

    def test_a_rejected_key_says_so(self):
        rejected = response(401, {"status_code": 7, "status_message": "Invalid API key", "success": False})
        with patch.object(tmdb.requests, "get", return_value=rejected):
            for lookup in (lambda: tmdb.person_search("Kon"), lambda: tmdb.director_works(ENTITY)):
                with self.assertRaises(CatalogError) as caught:
                    lookup()
                self.assertEqual(caught.exception.reason, REJECTED_KEY)
                self.assertEqual(str(caught.exception),
                                 "TMDB rejected the configured credentials. Check them in Credentials.")

    def test_a_missing_key_is_not_an_outage(self):
        with patch.object(tmdb.credentials, "get_credential", return_value=None):
            with self.assertRaises(CatalogError) as caught:
                tmdb.company_works(ENTITY, page=2)
        self.assertEqual(caught.exception.reason, MISSING_KEY)

    def test_a_failed_film_count_keeps_the_company(self):
        def fetch(path, params=None):
            if path == "/search/company":
                return {"results": [{"id": 1, "name": "Stub"}, {"id": 2, "name": "Ghibli"}, {"id": 3, "name": "Slow"}]}
            if params["with_companies"] == 3:
                raise CatalogError("TMDB", RATE_LIMITED)
            return {"total_results": {1: 0, 2: 24}[params["with_companies"]]}
        with patch.object(tmdb, "_fetch", side_effect=fetch):
            found = tmdb.company_search("Ghibli")
        self.assertEqual([(e.name, e.detail) for e in found],
                         [("Ghibli", "24 films"), ("Slow", "film count unavailable")])

    def test_the_title_catalog_keeps_its_quiet_helper(self):
        with patch.object(tmdb.requests, "get", return_value=response(401)):
            self.assertIsNone(tmdb._get("/search/multi"))


class IgdbTests(unittest.TestCase):
    def setUp(self):
        creds = {"IGDB_CLIENT_ID": "id", "IGDB_CLIENT_SECRET": "secret"}
        for patcher in (patch.object(igdb.credentials, "get_credential", side_effect=creds.get),
                        patch.dict(igdb._token_cache, {"token": None, "exp": 0.0, "cid": None})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_rejected_twitch_credentials_say_so(self):
        for status in (400, 403):
            with self.subTest(status=status), \
                 patch.object(igdb.requests, "post", return_value=response(status, {"message": "invalid client"})):
                with self.assertRaises(CatalogError) as caught:
                    igdb.developer_works(ENTITY)
                self.assertEqual(caught.exception.reason, REJECTED_KEY)
                self.assertIsNone(igdb._get_token())

    def test_a_full_page_of_credits_says_more_exist(self):
        involved = [{"game": n} for n in range(igdb._LIMIT)]
        games = [{"name": f"Game {n}", "first_release_date": 0} for n in range(3)]
        with patch.object(igdb, "_request", side_effect=[involved, games]):
            works, _ = igdb.publisher_works(ENTITY)
        self.assertEqual(incomplete_note(works),
                         "Only 500 entries were read; IGDB lists more, so some titles may be missing.")

    def test_a_failed_second_step_raises(self):
        with patch.object(igdb, "_request", side_effect=[[{"game": 1}], CatalogError("IGDB", SERVER, status_code=500)]):
            with self.assertRaises(CatalogError):
                igdb.developer_works(ENTITY)


class AliasLookupTests(unittest.TestCase):
    def setUp(self):
        reset_anilist(self)

    def test_the_lookup_stops_at_the_first_failure_and_says_why(self):
        limited = response(429, headers={"Retry-After": "60", "X-RateLimit-Limit": "30"})
        with patch.object(anilist.requests, "post", return_value=limited) as post:
            found = titles.known_aliases("manga", "Tate no Yusha no Nariagari")
            names, failure = titles.find_aliases("manga", "Tate no Yusha no Nariagari")
        self.assertEqual((found, names), ((), ()))
        self.assertEqual(post.call_count, 1)  # neither the other spellings nor the second lookup asked again
        self.assertEqual(titles.last_failure().reason, RATE_LIMITED)
        self.assertEqual(failure.reason, RATE_LIMITED)

    def test_a_patched_quiet_failure_also_stops(self):
        with patch.object(titles.anilist, "_post", return_value=None) as post:
            self.assertEqual(titles.known_aliases("manga", "Tate no Yusha no Nariagari"), ())
        self.assertEqual(post.call_count, 1)
        self.assertIsInstance(titles.last_failure(), CatalogError)

    def test_an_answered_lookup_has_no_failure(self):
        page = {"Page": {"media": [{"id": 1, "title": {"romaji": "Yokohama Kaidashi Kikou"},
                                    "synonyms": ["Yokohama Shopping Log"]}]}}
        with patch.object(titles.anilist, "_post", return_value=page):
            self.assertEqual(titles.known_aliases("manga", "Yokohama Shopping Log"), ("Yokohama Kaidashi Kikou",))
        self.assertIsNone(titles.last_failure())


def run_inline(fn, message, cancel=None):
    """_run_cancellable without the thread and spinner; same return values."""
    try:
        return False, fn()
    except SearchError as error:
        return False, error
    except Exception:
        return False, None


class CreatorFlowTests(unittest.TestCase):
    def setUp(self):
        self.notices = []
        self.provider = Mock(slug="anime", active_presets=[])
        self.provider.name = "Anime"
        for patcher in (patch.object(creator, "_run_cancellable", side_effect=run_inline),
                        patch.object(creator, "_notice", side_effect=self.notices.append)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def facet(self, list_works=None, search=None):
        return CreatorFacet("studio", "Studio", search_entities=search or (lambda name: [ENTITY]),
                            list_works=list_works or Mock(return_value=([Work("Paprika")], False)))

    def flow(self, facet, names=(None,), prompts=(None,)):
        with patch.object(creator, "_name_input", side_effect=list(names)), \
             patch.object(creator, "_works_select_prompt", side_effect=list(prompts)) as prompt:
            result = creator.creator_search_flow(self.provider, None, facet, Mock(), initial_name="Kon")
        return result, prompt

    def test_a_failed_works_fetch_says_why_and_is_fetched_again(self):
        list_works = Mock(side_effect=[CatalogError("AniList", RATE_LIMITED, retry_after=42, limit=30),
                                       ([Work("Paprika")], False)])
        result, prompt = self.flow(self.facet(list_works), names=("Kon", None))
        self.assertEqual(result, "back")
        self.assertEqual(list_works.call_count, 2)  # the failure was not cached
        self.assertEqual(self.notices, ["AniList is rate limiting requests (too many in a short time). "
                                        "Try again in 42 seconds. It allows 30 requests a minute."])
        self.assertEqual(prompt.call_count, 1)

    def test_a_failed_name_lookup_says_why(self):
        def search(name):
            raise CatalogError("TMDB", REJECTED_KEY, status_code=401)
        self.flow(self.facet(search=search))
        self.assertEqual(self.notices, ["TMDB rejected the configured credentials. Check them in Credentials."])

    def test_an_unexpected_error_is_named(self):
        self.flow(self.facet(Mock(side_effect=KeyError("edges"))))
        self.assertEqual(self.notices, ["The lookup failed with an unexpected error: KeyError: 'edges'"])

    def test_an_empty_list_cut_short_explains_itself(self):
        cut = WorkList(service="AniList", read=50, stopped=CatalogError("AniList", UNREACHABLE))
        self.flow(self.facet(Mock(return_value=(cut, False))))
        self.assertEqual(self.notices, ["No titles found for Satoshi Kon. List incomplete: AniList stopped answering "
                                        "after 50 entries, so some titles are missing. Reopen the list later to try again."])

    def test_the_picker_shows_why_a_list_is_short_and_retries_a_cut_list(self):
        cut = WorkList([Work("Paprika")], service="AniList", read=50, stopped=CatalogError("AniList", TIMEOUT))
        list_works = Mock(return_value=(cut, False))
        _, prompt = self.flow(self.facet(list_works), names=("Kon", None), prompts=(None, None))
        self.assertEqual(list_works.call_count, 2)  # left the picker: the cut list is fetched whole again
        self.assertIn("List incomplete: AniList stopped answering after 50 entries", prompt.call_args.kwargs["note"])

        capped = WorkList([Work("Paprika")], service="AniList", read=600, capped=True, newest=True)
        list_works = Mock(return_value=(capped, False))
        _, prompt = self.flow(self.facet(list_works), names=("Kon", None), prompts=(None, None))
        self.assertEqual(list_works.call_count, 1)  # a capped list is complete as far as it goes: cached
        self.assertTrue(prompt.call_args.kwargs["note"].startswith("Only the newest 600 entries were read"))

    def test_a_crashed_torrent_search_is_reported_not_empty(self):
        with patch.object(creator, "fan_out", side_effect=RuntimeError("boom")):
            self.flow(self.facet(), prompts=(("confirm", {"Paprika"}), None))
        self.assertEqual(self.notices, ["The search failed with an unexpected error: RuntimeError: boom"])

    def test_a_search_error_keeps_its_own_words(self):
        with patch.object(creator, "fan_out", side_effect=SearchError("Nyaa is blocked by a check page.")):
            self.flow(self.facet(), prompts=(("confirm", {"Paprika"}), None))
        self.assertEqual(self.notices, ["Nyaa is blocked by a check page."])


class PagingTests(unittest.TestCase):
    """Network-paged lists (Jikan magazines, TMDB studios, Open Library authors)."""

    def cache(self):
        return {"all": [Work(f"T{i}") for i in range(100)], "page_idx": 0, "net_page": 2, "net_more": True,
                "toggled": set(), "note": "", "partial": False}

    def test_a_failed_next_page_ends_the_list_with_a_note(self):
        cache = self.cache()
        facet = CreatorFacet("magazine", "Magazine", search_entities=Mock(),
                             list_works=Mock(side_effect=CatalogError("Jikan (MyAnimeList)", RATE_LIMITED)))
        creator._fill_to(cache, facet, ENTITY, 200)
        self.assertEqual((cache["net_more"], cache["partial"]), (False, True))
        self.assertIn("Jikan (MyAnimeList) began rate limiting after 100 entries", cache["note"])

    def test_a_next_page_cut_short_keeps_its_titles_and_says_so(self):
        cache = self.cache()
        cut = WorkList([Work("New")], service="Jikan (MyAnimeList)", stopped=CatalogError("Jikan (MyAnimeList)", TIMEOUT))
        facet = CreatorFacet("magazine", "Magazine", search_entities=Mock(), list_works=Mock(return_value=(cut, False)))
        creator._fill_to(cache, facet, ENTITY, 200)
        self.assertEqual(cache["all"][-1].title, "New")
        self.assertIn("stopped answering after 101 entries", cache["note"])

    def test_a_failed_prefetch_keeps_what_it_read_and_leaves_the_page_to_retry(self):
        cache = self.cache()
        list_works = Mock(side_effect=[([Work("A")], True), CatalogError("TMDB", SERVER, status_code=502)])
        facet = CreatorFacet("studio", "Studio", search_entities=Mock(), list_works=list_works)
        cache["prefetch"] = creator._start_prefetch(facet, ENTITY, 2, True, {w.title for w in cache["all"]}, 300)
        cache["prefetch"]["thread"].join(5)
        self.assertIsInstance(cache["prefetch"]["failed"], CatalogError)
        creator._apply_prefetch(cache)
        self.assertEqual((cache["all"][-1].title, cache["net_page"], cache["net_more"], cache["note"]),
                         ("A", 3, True, ""))  # page 3 is fetched (and reported) in the foreground

    def test_a_prefetch_cut_short_is_reported_when_merged(self):
        cache = self.cache()
        cut = WorkList([Work("A")], stopped=CatalogError("Open Library", TIMEOUT))
        facet = CreatorFacet("author", "Author", search_entities=Mock(), list_works=Mock(return_value=(cut, False)))
        cache["prefetch"] = creator._start_prefetch(facet, ENTITY, 2, True, {w.title for w in cache["all"]}, 300)
        cache["prefetch"]["thread"].join(5)
        creator._apply_prefetch(cache)
        self.assertEqual((cache["net_more"], cache["partial"]), (False, True))
        self.assertIn("Open Library stopped answering after 101 entries", cache["note"])

    def test_the_note_is_drawn_under_the_keys(self):
        facet = CreatorFacet("studio", "Studio", search_entities=Mock(), list_works=Mock())
        with patch.object(creator, "arrow_select", return_value=None) as select:
            creator._works_select_prompt([Work("Paprika")], ENTITY, facet, note="List incomplete: [x] cut")
        footer = select.call_args.kwargs["footer"]
        self.assertTrue(footer.endswith("\n[warn]List incomplete: \\[x] cut[/warn]"))


class SearchErrorTextTests(unittest.TestCase):
    def test_discovery_shows_the_real_search_error(self):
        from torrent_finder.providers.anime_provider import AnimeProvider
        from torrent_finder.resolvers import topics
        from torrent_finder.resolvers.titles import CATALOGS, TitleMatch
        match = TitleMatch("anime", "1", Work("Paprika"))
        steps = iter(("pick", "search", "back"))

        def select(items, **kwargs):
            step = next(steps)
            if step == "pick":  # check the title, then review its names
                items[0].toggled = True
            if step == "back":
                return None
            return next(i for i, item in enumerate(items) if item.value == "search")

        details = []
        with patch.object(discovery, "_lookup", return_value=([match], False)), \
             patch.object(discovery, "arrow_select", side_effect=select), \
             patch.object(discovery, "_run_cancellable", return_value=(False, SearchError("Nyaa is rate limiting."))), \
             patch.object(discovery, "read_details", side_effect=lambda text, title: details.append(text)):
            outcome = discovery._browse_works(AnimeProvider(), CATALOGS[0],
                                              [topics.Topic("genre", "Action", "Action")], None, Mock())
        self.assertEqual((outcome, details), ("back", ["Nyaa is rate limiting."]))

    def test_saved_searches_show_the_real_search_error(self):
        from torrent_finder import main
        entry = {"kind": "search", "queries": ["Paprika"]}
        notices = []
        with patch.object(main, "_saved_data_action", side_effect=[("search", entry), Mock(), None]), \
             patch("torrent_finder.ui.creator._run_cancellable", return_value=(False, SearchError("Knaben is down."))), \
             patch("torrent_finder.ui.creator._notice", side_effect=notices.append):
            main._bookmarks_flow()
        self.assertEqual(notices, ["Knaben is down."])


class PublicIpCheckTests(unittest.TestCase):
    IPINFO = {"ip": "203.0.113.7", "city": "São Paulo", "region": "São Paulo", "country": "BR",
              "org": "AS64500 Example Telecom", "timezone": "America/Sao_Paulo"}

    def setUp(self):
        self.addCleanup(security._exposure.update, state=None)

    def lookup(self, ip_api, ipinfo=None):
        def get(url, **kwargs):
            answer = ip_api if url.startswith("http://ip-api.com") else ipinfo
            if isinstance(answer, Exception):
                raise answer
            return answer
        with patch.object(security.requests, "get", side_effect=get) as calls:
            return security._fetch_network_info(), calls

    def test_each_cause_is_worded(self):
        cases = (
            (requests.ConnectTimeout("slow"), "no answer within 3 seconds"),
            (requests.ConnectionError("refused"), "couldn't connect (offline, or plain HTTP is blocked on this network)"),
            (response(429, text=""), "rate limited (45 lookups a minute per address; VPN exits share addresses)"),
            (response(200, {"status": "fail", "message": "reserved range"}), "lookup failed (reserved range)"),
            (response(200, text="<html>Sign in to the Wi-Fi</html>"),
             "sent something other than its JSON answer (a captive portal or filter?)"),
            (response(503), "answered HTTP 503"),
        )
        for answer, reason in cases:
            with self.subTest(reason=reason):
                info, _ = self.lookup(answer, requests.ConnectionError("down"))
                self.assertFalse(info)
                self.assertEqual(info.reasons, [("ip-api.com", reason), ("ipinfo.io", "couldn't connect (offline?)")])

    def test_the_https_fallback_answers_when_ip_api_fails(self):
        info, calls = self.lookup(response(429, text=""), response(200, self.IPINFO))
        self.assertEqual(calls.call_args.args[0], "https://ipinfo.io/json")
        self.assertEqual((info["query"], info["isp"], info["as"], info["city"], info["country"], info["via"]),
                         ("203.0.113.7", "Example Telecom", "AS64500 Example Telecom", "São Paulo", "BR", "ipinfo.io"))
        self.assertFalse(info["proxy"] or info["hosting"] or info["flags"])

    def test_a_working_ip_api_is_the_only_lookup(self):
        data = {"status": "success", "query": "203.0.113.7", "isp": "Example ISP", "proxy": False}
        info, calls = self.lookup(response(200, data))
        self.assertEqual((info["isp"], calls.call_count), ("Example ISP", 1))
        self.assertIn("message", calls.call_args.kwargs["params"]["fields"])  # a "fail" says why

    def draw(self, info, keys):
        outputs = []
        screen = Console(file=io.StringIO(), width=100, height=40, color_system=None)

        def capture(_banner, frame):
            with screen.capture() as result:
                screen.print(frame)
            outputs.append(result.get())

        with patch.object(security, "console", screen), \
             patch.object(security, "_fetch_network_info", return_value=info), \
             patch.object(security, "_render", side_effect=capture), \
             patch.object(security.readchar, "readkey", side_effect=keys), \
             patch("sys.stdout", io.StringIO()):
            security.show_security_warning(force=True)
        return [" ".join(frame.split()) for frame in outputs]

    def test_the_screen_lists_why_both_lookups_failed(self):
        failure = security.LookupFailure([("ip-api.com", "no answer within 3 seconds"),
                                          ("ipinfo.io", "couldn't connect (offline?)")])
        frame = self.draw(failure, ["\r"])[0]
        self.assertIn("Could not fetch public IP info. ip-api.com: no answer within 3 seconds. "
                      "ipinfo.io: couldn't connect (offline?).", frame)
        self.assertNotIn("(offline?).  ", frame)
        self.assertIsNone(security.exposure())

    def test_the_fallback_is_named_and_the_ip_stays_masked_until_r(self):
        info, _ = self.lookup(response(429, text=""), response(200, self.IPINFO))
        frames = self.draw(info, ["r", "\r"])
        self.assertIn("Checked through ipinfo.io instead. ip-api.com: rate limited", frames[0])
        self.assertIn("this lookup has no proxy flags", frames[0])
        self.assertEqual(["203.0.113.7" in frame for frame in frames], [False, True])
        self.assertEqual(["São Paulo, BR" in frame for frame in frames], [False, True])
        self.assertEqual(security.exposure(), "exposed")

    def test_a_vpn_name_still_counts_through_the_fallback(self):
        info, _ = self.lookup(requests.ConnectTimeout("slow"), response(200, dict(self.IPINFO, org="AS9009 M247 Europe SRL")))
        frame = self.draw(info, ["\r"])[0]
        self.assertIn("VPN provider name detected", frame)
        self.assertEqual(security.exposure(), "vpn")


if __name__ == "__main__":
    unittest.main()
