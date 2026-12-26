"""File writing shared by the direct-download sources (Madokami, Libgen,
F-Droid, Online-Fix and Jimaku).

A transfer streams into a temporary ``.part`` sibling and appears under its
final name only once complete. Cancelling (Esc), a network or disk error, or
Ctrl+C removes just that temporary file, so an interrupted download never looks
finished and never touches an existing file. When the name is already taken
the new file is saved as ``Name (1).ext``: two different books can share a
filename, and replacing one would silently lose it.

Names come from servers, so ``safe_filename`` reduces each to one ordinary
file name inside the download folder before anything is written.

A server that answers with a web page (an expired link, a login or hotlink
page, an anti-bot check) instead of the file is refused with ``NotTheFile``:
saving it under the book's or torrent's name would look like a finished
download.
"""

# i18n: converted
import os
import re
import secrets
import time

import requests

from torrent_finder.i18n import t


class Cancelled(Exception):
    """The caller's cancel_event fired mid-transfer."""


class NotTheFile(OSError):
    """The server sent something other than the expected file (usually an HTML
    page). An ``OSError``, so callers that treat a failed write as "not
    downloaded" handle it the same way."""


_HTML_NAMES = (".htm", ".html", ".xhtml", ".mht", ".mhtml")
_HTML_START = (b"<!doctype html", b"<html", b"<head", b"<body")


def _not_the_file() -> str:
    return t("The server didn't send the file (it answered with a web page or an error instead).")


def _is_web_page(resp, first_chunk: bytes) -> bool:
    """Whether a response is an HTML page: by its Content-Type, or by how its
    body starts when the type is missing or generic."""
    headers = getattr(resp, "headers", None) or {}
    try:
        kind = str(headers.get("Content-Type", "") or "").split(";")[0].strip().lower()
    except AttributeError:
        kind = ""
    if kind in ("text/html", "application/xhtml+xml"):
        return True
    start = first_chunk.lstrip(b"\xef\xbb\xbf \t\r\n")[:32].lower()
    return start.startswith(_HTML_START)


# Windows: antivirus briefly holds a file that was just closed.
_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8)
# Characters Windows refuses in names (":" would also open a hidden stream),
# plus control characters.
_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", re.I)
# Room for " (999)" and the temporary suffix within 255 characters.
_MAX_NAME = 180
_SUFFIX = len(".01234567.part")
# Linux and macOS count bytes, not characters: 255 per name, less the suffix.
_NAME_BYTES = None if os.name == "nt" else 255 - _SUFFIX
# Windows without long paths enabled refuses whole paths of 260 characters.
_PATH_LIMIT = 259 if os.name == "nt" else None


def safe_filename(name: str, fallback: str = "download", limit: int = _MAX_NAME) -> str:
    """One ordinary file name from a server-provided name: only its last path
    part (either slash), Windows-invalid characters replaced, no trailing dots
    or spaces, no reserved device names, at most *limit* characters (and what
    the file system takes) with the extension kept. *fallback* when nothing
    usable remains."""
    name = re.split(r"[/\\]", str(name or ""))[-1]
    name = _UNSAFE_CHARS.sub("_", name).strip().rstrip(". ")
    if not name or set(name) <= {"."}:
        name = fallback
    if _RESERVED.fullmatch(name):
        name = "_" + name
    too_many_bytes = _NAME_BYTES and len(name.encode("utf-8", "replace")) > _NAME_BYTES
    if len(name) > limit or too_many_bytes:
        root, extension = os.path.splitext(name)
        extension = extension if len(extension) <= 16 else ""
        root = root[:limit - len(extension)]
        if _NAME_BYTES:
            room = _NAME_BYTES - len(extension.encode("utf-8", "replace"))
            root = root.encode("utf-8", "replace")[:room].decode("utf-8", "ignore")
        name = root.rstrip(". ") + extension
    return name


def name_limit(dest_dir: str) -> int:
    """How long a name may be in *dest_dir* for the whole path to stay usable."""
    room = _PATH_LIMIT - len(os.path.abspath(dest_dir)) - 1 - _SUFFIX if _PATH_LIMIT else _MAX_NAME
    return min(_MAX_NAME, room) if room >= 20 else _MAX_NAME


def _create_part(dest_dir: str, filename: str) -> "tuple[int, str]":
    """A new temporary sibling of *filename*. Not mkstemp: its files are private
    to the user, and the finished download would stay unreadable to others."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    while True:
        path = os.path.join(dest_dir, f"{filename}.{secrets.token_hex(4)}.part")
        try:
            return os.open(path, flags, 0o666), path
        except FileExistsError:
            continue


# Seconds to wait before asking again, for each failure in a row (about four minutes).
_RESUME_DELAYS = (1, 2, 5, 10, 20, 30, 60, 60, 60)


class Resuming:
    """A download of many gigabytes, for ``save_response``: when the connection
    drops, or ends early, the rest is asked for from where it stopped. Every
    byte received starts the count of failures over. *size* is the file's, as
    its listing gives it: anything else is ``NotTheFile``. Raises
    ``requests.RequestException`` when the file is refused or can't be
    resumed, and ``Cancelled`` when *cancel_event* fires while waiting."""

    def __init__(self, url: str, headers: dict, cancel_event=None, timeout: int = 60, *, size: int) -> None:
        self._url, self._cancel, self._timeout, self._size = url, cancel_event, timeout, size
        self._headers = {**headers, "Accept-Encoding": "identity"}  # byte counts must be the file's
        self._response = requests.get(url, headers=self._headers, timeout=timeout, stream=True)
        try:
            self._response.raise_for_status()
        except requests.RequestException:
            self._response.close()
            raise
        self.headers = self._response.headers
        if self.headers.get("Content-Length", str(size)) != str(size):
            self._response.close()
            raise NotTheFile(_not_the_file())

    def __enter__(self) -> "Resuming":
        return self

    def __exit__(self, *_exc) -> None:
        self._response.close()

    def _rest(self, done: int):
        """The response that continues after *done* bytes."""
        same_file = {"If-Range": self.headers["ETag"]} if self.headers.get("ETag") else {}
        response = requests.get(self._url, headers={**self._headers, "Range": f"bytes={done}-", **same_file},
                                timeout=self._timeout, stream=True)
        if response.status_code == 206 and response.headers.get("Content-Range") == f"bytes {done}-{self._size - 1}/{self._size}":
            return response
        response.close()
        if response.status_code in (200, 206):  # it changed, or the server can't resume
            raise NotTheFile(_not_the_file())
        raise requests.HTTPError(response=response)

    def iter_content(self, chunk_size: int = 65536):
        done = failures = 0
        while True:
            problem = requests.ConnectionError("the connection closed early")  # i18n: ignore — caught by the callers
            try:
                for chunk in self._response.iter_content(chunk_size):
                    done, failures = done + len(chunk), 0
                    yield chunk
                if done == self._size:
                    return
                if done > self._size:
                    raise NotTheFile(_not_the_file())
            except requests.RequestException as error:
                problem = error
            self._response.close()
            while True:
                if failures >= len(_RESUME_DELAYS):
                    raise problem
                wait = _RESUME_DELAYS[failures]
                failures += 1
                if self._cancel is not None and self._cancel.wait(wait):
                    raise Cancelled()
                if self._cancel is None:
                    time.sleep(wait)
                try:
                    self._response = self._rest(done)
                    break
                except requests.RequestException as error:
                    problem = error


def save_response(resp, dest_dir: str, filename: str, cancel_event=None, progress_cb=None,
                  *, starts_with: bytes = b"") -> str:
    """Stream a ``requests`` response body into a new file in *dest_dir*; return its path.

    ``cancel_event`` is checked between chunks and ``progress_cb(bytes_done,
    total_or_None)`` runs per chunk, the total coming from Content-Length when
    the server sends one. *filename* is made safe first (``safe_filename``).
    Raises ``Cancelled`` or the underlying error, and ``NotTheFile`` (nothing
    saved) when the body is empty, is a web page although *filename* isn't one,
    or doesn't begin with *starts_with* (e.g. ``b"d"`` for a ``.torrent``).
    """
    filename = safe_filename(filename, limit=name_limit(dest_dir))
    dest = os.path.join(dest_dir, filename)
    if os.path.dirname(os.path.abspath(dest)) != os.path.abspath(dest_dir):
        raise OSError(t("Refusing to save outside the download folder: {filename}", filename=filename))
    try:
        total = int(resp.headers.get("Content-Length", "")) or None
    except ValueError:
        total = None
    page_allowed = filename.lower().endswith(_HTML_NAMES)
    fd, temporary = _create_part(dest_dir, filename)
    try:
        with os.fdopen(fd, "wb") as fh:
            done = 0
            checked = False
            if progress_cb:
                progress_cb(0, total)
            for chunk in resp.iter_content(chunk_size=65536):
                if cancel_event is not None and cancel_event.is_set():
                    raise Cancelled()
                if chunk and not checked:
                    checked = True
                    if (not page_allowed and _is_web_page(resp, chunk)) or not chunk.startswith(starts_with):
                        raise NotTheFile(_not_the_file())
                if chunk:
                    fh.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, total)
        # A cancel that arrives after the last chunk still wins: the partial
        # file is removed below instead of being published under its name.
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()
        if not checked:
            raise NotTheFile(_not_the_file())  # an empty body is no file either
        return _promote(temporary, dest, cancel_event)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def _promote(temporary: str, dest: str, cancel_event=None) -> str:
    """Give a finished transfer the first free name among *dest*, ``dest (1)``, …"""
    root, extension = os.path.splitext(dest)
    for number in range(1000):
        candidate = f"{root} ({number}){extension}" if number else dest
        try:
            _rename_new(temporary, candidate, cancel_event)
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError(t("No free filename for {dest}", dest=dest))


def _rename_new(source: str, target: str, cancel_event=None) -> None:
    """Rename *source* to *target*, raising ``FileExistsError`` instead of replacing it.

    A cancel that arrives while a locked file is being retried stops the
    rename; the caller then removes the temporary file.
    """
    for delay in (*_RETRY_DELAYS, None):
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()
        try:
            if os.name == "nt":
                os.rename(source, target)  # never replaces on Windows
            else:
                _link_rename(source, target)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _link_rename(source: str, target: str) -> None:
    try:
        os.link(source, target)  # fails when target exists, unlike os.rename
    except FileExistsError:
        raise
    except OSError:
        # A filesystem without hard links (FAT, some network shares).
        if os.path.lexists(target):
            raise FileExistsError(target) from None
        os.rename(source, target)
        return
    os.remove(source)
