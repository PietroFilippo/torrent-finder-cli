"""Jackett / Prowlarr (Torznab): search through the user's own indexer manager.

RuTracker shows Cloudflare's browser check to programs on its login and search
pages, and its official API is disabled; the app does not get around the check
(ADR-0035). Jackett and Prowlarr, which users run themselves, keep a RuTracker
login (and any other tracker's) and answer the standard Torznab API. The
RuTracker provider searches through one when its feed is saved in Credentials.

A feed is the URL "Copy Torznab Feed" gives in Jackett
(``http://127.0.0.1:9117/api/v2.0/indexers/rutracker/results/torznab/``) or
Prowlarr (``http://localhost:9696/5/api``); Jackett's ``all`` searches every
indexer. A row carries its info hash when the indexer gives one (an infohash
or magnet attribute); otherwise its .torrent is fetched when it is picked.
The API key never stays in a row: download links keep the parameter empty and
get the saved key back when used, so bookmarks and history don't hold it. Only a
link to the saved feed's own server gets it: a bookmark may name an earlier
server, and an indexer's link any server at all.
"""

# i18n: converted
import hashlib
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

from torrent_finder.credentials import get_credential
from torrent_finder.i18n import N_, t
from torrent_finder.search_control import search_request
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult

SOURCE = "Jackett/Prowlarr"  # i18n: ignore — source identity, also the engine's name
URL_KEY, API_KEY = "TORZNAB_URL", "TORZNAB_APIKEY"
_NS = "{http://torznab.com/schemas/2015/feed}"  # i18n: ignore — XML namespace
_HASH = re.compile(r"[0-9a-fA-F]{40}")
_KEY_PARAMS = ("apikey", "jackett_apikey")  # i18n: ignore — Torznab and Jackett download-link parameters
# Torznab's error codes for an API key that is wrong, suspended or not allowed.
_KEY_ERRORS = {"100", "101", "102"}


def configured() -> bool:
    """A feed URL and API key are saved."""
    return bool(feed_url(get_credential(URL_KEY) or "") and get_credential(API_KEY))


def feed_url(value: str) -> str:
    """The Torznab endpoint of a feed URL as Jackett or Prowlarr copies it
    ("…/torznab/" → "…/torznab/api"); "" unless it is an http(s) URL."""
    try:
        parts = urlsplit((value or "").strip())
    except ValueError:  # "http://[::1/api"
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    path = parts.path.rstrip("/")
    if not path.endswith("/api"):
        path += "/api"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _answer(response) -> ET.Element:
    """The feed's XML root; a SearchError for a rejected key, an error answer
    or something that is not a Torznab feed."""
    if response.status_code in (401, 403):
        raise SearchError(t("Jackett/Prowlarr rejected the API key. Check it in Credentials."),
                          status="rejected_login")
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError:
        raise SearchError(t("Jackett/Prowlarr answered with something that isn't a Torznab feed (HTTP {status}). "
                            "Check the feed URL in Credentials.", status=response.status_code),
                          status="error") from None
    if root.tag == "error":
        code, description = root.get("code", ""), root.get("description", "") or root.get("code", "")
        if code in _KEY_ERRORS:
            raise SearchError(t("Jackett/Prowlarr rejected the API key ({description}). Check it in Credentials.",
                                description=description), status="rejected_login")
        raise SearchError(t("Jackett/Prowlarr reported an error: {description}", description=description),
                          status="error")
    return root


def _without_key(url: str) -> str:
    """*url* with its API key parameters emptied (kept by name, so ``with_key`` refills them)."""
    parts = urlsplit(url)
    query = [(name, "" if name.lower() in _KEY_PARAMS else value)
             for name, value in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def with_key(url: str, key: str) -> str:
    """*url* with its emptied API key parameters filled with *key*."""
    parts = urlsplit(url)
    query = [(name, key if name.lower() in _KEY_PARAMS and not value else value)
             for name, value in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _server(url: str) -> tuple:
    """What *url* connects to, for comparing two: scheme, host and port. This
    computer's names are one host: Jackett may answer 127.0.0.1 for localhost."""
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    port = {"http": 80, "https": 443}.get(parts.scheme) if parts.port is None else parts.port
    return parts.scheme, "localhost" if host in ("127.0.0.1", "::1") else host, port


def _needs_key(url: str) -> bool:
    """Whether *url* has an emptied API key parameter to fill."""
    return any(name.lower() in _KEY_PARAMS and not value
               for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _host(url: str) -> str:
    """*url*'s host and port for a message, without any user:password@."""
    return urlsplit(url).netloc.rpartition("@")[2]


def _magnet_hash(magnet: str) -> str:
    """The v1 info hash a magnet names, or ""."""
    if not magnet.startswith("magnet:"):
        return ""
    from torrent_finder.qbittorrent import ClientError, magnet_payload
    try:
        return magnet_payload(magnet).info_hash.lower()
    except ClientError:
        return ""


def _number(value) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _row(item: ET.Element) -> "SearchResult | None":
    """One feed item as a result; None when it names nothing downloadable."""
    attrs = {attr.get("name"): attr.get("value") or "" for attr in item.iter(_NS + "attr")}
    title = " ".join((item.findtext("title") or "").split())
    enclosure = item.find("enclosure")
    link = (item.findtext("link") or "").strip()
    torrent_url = (enclosure.get("url") or "").strip() if enclosure is not None else ""
    magnet = attrs.get("magneturl", "")
    for candidate in (link, torrent_url):
        if candidate.startswith("magnet:"):
            magnet = magnet or candidate
    if torrent_url.startswith("magnet:"):
        torrent_url = ""
    if not torrent_url and link.startswith(("http://", "https://")):
        torrent_url = link
    info_hash = attrs.get("infohash", "")
    info_hash = info_hash.lower() if _HASH.fullmatch(info_hash) else _magnet_hash(magnet)
    if not title or not (info_hash or torrent_url):
        return None
    handle = {}
    if not info_hash:
        torrent_url = _without_key(torrent_url)
        handle["tz_torrent_url"] = torrent_url
        # A placeholder until the pick reads the .torrent; unique per listing.
        info_hash = "torznab:" + hashlib.sha1(torrent_url.encode("utf-8")).hexdigest()
    seeders = _number(attrs.get("seeders"))
    peers = _number(attrs.get("peers"))
    size = item.findtext("size") or attrs.get("size") or (enclosure.get("length") if enclosure is not None else 0)
    page = next((value for value in (item.findtext("comments"), item.findtext("guid"))
                 if value and value.startswith(("http://", "https://"))), "")
    return SearchResult(name=title, info_hash=info_hash, seeders=seeders, leechers=max(0, peers - seeders),
                        size=_number(size), source=SOURCE, page_url=page,
                        uploaded_at=item.findtext("pubDate") or "", handle=handle)


def search(query: str, categories: "tuple[int, ...]" = ()) -> list[SearchResult]:
    """Search the saved feed, in *categories* (Torznab numbers) when given. A
    missing feed, an unreachable or refusing Jackett/Prowlarr and an indexer's
    own error raise ``SearchError``."""
    feed, key = feed_url(get_credential(URL_KEY) or ""), get_credential(API_KEY) or ""
    if not feed or not key:
        raise SearchError(t("Save a Jackett or Prowlarr feed URL and API key in Credentials."),
                          status="missing_login")
    try:
        params = {"t": "search", "q": query, "apikey": key}
        if categories:
            params["cat"] = ",".join(str(number) for number in categories)
        response = search_request(requests.get, feed, params=params, timeout=30)
    except requests.Timeout:
        # A search caps each request's wait (search_control); Jackett may still be asking the tracker.
        raise SearchError(t("Jackett/Prowlarr at {host} didn't answer in time; it may still be asking the "
                            "tracker. Press r to try again.", host=_host(feed)), status="timeout") from None
    except requests.RequestException:
        raise SearchError(t("Jackett/Prowlarr at {host} could not be reached. Is it running?",
                            host=_host(feed)), status="error") from None
    root = _answer(response)
    if root.tag != "rss":
        raise SearchError(t("Jackett/Prowlarr answered with something that isn't a Torznab feed (HTTP {status}). "
                            "Check the feed URL in Credentials.", status=response.status_code), status="error")
    return [row for row in map(_row, root.iter("item")) if row is not None]


def _category_hint() -> str:
    """Advice for an empty search where the category engine did not run."""
    if configured():
        return t("Jackett/Prowlarr is off here: turn it on in Filters & engines to search your feed (such as "
                 "RuTracker) in this category too.")
    return t("RuTracker can be searched here too, through your own Jackett or Prowlarr: save its Torznab feed "
             "in Credentials → Jackett / Prowlarr.")


def category_engine(categories: "tuple[int, ...]"):
    """The Jackett/Prowlarr engine a category provider adds (``torznab_categories``):
    the saved feed, limited to *categories*; it runs only while a feed is saved."""
    from torrent_finder.providers.base import SearchEngine

    def search_categories(query: str) -> list[SearchResult]:
        return search(query, tuple(categories))

    return SearchEngine(SOURCE, "🔌", search_categories, enabled=True, available=configured,
                        off_hint=_category_hint, description=_CATEGORY_HELP)


_CATEGORY_HELP = N_("Your own Jackett or Prowlarr (for example its RuTracker indexer), limited to this "
                    "category. Searched only while its Torznab feed is saved in Credentials → Jackett / "
                    "Prowlarr; rutracker.org itself blocks programs.")


def resolve_info_hash(torrent_url: str) -> "str | None":
    """The info hash behind a row's download link (a .torrent, or a redirect
    to a magnet), with the saved API key filled back in. None without a link;
    otherwise ``SearchError`` says what went wrong: a refused key, a torrent the
    indexer no longer has, no answer, or a download that is no torrent. The
    message never holds the link, which carries the key."""
    if not torrent_url:
        return None
    from torrent_finder.qbittorrent import ClientError, torrent_payload
    unreadable = SearchError(t("Jackett/Prowlarr sent a download the app can't read (not a torrent or magnet)."),
                             status="error")
    try:
        url, host = torrent_url, _host(torrent_url)
        if not host:
            raise unreadable
        if _needs_key(url):
            feed = feed_url(get_credential(URL_KEY) or "")
            if not feed:
                raise SearchError(t("Save a Jackett or Prowlarr feed URL and API key in Credentials."),
                                  status="missing_login")
            if _server(url) != _server(feed):
                raise SearchError(t("This result's link is on {host}, not on the Jackett/Prowlarr saved in Credentials, "
                                    "so your API key isn't sent there. Search again for a fresh link.", host=host),
                                  status="error")
            # Only the path is the link's; the server is always the saved one. Parsers disagree
            # on odd links: requests would send "http://evil.example\\@127.0.0.1/" to evil.example.
            link, saved = urlsplit(url), urlsplit(feed)
            url = with_key(urlunsplit((saved.scheme, saved.netloc, link.path, link.query, "")),
                           get_credential(API_KEY) or "")
            host = _host(url)
    except ValueError:  # an address no request can be made from
        raise unreadable from None
    try:
        for _hop in range(6):
            response = requests.get(url, timeout=30, allow_redirects=False)
            location = response.headers.get("location", "")
            if response.is_redirect and location:
                if location.startswith("magnet:"):
                    return _hash_or_raise(_magnet_hash(location), unreadable)
                url = urljoin(url, location)
                continue
            if response.status_code in (401, 403) and _host(url) == host:  # not a host it redirected to
                raise SearchError(t("Jackett/Prowlarr rejected the API key. Check it in Credentials."),
                                  status="rejected_login")
            if response.status_code == 404:
                raise SearchError(t("Jackett/Prowlarr no longer has this torrent (HTTP 404). Search again for a "
                                    "fresh link."), status="error")
            if response.status_code >= 400:
                raise SearchError(t("Jackett/Prowlarr couldn't fetch the torrent from the indexer (HTTP {status}).",
                                    status=response.status_code), status="error")
            if response.content[:7] == b"magnet:":
                return _hash_or_raise(_magnet_hash(response.text.strip()), unreadable)
            return torrent_payload(response.content).info_hash.lower()
    except requests.Timeout:
        raise SearchError(t("Jackett/Prowlarr at {host} didn't send the torrent in time. Try again.", host=host),
                          status="timeout") from None
    except requests.RequestException:
        raise SearchError(t("Jackett/Prowlarr at {host} could not be reached. Is it running?", host=host),
                          status="error") from None
    except (ClientError, ValueError):
        raise unreadable from None
    raise SearchError(t("Jackett/Prowlarr redirected the download too many times."), status="error")


def _hash_or_raise(info_hash: str, error: SearchError) -> str:
    if not info_hash:
        raise error
    return info_hash


def verify(url: str, key: str) -> tuple["bool | None", str]:
    """Check a feed with Torznab's capabilities call: (True, …) when it answers
    as a feed, False for a rejected key or an address that answers otherwise,
    None when nothing answers."""
    feed = feed_url(url)
    if not feed:
        return False, t("Enter the feed's full http:// or https:// address.")
    try:
        response = requests.get(feed, params={"t": "caps", "apikey": key}, timeout=15)
    except requests.RequestException:
        return None, t("Couldn't reach Jackett/Prowlarr at that address. Is it running?")
    try:
        root = _answer(response)
    except SearchError as error:  # a rejected key, an error answer or a page that is no feed
        return False, str(error)
    if root.tag != "caps":
        return False, t("That address answered, but not as a Torznab feed. Copy the feed from Jackett or Prowlarr.")
    return True, t("Feed answered")
