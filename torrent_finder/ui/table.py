"""Interactive table selection UI for torrent results."""

# i18n: converted
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

import readchar
from rich.cells import cell_len
from rich.console import Group
from rich.live import Live
from rich.table import Table
from rich.text import Text

from torrent_finder.constants import RESULTS_PER_PAGE, console
from torrent_finder.i18n import N_, t, tn, current as current_language
from torrent_finder.ui import chrome as frames, theme
from torrent_finder.ui.layout import ellipsize_cells, marquee_cells, one_line
from torrent_finder.utils import format_size, leech_style, open_in_browser, seed_style
from torrent_finder.result_view import match_mode_label, sort_label, result_indices, timestamp
from torrent_finder.ui.result_filters import refine_results
from torrent_finder.result_details import detail_lines, release_tags, tag_label, tag_matches
from torrent_finder.providers.combined_provider import result_identity


# Marquee timing for the selected-row name
_MARQUEE_DWELL_S = 1.0
_MARQUEE_RATE = 6           # chars/sec
_TICK_INTERVAL_S = 0.12


def _source_label(item: dict) -> str:
    source = str(item.get("source") or t("Unknown"))
    return f"{source}*" if item.get("apibay_cached_at") else source


def _result_name(item: dict) -> str:
    """Draw library folder labels without changing names saved in result rows."""
    if item.get("mdk_path"):
        from torrent_finder.madokami import localized_display_name
        return localized_display_name(item["mdk_path"])
    return one_line(item.get("name", t("Unknown")))


def _provider_label(item: dict) -> str:
    label = str(item.get("provider_label", ""))
    return t(label)


@dataclass(frozen=True)
class _TableLayout:
    mode: str
    name_width: int
    source: bool
    from_work: bool
    size: bool
    seeds: bool
    leeches: bool
    provider: bool = False
    age: bool = False
    # Cells a narrowed name column gives back: an empty last column keeps the
    # table (and so its caption: the rule, notices and keys) the window's width.
    filler: int = 0


# Borderless columns: widths in cells. Rich pads every cell by one, so
# neighbouring cells are two apart and the table edges carry one cell each:
# with the gutter's own space the left margin is two cells, and the right
# margin reserves two (the edge cell plus one).
_GUTTER_W, _SOURCE_W, _PROVIDER_W, _FROM_W = 3, 9, 14, 12
_SIZE_W, _SEEDS_W, _LEECHES_W, _AGE_W = 9, 6, 7, 4
_RIGHT_MARGIN = 3


def _column_widths() -> dict[str, int]:
    """Measure translated headers at render time, including after a language switch."""
    return {header: max(minimum, cell_len(t(header))) for header, minimum in (
        (N_("Source"), _SOURCE_W), (N_("Provider"), _PROVIDER_W), (N_("From"), _FROM_W),
        (N_("Size"), _SIZE_W), (N_("Seeds"), _SEEDS_W), (N_("Leeches"), _LEECHES_W),
        (N_("Age"), _AGE_W),
    )}


def _fixed(*widths: int) -> int:
    """Cells used by the given fixed columns, the name's padding and the right margin."""
    return sum(widths) + 2 * len(widths) + _RIGHT_MARGIN


def _lead_width(digits: int) -> int:
    """The first column: a space, cursor bar, check mark, a space, the row number."""
    return _GUTTER_W + 1 + digits


def _index_digits(indexes) -> int:
    return len(str(max(indexes))) if indexes else 1


_NAME_MIN = 60  # a name column no narrower than this, however short the page's names


def _table_layout(width: int, show_from: bool, show_provider: bool = False,
                  show_age: bool = False, digits: int = 2, longest: int = 0) -> _TableLayout:
    """Choose progressively smaller result columns for the terminal width.

    With the page's *longest* name, a wide window's name column is only as
    wide as that name needs, so size and seeds stay next to the names
    instead of across the window.
    """
    lead = _lead_width(digits)
    widths = _column_widths()
    full = [lead, widths["Source"], widths["Size"], widths["Seeds"], widths["Leeches"]]
    if show_provider:
        full.append(widths["Provider"])
    if show_from:
        full.append(widths["From"])
    if show_age:
        full.append(widths["Age"])
    if width - _fixed(*full) >= 36:
        room = width - _fixed(*full)
        name = min(room, max(_NAME_MIN, longest + 2)) if longest else room
        filler = room - name if room - name >= 3 else 0
        name = room - filler
        return _TableLayout("full", name, True, show_from, True, True, True, show_provider, show_age, filler)
    medium = _fixed(lead, widths["Source"], widths["Size"], widths["Seeds"])
    if width - medium >= 29:
        return _TableLayout("medium", width - medium, True, False, True, True, False)
    compact = _fixed(lead, widths["Seeds"])
    if width - compact >= 25:
        return _TableLayout("compact", width - compact, False, False, False, True, False)
    return _TableLayout(
        "minimal", max(8, width - _RIGHT_MARGIN - lead - 2), False, False, False, False, False
    )


def _page_layout(rows: list[dict], width: int, show_from: bool, indexes=()) -> _TableLayout:
    """The layout build_table draws for these rows; marquee and detail scrolling share it.

    *indexes* are the row numbers the page shows; they set the number column's width.
    """
    longest = max((cell_len(_result_name(r)) + (cell_len(t(r["provider_label"])) + 3 if r.get("provider_label") else 0)
                   for r in rows), default=0)
    return _table_layout(width, show_from, any(r.get("provider_slug") for r in rows),
                         any(timestamp(r.get("uploaded_at")) for r in rows), _index_digits(indexes), longest)


def _pack(parts: list[str], width: int) -> list[str]:
    """Join *parts* with " · " into lines of *width* cells.

    Parts stay whole when they fit; a part longer than a line is wrapped on its
    own lines, so every returned line fits and line counts match the screen.
    """
    lines: list[str] = []
    for part in parts:
        if lines and cell_len(lines[-1]) + 3 + cell_len(part) <= width:
            lines[-1] += " · " + part
        elif cell_len(part) <= width:
            lines.append(part)
        else:
            lines.extend(line.plain for line in Text(part).wrap(console, max(1, width), overflow="fold"))
    return lines


def _rows() -> int:
    """Rows the results screen may use: the window less the Athanor chrome."""
    return theme.view_height(console.size.height, console.size.width)


def _tiny() -> bool:
    """Windows under 16 rows keep one header line and one line of details."""
    return _rows() < 16


def _age(uploaded: int, now: float | None = None) -> str:
    """Compact upload age: 5h, 3d, 2w, 7mo, 1y; empty when unknown."""
    if not uploaded:
        return ""
    seconds = max(0, (now if now is not None else time.time()) - uploaded)
    hours = seconds / 3600
    if hours < 24:
        return t("{n}h", n=max(1, int(hours)), ctx="age")
    days = hours / 24
    if days < 14:
        return t("{n}d", n=int(days), ctx="age")
    if days < 60:
        return t("{n}w", n=int(days // 7), ctx="age")
    if days < 730:
        return t("{n}mo", n=int(days // 30), ctx="age")
    return t("{n}y", n=int(days // 365), ctx="age")


def _tags_line(name: str, preferred, room: int) -> "Text | None":
    """``Tags: 1080p ✓ · WEB-DL · H.264 · group FLUX``: release tags, those a preferred preset asks for ticked."""
    tags = release_tags(name)
    if not tags:
        return None
    line = Text(theme.MARGIN, no_wrap=True, overflow="ellipsis")
    line.append(t("Tags: "), style=theme.MUTED)
    for index, tag in enumerate(tags):
        if index:
            line.append(" · ", style=theme.MUTED)
        if tag_matches(tag, preferred):
            line.append(f"{tag_label(tag)} {theme.CHECK}", style=theme.GOOD)
        else:
            line.append(tag_label(tag))
    if cell_len(line.plain) > room + cell_len(theme.MARGIN):
        line.truncate(room + cell_len(theme.MARGIN), overflow="ellipsis")
    return line


def _selected_metadata(
    results: list[dict], selected_idx: int, layout: _TableLayout, show_from: bool, describe=None,
) -> Text:
    """Render metadata hidden by the active column layout for the selected row.

    *describe* gives the row's ranking reason and the preferred presets it
    matches (see ``result_view.ranking_notes``): the reason joins the
    metadata as "Ranked:", the presets tick the matching release tags.
    """
    details = Text()
    if not (0 <= selected_idx < len(results)):
        return details

    item = results[selected_idx]
    room = theme.inner_width(console.size.width)
    reason, preferred = describe(item) if describe else ("", ())
    parts: list[str] = []
    origin: list[str] = []
    if item.get("provider_label"):
        origin = [t("Provider: {provider}", provider=t(item["provider_label"])),
                  t("Source: {source}", source=_source_label(item))]
    uploaded = timestamp(item.get("uploaded_at"))
    parts.append(t("Uploaded: {date}", date=datetime.fromtimestamp(uploaded, timezone.utc).strftime("%Y-%m-%d")
                   if uploaded else t("unknown")))
    if not layout.source and not item.get("provider_label"):
        parts.append(t("Source: {source}", source=_source_label(item)))
    if item.get("source") == "Knaben" and item.get("knaben_tracker"):
        parts.append(t("Knaben tracker: {tracker}", tracker=item.get("knaben_tracker")))
    if show_from and not layout.from_work and item.get("from_work"):
        parts.append(t("From: {work}", work=item.get("from_work")))
    if not layout.size:
        parts.append(t("Size: {size}", size=format_size(int(item.get("size", 0) or 0))))
    if not layout.seeds:
        parts.append(t("Seeds: {count}", count=int(item.get("seeders", 0) or 0)))
    if not layout.leeches:
        parts.append(t("Leeches: {count}", count=int(item.get("leechers", 0) or 0)))
    if reason:
        parts.append(t("Ranked: {reason}", reason=reason))
    if _tiny():
        lines = [theme.labelled(ellipsize_cells(" · ".join(origin + parts), room), theme.MARGIN)]
    else:
        cap = _metadata_cap()
        origin_lines = [theme.labelled(line, theme.MARGIN) for line in (_pack(origin, room) if origin else [])]
        part_lines = [theme.labelled(line, theme.MARGIN) for line in _pack(parts, room)]
        tags = _tags_line(str(item.get("name", "")), preferred, room)
        # Tags give way first: hidden columns (size, seeds, leeches) matter more.
        room_for_tags = tags is not None and len(origin_lines) + len(part_lines) < cap
        lines = origin_lines + ([tags] if room_for_tags else []) + part_lines
        if len(lines) > cap:  # very long values (a long "From" title) stop at the cap
            lines = lines[:cap]
            last = lines[-1]
            if cell_len(last.plain) + 2 <= room + cell_len(theme.MARGIN):
                last.append(" …", style=theme.MUTED)
            else:
                last.truncate(room + cell_len(theme.MARGIN) - 1)
                last.append("…")
    for line in lines:
        details.append_text(line)
        details.append("\n")
    return details


def _metadata_cap() -> int:
    """Most metadata lines under the focused row, so results keep their rows."""
    return max(2, min(6, _rows() // 6))


def _wrapped_details(item, layout):
    width = max(8, console.size.width - 12) if layout.mode == "minimal" else layout.name_width
    return Text("\n".join(one_line(line) for line in detail_lines(item))).wrap(console, width)


def _detail_count():
    # Leave a line for the compact search-notice banner, including bookmarks.
    return max(2, min(8, _rows() // 4) - 1)


def _result_keys(total_pages: int, picked: "frozenset[int]", expanded: bool = False, *, full: bool = False,
                 empty: bool = False) -> str:
    """The results key bar as plain text (it contains "[/]"), most frequent keys first.

    An *empty* table names only what still works: refining, and going back.
    """
    if empty and not full:
        return t("f refine/sort • Esc back to the search")
    if expanded:
        return t("i close • {scroll} scroll details • b bookmark • Esc back", scroll="[/]")
    enter = tn("Enter download {n} selected", "Enter download {n} selected", len(picked)) if picked else t("Enter open")
    keys = t("↑/↓ navigate • Space select • {enter} • i details • f refine/sort • b bookmark", enter=enter)
    tail = " • " + t("a all • c clear")
    if total_pages > 1:
        tail += " • " + t("←/→ page")
    tail += " • " + t("Esc back")
    # Measure the rendered key bar: spacing is owned by the theme, and labels vary by language.
    if not full and len(theme.wrap_keys(theme.parse_footer(Text(keys + tail)).keys, console.size.width)) > 1:
        enter = t("Enter download {count}", count=len(picked)) if picked else t("Enter open")
        keys = t("↑/↓ move • Space pick • {enter} • i details • b save • f refine", enter=enter)
    return keys + tail


# Keys the results key bar has no room to name; the ? list shows them all.
RESULT_EXTRA_KEYS = (("←/→", N_("previous / next page")), ("0-9", N_("jump to a result number")),
                     ("Home/End", N_("first / last result")), ("PgUp/PgDn", N_("move a page of rows")),
                     ("d", N_("download the picked results")), ("n", N_("search notices and diagnostics")),
                     ("r", N_("retry failed sources")), ("m", N_("load more results")),
                     ("o", N_("open the same search in your browser: RuTracker's always, others when nothing was found")),
                     ("[/]", N_("scroll the details (with i)")), ("Esc", N_("back")), ("Ctrl+C", N_("back")))


def _table_caption(
    results: list[dict],
    selected_idx: int,
    layout: _TableLayout,
    show_from: bool,
    total_pages: int,
    picked: "frozenset[int]",
    expanded: bool = False,
    describe=None,
    announcement: str = "",
) -> Text:
    """Details for the focused row, then the key bar, under the left margin.

    *announcement* is Simple's notice line above the key bar (Athanor shows it
    on the message line instead).
    """
    width = console.size.width
    caption = Text(no_wrap=False, overflow="fold")
    tiny = _tiny()
    if not expanded and 0 <= selected_idx < len(results):
        if not tiny:  # the row itself shows the name; tiny windows keep rows instead
            name = ellipsize_cells(_result_name(results[selected_idx]),
                                   theme.inner_width(width))
            caption.append("\n" + theme.MARGIN + name + "\n", style="bold")
        caption.append_text(_selected_metadata(results, selected_idx, layout, show_from, describe))
    if not expanded and not tiny and any(item.get("apibay_cached_at") for item in results):
        room = theme.inner_width(width)
        legend = t("Apibay* = cached last-known-good results")
        if cell_len(legend) > room:  # one line, always: the row budget counts one
            legend = ellipsize_cells(t("Apibay* = cached results"), room)
        caption.append(theme.MARGIN + legend + "\n", style=theme.WARN)
    if announcement:  # set apart from the details by a row when the window has one
        caption.append("\n" if theme.roomy(_rows(), 20) else "")
        caption.append_text(frames.notice_line(announcement, width))
        caption.append("\n")
    if theme.roomy(_rows(), 20):  # short windows keep the row for results
        caption.append_text(theme.rule(width))
        caption.append("\n")
    segments = theme.parse_footer(Text(_result_keys(total_pages, picked, expanded, empty=not results))).keys
    caption.append_text(Text("\n").join(theme.wrap_keys(_shown_keys(segments, width, console.size.height), width)))
    return caption


def _shown_keys(segments: list, width: int, height: int) -> list:
    """The key bar as drawn, "? keys" included: two rows in a small window. The row budget measures the same."""
    segments = theme.with_help(segments, width)
    if theme.small_window(width, height):  # two rows of keys; ? lists the rest
        segments = theme.budget_keys(segments, width)
    return segments


def _notes_compact(note: str) -> bool:
    """Short windows or many notices: a count stands in for the notices themselves."""
    return _rows() < 28 or len(note.splitlines()) > 2


def _indented(text: str, width: int | None = None) -> str:
    """*text* wrapped to the window's inner width, every line behind the margin,
    so a long notice's second line does not start against the frame."""
    inner = theme.inner_width(width or console.size.width)
    lines = Text(text).wrap(console, max(8, inner))
    return "\n".join(theme.MARGIN + line.plain.rstrip() for line in lines)


def _note_preview(note: str, count: int | None = None) -> Text:
    """Keep partial-search notices from crowding results out of short windows.
    *count* is how many notices *note* holds (one may span several lines)."""
    count = len(note.splitlines()) if count is None else count
    if _notes_compact(note):
        return Text(theme.MARGIN + tn("{n} search notice — n to read", "{n} search notices — n to read", count),
                    style=theme.WARN, no_wrap=True, overflow="ellipsis")
    preview = Text(style=theme.WARN, overflow="fold")
    for line in note.splitlines():
        preview.append(_indented(line) + "\n")
    preview.append(theme.MARGIN + t("n: read search notices"))
    return preview


def _show_search_notices(notices) -> None:
    """Each notice in a list; Enter opens one's whole text (a short window clips descriptions)."""
    from rich.markup import escape
    from torrent_finder.ui.search_diagnostics import read_details
    from torrent_finder.ui.selector import SelectItem, arrow_select
    notices = notices.splitlines() if isinstance(notices, str) else list(notices)
    notices = [notice for notice in notices if notice.strip()]
    items = [SelectItem(notice.splitlines()[0].split(":", 1)[0], value=notice, description=escape(notice))
             for notice in notices]
    items.append(SelectItem(t("Back to results"), is_action=True))
    idx = 0
    while True:
        idx = arrow_select(items, title=t("Search notices"), start_index=idx,
                           footer=t("↑/↓ read notices • Enter whole text • Esc back to results"))
        if idx is None or items[idx].value is None:
            return
        read_details(items[idx].value, title=N_("Search notices"))


def _note_line_count(note: str, width: int) -> int:
    if not note:
        return 0
    return max(1, len(_note_preview(note).wrap(console, max(8, width))))


_PAGE_SAMPLE = 60  # rows measured to choose the page's size
_METADATA_LINES = {"full": 1, "medium": 1, "compact": 2, "minimal": 3}


def _details_lines(rows: list[dict], layout: _TableLayout, show_from: bool, describe=None) -> int:
    """The most lines the focused-row details take on this page: name plus metadata."""
    if _tiny():
        return 1  # one shortened metadata line, no name line
    most = 0
    for index in range(len(rows)):
        metadata = _selected_metadata(rows, index, layout, show_from, describe).plain.rstrip("\n")
        most = max(most, len(metadata.split("\n")) if metadata else 0)
    return 1 + most


def _visible_count(
    total: int, height: int, width: int, note: str, show_from: bool, show_provider: bool = False,
    heading: str = "", rows: list[dict] | None = None, indexes=(), describe=None, announcement: str = "",
    controls: bool = False,
) -> int:
    """Return rows that fit after the header, notices, details and key bar.

    With the page's *rows* (and their numbers in *indexes*) the details block
    is measured for the tallest row, so a long wrapped "From" or provider line
    never pushes the key bar off screen; without them it is estimated.
    """
    framed = theme.framed(width, height)  # the Athanor frame carries the header
    height = theme.view_height(height, width)
    tiny = height < 16
    if rows is not None:
        layout = _page_layout(rows, width, show_from, indexes)
        details = _details_lines(rows, layout, show_from, describe)
    else:
        layout = _table_layout(width, show_from, show_provider)
        details = 1 if tiny else 1 + _METADATA_LINES[layout.mode] + (2 if show_provider else 0)
    header = 0 if framed else 1 if tiny else len(theme.header_lines(
        heading or t("Results"), results_status(887, 1, 888, 87, 88, frozenset(range(888))), width))
    compact = not theme.roomy(height, 20) or framed
    keys = len(theme.wrap_keys(_shown_keys(theme.parse_footer(
        Text(_result_keys(2, frozenset(range(100))))).keys, width, height), width))
    # A session's controls line carries the notice count when the notices go compact.
    notes = 0 if controls and note and _notes_compact(note) else _note_line_count(note, width)
    chrome = (
        header + (0 if compact else 1)       # header lines, spacer
        + 1 + notes                          # view status, notices
        + (1 if controls else 0)             # a search session's diagnostics/retry/more line
        + 1                                  # table header row
        + (0 if tiny else 1) + details       # spacer, name and metadata
        + (0 if tiny else 1) + (0 if compact else 1) + keys  # cached note, spacer, keys
        + ((2 if not compact else 1) if announcement else 0)  # Simple's notice line and its spacer
    )
    available = max(1, height - chrome)
    return min(total, available)


def build_table(
    results: list[dict],
    selected_idx: int,
    scroll_offset: int,
    visible_count: int,
    total: int,
    current_page: int = 0,
    total_pages: int = 1,
    global_offset: int = 0,
    tick: int = 0,
    picked: "frozenset[int]" = frozenset(),
    show_from: bool = False,
    original_indices: list[int] | None = None,
    expanded: bool = False,
    detail_offset: int = 0,
    describe=None,
    announcement: str = "",
    received: int = 0,
    failure: str = "",
) -> Table:
    """Build a borderless result table whose columns collapse by width."""
    width = console.size.width
    page_indexes = (original_indices if original_indices is not None
                    else range(global_offset, global_offset + max(total, 1)))
    digits = _index_digits(page_indexes)
    layout = _page_layout(results, width, show_from, page_indexes)
    widths = _column_widths()
    end_idx = min(scroll_offset + visible_count, total)
    table = Table(
        box=None,
        show_edge=False,
        # The layout counts a cell of padding on both sides of every column, the outer ones too.
        # Rich before 15 padded the edges whatever pad_edge said; 15 honours it, so ask for it.
        pad_edge=True,
        padding=(0, 1),
        header_style=theme.SECTION,
        show_lines=False,
        width=width - 1 if layout.mode == "minimal" else None,
        caption=_table_caption(
            results, selected_idx, layout, show_from, total_pages, picked, expanded, describe, announcement
        ),
        caption_justify="left",
    )
    if not total:
        # *received* results that the refinement hides, none came back, or some
        # or all sources couldn't be searched (*failure* is the line saying why,
        # from empty_reason_line: "no results" would be wrong).
        if received:
            why = t("Nothing to show: the refinement hides every result. f changes it.")
        elif failure:
            why = failure
        else:
            why = t("No results came back for this search. Esc goes back to edit it.")
        notice = Text("\n" + _indented(why, width) + "\n", style=theme.WARN)
        notice.append_text(table.caption)
        table.caption = notice
        table.show_header = False  # column names over no rows say nothing

    if layout.mode == "minimal":
        table.add_column("  " + t("Result"), no_wrap=not expanded,  # over the rows, past their cursor
                         overflow="fold" if expanded else "ellipsis")
    else:
        table.add_column("#", justify="right", width=_lead_width(digits), no_wrap=True)
        if layout.source:
            table.add_column(t("Source"), width=widths["Source"], no_wrap=True, overflow="ellipsis")
        if layout.provider:
            table.add_column(t("Provider"), width=widths["Provider"], no_wrap=True, overflow="ellipsis")
        if layout.from_work:
            table.add_column(t("From"), width=widths["From"], no_wrap=True, overflow="ellipsis")
        table.add_column(t("Name"), width=layout.name_width, no_wrap=not expanded)
        if layout.size:
            table.add_column(t("Size"), justify="right", width=widths["Size"], no_wrap=True)
        if layout.seeds:
            table.add_column(t("Seeds"), justify="right", width=widths["Seeds"], no_wrap=True)
        if layout.leeches:
            table.add_column(t("Leeches"), justify="right", width=widths["Leeches"], no_wrap=True)
        if layout.age:
            table.add_column(t("Age"), justify="right", style=theme.MUTED, width=widths["Age"], no_wrap=True)
        if layout.filler:
            table.add_column("", width=layout.filler - 2, no_wrap=True)  # its padding takes the other two

    now = time.time()
    for visible_idx, item in enumerate(results[scroll_offset:end_idx]):
        index = scroll_offset + visible_idx
        global_index = original_indices[index] if original_indices is not None else global_offset + index
        seeds = int(item.get("seeders", 0) or 0)
        leeches = int(item.get("leechers", 0) or 0)
        size = int(item.get("size", 0) or 0)
        name = _result_name(item)
        if item.get("provider_label") and not layout.provider:
            name = f"{t(item['provider_label'])} · {name}"
        is_selected = index == selected_idx
        checked = global_index in picked

        display_name = (
            marquee_cells(name, layout.name_width, tick)
            if is_selected and cell_len(name) > layout.name_width
            else ellipsize_cells(name, layout.name_width)
        )
        lead = Text(" ")
        lead.append(theme.CURSOR if is_selected else " ", style=theme.ACCENT)
        lead.append(theme.CHECK if checked else " ", style=theme.GOOD)
        lead.append(f" {global_index:>{digits}}")

        name_cell = Text(display_name)
        if expanded and is_selected:
            lines = _wrapped_details(item, layout)
            count = _detail_count()
            offset = min(detail_offset, max(0, len(lines) - count))
            name_cell.append("\n" + t("Details {start}-{end}/{total} ({scroll})", start=offset + 1,
                                      end=min(len(lines), offset + count), total=len(lines), scroll="[/]"),
                             style=theme.ACCENT)
            for line in lines[offset:offset + count]:
                name_cell.append("\n")
                name_cell.append(line)
        row_style = theme.FOCUS if is_selected else ""
        if is_selected and theme.FILL_FOCUS:
            row_style += f" on {theme.FILL}"  # i18n: ignore — Rich style syntax
        seed_text = Text(str(seeds), style=seed_style(seeds))
        leech_text = Text(str(leeches), style=leech_style(leeches))

        if layout.mode == "minimal":
            result_cell = Text()
            result_cell.append_text(lead)
            result_cell.append("  ")
            result_cell.append_text(name_cell)
            table.add_row(result_cell, style=row_style)
            continue

        cells: list[object] = [lead]
        if layout.source:  # provenance, not the thing chosen: steel unless focused
            cells.append(Text(_source_label(item), style="" if is_selected else theme.MUTED))
        if layout.provider:
            cells.append(Text(_provider_label(item)))
        if layout.from_work:
            cells.append(Text(str(item.get("from_work", "") or "")))
        cells.append(name_cell)
        if layout.size:
            cells.append(format_size(size))
        if layout.seeds:
            cells.append(seed_text)
        if layout.leeches:
            cells.append(leech_text)
        if layout.age:
            cells.append(ellipsize_cells(_age(timestamp(item.get("uploaded_at")), now), widths["Age"]))
        if layout.filler:
            cells.append("")
        table.add_row(*cells, style=row_style)

    return table


@dataclass(frozen=True)
class EmptySearch:
    """Why a search came back with no rows.

    *kind* is "" when "no results" is simply true (there are rows, no session,
    or every source that ran answered), "failed" when no source answered,
    "partial" when some failed and the rest found nothing, and "stopped" when
    the user ended the search before every source answered. *reasons* are the
    failures as search notices, each naming its source; *failed* counts the
    sources that couldn't be searched; *links* are the same searches on the
    sites that refused the app, or may have more than it lists, which **o** opens.
    """
    kind: str = ""
    reasons: tuple = ()
    failed: int = 0
    links: tuple = ()


_ANSWERED = frozenset({"results", "empty", "filtered"})
_NOT_RUN = frozenset({"off", "auto", "skipped", "pending", "searching"})
_REASONS_SHOWN = 2  # the table's line; n lists every notice


def empty_search(results) -> EmptySearch:
    """How the empty results screen explains *results* (see EmptySearch)."""
    session = getattr(results, "session", None)
    if results or session is None:
        return EmptySearch()
    ran = [d for d in session.diagnostics if d.status not in _NOT_RUN]
    failed = [d for d in ran if d.status not in _ANSWERED]
    pages = sorted((d for d in [*failed, *ran] if d.browse_url), key=lambda d: not d.is_listing)  # the title itself first
    links = tuple(dict.fromkeys(d.browse_url for d in pages))
    if not failed:
        return EmptySearch(links=links)
    if getattr(session, "stopped_by_user", False) and any(d.status == "interrupted" for d in failed):
        return EmptySearch("stopped")
    reasons = tuple(dict.fromkeys(d.notice() for d in failed if d.message))
    sources = len({(d.provider, d.engine) for d in failed})
    return EmptySearch("partial" if any(d.status in _ANSWERED for d in ran) else "failed", reasons, sources,
                       links)


def site_links(results) -> tuple:
    """The searches **o** opens in the browser. With results, only those of sites
    the app gets just a part of; without any, every one EmptySearch names."""
    session = getattr(results, "session", None)
    if not results or session is None:
        return empty_search(results).links
    return tuple(dict.fromkeys(d.browse_url for d in session.diagnostics if d.partial and d.browse_url))


def empty_reason_line(outcome: EmptySearch) -> str:
    """The table's line for an empty search that *outcome* explains ("" when "no results" is true)."""
    shown = " ".join(outcome.reasons[:_REASONS_SHOWN])
    if len(outcome.reasons) > _REASONS_SHOWN:
        shown += " " + tn("(+{n} more: n lists them)", "(+{n} more: n lists them)",
                          len(outcome.reasons) - _REASONS_SHOWN)
    if outcome.kind == "failed":
        return t("No source answered, so nothing came back: {reason}", reason=shown or t("No source answered."))
    if outcome.kind == "partial":
        return tn("Nothing found by the sources that answered; {n} couldn't be searched: {reasons}",
                  "Nothing found by the sources that answered; {n} couldn't be searched: {reasons}",
                  outcome.failed, reasons=shown)
    if outcome.kind == "stopped":
        return t("You stopped the search before every source answered, so nothing came back. r searches the rest.")
    if outcome.links:
        sites = dict.fromkeys(urlsplit(link).netloc for link in outcome.links)
        return t("No results came back for this search. o opens it on {sites} in your browser; Esc goes back to edit it.",
                 sites=" / ".join(sites))
    return ""


def results_status(scroll_offset: int, visible_count: int, total: int, current_page: int,
                   total_pages: int, picked: "frozenset[int]", failed: bool = False, stopped: bool = False) -> str:
    """Header status: visible rows, page and picks; *failed* when no source
    answered, *stopped* when the user stopped the search first."""
    if not total:
        if stopped:
            return t("search stopped")
        return t("search failed") if failed else t("no matching results")
    end_idx = min(scroll_offset + visible_count, total)
    parts = [t("{start}–{end} of {total}", start=scroll_offset + 1, end=end_idx, total=total)]
    if total_pages > 1:
        parts.append(t("page {page}/{pages}", page=current_page + 1, pages=total_pages))
    if picked:
        parts.append(tn("{n} picked", "{n} picked", len(picked)))
    return " · ".join(parts)


def _pick_result(picked: set[int]) -> tuple:
    """Map the checkbox set to the selector's return shape.

    Exactly one checked collapses to the single-torrent path (so a lone pick
    keeps the full per-torrent download menu); two or more is a batch.
    """
    idxs = sorted(picked)
    return ("one", idxs[0]) if len(idxs) == 1 else ("many", idxs)


def _source_counts(rows: list[dict], most: int = 4) -> str:
    """``Apibay 3 · Knaben 3 · YTS 1``: rows per source in this view, the biggest first."""
    counts: dict[str, int] = {}
    for row in rows:
        label = _source_label(row)
        counts[label] = counts.get(label, 0) + 1
    ranked = sorted(counts.items(), key=lambda pair: -pair[1])
    text = " · ".join(f"{label} {count}" for label, count in ranked[:most])
    return text + (f" · +{len(ranked) - most}" if len(ranked) > most else "")


@dataclass
class ResultsViewState:
    """The workspace of one result set, including returns from download options."""
    query: str = ""
    mode: str = "contains"
    order: str | None = None
    focused: tuple | None = None
    checked: set[tuple] = field(default_factory=set)
    page: int = 0
    scroll: int = 0


def interactive_select(results: list[dict], note: str = "", *, initial_order: str = "relevance",
                       search_summary: str = "", on_bookmark=None, heading: str = "",
                       describe=None, view_state: ResultsViewState | None = None,
                       search_summary_label: str | None = None) -> "tuple | None":
    """Interactive torrent results table with multi-select.

    Navigate with arrows; Left/Right switch pages; type a number to jump.
    Space toggles a row's checkbox; ``a`` selects every result, ``c`` clears.
    ``note`` is the caller's own context shown above the table (a replay's
    explanation); the search's notices (``results.notices``) and which of
    several titles found nothing are added here, from the current results, each
    time the table opens or a retry or load-more refreshes them. Returns:
      - ``("one", global_idx)`` — Enter with nothing checked (open that row), or
        Enter/``d`` with exactly one checked;
      - ``("many", [global_idx, ...])`` — Enter/``d`` with two or more checked
        (batch hand-off);
      - ``None`` if cancelled (Esc).

    *describe* (``result_view.ranking_notes``) explains the focused row's
    place: its title match and the preferred presets it matches, shown under
    it while the order is Recommended. ``?`` lists every key.

    *search_summary* keeps the English sentinel; *search_summary_label* is
    its separately translated display text, supplied by the provider's caller.
    """
    workspace = view_state if view_state is not None else ResultsViewState()
    view_query, view_mode, view_order = workspace.query, workspace.mode, workspace.order or initial_order

    def notes():
        """The focused-row notes for the current order: the reason only means something for Recommended."""
        if describe is None:
            return None
        if view_order == "relevance":
            return describe
        return lambda row: ("", describe(row)[1])
    session = getattr(results, "session", None)  # its controls line is reserved in _fit_rows
    context = note

    def current_notices() -> list[str]:
        """The caller's context, the missing titles and the search's notices, each notice once."""
        from torrent_finder.result_view import missing_titles_note
        chunks = [*missing_titles_note(results).splitlines(), context, *getattr(results, "notices", ())]
        return list(dict.fromkeys(chunk for chunk in chunks if chunk and chunk.strip()))

    def current_note() -> str:
        return "\n".join(current_notices())

    note = current_note()
    view_indexes = result_indices(results, view_query, view_mode, view_order)
    all_results = [results[i] for i in view_indexes]
    view_revision = 0
    counts_revision = None
    source_counts = ""
    total_all = len(all_results)
    # Provenance "From" column: only when results came from more than one searched
    # title (multi-title search); redundant for a single query.
    show_from = len({r.get("from_work") for r in all_results if r.get("from_work")}) > 1
    show_provider = any(r.get("provider_slug") for r in all_results)
    # The Athanor message line while the table is open (Simple: a notice above the keys); without one, the
    # message waits for a screen that has it.
    from torrent_finder.ui import downloads as downloads_ui
    watched = downloads_ui.watch()
    announcement = frames.take_message() if frames.shows_message(console.size.width, console.size.height) else ""
    simple_notice = "" if theme.FRAMED else announcement

    def _page_size() -> int:
        """Results per page: as many as a tall window shows, never fewer than RESULTS_PER_PAGE."""
        return max(RESULTS_PER_PAGE, _visible_count(
            total_all, console.size.height, console.size.width, note, show_from, show_provider, heading=heading,
            rows=all_results[:_PAGE_SAMPLE], indexes=view_indexes[:_PAGE_SAMPLE], describe=notes(),
            announcement=simple_notice, controls=session is not None))

    per_page, paged_size = _page_size(), console.size
    total_pages = max(1, math.ceil(total_all / per_page))
    position = next((i for i, row in enumerate(all_results) if result_identity(row) == workspace.focused),
                    min(workspace.page * per_page, max(0, total_all - 1)))
    current_page, current = divmod(position, per_page)

    def page_results():
        start = current_page * per_page
        end = start + per_page
        return all_results[start:end]

    # Current selection index (local to the page)
    num_buffer = ""
    # Checkbox multi-select: global indexes the user has ticked. Persists across
    # page flips (it stores global indexes, not page-local ones).
    picked = {i for i in view_indexes if result_identity(results[i]) in workspace.checked}
    page_items = page_results()
    total = len(page_items)
    global_offset = current_page * per_page

    def _fit_rows() -> int:
        """Result rows that fit now, measuring this page's tallest details block."""
        return _visible_count(total, console.size.height, console.size.width, note, show_from,
                              show_provider, heading=heading, rows=page_items,
                              indexes=view_indexes[global_offset:global_offset + total], describe=notes(),
                              announcement=simple_notice, controls=session is not None)

    # The ticker thread draws the page too: it must never see half of a page change.
    page_lock = threading.RLock()

    def turn_to(position: int) -> None:
        """Move to the result at *position* in the view, on the page that holds it."""
        nonlocal current_page, current, page_items, total, global_offset, visible_count, scroll_offset
        with page_lock:
            left = current_page
            current_page, current = divmod(position, per_page)
            if current_page != left:
                scroll_offset = 0
            page_items = page_results()
            total = len(page_items)
            global_offset = current_page * per_page
            visible_count = _fit_rows()

    # Reserve room for the header, notices, details and key bar.
    visible_count = _fit_rows()

    scroll_offset = min(workspace.scroll, max(0, total - visible_count))
    scroll_offset = min(current, max(scroll_offset, current - visible_count + 1))
    expanded, detail_offset, saved_scroll = False, 0, 0
    opened = 0  # searches opened in the browser with o
    feedback, feedback_style = "", theme.WARN  # a one-line outcome; green when it worked

    # Marquee state shared with the ticker thread
    marquee_state = {
        "tick": 0,
        "cursor_changed_at": time.monotonic(),
    }
    stop_event = threading.Event()

    def framed(tbl):
        """The whole results screen: header, view line, notices, table, details, keys."""
        nonlocal counts_revision, source_counts
        empty = empty_search(results)
        status = results_status(current if expanded else scroll_offset, 1 if expanded else visible_count,
                                total, current_page, total_pages, frozenset(picked),
                                failed=empty.kind == "failed", stopped=empty.kind == "stopped")
        # The table names the failures it shows; the preview keeps the other notices.
        in_table = set(empty.reasons[:_REASONS_SHOWN])
        shown_notices = [notice for notice in current_notices() if notice not in in_table]
        note = "\n".join(shown_notices)
        if not theme.FRAMED:
            status = " · ".join(part for part in (downloads_ui.badge(), status) if part)
        width, full_height = console.size.width, console.size.height
        if frames.too_small(width, full_height):
            return Group(*frames.enlarge_notice(width, full_height))
        title = heading or t("Results")
        if theme.framed(width, full_height):
            parts: list[object] = []  # the frame's top edge names the screen
        elif _tiny():
            parts = [theme.header(title, status, width)]
        else:
            parts = list(theme.header_lines(title, status, width))
        if theme.roomy(_rows(), 20):
            parts += theme.frame_rule(width, full_height)
        order_label = sort_label(view_order)
        if view_order != "relevance":
            order_label = t("{order} (overrides preferences)", order=order_label)
        view_parts = [t("Sort: {order}", order=order_label)]
        if view_query:
            view_parts.append(f"{match_mode_label(view_mode)}: {view_query}")
        if search_summary and search_summary != "No presets":
            view_parts.append(search_summary_label if search_summary_label is not None else search_summary)
        if all_results:
            revision = (view_revision, current_language())
            if counts_revision != revision:
                source_counts = _source_counts(all_results)
                counts_revision = revision
            view_parts.append(t("Sources: {sources}", sources=source_counts))
        view_status = theme.labelled(" · ".join(view_parts), theme.MARGIN)
        if feedback:
            view_status = Text(theme.MARGIN + feedback, style=feedback_style, no_wrap=True, overflow="ellipsis")
        if session is not None:
            failures = sum(d.retryable for d in session.diagnostics)
            retry_label = t("r retry ({count})", count=failures) if failures else t("r retry")
            controls = Text(theme.MARGIN, no_wrap=True, overflow="ellipsis")
            keys = t("n diagnostics • {retry} • m more", retry=retry_label)
            links = site_links(results)
            if results and links:
                keys += " • " + t("o more on {site}", site=urlsplit(links[0]).netloc)
            elif links:  # the one thing left to do comes first
                keys = t("o open in your browser") + " • " + keys
            for i, segment in enumerate(theme.parse_footer(keys).keys):
                if i:
                    controls.append(theme.KEY_GAP)
                controls.append_text(segment)
            if not results and not feedback:
                line = {"failed": t("Search failed • n explains why"),
                        "partial": t("Search incomplete • n explains why"),
                        "stopped": t("Search stopped • n explains the search")}.get(
                            empty.kind, t("No results • n explains the search"))
                view_status = Text(theme.MARGIN + line, style=theme.WARN, no_wrap=True, overflow="ellipsis")
            if note and _notes_compact(note):  # no extra line: the count rides on the controls
                count = len(shown_notices)
                controls.append(theme.KEY_GAP)
                controls.append(tn("{n} search notice", "{n} search notices", count), style=theme.WARN)
            elif note:
                return frames.Framed(Group(*parts, view_status, controls, _note_preview(note, len(shown_notices)), tbl),
                                     title, status, announcement)
            return frames.Framed(Group(*parts, view_status, controls, tbl), title, status, announcement)
        if note:
            return frames.Framed(Group(*parts, view_status, _note_preview(note, len(shown_notices)), tbl),
                                 title, status, announcement)
        return frames.Framed(Group(*parts, view_status, tbl), title, status, announcement)

    # screen=True renders into the terminal's alternate-screen buffer — a fixed
    # viewport that never scrolls. Without it, Live updates (e.g. the marquee on
    # a long selected name) redraw on the scrolling main buffer and the bottom
    # caption flickers in and out. The flicker-free menu selector uses the same
    # alternate-screen trick.
    with Live(
        framed(build_table(
            page_items, current, current if expanded else scroll_offset, 1 if expanded else visible_count, total,
            current_page, total_pages, global_offset, tick=0,
            picked=frozenset(picked), show_from=show_from,
            original_indices=view_indexes[global_offset:global_offset + total],
            expanded=expanded, detail_offset=detail_offset, describe=notes(), announcement=simple_notice, received=len(results),
            failure=empty_reason_line(empty_search(results)),
        )),
        console=console,
        refresh_per_second=15,
        auto_refresh=False,  # the ticker/input redraw only when the frame changes
        transient=False,
        screen=True,
    ) as live:

        def ticker():
            nonlocal scroll_offset, visible_count, announcement, simple_notice
            last_tick = 0
            previous_size = console.size
            measured_key = None
            overflows = False
            while not stop_event.is_set():
                if stop_event.wait(_TICK_INTERVAL_S):
                    break

                with page_lock:
                    current_size = console.size
                    size_changed = current_size != previous_size
                    previous_size = current_size
                    cur = current

                    downloads_changed = downloads_ui.poll(watched)
                    old_notice = simple_notice
                    if (downloads_changed or size_changed) and frames.shows_message(*current_size):
                        announcement = frames.take_message() or announcement
                        simple_notice = "" if theme.FRAMED else announcement
                    if size_changed or simple_notice != old_notice:
                        visible_count = _fit_rows()
                        if cur < scroll_offset:
                            scroll_offset = cur
                        elif cur >= scroll_offset + visible_count:
                            scroll_offset = max(0, cur - visible_count + 1)

                    key = (view_revision, current_page, cur, current_size,
                           theme.current(), theme.FRAMED, current_language())
                    layout_changed = measured_key is not None and measured_key != key
                    if key != measured_key:
                        layout = _page_layout(page_items, current_size.width, show_from,
                                              view_indexes[global_offset:global_offset + total])
                        has_current = 0 <= cur < len(page_items)
                        name = _result_name(page_items[cur]) if has_current else ""
                        if has_current and show_provider and not layout.provider:
                            name = f"{_provider_label(page_items[cur])} · {name}"
                        overflows = cell_len(name) > layout.name_width
                        measured_key = key
                    tick_changed = False
                    new_tick = 0
                    if overflows:
                        elapsed = time.monotonic() - marquee_state["cursor_changed_at"]
                        if elapsed > _MARQUEE_DWELL_S:
                            new_tick = int(
                                (elapsed - _MARQUEE_DWELL_S) * _MARQUEE_RATE
                            )
                        tick_changed = new_tick != last_tick
                    elif last_tick:
                        tick_changed = True

                    if not size_changed and not tick_changed and not layout_changed and not downloads_changed:
                        continue
                    last_tick = new_tick
                    marquee_state["tick"] = new_tick
                    live.update(
                        framed(build_table(
                            page_items, cur, cur if expanded else scroll_offset, 1 if expanded else visible_count, total,
                            current_page, total_pages, global_offset, tick=new_tick,
                            picked=frozenset(picked), show_from=show_from,
                            original_indices=view_indexes[global_offset:global_offset + total],
                            expanded=expanded, detail_offset=detail_offset, describe=notes(), announcement=simple_notice, received=len(results),
                            failure=empty_reason_line(empty_search(results)),
                        )), refresh=True
                    )

        ticker_thread = threading.Thread(target=ticker, daemon=True)
        ticker_thread.start()

        try:
            while True:
                try:
                    key = readchar.readkey()
                except KeyboardInterrupt:
                    # Some terminals raise for Ctrl+C instead of returning
                    # the CTRL_C key code handled below.
                    return None
                if console.size != paged_size:  # resized since: the page holds what the window shows now
                    with page_lock:
                        paged_size, position = console.size, global_offset + current
                        per_page = _page_size()
                        total_pages = max(1, math.ceil(total_all / per_page))
                        turn_to(position)
                        scroll_offset = min(current, max(0, total - visible_count))
                prev_current = current
                prev_page = current_page

                if key == readchar.key.UP:
                    current = max(0, current - 1)
                    num_buffer = ""
                elif key == readchar.key.DOWN:
                    current = max(0, min(total - 1, current + 1))
                    num_buffer = ""
                elif key in (readchar.key.HOME, readchar.key.END, readchar.key.PAGE_UP, readchar.key.PAGE_DOWN):
                    position = global_offset + current
                    if key == readchar.key.HOME:
                        position = 0
                    elif key == readchar.key.END:
                        position = max(0, total_all - 1)
                    else:
                        step = max(1, visible_count)
                        position += step if key == readchar.key.PAGE_DOWN else -step
                        position = max(0, min(max(0, total_all - 1), position))
                    turn_to(position)
                    num_buffer = ""
                elif key == readchar.key.LEFT:
                    if current_page > 0:
                        turn_to((current_page - 1) * per_page)
                    num_buffer = ""
                elif key == readchar.key.RIGHT:
                    if current_page < total_pages - 1:
                        turn_to((current_page + 1) * per_page)
                    num_buffer = ""
                elif key == " ":
                    if not total:
                        continue
                    gi = view_indexes[global_offset + current]
                    if gi in picked:
                        picked.discard(gi)
                    else:
                        picked.add(gi)
                    num_buffer = ""
                elif key in ("a", "A"):
                    picked.update(view_indexes)
                    num_buffer = ""
                elif key in ("c", "C"):
                    picked.clear()
                    num_buffer = ""
                elif key in (readchar.key.ENTER, readchar.key.CR, readchar.key.LF):
                    if picked:
                        return _pick_result(picked)
                    if total:
                        return ("one", view_indexes[global_offset + current])
                elif key in ("i", "I") and total:
                    expanded = not expanded
                    detail_offset = 0
                    if expanded:
                        saved_scroll = scroll_offset
                        scroll_offset = current
                    else:
                        scroll_offset = saved_scroll
                elif key in ("[", "]") and expanded:
                    layout = _page_layout(page_items, console.size.width, show_from,
                                          view_indexes[global_offset:global_offset + total])
                    limit = max(0, len(_wrapped_details(page_items[current], layout)) - _detail_count())
                    detail_offset = min(limit, max(0, min(limit, detail_offset) + (1 if key == "]" else -1)))
                elif key in ("b", "B") and on_bookmark and total:
                    ids = sorted(picked) if picked else [view_indexes[global_offset + current]]
                    try:
                        feedback, feedback_style = theme.CHECK + " " + on_bookmark([results[i] for i in ids]), theme.GOOD
                    except (OSError, ValueError) as error:
                        feedback, feedback_style = t("Bookmark not saved: {error}", error=str(error)), theme.BAD
                elif key.lower() in ("n", "r", "m") and session is not None:
                    from torrent_finder.ui.search_diagnostics import diagnostics_menu, run_action
                    selected_id = result_identity(page_items[current]) if total else None
                    checked_ids = {result_identity(results[i]) for i in picked}
                    stop_event.set()
                    ticker_thread.join(timeout=1)
                    live.stop()
                    try:
                        action = (diagnostics_menu(session, current_notices())
                                  if key.lower() == "n" else "retry" if key.lower() == "r" else "more")
                        if action:
                            available = session.can_retry if action == "retry" else session.can_load_more
                            if available:
                                updated, error = run_action(session, action)
                                if updated is not None:
                                    old_count = len(results)
                                    results[:] = updated
                                    results.notices = updated.notices
                                    note = current_note()
                                    feedback = t("{added} added • {total} total • n: diagnostics",
                                                 added=len(results) - old_count, total=len(results))
                                    feedback_style = theme.GOOD
                                if error:
                                    feedback, feedback_style = error, theme.WARN
                            else:
                                feedback = t("No failed sources to retry") if action == "retry" else t("No more pages available • n: details")
                                feedback_style = theme.WARN
                    except KeyboardInterrupt:
                        pass
                    view_indexes = result_indices(results, view_query, view_mode, view_order)
                    all_results = [results[i] for i in view_indexes]
                    view_revision += 1
                    picked = {i for i in view_indexes if result_identity(results[i]) in checked_ids}
                    total_all = len(all_results)
                    show_from = len({r.get("from_work") for r in all_results if r.get("from_work")}) > 1
                    show_provider = any(r.get("provider_slug") for r in all_results)
                    per_page, paged_size = _page_size(), console.size
                    total_pages = max(1, math.ceil(total_all / per_page))
                    position = next((i for i, row in enumerate(all_results) if result_identity(row) == selected_id), 0)
                    turn_to(position)
                    scroll_offset = min(scroll_offset, max(0, total - visible_count))
                    num_buffer = ""
                    # These are identity-preserving changes, not a user move.
                    prev_page, prev_current = current_page, current
                    live.start()
                    stop_event.clear()
                    ticker_thread = threading.Thread(target=ticker, daemon=True)
                    ticker_thread.start()
                elif key in ("n", "N") and note:
                    stop_event.set()
                    ticker_thread.join(timeout=1)
                    live.stop()
                    try:
                        _show_search_notices(current_notices())
                    except KeyboardInterrupt:
                        pass
                    visible_count = _fit_rows()
                    live.start()
                    stop_event.clear()
                    ticker_thread = threading.Thread(target=ticker, daemon=True)
                    ticker_thread.start()
                elif key in ("o", "O") and site_links(results):
                    links = site_links(results)
                    link = links[opened % len(links)]  # several titles or sites: the next one each time
                    opened += 1
                    if open_in_browser(link):
                        feedback = (t("Opened search {n} of {total} in your browser; o opens the next.",
                                      n=(opened - 1) % len(links) + 1, total=len(links)) if len(links) > 1
                                    else t("Opened in your browser."))
                        feedback_style = theme.GOOD
                    else:
                        feedback, feedback_style = t("Could not open the browser. Open it yourself: {url}", url=link), theme.BAD
                elif key == "?":
                    num_buffer = ""
                    stop_event.set()
                    ticker_thread.join(timeout=1)
                    live.stop()
                    try:
                        from torrent_finder.ui.selector import show_keys
                        show_keys(Text(heading or t("Results")), Text(_result_keys(total_pages, frozenset(picked), full=True)),
                                  extra=tuple((key, t(action)) for key, action in RESULT_EXTRA_KEYS))
                    except KeyboardInterrupt:
                        pass
                    live.start()
                    stop_event.clear()
                    ticker_thread = threading.Thread(target=ticker, daemon=True)
                    ticker_thread.start()
                elif key in ("f", "F"):
                    num_buffer = ""
                    selected_id = result_identity(page_items[current]) if total else None
                    previous_refinement = (view_query, view_mode, view_order)
                    feedback = ""  # an older message would hide the new sort and filter
                    # Stop background redraws while the modal owns the terminal.
                    stop_event.set()
                    ticker_thread.join(timeout=1)
                    live.stop()
                    try:
                        view_query, view_mode, view_order = refine_results(view_query, view_mode, view_order)
                    except KeyboardInterrupt:
                        pass
                    view_indexes = result_indices(results, view_query, view_mode, view_order)
                    all_results = [results[i] for i in view_indexes]
                    view_revision += 1
                    cleared = len(picked.difference(view_indexes))
                    picked.intersection_update(view_indexes)
                    if cleared:
                        feedback = tn("{n} hidden selection cleared", "{n} hidden selections cleared", cleared)
                        feedback_style = theme.WARN
                    total_all = len(all_results)
                    per_page, paged_size = _page_size(), console.size
                    total_pages = max(1, math.ceil(total_all / per_page))
                    position = next((i for i, row in enumerate(all_results)
                                     if result_identity(row) == selected_id), 0)
                    turn_to(position)
                    if previous_refinement != (view_query, view_mode, view_order):
                        scroll_offset = 0
                    # Refining is not a cursor move: keep its feedback through the redraw.
                    prev_page, prev_current = current_page, current
                    marquee_state["tick"] = 0
                    marquee_state["cursor_changed_at"] = time.monotonic()
                    live.start()
                    stop_event.clear()
                    ticker_thread = threading.Thread(target=ticker, daemon=True)
                    ticker_thread.start()
                elif key in ("d", "D"):
                    if picked:
                        return _pick_result(picked)
                    num_buffer = ""
                elif key == readchar.key.ESC:
                    return None
                elif key in (readchar.key.CTRL_C,):
                    return None
                elif key.isdigit():
                    num_buffer += key
                    try:
                        if not any(str(i).startswith(num_buffer) for i in view_indexes):
                            num_buffer = key
                        original = int(num_buffer)
                        if original in view_indexes:
                            turn_to(view_indexes.index(original))
                    except ValueError:
                        num_buffer = ""
                else:
                    num_buffer = ""

                # A refined, retried or extended view may have no current row:
                # details stay open only while there is a row to show them for.
                current = min(current, max(0, total - 1))
                if expanded and not total:
                    expanded, detail_offset, scroll_offset = False, 0, 0

                # Keep cursor visible: adjust scroll_offset to follow current
                if current < scroll_offset:
                    scroll_offset = current
                elif current >= scroll_offset + visible_count:
                    scroll_offset = current - visible_count + 1

                # Reset marquee on selection or page change
                if current != prev_current or current_page != prev_page:
                    detail_offset = 0
                    feedback = ""
                    marquee_state["tick"] = 0
                    marquee_state["cursor_changed_at"] = time.monotonic()

                live.update(
                    framed(build_table(
                        page_items, current, current if expanded else scroll_offset, 1 if expanded else visible_count, total,
                        current_page, total_pages, global_offset,
                        tick=marquee_state["tick"],
                        picked=frozenset(picked), show_from=show_from,
                        original_indices=view_indexes[global_offset:global_offset + total],
                        expanded=expanded, detail_offset=detail_offset, describe=notes(), announcement=simple_notice, received=len(results),
                        failure=empty_reason_line(empty_search(results)),
                    )), refresh=True
                )
        finally:
            stop_event.set()
            ticker_thread.join(timeout=1)
            workspace.query, workspace.mode, workspace.order = view_query, view_mode, view_order
            workspace.focused = result_identity(page_items[current]) if total else None
            workspace.checked = {result_identity(results[i]) for i in picked}
            workspace.page, workspace.scroll = current_page, scroll_offset

    return None
