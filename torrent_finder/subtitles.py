"""Subtitle downloading module using subliminal."""

# i18n: converted
import os
import re
import warnings
from http import HTTPStatus
from typing import Optional

# Suppress subliminal/pkg_resources warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)

import requests
from babelfish import Language
from subliminal import ProviderPool, Video, refine, save_subtitles, scan_video
from subliminal.cache import region as _subliminal_region
from subliminal.exceptions import AuthenticationError, DownloadLimitExceeded, ServiceUnavailable

from rich.markup import escape
from torrent_finder.constants import console, get_download_dir
from torrent_finder.direct_download import safe_filename
from torrent_finder.i18n import N_, t
from torrent_finder.ui import theme

# subliminal caches provider auth tokens (e.g. the OpenSubtitles.com session) in
# a dogpile cache region that must be configured before use. As a library (not
# the subliminal CLI) we configure it ourselves; otherwise downloads fail with
# RegionNotConfigured. A per-process memory backend is enough for a CLI run.
try:
    _subliminal_region.configure("dogpile.cache.memory")
except Exception:
    pass  # already configured
from torrent_finder.credentials import opensubtitles_config, addic7ed_config

# Curated provider set. subliminal ships ~12 providers; most are dead weight —
# defunct legacy APIs (opensubtitles XML-RPC), VIP-only variants, single-language
# scrapers (napiprojekt/subtitulamos/subtis), or redundant mirrors (gestdown
# duplicates addic7ed). We keep the few broad, working ones. Podnapisi and
# TVsubtitles went in December 2026: www.podnapisi.net no longer resolves, and
# TVsubtitles moved its search to search2.php, so subliminal's search.php gets 403.
SUBTITLE_PROVIDERS = ["opensubtitlescom", "addic7ed"]

# How each provider is named on screen.
_PROVIDER_NAMES = {"opensubtitlescom": "OpenSubtitles.com", "addic7ed": "Addic7ed"}  # i18n: ignore — source names

# Reason phrases OpenSubtitles.com errors carry in place of the status code.
_HTTP_PHRASES = {status.phrase.lower(): status.value for status in HTTPStatus}


class _ErrorRecorder:
    """Stands in for a provider and notes the error a search or download raises."""

    def __init__(self, provider, note):
        self._provider = provider
        self._note = note

    def __getattr__(self, name):
        return getattr(self._provider, name)

    def _call(self, method, *args):
        try:
            return method(*args)
        except Exception as error:
            self._note(error)
            raise

    def list_subtitles(self, video, languages):
        return self._call(self._provider.list_subtitles, video, languages)

    def download_subtitle(self, subtitle):
        return self._call(self._provider.download_subtitle, subtitle)


class _ReportingPool(ProviderPool):
    """A ProviderPool that keeps each provider's error.

    subliminal catches every provider error and only logs it, so a search where
    every provider failed looks the same as one that found nothing. This pool
    keeps the last error of each provider and which providers answered the
    search, so the user can be told why.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.errors: dict = {}
        self.answered: set = set()

    def _note(self, name, error):
        self.errors[name] = error

    def __getitem__(self, name):
        try:
            provider = super().__getitem__(name)  # initialises it on first use: logins fail here
        except Exception as error:
            self._note(name, error)
            raise
        return _ErrorRecorder(provider, lambda error: self._note(name, error))

    def list_subtitles_provider(self, provider, video, languages):
        result = super().list_subtitles_provider(provider, video, languages)
        if result.ok():
            self.answered.add(provider)
        return result

    def failures(self):
        """``(search, download)``: lists of (provider, error) in provider order.

        A provider that failed before answering the search failed the search;
        one that answered and then failed, failed a download.
        """
        search, download = [], []
        for name in self.providers:
            if name in self.errors:
                (download if name in self.answered else search).append((name, self.errors[name]))
        return search, download


def _failure_reason(error) -> str:
    """A few words on why a provider failed, e.g. "HTTP 400" or "unreachable"."""
    chain, current = [], error
    while current is not None and len(chain) < 5 and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    for current in chain:
        if isinstance(current, (requests.Timeout, TimeoutError)):
            return t("timed out")
        if isinstance(current, requests.ConnectionError):
            return t("unreachable")
        response = getattr(current, "response", None)
        if isinstance(current, requests.HTTPError) and response is not None:
            return f"HTTP {response.status_code}"  # i18n: ignore — status code
    if isinstance(error, DownloadLimitExceeded):
        return t("download limit reached")
    if isinstance(error, AuthenticationError):
        return t("login rejected")
    if isinstance(error, ServiceUnavailable):
        return "HTTP 503"  # i18n: ignore — status code
    text = " ".join(str(error).split())
    code = _HTTP_PHRASES.get(text.lower())
    if code:
        return f"HTTP {code}"  # i18n: ignore — status code
    return text[:80] or type(error).__name__


def _failure_list(failures) -> str:
    """``OpenSubtitles.com (HTTP 400), Addic7ed (unreachable)``."""
    return ", ".join(f"{_PROVIDER_NAMES.get(name, name)} ({_failure_reason(error)})"  # i18n: ignore — names and reasons
                     for name, error in failures)


def _fetch_best(video, languages, provider_configs):
    """Search every provider and download the best subtitle per language.

    Returns ``(found, search_failures, download_failures)``; the failures are
    (provider, error) pairs.
    """
    wanted = set(languages)
    with _ReportingPool(providers=SUBTITLE_PROVIDERS, provider_configs=provider_configs) as pool:
        listed = pool.list_subtitles(video, wanted)
        found = pool.download_best_subtitles(listed, video, wanted)
    return (found, *pool.failures())


def _lang_label(language) -> str:
    """Human-friendly language label, e.g. 'Portuguese (BR)' or 'English'."""
    name = getattr(language, "name", str(language))
    country = getattr(language, "country", None)
    if country is not None:
        return f"{name} ({country.alpha2})"
    return name


def _parse_one_language(token: str):
    """Parse a single language token into a babelfish Language, or None.

    Accepts alpha-3 (``eng``), alpha-2 (``en``), IETF region variants
    (``pt-BR``), and OpenSubtitles codes (``pob`` = Brazilian Portuguese).
    """
    t = token.strip()
    if not t:
        return None
    # IETF / region variant first (pt-BR, pt_BR) so the country is preserved.
    if "-" in t or "_" in t:
        try:
            return Language.fromietf(t.replace("_", "-"))
        except Exception:
            pass
    low = t.lower()
    for parse in (
        lambda: Language(low),                    # alpha-3: eng, por
        lambda: Language.fromalpha2(low),         # alpha-2: en, pt
        lambda: Language.fromopensubtitles(low),  # pob -> pt-BR
        lambda: Language.fromname(t.title()),     # "portuguese"
    ):
        try:
            return parse()
        except Exception:
            continue
    return None


def _parse_languages(raw: str):
    """Parse a comma/space separated string into ordered, de-duped Languages.

    Returns ``(languages, unknown_tokens)``, preserving the user's order since
    the first language becomes the primary subtitle track.
    """
    tokens = [t for t in re.split(r"[,\s]+", raw.strip()) if t]
    languages, unknown, seen = [], [], set()
    for tok in tokens:
        lang = _parse_one_language(tok)
        if lang is None:
            unknown.append(tok)
            continue
        key = (lang.alpha3, getattr(lang, "country", None))
        if key not in seen:
            seen.add(key)
            languages.append(lang)
    return languages, unknown


def _saved_path_for(subtitle, video, dl_dir: str):
    """Reconstruct the on-disk path that ``save_subtitles`` wrote, mirroring
    its naming (``<video>.<lang>.<ext>``) so we can return real file paths."""
    try:
        rel = subtitle.get_path(video, language_format="alpha2")
        return os.path.join(dl_dir, os.path.basename(rel))
    except Exception:
        return None


def download_subtitles(torrent_name: str, video_path: Optional[str] = None) -> list[str]:
    """Search and download subtitles, optionally in several languages.

    The user may enter multiple language codes separated by commas; every
    available one is downloaded and the saved paths are returned in the user's
    priority order (first = primary track). ``video_path`` — when the matching
    video has already been downloaded, hash-match the real file for accurate
    sync instead of guessing from the release name.
    """
    console.print(t("\n[info]Subtitle Search for:[/info] [highlight]{torrent_name}[/highlight]", torrent_name=escape(torrent_name)))
    console.print(
        t("[dim]Tip: enter one or more languages separated by commas (e.g. eng, por or pt-BR). The first found becomes the primary track.[/dim]")
    )

    # Prompt for one or more languages.
    while True:
        raw = console.input(t("[accent]›[/accent] Language code(s) [muted]\\[default: eng][/muted]: ")).strip()
        if not raw:
            languages, unknown = [Language("eng")], []
            break
        languages, unknown = _parse_languages(raw)
        if languages:
            break
        console.print(t("[warning]No valid language codes recognised. Try e.g. eng, por, pt-BR.[/warning]"))

    if unknown:
        console.print(t("[warning]Ignored unrecognised code(s): {value}[/warning]", value=escape(', '.join(unknown))))

    label_list = ", ".join(_lang_label(l) for l in languages)
    console.print(t("[info]Searching subtitles for:[/info] [highlight]{label_list}[/highlight]", label_list=escape(label_list)))

    # Per-provider credentials (if configured) unlock the best sources; without
    # them those providers still run anonymously with tighter limits.
    provider_configs = {}
    os_cfg = opensubtitles_config()
    if os_cfg:
        provider_configs["opensubtitlescom"] = os_cfg
    add_cfg = addic7ed_config()
    if add_cfg:
        provider_configs["addic7ed"] = add_cfg
    if not os_cfg:
        console.print(
            t("[dim]Tip: set OpenSubtitles.com credentials (main menu › Credentials) for far better matches.[/dim]")
        )

    try:
        # Prefer hashing the real downloaded file — this lets OpenSubtitles match
        # the exact release for accurate timing. Fall back to parsing the name.
        video = None
        hash_matched = False
        if video_path and os.path.isfile(video_path):
            try:
                video = scan_video(video_path)
                # scan_video reads only the name and size; the hash refiner
                # computes the OpenSubtitles hash the exact-release match needs.
                refine(video, refiners=["hash"], providers=SUBTITLE_PROVIDERS, languages=set(languages))
                hash_matched = True
                console.print(
                    t("[dim]Matching against downloaded file [/dim][highlight]{value}[/highlight] [dim]for accurate sync.[/dim]", value=escape(os.path.basename(video_path)))
                )
            except Exception:
                video = None
        if video is None:
            # Virtual video from the release name; the .mkv suffix makes
            # subliminal treat the string as a standard video filename.
            video = Video.fromname(f"{torrent_name}.mkv")
            # Subtitle files are named after the video: ":" or "?" in a release
            # name would lose or refuse them on Windows.
            named = Video(safe_filename(video.name))
        else:
            named = video

        with console.status(t("[accent]Downloading subtitles for '[highlight]{torrent_name}[/highlight]'...[/accent]", torrent_name=escape(torrent_name)), spinner=theme.SPINNER):
            # subliminal downloads the best subtitle per requested language.
            found, search_failures, download_failures = _fetch_best(video, languages, provider_configs)

        dl_dir = get_download_dir()
        os.makedirs(dl_dir, exist_ok=True)
        # Normalise to UTF-8 so accented characters (e.g. Portuguese ç/ã/é)
        # render correctly in players instead of as mojibake from the
        # subtitle's original latin-1/cp1252 encoding.
        saved = save_subtitles(named, found, directory=dl_dir, encoding="utf-8")

        # Map each saved subtitle's language -> path.
        saved_by_key = {}
        for sub in saved:
            p = _saved_path_for(sub, named, dl_dir)
            if p:
                saved_by_key[(sub.language.alpha3, getattr(sub.language, "country", None))] = p

        # Report per requested language (in priority order) and collect the
        # primary-first list of paths. A generic request (e.g. ``por``) matches
        # any country of that language.
        ordered_paths: list[str] = []
        missing = False
        for lang in languages:
            match = None
            want_country = getattr(lang, "country", None)
            for (a3, country), p in saved_by_key.items():
                if a3 == lang.alpha3 and (want_country is None or country == want_country):
                    match = p
                    break
            if match:
                if match not in ordered_paths:
                    ordered_paths.append(match)
                console.print(f"[success]✓ {escape(_lang_label(lang))} — {escape(os.path.basename(match))}[/success]")
            else:
                missing = True
                console.print(t("[warning]✗ {value} — no subtitle found.[/warning]", value=escape(_lang_label(lang))))

        # A source that failed may have had the missing languages: say which
        # failed and why, rather than blame the release name.
        if missing and search_failures:
            console.print(t("[warning]Couldn't search {sources}.[/warning]",
                            sources=escape(_failure_list(search_failures))))
        if missing and download_failures:
            console.print(t("[warning]Couldn't download from {sources}.[/warning]",
                            sources=escape(_failure_list(download_failures))))

        if not ordered_paths:
            if search_failures or download_failures:
                return []
            console.print(t("[warning]No subtitles found matching that release.[/warning]"))
            # Only meaningful when we matched by name — with a hashed file there's
            # nothing better to fall back to.
            if not hash_matched:
                console.print(
                    t("[dim]Tip: searched by release name. If you've downloaded the video, search again to match by file hash — more reliable, especially for non-English titles.[/dim]")
                )
            return []

        console.print(t("\n[success]Saved to {dl_dir}.[/success]", dl_dir=escape(dl_dir)))
        return ordered_paths

    except Exception as e:
        console.print(t("\n[error]Subtitle download failed: {value}[/error]", value=escape(str(e))))
        return []


def test_opensubtitles(username: str, password: str, apikey: str | None = None):
    """Verify OpenSubtitles.com credentials by logging in.

    Returns ``(ok, message)`` where ``ok`` is True (verified), False (rejected),
    or None (couldn't verify — rate limit / network). Calls ``login()``
    explicitly; ``initialize()`` only sets up the session and would reuse a
    cached token, so it can't detect a wrong password on its own.
    """
    from subliminal.providers.opensubtitlescom import OpenSubtitlesComProvider
    kwargs = {"username": username, "password": password}
    if apikey:
        kwargs["apikey"] = apikey
    provider = OpenSubtitlesComProvider(**kwargs)
    try:
        provider.initialize()
        provider.login()  # actually authenticate; raises on bad credentials
        return True, N_("Login successful")
    except Exception as e:
        msg = str(e) or type(e).__name__
        low = msg.lower()
        if any(t in low for t in ("401", "unauthor", "invalid", "403", "forbidden")):
            return False, N_("Invalid username or password")
        if any(t in low for t in ("429", "too many", "rate")):  # i18n: ignore — stable identity, source/tool data or public English value
            return None, N_("Rate limited by OpenSubtitles — try again shortly")
        return None, f"Couldn't verify ({msg[:120]})"  # i18n: ignore — stable identity, source/tool data or public English value
    finally:
        try:
            provider.terminate()
        except Exception:
            pass


ADDIC7ED_URL = "https://www.addic7ed.com/"


def test_addic7ed(username: str, password: str):
    """Check an Addic7ed login the way subliminal uses it.

    Addic7ed's login form has a reCAPTCHA, so subliminal never logs in: it
    sends the user ID and the password's MD5 as the site's own cookies and
    assumes they work. A wrong value then gives anonymous results, silently
    (user report, 2026-12-09: a username saved where the numeric user ID
    belongs). Send the same cookies to the home page: logged out, it still
    links login.php and newaccount.php; logged in, it links logout.php.
    """
    import hashlib

    import requests

    user = username.strip()
    cookies = {"wikisubtitlesuser": user,
               "wikisubtitlespass": hashlib.md5(password.encode("utf-8")).hexdigest()}  # noqa: S324 — Addic7ed's scheme
    try:
        page = requests.get(ADDIC7ED_URL, cookies=cookies, timeout=20,
                            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}).text
    except requests.RequestException:
        return None, N_("Couldn't reach Addic7ed")
    if "logout.php" in page:
        return True, N_("Login successful")
    if "login.php" in page and "newaccount.php" in page:
        if not user.isdigit():
            return False, N_("Addic7ed needs your numeric user ID here, not your username: the number at "
                             "the end of your profile link (addic7ed.com/user/…).")
        return False, N_("Addic7ed didn't accept this user ID and password.")
    return None, N_("Addic7ed returned an unexpected page")


def verification_label(message: str) -> str:
    """Translate a verification result only when displayed by the credential UI."""
    match = re.fullmatch(r"Couldn't verify \((.*)\)", message, re.S)  # i18n: ignore — public return value
    if match:
        return t("Couldn't verify ({error})", error=match[1])
    return t(message)
