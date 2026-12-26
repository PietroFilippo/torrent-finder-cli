"""The acquisition seam: how a picked result becomes files on disk.

Four styles exist (see CONTEXT.md → "Acquisition"): magnet-direct,
magnet-lazy-resolve, torrent-file-handoff, and direct-download. Each is an
adapter here, and every consumer path — single pick, batch handoff, magnet
collection (copy / aria2) — drives the same small interface instead of
re-testing ``result["source"]``.

The registry is keyed by result ``source`` rather than by provider because a
provider mixes engines with different styles (Games merges Apibay,
SolidTorrents, Online-Fix, and FitGirl rows into one table). Adding a
non-standard source means one adapter plus one ``_BY_SOURCE`` line.

Interface:
- ``magnet(result)`` — magnet URI or None; resolves lazily (network) but stays
  silent, callers wrap their own status UI. Drives copy-magnets and batch-aria2.
- ``pick(result)`` — interactive single-pick step. Returns a ``PickOutcome``:
  ``menu`` (magnet ready, proceed to the download-method menu), ``next``
  (acquisition fully handled here), or ``back`` (nothing happened, re-show the
  results table).
- ``batch_item(result, ...)`` — one item of a batch handoff. Returns a
  ``BatchItemOutcome`` the batch loop aggregates into its summary panel.
- ``background_fetch(result, folder)`` — direct-download styles only: a
  ``BackgroundFetch`` the Downloads jobs run (``downloads.enqueue_direct``)
  when "Downloads run: in background" is on, or None when the result needs a
  choice first (a Madokami folder). A pick then queues it and returns at once.
"""

# i18n: converted
import os
import threading

from rich.markup import escape

from torrent_finder import unpack
from torrent_finder.constants import console
from torrent_finder.i18n import N_, t, tn
from torrent_finder.ui import theme
from torrent_finder.utils import build_magnet, wait_key


def _unpack_saved(paths) -> list[str]:
    """Unpack the page archives among saved library files when the setting is
    on; summary lines for the result panel ([] when nothing to say)."""
    if not paths or not unpack.enabled():
        return []
    with console.status(t("[accent]Unpacking…[/accent]"), spinner=theme.SPINNER) as status:
        report = unpack.unpack_all(paths, expect_pages=True,
                                   status=lambda text: status.update(f"[accent]{escape(text)}[/accent]"))
    return unpack.summary_lines(report)


class BackgroundFetch:
    """One direct download for a background job: its row title, identity *key*,
    folder, the ``fetch(cancel_event, progress, note)`` that saves it, and
    whether its files are page archives."""

    def __init__(self, title: str, key: str, folder: str, fetch, *, expect_pages: bool = False):
        self.title, self.key, self.folder, self.fetch, self.expect_pages = title, key, folder, fetch, expect_pages
        self.provider_slug = ""  # the category, for a source more than one has


_DEFAULT_SLUG = {"Madokami": "madokami", "Libgen": "books", "Project Gutenberg": "books",  # i18n: ignore — source identities
                 "Internet Archive": "books", "F-Droid": "mobile"}  # i18n: ignore — source identities


class QueueFailure(Exception):
    """Queuing stopped part-way: *queued* and *running* (already downloading) were
    taken care of before *error*; the rest were not queued."""

    def __init__(self, queued: list, running: list, error: Exception):
        super().__init__(str(error))
        self.queued, self.running, self.error = queued, running, error


def queue_background(fetches: list, source: str, provider_slug: str = "") -> tuple[list, list]:
    """Queue *fetches* as background jobs (one group when several).

    Returns (queued, already running): a file already downloading to the same
    folder is said on the message line and not queued twice. Any other error
    stops the queuing and raises ``QueueFailure`` holding what was taken care
    of, so a caller never downloads those again.
    """
    import uuid
    from torrent_finder import downloads
    from torrent_finder.ui import chrome as frames
    group = uuid.uuid4().hex if len(fetches) > 1 else None
    queued: list = []
    running: list = []
    try:
        manager = downloads.manager()
        with manager.batch():
            for item in fetches:
                try:
                    manager.enqueue_direct(item.title, item.fetch, key=item.key, source=source,
                                           provider_slug=(provider_slug or item.provider_slug
                                                          or _DEFAULT_SLUG.get(source, "")),
                                           folder=item.folder, group=group, expect_pages=item.expect_pages)
                    queued.append(item)
                except downloads.DuplicateDownloadError as error:
                    frames.announce(f"[warn]{escape(str(error))}[/warn]")
                    running.append(item)
    except Exception as error:
        raise QueueFailure(queued, running, error) from error
    return queued, running


def _background_pick(name: str, fetches: list, source: str, result) -> "PickOutcome":
    """Queue a pick's direct downloads in the background and confirm: what's next, or back."""
    from torrent_finder import downloads
    from torrent_finder.ui import chrome as frames
    from torrent_finder.ui.downloads import background_started_prompt
    ahead = len(downloads.manager().active())
    try:
        queued, _running = queue_background(fetches, source, result.get("provider_slug") or "")
    except QueueFailure as failure:  # the folder is unusable, or the manager closed
        frames.announce(t("[warn]Could not start the background download: {error}[/warn]",
                          error=escape(str(failure.error))))
        queued = failure.queued
    if not queued:
        return PickOutcome("back")
    facts = [tn("{n} file", "{n} files", len(queued))] if len(queued) > 1 else []
    choice = background_started_prompt(name, fetches[0].folder, size_bytes=int(result.get("size", 0) or 0),
                                       ahead=ahead, facts=facts, back_to_results=True)
    return PickOutcome("next" if choice == "next" else "back")


def _background_on() -> bool:
    from torrent_finder.ui.downloads import enabled
    return enabled()


def _background_tip() -> None:
    """In the foreground, say once per download that it could run while you search."""
    from torrent_finder.ui.downloads import background_tip
    tip = background_tip()
    if tip:
        console.print(tip)


class PickOutcome:
    """Result of an interactive single pick.

    ``action`` is ``"menu"`` (proceed to the download-method menu with
    ``magnet``), ``"next"`` (handled here — show "what's next?"), or ``"back"``
    (nothing happened — re-show the results table).
    """

    __slots__ = ("action", "magnet")

    def __init__(self, action: str, magnet: str = "") -> None:
        self.action = action
        self.magnet = magnet


class BatchItemOutcome:
    """Result of one batch-handoff item.

    ``saved_direct`` marks a file saved straight to disk (not a client
    handoff), which the caller excludes from the magnet-dispatch stat.
    ``manual_url`` is a page the user must visit when automation failed (or
    the item can't be batched). ``password`` is surfaced once in the batch
    summary (Online-Fix archive password). ``note`` is a plain-text line for
    the summary (a downloaded archive that stayed packed).
    """

    __slots__ = ("ok", "saved_direct", "manual_url", "password", "note", "_kept")

    def __init__(self, ok: bool, saved_direct: bool = False,
                 manual_url: str = "", password: str = "", note: str = "") -> None:
        self.ok = ok
        self.saved_direct = saved_direct
        self.manual_url = manual_url
        self.password = password
        self.note = note
        self._kept = []

    def note_label(self) -> str:
        """The batch summary's display text; note keeps its English public value."""
        if self._kept:
            return "; ".join(t("Kept {name} packed: {reason}", name=os.path.basename(path),
                               reason=unpack.reason_label(reason)) for path, reason in self._kept)
        return self.note


class MagnetDirect:
    """Result already carries a usable ``info_hash`` — build the magnet."""

    style = "magnet-direct"
    has_magnet = True

    def magnet(self, result) -> str | None:
        info_hash = result.get("info_hash") or ""
        return (build_magnet(info_hash, result.get("name", "Unknown"), result.get("trackers") or ())
                if info_hash else None)

    def magnet_or_reason(self, result) -> "tuple[str | None, str]":
        """``(magnet, "")``, or ``(None, why)`` when there is none."""
        magnet = self.magnet(result)
        return (magnet, "") if magnet else (None, t("The source could not resolve a magnet for this result."))

    def client_payload(self, result):
        from torrent_finder.qbittorrent import magnet_payload, ClientError
        magnet, reason = self.magnet_or_reason(result)
        if not magnet:
            raise ClientError(reason)
        return magnet_payload(magnet)

    def pick(self, result) -> PickOutcome:
        # Single pick builds the magnet unconditionally (even from an empty
        # hash) — the download-method menu is still useful for its info rows.
        return PickOutcome("menu", build_magnet(result.get("info_hash", ""), result.get("name", "Unknown"),
                                                result.get("trackers") or ()))

    def batch_item(self, result, *, download_dir, cancel_event, set_status) -> BatchItemOutcome:
        magnet, reason = self.magnet_or_reason(result)
        if not magnet:
            # The listing's page still has it (a FitGirl post); the reason (a removed
            # post, a refused Jackett key) goes into the summary.
            return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "", note=reason)
        from torrent_finder.downloader import open_magnet
        try:
            open_magnet(magnet)
        except OSError:
            return BatchItemOutcome(ok=False)  # counted with the batch's failures
        return BatchItemOutcome(ok=True)


def _wait_with_esc(message: str, work, *args):
    """Run a lookup under a spinner that Esc cancels; ``(result, cancelled)``.

    A lookup can wait on slow servers (Libgen tries three mirrors, 25 s each),
    and Esc should leave it like it leaves the download itself. A cancelled
    lookup finishes in the background and its result is ignored; *work* gets
    the cancel event as ``cancel_event`` when it accepts one, so it can stop
    early and never write files after a cancel.
    """
    import inspect
    from torrent_finder.utils import start_esc_listener

    cancel = threading.Event()
    box: dict = {}
    kwargs = {"cancel_event": cancel} if "cancel_event" in inspect.signature(work).parameters else {}

    def run() -> None:
        try:
            box["value"] = work(*args, **kwargs)
        except Exception as error:  # re-raised below, in the caller's thread
            box["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    stop_listener = start_esc_listener(cancel)
    try:
        with console.status(t("[accent]{message}[/accent] [dim]Esc to cancel[/dim]", message=message), spinner=theme.SPINNER):
            worker.start()
            while worker.is_alive() and not cancel.is_set():
                worker.join(0.1)
    except KeyboardInterrupt:
        # Ctrl+C still goes back like before; the worker must stop too, so a
        # late result can no longer save files the user just cancelled.
        cancel.set()
        raise
    finally:
        stop_listener.set()
    if worker.is_alive():
        return None, True
    if cancel.is_set() and ("error" in box or box.get("value") is None):
        # The worker saw the cancel and stopped without a result: that is a
        # cancellation, not a failure. A result finished just before the
        # cancel is still returned below.
        return None, True
    if "error" in box:
        raise box["error"]
    return box.get("value"), False


class MagnetLazyResolve(MagnetDirect):
    """The real hash lives on the topic/post page — resolve on demand.

    Subclasses supply ``_resolve`` (a network call returning the hash or
    None), plus the status/error copy for the interactive pick. A resolver
    that knows why it failed raises ``SearchError`` with the reason, which is
    shown instead of the generic ``error_text`` (a removed post, a refused
    Jackett key); one that returns None gets ``error_text``.
    """

    style = "magnet-lazy-resolve"

    label = ""          # site name for the status line
    error_text = ""     # printed when resolution fails without a reason

    def _resolve(self, result) -> str | None:
        raise NotImplementedError

    def resolve(self, result) -> "tuple[str | None, str]":
        """``(hash, "")``, or ``(None, why)``: the resolver's reason, else ``error_text``."""
        from torrent_finder.search_errors import SearchError
        try:
            real_hash = self._resolve(result)
        except SearchError as error:
            return None, str(error) or t(self.error_text)
        return (real_hash, "") if real_hash else (None, t(self.error_text))

    def magnet(self, result) -> str | None:
        return self.magnet_or_reason(result)[0]

    def magnet_or_reason(self, result) -> "tuple[str | None, str]":
        real_hash, reason = self.resolve(result)
        return (build_magnet(real_hash, result.get("name", "Unknown")), "") if real_hash else (None, reason)

    def pick(self, result) -> PickOutcome:
        resolved, cancelled = _wait_with_esc(t("Fetching magnet from {label}…", label=self.label), self.resolve, result)
        if cancelled:
            return PickOutcome("back")
        real_hash, reason = resolved
        if not real_hash:
            console.print(f"[error] {escape(reason)}[/error]")
            console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
            wait_key()
            return PickOutcome("back")
        # Persist the real hash so everything downstream of the pick (session,
        # info screen, re-picks) sees it instead of the placeholder. The
        # placeholder stays as the listing's identity (see result_identity), so
        # bookmarks and selections still recognise the same listing.
        result.setdefault("listing_hash", result.get("info_hash", ""))
        result["info_hash"] = real_hash
        return PickOutcome("menu", build_magnet(real_hash, result.get("name", "Unknown")))


class OldRuTrackerAcquisition(MagnetLazyResolve):
    """Rows saved by versions that searched rutracker.org with a login (bookmarks,
    history): a topic number, not a hash, unless one was fetched back then. The
    login is gone, so the topic's page is all there is. RuTracker's torrents now
    come from Knaben as ordinary magnets."""

    label = "RuTracker"  # i18n: ignore — stable identity, source/tool data or public English value

    def _resolve(self, result) -> str | None:
        import re
        from torrent_finder.search_errors import SearchError
        info_hash = str(result.get("info_hash") or "")
        if re.fullmatch(r"[0-9a-fA-F]{40}", info_hash):
            return info_hash
        raise SearchError(t("This saved result needs a RuTracker login, which the app no longer has. Search the title "
                            "again, or open its page: {url}", url=result.get("page_url") or "https://rutracker.org"))


class FitGirlAcquisition(MagnetLazyResolve):
    label = "FitGirl"  # i18n: ignore — stable identity, source/tool data or public English value
    error_text = N_("Couldn't get the magnet from FitGirl (post layout changed or site unreachable).")

    def _resolve(self, result) -> str | None:
        from torrent_finder import fitgirl
        from torrent_finder.search_errors import SearchError
        reasons: list[str] = []
        real_hash = fitgirl.resolve_info_hash(result.get("fg_post_url") or result.get("page_url") or "", reasons)
        if not real_hash and reasons:
            # A precise reason (post removed, browser check) replaces the general one. Raised, not
            # stored: this adapter is shared, and a stored reason would outlive its pick.
            raise SearchError(reasons[0])
        return real_hash


class TorznabAcquisition(MagnetLazyResolve):
    """Jackett/Prowlarr rows: most carry their hash; the rest give a download
    link whose .torrent is read when picked (torznab.resolve_info_hash)."""

    label = "Jackett/Prowlarr"  # i18n: ignore — stable identity, source/tool data or public English value
    # torznab.resolve_info_hash says why it failed; this is for a row without a hash or link.
    error_text = N_("Couldn't get the torrent from Jackett/Prowlarr: the result has no download link.")

    def _resolve(self, result) -> str | None:
        from torrent_finder import torznab
        listed = (result.get("info_hash") or "").lower()
        if len(listed) == 40 and all(c in "0123456789abcdef" for c in listed):
            return listed
        return torznab.resolve_info_hash(result.get("tz_torrent_url") or "")


class OnlineFixAcquisition:
    """Online-Fix: no public magnet — fetch the ``.torrent`` and hand it to
    the system torrent client (torrent-file-handoff).

    The post page is public and the file host is referer-gated (no login), so
    the ``.torrent`` is saved into the user's download folder and opened in
    their client. On failure the page URL is shown for a manual grab.
    """

    style = "torrent-file-handoff"
    has_magnet = False

    def magnet(self, result) -> str | None:
        return None

    def client_payload(self, result):
        import tempfile
        from pathlib import Path
        from torrent_finder import online_fix
        from torrent_finder.qbittorrent import torrent_payload, ClientError
        with tempfile.TemporaryDirectory(prefix="torrent-finder-") as directory:
            path = online_fix.fetch_torrent_for(result.get("page_url") or result.get("of_post_url") or "", directory)
            if not path or Path(path).stat().st_size > 8 * 1024 * 1024:
                raise ClientError(t("Could not obtain Online-Fix torrent metadata. Open its listing manually."))
            return torrent_payload(Path(path).read_bytes())

    def pick(self, result) -> PickOutcome:
        from torrent_finder import online_fix
        from torrent_finder.constants import get_download_dir
        from torrent_finder.downloader import open_torrent_file
        from torrent_finder.ui.prompts import download_dir_ready

        if not download_dir_ready():
            return PickOutcome("back")

        name = result.get("name", "Unknown")
        page_url = result.get("page_url") or result.get("of_post_url") or ""
        path, cancelled = _wait_with_esc(t("Fetching .torrent from online-fix.me…"),
                                         online_fix.fetch_torrent_for, page_url, get_download_dir())
        if cancelled:
            return PickOutcome("back")
        if not path:
            console.print(theme.report("Online-Fix", t("[bold]{name}[/bold]\n\n[warning]Couldn't fetch the .torrent automatically[/warning] (post layout changed or host blocked).\n[muted]Open the page and grab it manually:[/muted]\n{page_url}", name=escape(name), page_url=escape(page_url)), tone=theme.WARN))
            console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
            wait_key()
            return PickOutcome("back")

        opened = open_torrent_file(path)
        handoff = (t("[success]✓ opened in your torrent client[/success]") if opened
                   else t("[warning]saved, but couldn't auto-open — add it to your client manually[/warning]"))
        console.print(theme.report("Online-Fix", t("[bold]{name}[/bold]\n\n[muted].torrent saved:[/muted]   {path}\n[muted]Handed to client:[/muted] {handoff}\n[muted]Archive password:[/muted] {ARCHIVE_PASSWORD}\n\n[dim]Your client downloads the game from online-fix's tracker; unpack the archives with the password above.[/dim]", name=escape(name), path=escape(path), handoff=handoff, ARCHIVE_PASSWORD=online_fix.ARCHIVE_PASSWORD)))
        console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
        wait_key()
        return PickOutcome("next")

    def batch_item(self, result, *, download_dir, cancel_event, set_status) -> BatchItemOutcome:
        from torrent_finder import online_fix
        from torrent_finder.downloader import open_torrent_file

        page_url = result.get("page_url") or result.get("of_post_url") or ""
        # Esc during the batch stops this item: nothing is saved or opened.
        path = online_fix.fetch_torrent_for(page_url, download_dir, cancel_event=cancel_event)
        if path and not (cancel_event is not None and cancel_event.is_set()) and open_torrent_file(path):
            return BatchItemOutcome(ok=True, password=online_fix.ARCHIVE_PASSWORD)
        return BatchItemOutcome(ok=False, manual_url=page_url)


class MadokamiAcquisition:
    """Madokami: direct-download library — no magnet, no ``.torrent``.

    A file hit streams straight to the download folder; a directory hit (a
    series) opens as a folder: sub-folders can be browsed into, and files are
    chosen in the file picker. Each checked file then downloads in turn (Esc
    aborts mid-file). Login required.
    """

    style = "direct-download"
    has_magnet = False

    def magnet(self, result) -> str | None:
        return None

    def pick(self, result) -> PickOutcome:
        import os
        from torrent_finder import madokami
        from torrent_finder.constants import get_download_dir
        from torrent_finder.credentials import madokami_config
        from torrent_finder.utils import start_esc_listener

        name = result.get("name", "Unknown")
        path = result.get("mdk_path") or ""
        page_url = result.get("page_url", "")

        if madokami_config() is None:
            console.print(theme.report("Madokami", t("[warning]Madokami needs a login[/warning] — add your account under Credentials on the provider screen (or set MADOKAMI_USERNAME / MADOKAMI_PASSWORD)."), tone=theme.WARN))  # i18n: ignore — stable identity, source/tool data or public English value
            console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
            wait_key()
            return PickOutcome("back")

        if madokami.is_file_path(path):
            dl_paths = [path]
        else:
            dl_paths = self._choose_files(path)
            if not dl_paths:  # Esc / Back out of the picked folder → back to results
                return PickOutcome("back")

        from torrent_finder.ui.prompts import download_dir_ready
        if not download_dir_ready():
            return PickOutcome("back")

        # Two or more files from one library folder are saved together in a
        # folder named after it ("Naki no Ryuu/"), not loose among other downloads.
        folders = madokami.download_folders(dl_paths, get_download_dir())
        if _background_on():
            return _background_pick(name, [self._fetch(p, folders[p]) for p in dl_paths], "Madokami", result)  # i18n: ignore — source identity
        _background_tip()

        from urllib.parse import unquote
        from rich.progress import (
            BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn,
            TransferSpeedColumn,
        )

        saved: list[str] = []
        failed: list[str] = []
        cancel_event = threading.Event()
        stop_listener = start_esc_listener(cancel_event)
        # A volume archive can run to hundreds of MB, so show a real transfer bar
        # (size / speed / ETA from Content-Length) instead of a blind spinner, and
        # let Esc abort mid-file (checked per chunk inside download_file).
        # markup=False: manga filenames routinely contain brackets ("[Group] …"),
        # which rich would otherwise try to parse as style tags.
        progress = Progress(
            TextColumn("{task.description}", style="accent", markup=False),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
        )
        console.print(
            tn("[info]Downloading {n} file(s) from Madokami — press Esc to stop.[/info]", "[info]Downloading {n} file(s) from Madokami — press Esc to stop.[/info]", len(dl_paths))
        )
        try:
            with progress:
                for i, p in enumerate(dl_paths, 1):
                    if cancel_event.is_set():
                        break
                    label = unquote(p.rsplit("/", 1)[-1])
                    if len(label) > 46:
                        label = label[:45] + "…"
                    if len(dl_paths) > 1:
                        label = f"({i}/{len(dl_paths)}) {label}"
                    task = progress.add_task(label, total=None)

                    def _on_progress(done: int, total: int | None, _task=task) -> None:
                        progress.update(_task, completed=done, total=total)

                    dest = madokami.download_file(
                        p, folders[p],
                        cancel_event=cancel_event, progress_cb=_on_progress,
                    )
                    if dest:
                        saved.append(dest)
                    elif not cancel_event.is_set():
                        failed.append(label)
        finally:
            stop_listener.set()

        # Finished files are unpacked even after Esc: each one is complete.
        unpacked = _unpack_saved(saved)
        lines = []
        if cancel_event.is_set():
            lines.append(t("[warning] Stopped after {count} of {count2}.[/warning]", count=len(saved), count2=len(dl_paths)))
        elif saved:
            where = {os.path.dirname(s) for s in saved}
            shown = where.pop() if len(where) == 1 else get_download_dir()
            lines.append(tn("[success]✓ {n} file(s) saved to {shown}[/success]", "[success]✓ {n} file(s) saved to {shown}[/success]", len(saved), shown=escape(shown)))
        for s in saved[:6]:
            lines.append(f"[dim]{escape(os.path.basename(s))}[/dim]")
        if len(saved) > 6:
            lines.append(tn("[dim]… +{n} more[/dim]", "[dim]… +{n} more[/dim]", len(saved) - 6))
        lines += unpacked
        if failed:
            lines.append(t("[warning] Couldn't download {count}:[/warning] {files}",
                           count=len(failed), files=escape(", ".join(failed[:4]))))
            lines.append(t("[dim]Grab manually: {page_url}[/dim]", page_url=escape(page_url)))
        if not lines:
            lines.append(t("[warning] Nothing downloaded.[/warning]"))
        console.print(theme.report("Madokami", f"[bold]{escape(name)}[/bold]\n\n" + "\n".join(lines)))  # i18n: ignore — stable identity, source/tool data or public English value
        console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
        wait_key()
        return PickOutcome("next" if saved else "back")

    @staticmethod
    def _fetch(path: str, folder: str) -> BackgroundFetch:
        from urllib.parse import unquote
        from torrent_finder import madokami
        from torrent_finder.downloads import DirectDownloadError

        def fetch(cancel_event, progress, note):
            dest = madokami.download_file(path, folder, cancel_event=cancel_event, progress_cb=progress)
            if dest or cancel_event.is_set():
                return [dest] if dest else []
            raise DirectDownloadError(t("Madokami did not send the file. Grab it manually: {url}",
                                        url=madokami._BASE + path))
        return BackgroundFetch(unquote(path.rsplit("/", 1)[-1]), path, folder, fetch, expect_pages=True)

    def background_fetch(self, result, folder: str) -> "BackgroundFetch | None":
        from torrent_finder import madokami
        path = result.get("mdk_path") or ""
        return self._fetch(path, folder) if madokami.is_file_path(path) else None  # a folder needs its picker

    def _choose_files(self, path) -> list[str]:
        """Browse from a picked folder to the files to download; [] when the user
        backs out of it.

        Series folders often hold only release folders ("!Deluxe Edition
        (Digital)"), so folders open in place. Esc or Back goes up one level, and
        from the picked folder back to the results. Each folder is listed at most
        once per pick: Madokami asks for gentle usage.
        """
        from torrent_finder import madokami
        from torrent_finder.ui.selector import SelectItem, arrow_select

        listings, cursors, trail = {}, {}, []
        current = path
        while True:
            if current not in listings:
                listing, cancelled = _wait_with_esc(t("Listing the Madokami folder…"), madokami.list_directory, current)
                if cancelled:  # Esc: up one level, or back to the results
                    if not trail:
                        return []
                    current = trail.pop()
                    continue
                listings[current] = listing
            children = listings[current]
            here = " › ".join(madokami.describe(current)[0])
            files = [c for c in children or () if not c["is_dir"]]
            folders = [c for c in children or () if c["is_dir"]]
            if children is None or not folders:
                if children is None:
                    del listings[current]  # visiting it again asks again
                    self._notice(here, t("[warning]Couldn't list the folder[/warning] (login rejected or site layout changed)."), current)
                elif not files:
                    self._notice(here, t("[warning]This folder is empty.[/warning]"), current)
                else:
                    picked = self._pick_files(files)
                    if picked:
                        return picked
                if not trail:
                    return []
                current = trail.pop()
                continue
            items = []
            if files:
                items.append(SelectItem(tn("Choose from the {n} file(s) here", "Choose from the {n} file(s) here", len(files)), "files",
                                        description=t("Volumes or chapters stored directly in this folder.")))
            items += [SelectItem(f"{folder['name']}/", folder["path"], description=t("Open this folder."))
                      for folder in folders]
            items.append(SelectItem(t("Back"), "back", is_action=True))
            choice = arrow_select(items, title=f"Madokami › {escape(here)}", start_index=cursors.get(current, 0),  # i18n: ignore — stable identity, source/tool data or public English value
                                  footer=t("Enter open • Esc back"))
            if choice is None or items[choice].value == "back":
                if not trail:
                    return []
                current = trail.pop()
                continue
            cursors[current] = choice
            if items[choice].value == "files":
                picked = self._pick_files(files)
                if picked:
                    return picked
                continue
            trail.append(current)
            current = items[choice].value

    @staticmethod
    def _pick_files(files) -> list[str]:
        """The checked files' paths from the file picker; [] when cancelled."""
        from torrent_finder.torrent_meta import TorrentFile
        from torrent_finder.ui.prompts import episode_select_prompt

        picker_files = [TorrentFile(index=i + 1, name=f["name"], size_bytes=f.get("size", 0))
                        for i, f in enumerate(files)]
        picked = episode_select_prompt(picker_files) or []
        return [files[i - 1]["path"] for i in picked if 1 <= i <= len(files)]

    @staticmethod
    def _notice(here, message, path):
        from torrent_finder import madokami

        console.print(theme.report("Madokami", t("[bold]{here}[/bold]\n\n{message}\n[muted]Open it in your browser instead:[/muted]\n{value}", here=escape(here), message=message, value=escape(madokami._BASE + path)), tone=theme.WARN))  # i18n: ignore — stable identity, source/tool data or public English value
        console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
        wait_key()

    def batch_item(self, result, *, download_dir, cancel_event, set_status) -> BatchItemOutcome:
        # Direct download, not a client handoff. Only file hits can be batched
        # — a folder needs its volume picker, so it goes to the manual list.
        from torrent_finder import madokami

        mpath = result.get("mdk_path") or ""
        if not madokami.is_file_path(mpath):
            return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "")

        # cancel_event makes Esc abort mid-archive, not just between items —
        # these can run to hundreds of MB. The callback keeps a MB counter on
        # the batch status line while the archive streams.
        def _on_progress(done, total):
            size = (f"{done / 1048576:.1f}/{total / 1048576:.1f} MB"  # i18n: ignore — stable identity, source/tool data or public English value
                    if total else f"{done / 1048576:.1f} MB")  # i18n: ignore — stable identity, source/tool data or public English value
            set_status(size)

        dest = madokami.download_file(
            mpath, download_dir,
            cancel_event=cancel_event, progress_cb=_on_progress,
        )
        if dest:
            note = ""
            kept = []
            if unpack.enabled():
                set_status(t("unpacking"))
                kept = unpack.unpack_all([dest], expect_pages=True).kept
                note = "; ".join(f"Kept {os.path.basename(path)} packed: {problem}" for path, problem in kept)
            outcome = BatchItemOutcome(ok=True, saved_direct=True, note=note)
            outcome._kept = kept
            return outcome
        return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "")


def _paths(saved) -> "list[str]":
    """What a ``_download`` saved, as a list: one path, several, or nothing."""
    return [saved] if isinstance(saved, str) else list(saved or ())


class BookAcquisition:
    """A library's book file: no magnet, no login.

    A pick looks up the file's download link and streams it to the download
    folder with a transfer bar; Esc aborts mid-file. On failure the listing's
    page is shown for a manual grab. Subclasses supply the *source* name, a
    row's identity (``_key``), ``_resolve`` and ``_download``.
    """

    style = "direct-download"
    has_magnet = False
    source = ""

    def _key(self, result) -> str:
        raise NotImplementedError

    def _resolve(self, result, cancel_event=None) -> str | None:
        """What ``_download`` needs, usually the file's address, or None when the
        site doesn't give one."""
        raise NotImplementedError

    def _download(self, url, result, folder, cancel_event, progress_cb) -> "str | list[str] | None":
        """The saved path, or paths, or nothing when nothing was saved. Raises
        ``DirectDownloadError`` with a reason the user can act on."""
        raise NotImplementedError

    def magnet(self, result) -> str | None:
        return None

    def pick(self, result) -> PickOutcome:
        import os
        from torrent_finder.constants import get_download_dir
        from torrent_finder.utils import start_esc_listener
        from rich.progress import (
            BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn,
            TransferSpeedColumn,
        )

        name = result.get("name", "Unknown")
        page_url = result.get("page_url", "")

        from torrent_finder.ui.prompts import download_dir_ready
        if not download_dir_ready():
            return PickOutcome("back")
        if _background_on():  # the link is resolved in the job too: nothing to wait for here
            return _background_pick(name, [self.background_fetch(result, get_download_dir())], self.source, result)
        _background_tip()

        folder = get_download_dir()  # another window may change it meanwhile
        url, cancelled = _wait_with_esc(t("Resolving the download link from {site}…", site=self.source),
                                        self._resolve, result)
        if cancelled:
            return PickOutcome("back")
        if not url:
            console.print(theme.report(self.source, t("[bold]{name}[/bold]\n\n[warning]Couldn't resolve the download link[/warning] (site unreachable, its pages changed, or no single file to pick).\n[muted]Open the page and grab it manually:[/muted]\n{page_url}", name=escape(name), page_url=escape(page_url)), tone=theme.WARN))
            console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
            wait_key()
            return PickOutcome("back")

        cancel_event = threading.Event()
        stop_listener = start_esc_listener(cancel_event)
        # markup=False: book titles routinely contain brackets, which rich
        # would otherwise try to parse as style tags.
        progress = Progress(
            TextColumn("{task.description}", style="accent", markup=False),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
        )
        console.print(t("[info]Downloading from {site} — press Esc to stop.[/info]", site=self.source))
        from torrent_finder.downloads import DirectDownloadError
        dest, reason = None, ""
        try:
            with progress:
                label = name if len(name) <= 46 else name[:45] + "…"
                task = progress.add_task(label, total=None)

                def _on_progress(done: int, total: int | None) -> None:
                    progress.update(task, completed=done, total=total)

                dest = self._download(url, result, folder, cancel_event, _on_progress)
        except DirectDownloadError as error:
            reason = str(error)
        finally:
            stop_listener.set()

        if dest:
            names = "\n".join(os.path.relpath(path, folder) for path in _paths(dest))
            body = (t("[success]✓ Saved to {value}[/success]\n[dim]{value2}[/dim]", value=escape(folder), value2=escape(names)))
        elif cancel_event.is_set():
            body = t("[warning] Download cancelled.[/warning]")
        elif reason:
            body = f"[warning]{escape(reason)}[/warning]"
        else:
            body = (t("[warning]Download failed.[/warning]\n[muted]Grab it manually:[/muted]\n{page_url}", page_url=escape(page_url)))
        console.print(theme.report(self.source, f"[bold]{escape(name)}[/bold]\n\n{body}"))
        console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
        wait_key()
        return PickOutcome("next" if dest else "back")

    def background_fetch(self, result, folder: str) -> BackgroundFetch:
        from torrent_finder.downloads import DirectDownloadError
        page_url = result.get("page_url") or ""
        key = self._key(result) or page_url

        def fetch(cancel_event, progress, note):
            url = self._resolve(result, cancel_event)
            if cancel_event.is_set():
                return []
            if not url:
                raise DirectDownloadError(t("Couldn't resolve the download link (site unreachable, its pages "
                                            "changed, or no single file to pick). Grab it manually: {url}", url=page_url))
            dest = self._download(url, result, folder, cancel_event, progress)
            if dest or cancel_event.is_set():
                return _paths(dest)
            raise DirectDownloadError(t("Download failed. Grab it manually: {url}", url=page_url))
        return BackgroundFetch(result.get("name") or key, key, folder, fetch)

    def batch_item(self, result, *, download_dir, cancel_event, set_status) -> BatchItemOutcome:
        # Direct download, not a client handoff (mirrors Madokami's batch path).
        url = self._resolve(result, cancel_event)
        if not url:
            return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "")

        def _on_progress(done, total):
            size = (f"{done / 1048576:.1f}/{total / 1048576:.1f} MB"  # i18n: ignore — stable identity, source/tool data or public English value
                    if total else f"{done / 1048576:.1f} MB")  # i18n: ignore — stable identity, source/tool data or public English value
            set_status(size)

        from torrent_finder.downloads import DirectDownloadError
        try:
            saved, reason = self._download(url, result, download_dir, cancel_event, _on_progress), ""
        except DirectDownloadError as error:
            saved, reason = None, str(error)
        if saved:
            return BatchItemOutcome(ok=True, saved_direct=True)
        return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "", note=reason)


class LibgenAcquisition(BookAcquisition):
    """Libgen: the link is keyed and looked up on its mirrors in turn."""

    source = "Libgen"  # i18n: ignore — source identity

    def _key(self, result) -> str:
        return result.get("lg_md5") or ""

    def _resolve(self, result, cancel_event=None) -> str | None:
        from torrent_finder import libgen
        return libgen.resolve_download_url(self._key(result), cancel_event=cancel_event)

    def _download(self, url, result, folder, cancel_event, progress_cb) -> str | None:
        from torrent_finder import libgen
        return libgen.download_file(url, folder, f"libgen-{self._key(result)[:8]}.{result.get('lg_ext') or 'bin'}",
                                    cancel_event=cancel_event, progress_cb=progress_cb)


class OpenBookAcquisition(BookAcquisition):
    """Project Gutenberg's and the Internet Archive's books (``open_books``)."""

    def __init__(self, source: str) -> None:
        self.source = source

    def _key(self, result) -> str:
        return result.get("info_hash") or ""  # names the book and its format

    def _resolve(self, result, cancel_event=None) -> str | None:
        from torrent_finder import open_books
        return open_books.download_url(result)

    def _download(self, url, result, folder, cancel_event, progress_cb) -> str | None:
        from torrent_finder import open_books
        return open_books.download_file(url, folder, result.get("book_file") or "book",
                                        cancel_event=cancel_event, progress_cb=progress_cb)


class ArchiveAcquisition(OpenBookAcquisition):
    """Internet Archive files: books, and films (``open_films``)."""

    def _resolve(self, result, cancel_event=None):
        if not result.get("film_file"):
            return super()._resolve(result, cancel_event)
        from torrent_finder import open_films
        return open_films.film_files(result.get("ia_item") or "")

    def _download(self, url, result, folder, cancel_event, progress_cb):
        if not result.get("film_file"):
            return super()._download(url, result, folder, cancel_event, progress_cb)
        from torrent_finder import open_films
        return open_films.download(url, folder, result["film_file"], cancel_event, progress_cb)

    def background_fetch(self, result, folder: str) -> BackgroundFetch:
        fetch = super().background_fetch(result, folder)
        fetch.provider_slug = "movies" if result.get("film_file") else ""
        return fetch


class FDroidAcquisition:
    """F-Droid: official repository APKs — no magnet, no login.

    A pick resolves the repository's suggested version and downloads that APK
    from f-droid.org with a transfer bar; Esc aborts mid-file. The done panel
    names the package and version, and links F-Droid's PGP signature.
    """

    style = "direct-download"
    has_magnet = False

    def magnet(self, result) -> str | None:
        return None

    def pick(self, result) -> PickOutcome:
        import os
        from torrent_finder import fdroid
        from torrent_finder.constants import get_download_dir
        from torrent_finder.utils import start_esc_listener
        from rich.progress import (
            BarColumn, DownloadColumn, Progress, TextColumn, TimeRemainingColumn,
            TransferSpeedColumn,
        )

        name = result.get("name", "Unknown")
        package = result.get("fd_package") or ""
        page_url = result.get("page_url", "")

        from torrent_finder.ui.prompts import download_dir_ready
        if not download_dir_ready():
            return PickOutcome("back")
        if _background_on():  # the version is found in the job too
            return _background_pick(name, [self.background_fetch(result, get_download_dir())], "F-Droid", result)  # i18n: ignore — source identity
        _background_tip()

        apk, cancelled = _wait_with_esc(t("Finding the current version on F-Droid…"), fdroid.suggested_apk, package)
        if cancelled:
            return PickOutcome("back")
        if not apk:
            console.print(theme.report("F-Droid", t("[bold]{name}[/bold]\n\n[warning]Couldn't find a version to download[/warning] (F-Droid unreachable or no suggested version).\n[muted]Open the package page instead:[/muted]\n{page_url}", name=escape(name), page_url=escape(page_url)), tone=theme.WARN))
            console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
            wait_key()
            return PickOutcome("back")
        url, version, builds = apk

        cancel_event = threading.Event()
        stop_listener = start_esc_listener(cancel_event)
        progress = Progress(
            TextColumn("{task.description}", style="accent", markup=False),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
        )
        console.print(t("[info]Downloading from F-Droid — press Esc to stop.[/info]"))
        try:
            with progress:
                task = progress.add_task(url.rsplit("/", 1)[-1], total=None)

                def _on_progress(done: int, total: int | None) -> None:
                    progress.update(task, completed=done, total=total)

                dest = fdroid.download_apk(url, get_download_dir(), cancel_event=cancel_event,
                                           progress_cb=_on_progress)
        finally:
            stop_listener.set()

        if dest:
            body = (t("[success]✓ Saved to {value}[/success]\n[dim]{value2}[/dim]\n\nPackage {package}, version {value3}, from f-droid.org.\n", value=escape(get_download_dir()), value2=escape(os.path.basename(dest)), package=escape(package), value3=escape(version or '?'))
                    + (t("[warning]This version has {builds} builds, usually one per CPU type; this is the one F-Droid suggests (most phones). For another device type, use the F-Droid app or the package page: {page_url}[/warning]\n", builds=builds, page_url=escape(page_url)) if builds > 1 else "")
                    +
                    t("[dim]Android checks the APK's signature when you install it. F-Droid's PGP signature: {url}.asc[/dim]", url=escape(url)))
        elif cancel_event.is_set():
            body = t("[warning] Download cancelled.[/warning]")
        else:
            body = (t("[warning]Download failed.[/warning]\n[muted]Get it from the package page:[/muted]\n{page_url}", page_url=escape(page_url)))
        console.print(theme.report("F-Droid", f"[bold]{escape(name)}[/bold]\n\n{body}"))
        console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
        wait_key()
        return PickOutcome("next" if dest else "back")

    def background_fetch(self, result, folder: str) -> BackgroundFetch:
        from torrent_finder import fdroid
        from torrent_finder.downloads import DirectDownloadError
        package = result.get("fd_package") or ""
        page_url = result.get("page_url") or ""

        def fetch(cancel_event, progress, note):
            apk = fdroid.suggested_apk(package)
            if cancel_event.is_set():
                return []
            if not apk:
                raise DirectDownloadError(t("Couldn't find a version to download (F-Droid unreachable or no "
                                            "suggested version). Open the package page instead: {url}", url=page_url))
            url, version, builds = apk
            note(t("Package {package}, version {version}, from f-droid.org.", package=package, version=version or "?"))
            if builds > 1:
                note(t("This version has {builds} builds, usually one per CPU type; this is the one F-Droid "
                       "suggests (most phones). For another device type: {url}", builds=builds, url=page_url))
            dest = fdroid.download_apk(url, folder, cancel_event=cancel_event, progress_cb=progress)
            if dest or cancel_event.is_set():
                return [dest] if dest else []
            raise DirectDownloadError(t("Download failed. Get it from the package page: {url}", url=page_url))
        return BackgroundFetch(result.get("name") or package, package, folder, fetch)

    def batch_item(self, result, *, download_dir, cancel_event, set_status) -> BatchItemOutcome:
        from torrent_finder import fdroid

        apk = fdroid.suggested_apk(result.get("fd_package") or "")
        if not apk:
            return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "")

        def _on_progress(done, total):
            size = (f"{done / 1048576:.1f}/{total / 1048576:.1f} MB"  # i18n: ignore — stable identity, source/tool data or public English value
                    if total else f"{done / 1048576:.1f} MB")  # i18n: ignore — stable identity, source/tool data or public English value
            set_status(size)

        if fdroid.download_apk(apk[0], download_dir, cancel_event=cancel_event, progress_cb=_on_progress):
            return BatchItemOutcome(ok=True, saved_direct=True)
        return BatchItemOutcome(ok=False, manual_url=result.get("page_url") or "")


# The registry: one line per non-standard source. Anything absent acquires via
# magnet-direct (Apibay, Knaben, SolidTorrents, Nyaa, YTS, …).
_DEFAULT = MagnetDirect()
_BY_SOURCE = {
    "RuTracker": OldRuTrackerAcquisition(),
    "FitGirl": FitGirlAcquisition(),
    "Online-Fix": OnlineFixAcquisition(),
    "Madokami": MadokamiAcquisition(),
    "Libgen": LibgenAcquisition(),
    "Project Gutenberg": OpenBookAcquisition("Project Gutenberg"),  # i18n: ignore — source identity (open_books.GUTENBERG)
    "Internet Archive": ArchiveAcquisition("Internet Archive"),  # i18n: ignore — source identity (open_books.ARCHIVE)
    "F-Droid": FDroidAcquisition(),
    "Jackett/Prowlarr": TorznabAcquisition(),  # i18n: ignore — source identity (torznab.SOURCE)
}


def for_result(result):
    """The acquisition adapter for one result, chosen by its ``source``."""
    return _BY_SOURCE.get(result.get("source") or "", _DEFAULT)


def batch_download_dir(result, selection, download_dir: str) -> str:
    """Where one batch item is saved: Madokami files are grouped like a pick's
    (``madokami.download_folders``) across the selected Madokami files."""
    from torrent_finder import madokami

    files = [r.get("mdk_path") for r in selection if madokami.is_file_path(r.get("mdk_path") or "")]
    return madokami.download_folders(files, download_dir).get(result.get("mdk_path"), download_dir)


def magnet_for(result) -> str | None:
    """Magnet URI for a result, or None when its style has none.

    Lazy-resolve sources hit the network here. Used by batch handoff,
    copy-magnets, and batch-aria2.
    """
    return for_result(result).magnet(result)
