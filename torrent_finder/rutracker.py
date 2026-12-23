"""RuTracker search client — login + HTML scrape (no official API).

RuTracker needs a login to search and exposes magnets only on topic pages, not
in the search results. So this module:

  1. logs in once (a cp1251-encoded form POST) and caches the session,
  2. scrapes ``tracker.php?nm=<query>`` for the display rows (title / size /
     seeders / leechers), using the numeric topic id as a placeholder
     ``info_hash`` so a search costs a single request,
  3. resolves the real magnet lazily from the topic page when a result is
     actually picked (``resolve_info_hash``) — one request, not one per row.

Credentials come from ``credentials.py`` (env var or gitignored file). With none
configured, a search links the same search on rutracker.org. This is
HTML scraping behind a login, so it's inherently fragile: a RuTracker layout
change will need updates here.
"""

# i18n: converted
import re
import threading
import time
from html import unescape

from urllib.parse import quote_plus

import requests

from torrent_finder.i18n import N_, t
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult
from torrent_finder.search_control import search_request

from torrent_finder.credentials import rutracker_config, storage_problem

_BASE = "https://rutracker.org/forum"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}  # i18n: ignore — HTTP header

_session: requests.Session | None = None
_session_credentials: tuple[str, str] | None = None
_session_lock = threading.Lock()
# Login outcomes that repeating can't fix: Cloudflare's check and a captcha are
# not retried for a few minutes, rejected credentials not until they change.
_BLOCK_BACKOFF = 300.0
_blocked_until = 0.0  # Cloudflare's check or a captcha: no login attempt before this
_blocked_reason = "blocked"
_failed_login: str = ""  # "rejected" for _session_credentials, until they change

_LOGIN_ERRORS = {
    "blocked": (N_("RuTracker's Cloudflare browser check blocked the app (this is not a password problem; "
                "your credentials weren't checked). The app can't pass that check, so it won't try again "
                "for a few minutes."), "blocked"),
    "captcha": (N_("RuTracker asks for a captcha after failed logins. Log in once at rutracker.org in your "
                "browser; the app tries again in a few minutes."), "login_error"),
    # No login saved: a login wouldn't get past the check either, so the app doesn't ask for one.
    "no_login": (N_("RuTracker needs a login, and its Cloudflare browser check has blocked programs since about "
                 "July 2026, even with one, so the app can't search it here."), "missing_login"),
    "rejected": (N_("RuTracker rejected the login. Check your saved credentials in Credentials."), "rejected_login"),
    "unreachable": (N_("RuTracker could not be reached. Try again later."), "error"),
    "unexpected": (N_("RuTracker returned an unexpected login page. Try again later."), "error"),
}


def _login_error(reason: str) -> SearchError:
    """A new error for *reason*: a shared instance would collect every raise's traceback."""
    message, status = _LOGIN_ERRORS[reason]
    return SearchError(t(message), status=status)

_ROW_RE = re.compile(r'<tr id="trs-tr-\d+".*?</tr>', re.S)


def _strip_tags(html: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", html)).strip()


def _is_challenge(response: requests.Response) -> bool:
    """Cloudflare's "Just a moment…" browser check (or DDoS-Guard's), which a
    script can't pass; see search_diagnostics.challenge."""
    from torrent_finder.search_diagnostics import challenge
    return bool(challenge(response))


def _login(username: str, password: str) -> tuple[requests.Session | None, str]:
    """Log in; ``(session, "ok")`` or ``(None, reason)`` with reason "blocked"
    (Cloudflare's check), "captcha", "rejected", "unreachable" or "unexpected".
    RuTracker forms are Windows-1251, so the body is cp1251-encoded and percent-escaped;
    characters cp1251 lacks ("coração") become character references, as browsers send them."""
    s = requests.Session()
    s.headers.update(_UA)
    fields = {"login_username": username, "login_password": password, "login": "вход"}
    body = "&".join(
        f"{k}={requests.utils.quote(str(v).encode('cp1251', errors='xmlcharrefreplace'))}"
        for k, v in fields.items()
    )
    try:
        r = search_request(s.post,
            f"{_BASE}/login.php",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=25,
        )
    except requests.RequestException:
        return None, "unreachable"
    if "bb_session" in s.cookies.get_dict():
        return s, "ok"
    if _is_challenge(r):
        return None, "blocked"
    r.encoding = "cp1251"
    if "cap_sid" in r.text or "captcha" in r.text.casefold():
        return None, "captcha"
    if r.status_code == 200 and "login_username" in r.text:
        return None, "rejected"  # the login form came back
    return None, "unexpected"


def _get_session() -> requests.Session:
    """A logged-in session (cached for the process). Raises ``SearchError``
    explaining why not, without repeating a login that can't succeed yet."""
    global _session, _session_credentials, _blocked_until, _blocked_reason, _failed_login
    with _session_lock:
        cfg = rutracker_config()
        auth = (cfg["username"], cfg["password"]) if cfg else None
        if auth != _session_credentials:
            if _session is not None:
                _session.close()
            _session, _session_credentials, _blocked_until, _failed_login = None, auth, 0.0, ""
        if time.monotonic() < _blocked_until:  # also with a session: the backoff covers every request
            raise _login_error(_blocked_reason)
        if _session is not None:
            return _session
        if not auth:
            problem = storage_problem()  # a login may be saved, but unreadable
            raise SearchError(problem, status="login_error") if problem else _login_error("no_login")
        if _failed_login:
            raise _login_error(_failed_login)
        session, reason = _login(*auth)
        if session is None:
            if reason in ("blocked", "captcha"):
                _blocked_until, _blocked_reason = time.monotonic() + _BLOCK_BACKOFF, reason
            elif reason == "rejected":
                _failed_login = reason
            raise _login_error(reason)
        _session = session
        return _session


# rutracker.org shows Cloudflare's check to programs, so the app's own login and
# search can't work: the direct engine and the login's row in Credentials stay
# hidden, and RuTracker is searched through Knaben (ADR-0037). False brings them
# back, should the site open up again.
SITE_BLOCKED = True

# What a browser gets past. Not a wrong password: that is fixed in Credentials.
_BROWSER_HELPS = ("blocked", "login_error", "missing_login")


def browser_search_url(query: str) -> str:
    """The same search on rutracker.org, for a browser that passes its checks."""
    return f"{_BASE}/tracker.php?nm={quote_plus(query)}"


def _with_browser_link(error: SearchError, query: str) -> SearchError:
    """*error* with a link to the same search in the browser, when the browser
    can do what the app can't: pass Cloudflare's check, or a captcha, or log in."""
    if error.status not in _BROWSER_HELPS:
        return error
    page = browser_search_url(query)
    return SearchError(t("{reason} Search it in your browser: {url}", reason=str(error), url=page),
                       status=error.status, browse_url=page)


def search(query: str) -> list[SearchResult]:
    """Search RuTracker. Returns SearchResult rows with the topic id as a placeholder
    ``info_hash`` (resolve the real one with ``resolve_info_hash`` on select).
    Login and access problems raise ``SearchError`` with a specific status;
    those a browser gets past also link to the same search on rutracker.org."""
    global _blocked_until, _blocked_reason
    try:
        session = _get_session()
    except SearchError as error:
        raise _with_browser_link(error, query) from None
    try:
        r = search_request(session.get, f"{_BASE}/tracker.php", params={"nm": query}, timeout=30)
    except requests.RequestException:
        return []
    if _is_challenge(r):
        with _session_lock:
            _blocked_until, _blocked_reason = time.monotonic() + _BLOCK_BACKOFF, "blocked"
        raise _with_browser_link(_login_error("blocked"), query)
    if r.status_code == 401 or "login.php" in r.url:
        _drop_session(session)
        raise _session_ended()
    if r.status_code == 403:  # no browser check: RuTracker itself said no
        raise _with_browser_link(SearchError(t("RuTracker refused the app access to its search (HTTP 403). "
                                               "This is not a login problem."), status="blocked"), query)
    if r.status_code >= 400:
        raise SearchError(t("Source returned HTTP {code}.", code=r.status_code), status="error")
    r.encoding = "cp1251"
    html = r.text

    results: list[SearchResult] = []
    for row in _ROW_RE.findall(html):
        tid = re.search(r'data-topic_id="(\d+)"', row)
        title = re.search(r'class="[^"]*tt-text[^"]*"[^>]*>(.*?)</a>', row, re.S)
        size = re.search(r'tor-size"\s+data-ts_text="(\d+)"', row)
        if not (tid and title and size):
            continue
        seeders = re.search(r'class="seedmed"[^>]*>(\d+)', row)
        leechers = re.search(r'leechmed[^>]*>(\d+)<', row)
        results.append(SearchResult(
            name=_strip_tags(title.group(1)),
            info_hash=tid.group(1),  # placeholder; real hash resolved on select
            seeders=seeders.group(1) if seeders else 0,
            leechers=leechers.group(1) if leechers else 0,
            size=size.group(1),      # bytes
            source="RuTracker",  # i18n: ignore — source identity
            page_url=f"{_BASE}/viewtopic.php?t={tid.group(1)}",
            handle={"rt_topic_id": tid.group(1)},
        ))
    if not results and 'id="tor-tbl"' not in html:
        # No results table: not an empty search, but a page that isn't one.
        if "login_username" in html:  # the login form came back
            _drop_session(session)
            raise _session_ended()
        raise SearchError(t("RuTracker returned a page the app can't read; its layout may have changed."),
                          status="error")
    return results


def _drop_session(session) -> None:
    """Forget *session* (its login ended), so the next request logs in again."""
    global _session
    with _session_lock:
        if _session is session:
            _session = None


def _session_ended() -> SearchError:
    return SearchError(t("RuTracker ended the login session. Press r to log in again."), status="login_error")


def _topic_error(error: SearchError, topic_id: str) -> SearchError:
    """*error* with the topic's address, when a browser can do what the app can't."""
    if error.status not in _BROWSER_HELPS:
        return error
    return SearchError(t("{reason} Open the topic in your browser: {url}", reason=str(error),
                         url=f"{_BASE}/viewtopic.php?t={topic_id}"), status=error.status)


def resolve_info_hash(topic_id: str) -> str | None:
    """Fetch a topic page and pull out its real info hash (search rows don't
    carry magnets). Returns a 40-char lowercase hex hash, None without a topic,
    or raises ``SearchError`` saying why not: Cloudflare's check (on the login or
    the topic page, or the pause after one), a refused login, no answer, or a
    topic page without a magnet."""
    global _blocked_until, _blocked_reason
    if not topic_id:
        return None
    for _attempt in range(2):
        try:
            session = _get_session()
        except SearchError as error:
            raise _topic_error(error, topic_id) from None
        try:
            r = session.get(f"{_BASE}/viewtopic.php", params={"t": topic_id}, timeout=25)
        except requests.RequestException:
            raise _login_error("unreachable") from None
        if _is_challenge(r):
            with _session_lock:
                _blocked_until, _blocked_reason = time.monotonic() + _BLOCK_BACKOFF, "blocked"
            raise _topic_error(_login_error("blocked"), topic_id)
        if r.status_code != 401 and "login.php" not in r.url:
            break
        _drop_session(session)  # the login expired: log in again once
    else:
        raise _topic_error(SearchError(t("RuTracker kept sending the app to its login page. Try again later."),
                                       status="login_error"), topic_id)
    if r.status_code == 403:
        raise _topic_error(SearchError(t("RuTracker refused the app access to this topic (HTTP 403)."),
                                       status="blocked"), topic_id)
    if r.status_code == 404:
        raise SearchError(t("RuTracker no longer has topic {topic}.", topic=topic_id), status="error")
    if r.status_code >= 400:
        raise SearchError(t("RuTracker answered the topic page with HTTP {code}. Try again later.",
                            code=r.status_code), status="error")
    r.encoding = "cp1251"
    m = re.search(r"magnet:\?xt=urn:btih:([A-Fa-f0-9]{40})", r.text)
    if not m:
        raise SearchError(t("RuTracker's topic page has no magnet link; the topic may have been removed or "
                            "closed."), status="error")
    return m.group(1).lower()


def test_credentials(username: str, password: str) -> tuple[bool | None, str]:
    """Verify credentials by logging in. Returns (ok, message): True logged in,
    False rejected, None couldn't reach RuTracker."""
    reason = _login(username, password)[1]
    return {
        "ok": (True, t("Login successful")),
        "rejected": (False, t("Login failed — check username/password")),
        "captcha": (False, t("RuTracker wants a captcha after failed logins — log in once in your browser")),
        "blocked": (None, t("RuTracker's Cloudflare browser check blocked the app — credentials not tested")),
        "unreachable": (None, t("Couldn't reach RuTracker")),
        "unexpected": (None, t("RuTracker returned an unexpected page")),
    }[reason]
