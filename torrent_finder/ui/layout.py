"""Shared helpers for terminal-width-aware UI rendering."""

import re

from rich.cells import cell_len, chop_cells

# i18n: converted


def ellipsize_cells(value: object, width: int) -> str:
    """Crop *value* to a terminal-cell width, appending an ellipsis."""
    text = str(value)
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    if width == 1:
        return "…"
    return chop_cells(text, width - 1)[0] + "…"


# Terminal escape sequences (a title change, a cursor move), then any other control character.
_CONTROLS = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0e-\x1f\x7f-\x9f]")


def one_line(value: object) -> str:
    """A name from a source as one plain row: line breaks and tabs become spaces, escape codes go."""
    return re.sub(r"[\t-\r]+", " ", _CONTROLS.sub("", str(value))).strip()


def marquee_cells(text: str, width: int, tick: int, sep: str = "   •   ") -> str:
    """Return a scrolling window bounded by terminal cells, not code points."""
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    period = len(text) + len(sep)
    offset = tick % period
    repeated = text + sep + text + sep
    return chop_cells(repeated[offset:], width)[0]
