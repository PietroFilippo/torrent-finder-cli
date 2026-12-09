"""The info screen reads today's origins: YTS through its search hosts and the
row's movie id, Nyaa pages checked before parsing, and Apibay's deleted
torrents, file-list sentinel, int dates, sizes and categories (live probes,
2026-12-09)."""

import unittest
from unittest.mock import Mock, patch

import requests

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import i18n, torrent_info

_HASH = "A" * 40
_MOVIE = {"id": 3175, "title": "Dune", "title_long": "Dune (1984)", "year": 1984, "rating": 6.3,
          "genres": ["Action", "Sci-Fi"], "description_full": "A duke's son.", "url": "https://yts.pw/movies/dune-1984",
          "torrents": [{"hash": _HASH, "quality": "2160p", "seeds": 12, "peers": 3, "size": "4.2 GB"}]}


def _reply(payload=None, status=200, text="", headers=None, json_error=False):
    reply = Mock(status_code=status, text=text, headers=headers or {})
    if json_error:
        reply.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", text, 0)
    else:
        reply.json.return_value = payload
    return reply


class YtsInfoTests(unittest.TestCase):
    def fetch(self, row, replies):
        with patch.object(torrent_info.requests, "get", side_effect=list(replies)) as get:
            info, reason = torrent_info.fetch_torrent_info({"source": "YTS", "info_hash": _HASH, **row})
        return info, reason, get

    def test_a_row_with_its_movie_id_asks_for_that_movie(self):
        info, reason, get = self.fetch({"name": "Dune (1984) [2160p bluray]", "yts_id": 3175},
                                       [_reply({"status": "ok", "data": {"movie": _MOVIE}})])
        self.assertEqual(reason, "")
        self.assertEqual(get.call_args.args[0], "https://movies-api.accel.li/api/v2/movie_details.json")
        self.assertEqual(get.call_args.kwargs["params"], {"movie_id": 3175})
        self.assertEqual((info.title, info.date, info.category), ("Dune (1984)", "1984", "Action, Sci-Fi"))
        self.assertEqual((info.seeders, info.leechers, info.size), ("12", "3", "4.2 GB"))
        self.assertTrue(info.description.startswith("IMDb rating: 6.3/10"))

    def test_an_older_row_searches_its_clean_title_and_picks_the_year(self):
        remake = dict(_MOVIE, id=1, year=2021, title_long="Dune (2021)")
        info, reason, get = self.fetch({"name": "Dune (1984) [2160p bluray]"},
                                       [_reply({"status": "ok", "data": {"movie_count": 2, "movies": [remake, _MOVIE]}})])
        self.assertEqual(get.call_args.args[0], "https://movies-api.accel.li/api/v2/list_movies.json")
        self.assertEqual(get.call_args.kwargs["params"]["query_term"], "Dune")
        self.assertEqual(info.title, "Dune (1984)")

    def test_the_second_host_is_asked_when_the_first_is_down(self):
        info, reason, get = self.fetch({"name": "Dune (1984) [2160p bluray]", "yts_id": 3175},
                                       [requests.ConnectionError("gone"),
                                        _reply({"status": "ok", "data": {"movie": _MOVIE}})])
        self.assertEqual(get.call_args.args[0], "https://yts.pw/api/v2/movie_details.json")
        self.assertEqual(info.title, "Dune (1984)")

    def test_failures_say_what_happened(self):
        _, reason, _ = self.fetch({"name": "Dune (1984) [x]", "yts_id": 1},
                                  [requests.ConnectionError("gone")] * 2)
        self.assertEqual(reason, "Couldn't reach YTS (ConnectionError).")
        _, reason, _ = self.fetch({"name": "Dune (1984) [x]", "yts_id": 1},
                                  [_reply(text="<html>", json_error=True)] * 2)
        self.assertEqual(reason, "YTS answered with a page that is not its API; its address may have moved.")
        _, reason, _ = self.fetch({"name": "Dune (1984) [x]"},
                                  [_reply({"status": "ok", "data": {"movie_count": 0}})])
        self.assertEqual(reason, "YTS returned no details for this title.")


class NyaaInfoTests(unittest.TestCase):
    def fetch(self, reply):
        with patch.object(torrent_info.requests, "get", return_value=reply):
            return torrent_info.fetch_torrent_info({"source": "Nyaa", "page_url": "https://nyaa.si/view/1"})

    def test_a_removed_torrent_says_so(self):
        info, reason = self.fetch(_reply(status=404, text="<title>404 Not Found :: Nyaa</title>",
                                         headers={"server": "ddos-guard"}))
        self.assertIsNone(info)
        self.assertEqual(reason, "Nyaa no longer has this torrent (its page is gone).")

    def test_an_anti_bot_check_is_named(self):
        info, reason = self.fetch(_reply(status=403, text="<title>DDoS-Guard</title>",
                                         headers={"server": "ddos-guard"}))
        self.assertIsNone(info)
        self.assertEqual(reason, "Nyaa's DDoS-Guard browser check blocked the app. The app can't pass that check; "
                                 "open the page in your browser.")

    def test_other_errors_and_other_pages(self):
        self.assertEqual(self.fetch(_reply(status=502, text="Bad gateway"))[1], "Nyaa returned HTTP 502.")
        self.assertEqual(self.fetch(_reply(text="<html><body>Maintenance</body></html>"))[1],
                         "Nyaa answered with a page that isn't a torrent's page.")

    def test_a_torrent_page_is_read(self):
        page = ('<h3 class="panel-title">Show - 01</h3><div class="col-md-1">Info hash:</div>'
                '<div class="col-md-5"><kbd>abc</kbd></div>')
        info, reason = self.fetch(_reply(text=page))
        self.assertEqual((reason, info.title, info.info_hash), ("", "Show - 01", "abc"))


class ApibayInfoTests(unittest.TestCase):
    ROW = {"source": "Apibay", "page_url": "https://thepiratebay.org/description.php?id=59191690", "name": "Ubuntu"}

    def fetch(self, details, files=None):
        replies = [details if isinstance(details, Mock) else _reply(details)]
        if files is not None:
            replies.append(_reply(files))
        with patch.object(torrent_info.requests, "get", side_effect=replies) as get:
            info, reason = torrent_info.fetch_torrent_info(self.ROW)
        return info, reason, get

    def test_a_deleted_torrent_says_the_pirate_bay_no_longer_has_it(self):
        deleted = {"id": 0, "category": 0, "name": "Torrent does not exsist.", "added": 1796786999,
                   "descr": "Torrent does not exsist.", "info_hash": "0" * 40}
        info, reason, get = self.fetch(deleted)
        self.assertIsNone(info)
        self.assertEqual(reason, "The Pirate Bay no longer has this torrent.")
        self.assertEqual(get.call_count, 1)  # no file list asked for

    def test_details_show_date_size_category_and_skip_the_file_list_sentinel(self):
        details = {"id": 59191690, "category": 303, "name": "Ubuntu 22.04 LTS", "size": 3654957056,
                   "seeders": 34, "leechers": 11, "username": "rjaa", "added": 1652877231,
                   "descr": "Ubuntu", "info_hash": "2C6B" + "0" * 36}
        info, reason, _ = self.fetch(details, [{"name": {"0": "Filelist not found"}, "size": {"0": "0"}}])
        self.assertEqual(reason, "")
        self.assertEqual(info.category, "Applications > UNIX")
        self.assertEqual(info.size, "3.4 GiB")
        self.assertRegex(info.date, r"^2022-05-1[78]$")  # local time zone
        self.assertEqual(info.files, [])

    def test_a_real_file_list_is_listed(self):
        details = {"id": 1, "category": "207", "name": "X", "size": "1024", "added": "1652877231"}
        info, _, _ = self.fetch(details, [{"name": ["x.mkv"], "size": [2048]}])
        self.assertEqual((info.category, info.size), ("Video > HD - Movies", "1.0 KiB"))
        self.assertEqual(info.files, [("x.mkv", "2.0 KiB")])
        self.assertTrue(info.date)

    def test_a_cloudflare_check_is_blocked_not_a_crash(self):
        check = _reply(status=403, text="<title>Just a moment...</title>", headers={"cf-mitigated": "challenge"})
        info, reason, _ = self.fetch(check)
        self.assertIsNone(info)
        self.assertIn("The Pirate Bay's Cloudflare browser check", reason)


class InfoLabelTests(unittest.TestCase):
    def test_new_messages_are_shown_in_the_interface_language(self):
        previous = i18n.current()
        self.addCleanup(i18n.use, previous)
        i18n.use("pt-BR")
        self.assertEqual(torrent_info.info_label("Nyaa returned HTTP 502."), "Nyaa retornou HTTP 502.")
        self.assertEqual(torrent_info.info_label("The Pirate Bay no longer has this torrent."),
                         "O The Pirate Bay não tem mais este torrent.")
        self.assertIn("(DDoS-Guard) do Nyaa", torrent_info.info_label(
            "Nyaa's DDoS-Guard browser check blocked the app. The app can't pass that check; "
            "open the page in your browser."))


if __name__ == "__main__":
    unittest.main()
