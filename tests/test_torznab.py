"""Jackett / Prowlarr (Torznab): RuTracker through the user's own indexer
manager, since RuTracker shows Cloudflare's check to programs (user report,
2026-12-09). Responses are fixtures: nothing here reaches the network."""

import hashlib
import io
import re
import threading
import unittest
from unittest.mock import Mock, patch

import requests
from rich.console import Console

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import acquisition, credential_registry, knaben, torznab
from torrent_finder.providers.rutracker_provider import RuTrackerProvider
from torrent_finder.search_errors import SearchError
from torrent_finder.search_session import SearchSession

KEY = "k3y"
JACKETT = "http://127.0.0.1:9117/api/v2.0/indexers/rutracker/results/torznab/"
FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
<item><title>Mahjong Hourouki (1984) DVDRip</title>
  <guid>https://rutracker.org/forum/viewtopic.php?t=111</guid>
  <comments>https://rutracker.org/forum/viewtopic.php?t=111</comments>
  <size>1400000000</size><pubDate>Mon, 01 Dec 2025 10:00:00 +0000</pubDate>
  <torznab:attr name="seeders" value="12"/><torznab:attr name="peers" value="15"/>
  <torznab:attr name="infohash" value="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"/></item>
<item><title>Second</title><link>magnet:?xt=urn:btih:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB&amp;dn=x</link>
  <torznab:attr name="seeders" value="3"/></item>
<item><title>Third   spaced</title>
  <enclosure url="http://127.0.0.1:9117/dl/rutracker/?jackett_apikey=k3y&amp;path=Q2&amp;file=Third" length="5000" type="application/x-bittorrent"/>
  <torznab:attr name="seeders" value="1"/></item>
<item><title></title><link>http://127.0.0.1:9117/dl/x</link></item>
<item><title>Nothing to download</title></item>
</channel></rss>"""
TORRENT = (b"d8:announce3:url4:infod6:lengthi1e4:name1:a12:piece lengthi16384e"
           b"6:pieces20:" + b"\x00" * 20 + b"ee")
TORRENT_HASH = hashlib.sha1(TORRENT[TORRENT.index(b"4:infod") + 6:-1]).hexdigest()


def response(content=b"", status=200, headers=None):
    answer = Mock(status_code=status, content=content if isinstance(content, bytes) else content.encode("utf-8"),
                  headers=headers or {})
    answer.text = answer.content.decode("utf-8", "replace")
    answer.is_redirect = status in (301, 302, 303, 307, 308) and "location" in (headers or {})
    answer.raise_for_status = Mock(side_effect=requests.HTTPError() if status >= 400 else None)
    return answer


def saved(url=JACKETT, key=KEY):
    values = {"TORZNAB_URL": url, "TORZNAB_APIKEY": key}
    return patch.object(torznab, "get_credential", side_effect=values.get)


class FeedTests(unittest.TestCase):
    def test_feed_urls_as_jackett_and_prowlarr_copy_them(self):
        self.assertEqual(torznab.feed_url(JACKETT),
                         "http://127.0.0.1:9117/api/v2.0/indexers/rutracker/results/torznab/api")
        self.assertEqual(torznab.feed_url(" http://localhost:9696/5/api "), "http://localhost:9696/5/api")
        self.assertEqual(torznab.feed_url("http://localhost:9696/5/api?apikey=x"), "http://localhost:9696/5/api")
        for value in ("", "localhost:9117", "ftp://host/api", "magnet:?xt=urn:btih:00"):
            with self.subTest(value=value):
                self.assertEqual(torznab.feed_url(value), "")

    def test_rows_carry_their_hash_or_a_link_without_the_key(self):
        with saved(), patch.object(torznab.requests, "get", return_value=response(FEED)) as get:
            rows = torznab.search("Mahjong Hourouki")
        self.assertEqual(get.call_args.kwargs["params"], {"t": "search", "q": "Mahjong Hourouki", "apikey": KEY})
        self.assertEqual([r.name for r in rows], ["Mahjong Hourouki (1984) DVDRip", "Second", "Third spaced"])
        first, second, third = rows
        self.assertEqual((first.info_hash, first.seeders, first.leechers, first.size),
                         ("a" * 40, 12, 3, 1400000000))
        self.assertEqual(first.page_url, "https://rutracker.org/forum/viewtopic.php?t=111")
        self.assertEqual(first.source, "Jackett/Prowlarr")
        self.assertEqual(second.info_hash, "b" * 40)  # from the magnet
        self.assertTrue(third.info_hash.startswith("torznab:"))  # read from the .torrent when picked
        self.assertNotIn(KEY, third["tz_torrent_url"])  # bookmarks and history never hold the key
        self.assertIn("jackett_apikey=&", third["tz_torrent_url"])
        self.assertIn(KEY, torznab.with_key(third["tz_torrent_url"], KEY))

    def test_failures_are_failures_not_an_empty_list(self):
        cases = [
            (response(status=401), "rejected_login"),
            (response('<error code="100" description="Invalid API Key"/>'), "rejected_login"),
            (response('<error code="900" description="Cloudflare challenge: FlareSolverr is not configured"/>'),
             "error"),
            (response("<html>Jackett login</html>"), "error"),
            (requests.ConnectionError("refused"), "error"),
            (requests.Timeout("slow"), "timeout"),  # still asking the tracker: not "is it running?"
        ]
        for answer, status in cases:
            with self.subTest(status=status, answer=answer), saved(), \
                 patch.object(torznab.requests, "get", side_effect=[answer]):
                with self.assertRaises(SearchError) as caught:
                    torznab.search("x")
                self.assertEqual(caught.exception.status, status)
        with saved(url="", key=""), self.assertRaises(SearchError) as caught:
            torznab.search("x")
        self.assertEqual(caught.exception.status, "missing_login")
        with saved(), patch.object(torznab.requests, "get", return_value=response(
                '<error code="900" description="Cloudflare challenge"/>')):
            with self.assertRaises(SearchError) as caught:
                torznab.search("x")
        self.assertIn("Cloudflare challenge", str(caught.exception))  # the indexer's own reason


class PickTests(unittest.TestCase):
    def test_a_torrent_link_is_read_with_the_key_filled_back_in(self):
        link = torznab._without_key("http://127.0.0.1:9117/dl/rutracker/?jackett_apikey=k3y&path=Q2")
        with saved(), patch.object(torznab.requests, "get", return_value=response(TORRENT)) as get:
            self.assertEqual(torznab.resolve_info_hash(link), TORRENT_HASH)
        self.assertIn("jackett_apikey=k3y", get.call_args.args[0])

    def test_the_key_goes_only_to_the_saved_server(self):
        """A bookmark from an earlier Jackett, or an indexer's own link, must not collect today's key."""
        for link in ("http://old.example:9117/dl/x?jackett_apikey=", "http://127.0.0.1:9118/dl/x?apikey=",
                     "https://127.0.0.1:9117/dl/x?apikey=", "http://127.0.0.1.evil.example:9117/dl/x?APIKEY=",
                     "http://127.0.0.1:9117@evil.example/dl/x?apikey=",
                     "http://[::1/dl/x?apikey=", "http://127.0.0.1:port/dl/x?apikey="):  # malformed: refused, no crash
            with self.subTest(link=link), saved(), patch.object(torznab.requests, "get") as get, \
                    self.assertRaises(SearchError) as refused:
                torznab.resolve_info_hash(link)
            get.assert_not_called()
            self.assertNotIn(KEY, str(refused.exception))
        for link in ("http://localhost:9117/dl/x?apikey=", "HTTP://127.0.0.1:9117/dl/x?apikey=",  # the same server
                     # requests alone would send these two to evil.example
                     "http://evil.example\\@127.0.0.1:9117/dl/x?apikey=", "http://evil.example&\\@localhost:9117/dl/x?apikey="):
            with self.subTest(link=link), saved(), patch.object(torznab.requests, "get", return_value=response(TORRENT)) as get:
                self.assertEqual(torznab.resolve_info_hash(link), TORRENT_HASH)
            self.assertEqual(get.call_args.args[0], f"http://127.0.0.1:9117/dl/x?apikey={KEY}")
        for link, feed, words in (("http://127.0.0.1:9117/dl/x?apikey=", "", "Save a Jackett or Prowlarr feed"),
                                  ("http://127.0.0.1:9117/dl/x?apikey=", "http://[::1/api", "Save a Jackett or Prowlarr feed"),
                                  ("/dl/x?apikey=", JACKETT, "can't read"),
                                  ("http://127.0.0.1:0/dl/x?apikey=", "http://127.0.0.1/api", "isn't sent there")):
            with self.subTest(link=link, feed=feed), saved(url=feed), patch.object(torznab.requests, "get") as get, \
                    self.assertRaises(SearchError) as refused:
                torznab.resolve_info_hash(link)
            get.assert_not_called()
            self.assertIn(words, str(refused.exception))
        # A key refused by the saved server is a wrong key, whichever name of this computer the link uses.
        with saved(), patch.object(torznab.requests, "get", return_value=response(status=401)) as get, \
                self.assertRaises(SearchError) as refused:
            torznab.resolve_info_hash("http://localhost:9117/jackett/dl/rutracker/?apikey=&path=a%2Bb%2F")
        self.assertEqual(get.call_args.args[0], f"http://127.0.0.1:9117/jackett/dl/rutracker/?apikey={KEY}&path=a%2Bb%2F")
        self.assertEqual(refused.exception.status, "rejected_login")
        with saved(), patch.object(torznab.requests, "get", return_value=response(TORRENT)) as get:
            torznab.resolve_info_hash("https://tracker.example/dl/1.torrent")  # needs no key: gets none
        self.assertEqual(get.call_args.args[0], "https://tracker.example/dl/1.torrent")

    def test_a_feed_address_that_cannot_be_read_counts_as_no_feed(self):
        for feed in ("http://[::1/api", "http://localhost\uff1a9117/api"):  # an open bracket, a full-width colon
            with self.subTest(feed=feed), saved(url=feed):
                self.assertFalse(torznab.configured())  # it stopped every category's search screen
                self.assertFalse(torznab.verify(feed, KEY)[0])

    def test_a_redirect_to_a_magnet_gives_its_hash(self):
        moved = response(status=302, headers={"location": "magnet:?xt=urn:btih:" + "C" * 40})
        with saved(), patch.object(torznab.requests, "get", return_value=moved):
            self.assertEqual(torznab.resolve_info_hash("http://127.0.0.1:9117/dl/x"), "c" * 40)
        self.assertIsNone(torznab.resolve_info_hash(""))  # no link: nothing to say

    def test_a_failed_pick_says_why(self):
        """A refused key, a gone torrent and a stopped Jackett were one None (2026-12-09 audit)."""
        link = "http://127.0.0.1:9117/dl/rutracker/?jackett_apikey=&path=Q2"
        cases = (
            (response(status=401), "rejected_login", "rejected the API key"),
            (response(status=403), "rejected_login", "rejected the API key"),
            (response(status=404), "error", "no longer has this torrent"),
            (response(status=500), "error", "couldn't fetch the torrent from the indexer (HTTP 500)"),
            (requests.ConnectionError("down"), "error", "at 127.0.0.1:9117 could not be reached"),
            (requests.ReadTimeout("slow"), "timeout", "didn't send the torrent in time"),
            (response(b"<html>gone</html>"), "error", "can't read (not a torrent or magnet)"),
            (response(status=302, headers={"location": "magnet:?xt=urn:btih:nothex"}), "error", "can't read"),
        )
        for answer, status, words in cases:
            with self.subTest(answer=answer), saved(), patch.object(torznab.requests, "get", side_effect=[answer]):
                with self.assertRaises(SearchError) as caught:
                    torznab.resolve_info_hash(link)
            self.assertEqual(caught.exception.status, status)
            self.assertIn(words, str(caught.exception))
            self.assertNotIn(KEY, str(caught.exception))  # the link carries the key; the message never does
        # Sent on to the tracker, a refusal is the tracker's, not a wrong key.
        moved = response(status=302, headers={"location": "https://tracker.example/dl/1.torrent"})
        with saved(), patch.object(torznab.requests, "get", side_effect=[moved, response(status=403)]):
            with self.assertRaises(SearchError) as caught:
                torznab.resolve_info_hash(link)
        self.assertEqual(caught.exception.status, "error")
        self.assertIn("from the indexer (HTTP 403)", str(caught.exception))

    def test_the_pick_prints_the_reason(self):
        row = torznab.SearchResult(name="Third", info_hash="torznab:" + "e" * 40, source="Jackett/Prowlarr",
                                   handle={"tz_torrent_url": "http://127.0.0.1:9117/dl/x?jackett_apikey="})
        screen = Console(file=io.StringIO(), width=200)
        with saved(), patch.object(torznab.requests, "get", side_effect=[response(status=404)]), \
             patch.object(acquisition, "console", screen), patch.object(acquisition, "wait_key"), \
             patch("torrent_finder.utils.start_esc_listener", return_value=threading.Event()):
            outcome = acquisition.for_result(row).pick(row)
        self.assertEqual(outcome.action, "back")
        self.assertIn("no longer has this torrent", screen.file.getvalue())
        self.assertNotIn("is it running", screen.file.getvalue())  # the old catch-all guess

    def test_rows_pick_through_their_own_adapter(self):
        with saved(), patch.object(torznab.requests, "get", return_value=response(FEED)):
            first, _second, third = torznab.search("x")
        adapter = acquisition.for_result(first)
        self.assertIsInstance(adapter, acquisition.TorznabAcquisition)
        self.assertIn("a" * 40, adapter.magnet(first))  # a listed hash needs no request
        with patch.object(torznab, "resolve_info_hash", return_value="d" * 40) as resolve:
            self.assertIn("d" * 40, acquisition.for_result(third).magnet(third))
        resolve.assert_called_once_with(third["tz_torrent_url"])


class ProviderTests(unittest.TestCase):
    def engines(self, bridged):
        with patch.object(torznab, "configured", return_value=bridged):
            return [engine.name for engine in RuTrackerProvider().effective_engines]

    def test_the_feed_is_an_engine_only_while_it_is_saved(self):
        self.assertEqual(self.engines(False), ["RuTracker"])
        self.assertEqual(self.engines(True), ["RuTracker", "Jackett/Prowlarr"])

    def test_the_feeds_rows_join_the_listing(self):
        rows = [torznab.SearchResult(name="Mahjong Hourouki", info_hash="a" * 40, source="Jackett/Prowlarr")]
        with patch.object(torznab, "configured", return_value=True), \
             patch.object(torznab, "search", return_value=rows), \
             patch.object(knaben, "search", return_value=[]):
            results = SearchSession([RuTrackerProvider()], ["Mahjong Hourouki"]).run()
        self.assertEqual([r.name for r in results], ["Mahjong Hourouki"])

    def test_without_a_feed_nothing_mentions_jackett(self):
        """Hidden while neither gets RuTracker past Cloudflare (user request, 2026-12-23)."""
        from torrent_finder.credential_registry import listed_credentials
        from torrent_finder.ui import tips
        with patch.object(torznab, "configured", return_value=False), \
             patch.object(knaben, "search", return_value=[]):
            provider = RuTrackerProvider()
            results = SearchSession([provider], ["Mahjong"]).run()
            listed = provider.listed_engines
        self.assertTrue(any(knaben.rutracker_search_url("Mahjong") in notice for notice in results.notices))
        shown = [*results.notices, provider.search_note, *(e.description for e in listed),
                 *(tip.text for tip in tips.iter_tips()), *(spec.name for spec in listed_credentials())]
        self.assertEqual([text for text in shown if re.search("jackett|prowlarr", text, re.I)], [])


class CredentialTests(unittest.TestCase):
    def verify(self, answer):
        spec = next(s for s in credential_registry.CREDENTIAL_REGISTRY if s.id == "torznab")
        with patch.object(torznab.requests, "get", side_effect=[answer]):
            return spec.verify({"TORZNAB_URL": JACKETT, "TORZNAB_APIKEY": KEY})

    def test_the_feed_is_checked_with_its_capabilities(self):
        self.assertIs(self.verify(response('<caps><server title="Jackett"/></caps>'))[0], True)
        self.assertIs(self.verify(response('<error code="100" description="Invalid API Key"/>'))[0], False)
        self.assertIs(self.verify(response("<html>not a feed</html>"))[0], False)
        self.assertIs(self.verify(response("Jackett <b>login"))[0], False)
        self.assertIs(self.verify(response("<rss/>"))[0], False)
        self.assertIs(self.verify(requests.ConnectionError("refused"))[0], None)


class CategoryEngineTests(unittest.TestCase):
    """RuTracker is a general tracker: with a feed saved, each category searches
    it for its own category (user request, 2026-12-09)."""

    EXPECTED = {"movies": (2000, 5000), "anime": (5070,), "manga": (7030,), "books": (7000, 3030),
                "games": (1000, 4050), "software": (4000,), "mobile": (4070,)}

    def test_each_category_asks_the_feed_for_its_own(self):
        from torrent_finder.providers import PROVIDERS
        with patch.object(torznab, "configured", return_value=True):
            providers = [type(provider)() for provider in PROVIDERS if not getattr(provider, "is_combined", False)]
        for provider in providers:
            with self.subTest(provider=provider.slug):
                bridged = [e for e in provider.engines if e.name == "Jackett/Prowlarr"]
                if provider.slug == "rutracker":
                    self.assertEqual(len(bridged), 1)  # its own, uncategorised
                elif provider.slug in self.EXPECTED:
                    self.assertEqual(len(bridged), 1)
                    with saved(), patch.object(torznab.requests, "get", return_value=response(FEED)) as get:
                        bridged[0].search_fn("Mahjong Hourouki")
                    expected = ",".join(map(str, self.EXPECTED[provider.slug]))
                    self.assertEqual(get.call_args.kwargs["params"]["cat"], expected)
                else:  # dedicated sites
                    self.assertEqual(bridged, [])

    def test_it_exists_only_with_a_feed(self):
        from torrent_finder.providers.movie_provider import MovieProvider
        with patch.object(torznab, "configured", return_value=False):
            self.assertNotIn("Jackett/Prowlarr", [e.name for e in MovieProvider().listed_engines])
        rows = [torznab.SearchResult(name="Mahjong Horoki (1984) DVDRip", info_hash="e" * 40,
                                     source="Jackett/Prowlarr")]
        with patch.object(torznab, "configured", return_value=True), \
             patch.object(torznab, "search", return_value=rows) as search:
            provider = MovieProvider()
            for engine in provider.engines:
                if engine.name != "Jackett/Prowlarr":
                    engine.search_fn = lambda query: []
            results = SearchSession([provider], ["Mahjong Horoki"]).run()
        self.assertEqual([r.name for r in results], ["Mahjong Horoki (1984) DVDRip"])
        self.assertEqual(search.call_args.args[1], (2000, 5000))

    def test_building_the_providers_reads_no_logins_and_keeps_a_saved_off(self):
        """Importing them rewrote the credentials file, and an engine left out forgot its Off (council, 2026-12-26)."""
        from torrent_finder.providers.movie_provider import MovieProvider
        from torrent_finder.state import apply_provider_state, provider_snapshot
        with patch.object(torznab, "get_credential", side_effect=AssertionError("read while building")):
            provider = MovieProvider()
            apply_provider_state(provider, {"engine_modes": {"Jackett/Prowlarr": "off"}})
            self.assertEqual(provider_snapshot(provider)["engine_modes"]["Jackett/Prowlarr"], "off")

    def test_rutracker_is_a_main_menu_row_not_software(self):
        from torrent_finder.providers import PROVIDER_MENU, SOFTWARE_GROUP, get_provider, group_for
        rutracker = get_provider("rutracker")
        self.assertIn(rutracker, PROVIDER_MENU)
        self.assertNotIn(rutracker, SOFTWARE_GROUP.children)
        self.assertIsNone(group_for(rutracker))  # Esc at its prompt goes to the main menu

    def test_filters_say_when_an_engine_cannot_run_now(self):
        from torrent_finder.providers.movie_provider import MovieProvider
        from torrent_finder.ui import prompts
        seen = []
        provider = MovieProvider()
        next(e for e in provider.engines if e.name == "Nyaa").available = lambda: False
        with patch.object(prompts, "arrow_select", side_effect=lambda items, **kw: seen.extend(items)):
            prompts.filter_menu(provider)
        hints = {item.label: item.hint for item in seen if isinstance(item.value, tuple) and item.value[0] == "engine"}
        self.assertEqual(hints["Nyaa"], "not searched now")
        self.assertEqual(hints["Apibay"], "")


if __name__ == "__main__":
    unittest.main()
