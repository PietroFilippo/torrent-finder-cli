"""Per-attempt evidence, scoped to a search worker rather than global state."""

# i18n: converted
from contextvars import ContextVar
from dataclasses import dataclass, field

import requests

from torrent_finder.i18n import N_, t, tn

_trace = ContextVar("search_diagnostic_trace", default=None)


@dataclass
class RequestTrace:
    failures: list[tuple[str, str]] = field(default_factory=list)
    requests: int = 0
    # Error responses already recorded: their HTTPError must not replace the reason.
    failed_responses: list = field(default_factory=list)
    # The engine chose not to search this query (see mark_skipped).
    skipped: str = ""

    def __enter__(self):
        self.token = _trace.set(self)
        return self

    def __exit__(self, *_args):
        _trace.reset(self.token)


def challenge(response) -> str:
    """The anti-bot check a response is, or "": "Cloudflare" or "DDoS-Guard".

    A script can't pass these browser checks, and the app does not try; a
    source that serves one is *blocked*, not empty and not a wrong password.
    Ordinary pages from those networks also load their scripts, so a marker
    alone isn't enough: the check comes with an error status (Cloudflare also
    flags it in a header).
    """
    headers = getattr(response, "headers", None) or {}
    code = getattr(response, "status_code", 200)
    try:
        text = response.text if code in (403, 429, 503) else ""
        mitigated, server = headers.get("cf-mitigated"), headers.get("server")
    except Exception:  # an unreadable answer is no evidence either way
        text, mitigated, server = "", None, None
    # Only text counts: a search must never fail on the evidence about it.
    text = text if isinstance(text, str) else ""
    server = server.lower() if isinstance(server, str) else ""
    if mitigated == "challenge" or (code in (403, 429, 503) and ("Just a moment" in text or "cf-chl" in text)):
        return "Cloudflare"  # i18n: ignore — service identity
    if code in (403, 429, 503) and ("ddos-guard" in server or "DDoS-Guard" in text):
        return "DDoS-Guard"  # i18n: ignore — service identity
    return ""


def failure_mark() -> int:
    """How many failures the current search has recorded (see forget_failures)."""
    trace = _trace.get()
    return len(trace.failures) if trace is not None else 0


def forget_failures(mark: int) -> None:
    """Drop failures recorded since *mark*: a later attempt (another mirror) answered."""
    trace = _trace.get()
    if trace is not None:
        del trace.failures[mark:]


def mark_skipped(reason: str) -> None:
    """Say the current engine did not search this query on purpose (a tag F-Droid
    can't use, a blank query), and *reason* why: the attempt reads "skipped", not
    "empty". Reused shared rows also send no request, so a request count can't
    tell the two apart. Rows returned anyway, or a failure, still win."""
    trace = _trace.get()
    if trace is not None:
        trace.skipped = reason


# Errors that stop a request before it is sent; requests also makes them ValueErrors.
_UNSENT = (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema,
           requests.exceptions.InvalidSchema, requests.exceptions.InvalidHeader)


def record_failure(error=None, *, message=""):
    trace = _trace.get()
    if trace is None:
        return
    if type(error).__name__ == "SearchInterrupted":
        return  # search_request already recorded the reason before unwinding
    if isinstance(error, requests.HTTPError) and any(
            response is error.response for response in trace.failed_responses):
        return  # observe_response named this response already (a browser check, HTTP 503)
    # Never expose exception URLs, request bodies, headers, or credentials.
    if isinstance(error, requests.Timeout):
        failure = ("timeout", t("Request timed out; this does not establish source availability."))
    elif isinstance(error, ValueError) and not isinstance(error, _UNSENT):
        # Before RequestException: requests.JSONDecodeError is both, and it is an answer.
        failure = ("error", message or t("The source returned an unreadable response."))
    elif isinstance(error, requests.RequestException):
        failure = ("error", t("Network or HTTP request failed."))
    else:
        failure = ("error", message or t("The source returned an unreadable response."))
    trace.failures.append(failure)


def main_failure(failures):
    """The failure that names an attempt: a browser check explains the rest, else the latest."""
    return next((failure for failure in failures if failure[0] == "blocked"), failures[-1])


def record_interruption(timed_out):
    trace = _trace.get()
    if trace is not None:
        trace.failures.append(("timeout", t("Source request budget expired.")) if timed_out else
                              ("interrupted", t("Stopped waiting; received rows are retained.")))


def _site(response) -> str:
    """The host a response came from ("rutracker.org"), or ""."""
    from urllib.parse import urlsplit
    for url in (getattr(response, "url", None), getattr(getattr(response, "request", None), "url", None)):
        if isinstance(url, str) and url:
            host = urlsplit(url).hostname or ""
            return host[4:] if host.startswith("www.") else host
    return ""


def observe_response(response):
    trace = _trace.get()
    if trace is None:
        return
    code = getattr(response, "status_code", 200)
    if not isinstance(code, int) or code < 400:
        return
    check = challenge(response)
    if check:
        # A "blocked" notice has no provider prefix (ACCESS_STATUSES), so it names the site.
        site = _site(response)
        failure = ("blocked", t("{host} showed {check}'s browser check, which the app can't pass.", host=site, check=check)
                   if site else t("The source showed {check}'s browser check, which the app can't pass.", check=check))
    else:
        failure = ("error", t("Source returned HTTP {code}.", code=code))
    trace.failures.append(failure)
    trace.failed_responses.append(response)


def observe_request():
    trace = _trace.get()
    if trace is not None:
        trace.requests += 1


# Access problems are shown by their own message, without a provider prefix.
ACCESS_STATUSES = {"missing_login", "rejected_login", "login_error", "blocked"}

# Mark the historical code-to-word display; status codes themselves remain identities.
_STATUS_LABELS = {
    "pending": N_("pending"), "searching": N_("searching"), "results": N_("results"),
    "empty": N_("empty"), "filtered": N_("filtered"), "off": N_("off"), "auto": N_("auto"),
    "skipped": N_("skipped"), "timeout": N_("timeout"), "interrupted": N_("interrupted"),
    "error": N_("error"), "blocked": N_("blocked"), "missing_login": N_("missing login"),
    "rejected_login": N_("rejected login"), "login_error": N_("login error"),
}


def status_label(status: str) -> str:
    return t(_STATUS_LABELS[status]) if status in _STATUS_LABELS else status.replace("_", " ")


@dataclass(frozen=True)
class Diagnostic:
    provider: str
    engine: str
    query: str
    page: int
    status: str
    raw: int = 0
    kept: int = 0
    removed: tuple[tuple[str, int], ...] = ()
    seconds: float = 0
    message: str = ""
    attempt: int = 0
    cached: int = 0
    requests: int | None = 0
    filters: str = ""
    hint: str = ""  # the engine's advice for an empty result
    browse_url: str = ""  # the same search on the site, when it refused the app or found nothing here
    is_listing: bool = False  # browse_url is the title's own page there, not a search
    partial: bool = False  # the app gets only part of that site, so its link is offered beside results too

    @property
    def retryable(self):
        # "blocked" (an anti-bot check) is left out: retrying right away can't pass it.
        return self.status in {"error", "timeout", "interrupted", "missing_login", "rejected_login", "login_error"}

    def notice(self) -> str:
        """The message as a search notice. Access problems name their site
        themselves; any other message is prefixed with "provider / engine:"."""
        if self.status in ACCESS_STATUSES:
            return self.message
        return t("{provider} / {engine}: {message}", provider=t(self.provider), engine=self.engine, message=self.message)

    def describe(self):
        counts = t("{raw} returned, {kept} kept before deduplication", raw=self.raw, kept=self.kept)
        from torrent_finder.providers.base import filter_reason_label
        removed = "; ".join(t("{name}: removed {count}", name=filter_reason_label(name), count=count)
                            for name, count in self.removed)
        page = t("page {number}", number=self.page) if self.page else t("initial search")
        # English retains its historical count wording; Portuguese has distinct plural forms.
        requests = tn("{n} requests", "{n} requests", self.requests) if self.requests is not None else t("request count unavailable")
        return "\n".join(filter(None, [
            t("{provider} / {engine} · {page} · attempt {attempt}", provider=t(self.provider),
              engine=self.engine, page=page, attempt=self.attempt),
            t("Query: {query}", query=self.query),
            t("{status} · {seconds:.1f}s · {requests}", status=status_label(self.status), seconds=self.seconds, requests=requests),
            counts, removed,
            t("Active filters: {filters}", filters=self.filters) if self.filters else "",
            tn("{n} cached rows; fetched times belong to the saved listing.",
               "{n} cached rows; fetched times belong to the saved listing.", self.cached) if self.cached else "",
            self.message,
        ]))
