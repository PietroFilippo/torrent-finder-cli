"""Madokami: only its own Basic-auth 401 is a rejected login. An anti-bot
check is blocked and another 401/403 is an access error, so a Cloudflare page
no longer says "check your saved credentials"."""

import unittest
from unittest.mock import Mock, patch

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder import madokami
from torrent_finder.search_errors import SearchError

_BASIC = {"WWW-Authenticate": 'Basic realm="Madokami"'}


def _reply(status, headers=None, text=""):
    return Mock(status_code=status, headers=headers or {}, text=text)


class MadokamiSearchAccessTests(unittest.TestCase):
    def search(self, reply):
        session = Mock()
        session.get.return_value = reply
        with self.assertRaises(SearchError) as caught:
            madokami._search_paths(session, "Saki")
        return caught.exception

    def test_a_basic_auth_401_is_a_rejected_login(self):
        error = self.search(_reply(401, _BASIC))
        self.assertEqual(error.status, "rejected_login")
        self.assertIn("Check your saved credentials", str(error))

    def test_a_cloudflare_403_is_blocked_not_a_password_problem(self):
        error = self.search(_reply(403, {"cf-mitigated": "challenge"}, "<title>Just a moment...</title>"))
        self.assertEqual(error.status, "blocked")
        self.assertIn("Madokami's Cloudflare browser check blocked the app", str(error))
        self.assertNotIn("credentials", str(error))

    def test_other_refusals_are_access_errors(self):
        for reply in (_reply(403, text="Forbidden"), _reply(401)):
            with self.subTest(status=reply.status_code):
                error = self.search(reply)
                self.assertEqual(error.status, "error")
                self.assertEqual(str(error), f"Madokami refused access (HTTP {reply.status_code}).")

    def test_a_search_page_is_read(self):
        session = Mock()
        session.get.return_value = _reply(200, text='<a href="/Manga/S/SA/SAKI/Saki">Saki</a>')
        self.assertEqual(madokami._search_paths(session, "Saki"), ["/Manga/S/SA/SAKI/Saki"])


class MadokamiCredentialTestTests(unittest.TestCase):
    def check(self, reply):
        with patch.object(madokami.requests, "get", return_value=reply):
            return madokami.test_credentials("user", "password")

    def test_only_a_basic_auth_refusal_rejects_the_credentials(self):
        self.assertIs(self.check(_reply(401, _BASIC))[0], False)
        ok, message = self.check(_reply(403, {"cf-mitigated": "challenge"}, "Just a moment..."))
        self.assertIsNone(ok)
        self.assertEqual(message, "Madokami's Cloudflare browser check blocked the app — credentials not tested")
        self.assertEqual(self.check(_reply(403, text="Forbidden")), (None, "Madokami refused access (HTTP 403)."))


if __name__ == "__main__":
    unittest.main()
