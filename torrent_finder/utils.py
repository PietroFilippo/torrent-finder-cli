"""Utility functions for formatting, styling, and magnet link building."""

# i18n: converted
import threading
import time
from urllib.parse import quote

import readchar

from torrent_finder.constants import TRACKERS
from torrent_finder.i18n import t, tn
from torrent_finder.ui import theme


def start_esc_listener(cancel_event: "threading.Event", *, finish_event=None) -> "threading.Event":
    """Watch for Esc on a daemon thread and set ``cancel_event`` when pressed.

    Lets a blocking, non-interactive wait (search fan-out, DHT metadata fetch,
    creator lookups) be aborted with Esc instead of Ctrl+C — which would kill
    the whole program. Returns a ``stop`` event the caller sets to tear the
    listener down once the wait completes.
    With ``finish_event``, Enter ends the wait and keeps partial search results.
    """
    import platform

    stop = threading.Event()

    def listen() -> None:
        if platform.system() == "Windows":
            import msvcrt
            while not stop.is_set():
                if msvcrt.kbhit():
                    key = msvcrt.getch()
                    if key in (b"\x00", b"\xe0"):
                        msvcrt.getch()  # consume the second byte of a special key
                    elif key == b"\x1b":  # Esc
                        cancel_event.set()
                        return
                    elif finish_event is not None and key in (b"\r", b"\n"):
                        finish_event.set()
                        return
                time.sleep(0.1)
        else:
            import select
            import sys
            import termios
            import tty
            fd = sys.stdin.fileno()
            try:
                old = termios.tcgetattr(fd)
            except Exception:
                return  # not a real tty — no key cancel available
            try:
                tty.setcbreak(fd)
                while not stop.is_set():
                    if select.select([sys.stdin], [], [], 0.1)[0]:
                        key = sys.stdin.read(1)
                        if key == "\x1b":  # Esc
                            cancel_event.set()
                            return
                        if finish_event is not None and key in ("\r", "\n"):
                            finish_event.set()
                            return
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)

    threading.Thread(target=listen, daemon=True).start()
    return stop


def open_in_browser(url: str) -> bool:
    """Open a web page in the default browser; False when that didn't work."""
    if not url.startswith(("http://", "https://")):
        return False
    import webbrowser
    try:
        return webbrowser.open(url)
    except Exception:  # no browser, or its launcher failed
        return False


def wait_key() -> None:
    """Wait at "Press any key"; Ctrl+C is a key like any other there, never a way out of the app."""
    try:
        readchar.readkey()
    except KeyboardInterrupt:
        pass


def parse_timestamp(iso_ts: object):
    """The moment an ISO-8601 timestamp names, or None when it is missing, malformed or has no timezone.

    Saved times are always recorded in UTC. A timezone-less value (hand-edited
    or from elsewhere) has no reliable moment, so callers treat it as unknown.
    """
    from datetime import datetime
    try:
        moment = datetime.fromisoformat(iso_ts)
    except (TypeError, ValueError):
        return None
    return moment if moment.utcoffset() is not None else None


def relative_time(iso_ts: object, now=None) -> str:
    """``just now``, ``5m ago``, ``2h ago``, ``3d ago``, ``4mo ago``; empty when the time is unknown."""
    from datetime import datetime, timezone
    moment = parse_timestamp(iso_ts)
    if moment is None:
        return ""
    seconds = int(((now or datetime.now(timezone.utc)) - moment).total_seconds())
    if seconds < 60:
        return t("just now")
    minutes = seconds // 60
    if minutes < 60:
        return tn("{n}m ago", "{n}m ago", minutes)
    hours = minutes // 60
    if hours < 24:
        return tn("{n}h ago", "{n}h ago", hours)
    days = hours // 24
    if days < 30:
        return tn("{n}d ago", "{n}d ago", days)
    return tn("{n}mo ago", "{n}mo ago", days // 30)


def format_size(size_bytes: int) -> str:
    """Convert bytes to a human-readable string."""
    if size_bytes <= 0:
        return "N/A"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    size = float(size_bytes)
    while size >= 1024 and idx < len(units) - 1:
        size /= 1024
        idx += 1
    return f"{size:.1f} {units[idx]}"


def seed_style(seeds: int) -> str:
    """Seed-health colour from the active theme: good from 10 seeds, warn below, bad at none."""
    return theme.seed_style(seeds)


def leech_style(leeches: int) -> str:
    """Leech colour from the active theme: muted when few, then warn, bad."""
    return theme.leech_style(leeches)


def build_magnet(info_hash: str, name: str, extra_trackers=()) -> str:
    """Build a magnet URI from an info hash; *extra_trackers* are the ones the
    listing itself names, asked first.

    The name is percent-encoded: a raw "&", "#" or "+" in a torrent name would
    otherwise end or alter the display-name parameter for every client.
    """
    trackers = "&".join([*(f"tr={quote(url, safe='')}" for url in extra_trackers), *(f"tr={t}" for t in TRACKERS)])
    # The hash is encoded too: a malformed one from an index must not end the
    # parameter or reach a client's command line with quotes.
    return f"magnet:?xt=urn:btih:{quote(info_hash, safe='')}&dn={quote(name, safe='')}&{trackers}"
