"""Actionable search failures that must not be shown as an empty result set."""
# i18n: converted
from torrent_finder.i18n import t


class SearchError(Exception):
    """A failure to show instead of "no results".

    *status* names the diagnostic status (e.g. "blocked", "rejected_login")
    when the message alone would be ambiguous. *browse_url* is the same search on
    the site, for when a browser can do what the app can't: the results screen opens it.
    """

    def __init__(self, message: str = "", status: str | None = None, browse_url: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.browse_url = browse_url


def login_required(provider: str) -> SearchError:
    from torrent_finder.credentials import storage_problem
    problem = storage_problem()
    return SearchError(
        problem or t("{provider}: not logged in. Add your username and password in Credentials on the provider screen.", provider=provider),
        status=None if problem else "missing_login",
    )
