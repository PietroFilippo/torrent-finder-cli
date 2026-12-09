"""Why a catalog lookup failed, and whether a list of works is whole.

The creator resolvers raise :class:`CatalogError` instead of returning an empty
list, so the screen says "AniList is rate limiting requests" rather than "No
titles found". A listing that stops part-way still returns what it read, as a
:class:`WorkList` that says why it is short (:func:`incomplete_note`).

Every helper reads ``requests.get``/``requests.post`` at call time, so tests
that patch them on a resolver module still intercept these calls.
"""

# i18n: converted
from email.utils import parsedate_to_datetime
import time

import requests

from torrent_finder.i18n import t, tn
from torrent_finder.search_errors import SearchError

# Why a request failed (CatalogError.reason).
TIMEOUT = "timeout"
UNREACHABLE = "unreachable"
RATE_LIMITED = "rate_limited"
REJECTED_KEY = "rejected_key"
MISSING_KEY = "missing_key"
SERVER = "server"
REFUSED = "refused"
BAD_RESPONSE = "bad_response"


class CatalogError(SearchError):
    """A catalog request that failed, worded for the screen.

    ``reason`` is one of the module's reason constants; ``service`` is the
    service's own name ("AniList"). ``retry_after`` (seconds) and ``limit``
    (requests a minute) are known only for some rate limits.
    """

    def __init__(self, service: str, reason: str, *, status_code: "int | None" = None,
                 retry_after: "int | None" = None, limit: "int | None" = None) -> None:
        self.service = service
        self.reason = reason
        self.status_code = status_code
        self.retry_after = retry_after
        self.limit = limit
        super().__init__(_describe(service, reason, status_code, retry_after, limit))


def _describe(service, reason, status_code, retry_after, limit) -> str:
    if reason == TIMEOUT:
        return t("{service} didn't answer in time. Try again in a bit.", service=service)
    if reason == UNREACHABLE:
        return t("Couldn't reach {service} (offline, or the service is down). Try again in a bit.", service=service)
    if reason == RATE_LIMITED:
        if retry_after:
            text = tn("{service} is rate limiting requests (too many in a short time). Try again in {n} second.",
                      "{service} is rate limiting requests (too many in a short time). Try again in {n} seconds.",
                      retry_after, service=service)
        else:
            text = t("{service} is rate limiting requests (too many in a short time). Try again in a minute.",
                     service=service)
        if limit:
            text += " " + tn("It allows {n} request a minute.", "It allows {n} requests a minute.", limit)
        return text
    if reason == REJECTED_KEY:
        return t("{service} rejected the configured credentials. Check them in Credentials.", service=service)
    if reason == MISSING_KEY:
        return t("{service} needs credentials. Add them in Credentials.", service=service)
    if reason == SERVER:
        return t("{service} is having trouble (HTTP {status}). Try again in a bit.", service=service, status=status_code)
    if reason == REFUSED:
        return t("{service} refused the request (HTTP {status}).", service=service, status=status_code)
    return t("{service} sent an answer this app couldn't read. Try again in a bit.", service=service)


def retry_after(response) -> "int | None":
    """Seconds a rate-limited response asks to wait: ``Retry-After`` (seconds
    or an HTTP date), else ``X-RateLimit-Reset`` (a Unix time). None if unsaid."""
    headers = getattr(response, "headers", None) or {}
    value = str(headers.get("Retry-After") or "").strip()
    seconds = None
    if value.isdigit():
        seconds = int(value)
    elif value:
        try:
            seconds = int(parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, IndexError, OverflowError):
            seconds = None
    if seconds is None:
        reset = str(headers.get("X-RateLimit-Reset") or "").strip()
        if reset.isdigit():
            seconds = int(reset) - int(time.time())
    if seconds is None:
        return None
    return min(3600, max(1, seconds))


def from_response(service: str, response, *, keyed: bool = False, limit: "int | None" = None) -> CatalogError:
    """The CatalogError for an HTTP error answer. ``keyed`` services read a
    401/403 as rejected credentials."""
    code = getattr(response, "status_code", None)
    code = code if isinstance(code, int) else None
    if code == 429:
        return CatalogError(service, RATE_LIMITED, status_code=code, retry_after=retry_after(response), limit=limit)
    if keyed and code in (401, 403):
        return CatalogError(service, REJECTED_KEY, status_code=code)
    if code is not None and code >= 500:
        return CatalogError(service, SERVER, status_code=code)
    return CatalogError(service, REFUSED, status_code=code)


def from_exception(service: str, error: Exception, *, keyed: bool = False, limit: "int | None" = None) -> CatalogError:
    """The CatalogError for an exception raised by ``requests`` or its JSON parsing."""
    if isinstance(error, CatalogError):
        return error
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return from_response(service, error.response, keyed=keyed, limit=limit)
    if isinstance(error, requests.Timeout):  # before ConnectionError: ConnectTimeout is both
        return CatalogError(service, TIMEOUT)
    bad_json = getattr(requests.exceptions, "InvalidJSONError", ())  # requests 2.27+
    if isinstance(error, requests.RequestException) and not isinstance(error, bad_json):
        return CatalogError(service, UNREACHABLE)
    return CatalogError(service, BAD_RESPONSE)


class WorkList(list):
    """The works a listing call read, and why the list may be short.

    ``service`` names the catalog; ``read`` counts its entries read (credits,
    before any role filter). ``stopped`` is the CatalogError that ended the
    listing early, ``capped`` is True when the resolver's own page or row limit
    ended it while the service had more; ``newest`` says the entries were read
    newest first.
    """

    def __init__(self, works=(), *, service: str = "", read: int = 0, stopped: "Exception | None" = None,
                 capped: bool = False, newest: bool = False) -> None:
        super().__init__(works)
        self.service = service
        self.read = read
        self.stopped = stopped
        self.capped = capped
        self.newest = newest


def stopped_note(error: Exception, read: int) -> str:
    """The note for a list cut short by *error* after *read* entries."""
    if isinstance(error, CatalogError):
        if error.reason == RATE_LIMITED:
            return tn("List incomplete: {service} began rate limiting after {n} entry, so some titles are missing. "
                      "Reopen the list in a minute to try again.",
                      "List incomplete: {service} began rate limiting after {n} entries, so some titles are missing. "
                      "Reopen the list in a minute to try again.", read, service=error.service)
        return tn("List incomplete: {service} stopped answering after {n} entry, so some titles are missing. "
                  "Reopen the list later to try again.",
                  "List incomplete: {service} stopped answering after {n} entries, so some titles are missing. "
                  "Reopen the list later to try again.", read, service=error.service)
    return t("List incomplete: loading more titles failed ({error}).", error=describe_error(error))


def incomplete_note(works) -> str:
    """Why *works* (a WorkList) may be missing titles, or "" when it is whole."""
    stopped = getattr(works, "stopped", None)
    read = getattr(works, "read", 0) or 0
    if stopped is not None:
        return stopped_note(stopped, read)
    if getattr(works, "capped", False):
        service = getattr(works, "service", "")
        if getattr(works, "newest", False):
            return tn("Only the newest {n} entry was read; {service} lists more, so older titles may be missing.",
                      "Only the newest {n} entries were read; {service} lists more, so older titles may be missing.",
                      read, service=service)
        return tn("Only {n} entry was read; {service} lists more, so some titles may be missing.",
                  "Only {n} entries were read; {service} lists more, so some titles may be missing.",
                  read, service=service)
    return ""


def is_partial(works) -> bool:
    """True when a failure, not a limit, cut *works* short (worth fetching again)."""
    return getattr(works, "stopped", None) is not None


def describe_error(error: Exception) -> str:
    """An unexpected error as one line: its message, or its type when it has none."""
    text = str(error).strip()
    name = type(error).__name__
    return f"{name}: {text}" if text and not isinstance(error, SearchError) else (text or name)
