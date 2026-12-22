"""'Search by creator' interactive flow.

Opened from a creator-capable provider's source screen (choose how to search →
by director/studio/…). Walks the user through: name → disambiguation →
multi-select titles → torrent results → download, with Esc stepping back one
screen at every stage (and backing out past the name prompt returning to the
source screen). The shared torrent-results + download UI is supplied by the
caller as ``browse_fn`` so this flow reuses the same path as keyword search.
"""

# i18n: converted
import re
import threading
import time

import readchar
from rich.markup import escape

from torrent_finder.constants import console
from torrent_finder.creator_search import fan_out
from torrent_finder.i18n import t, tn
from torrent_finder.resolvers.failures import describe_error, incomplete_note, is_partial, stopped_note
from torrent_finder.search_errors import SearchError
from torrent_finder.state import add_history_entry, creator_history
from torrent_finder.stats import record_creator_search
from torrent_finder.ui.prompts import (PROMPT, _make_banner_panel, filter_menu,
                                      get_query_with_shortcut, input_screen)
from torrent_finder.ui import theme
from torrent_finder.ui.selector import SelectItem, arrow_select
from torrent_finder.utils import start_esc_listener, wait_key

_WORKS_PAGE = 100   # titles per page in the works picker (and the no-pagination threshold)


def _run_cancellable(fn, message: str, cancel: "threading.Event | None" = None):
    """Run ``fn()`` on a worker thread under a spinner; Esc aborts.

    Returns ``(cancelled, value)``. On Esc, ``cancelled`` is True and the
    abandoned worker is left to finish in the background (daemon thread).
    """
    out: dict = {}

    def work() -> None:
        try:
            out["v"] = fn()
        except SearchError as error:
            out["v"] = error
        except Exception:
            out["v"] = None
        finally:
            out["done"] = True

    cancel = cancel or threading.Event()
    threading.Thread(target=work, daemon=True).start()
    stop = start_esc_listener(cancel)
    try:
        with console.status(f"[accent]{escape(message)}[/accent]", spinner=theme.SPINNER):
            while not out.get("done") and not cancel.is_set():
                time.sleep(0.05)
    except KeyboardInterrupt:
        cancel.set()
    finally:
        stop.set()
    return (cancel.is_set(), out.get("v"))


def _reporting(fn, wording):
    """``fn`` with an unexpected error raised again as a SearchError worded by
    ``wording(error_text)``, so ``_run_cancellable`` hands it back and the
    screen says what went wrong instead of showing an empty result."""
    def run():
        try:
            return fn()
        except SearchError:
            raise
        except Exception as error:
            raise SearchError(wording(describe_error(error))) from error
    return run


def _lookup_failed(error) -> str:
    return t("The lookup failed with an unexpected error: {error}", error=error)


def _failure_text(failure, facet) -> str:
    """What to say when a creator lookup failed: the error's own words (the
    resolvers say why: rate limit, rejected key, …), else "couldn't reach"."""
    if isinstance(failure, SearchError) and str(failure):
        return str(failure)
    return t("Couldn't reach the {facet} lookup service (it may be temporarily down). Try again in a bit.",
             facet=t(facet.label).lower())


def _notice(msg: str) -> None:
    console.print(f"[warning] {escape(msg)}[/warning]")
    console.print("[muted]" + t("Press [key]any key[/key] to continue…") + "[/muted]")
    wait_key()


def _role_episode_note(role: str) -> str:
    """Return the episode qualifier of a creator role, or "".

    AniList writes partial-direction credits as e.g. "Director (eps 8, 10, 13-23)";
    this returns "eps 8, 10, 13-23" for those and "" for a whole-series role.
    """
    if not role:
        return ""
    m = re.search(r"\(([^)]*)\)", role)
    if not m:
        return ""
    inside = m.group(1).strip()
    return inside if re.search(r"\beps?\b", inside, re.I) else ""


def _pick_entity(entities, facet):
    """Disambiguate between candidate people/studios. Auto-picks a lone match.

    Returns the chosen Entity, or None to go back.
    """
    if len(entities) == 1:
        return entities[0]
    items = [SelectItem(label=e.name, value=e, description=escape(e.detail)) for e in entities]
    items.append(SelectItem(label=t("Back"), value="__back__", is_action=True))
    idx = arrow_select(
        items,
        title=t("Select {facet}", facet=t(facet.label).lower()),
        banner=_make_banner_panel(),
        footer=t("↑/↓ navigate  •  Enter select  •  Esc back"),
    )
    if idx is None:
        return None
    val = items[idx].value
    return None if val == "__back__" else val


def _works_select_prompt(works, entity, facet, preselected=None, page_no=1,
                         total_pages=None, has_prev=False, has_next=False, note=""):
    """Multi-select one page of titles. Nothing is checked by default.

    ``works`` is the current page's window; ``preselected`` is the set of titles
    checked across all pages (so checks survive page flips). Titles a creator only
    partly directed are flagged with ⚠ + the episode list. ``a``/``i``/``c`` act
    on the visible page; ``n``/``p`` move between pages. ``note`` says why the
    list may be missing titles (shown under the keys). Returns:
      - ``("confirm", {checked titles on this page})``,
      - ``("next", {checked …})`` / ``("prev", {checked …})`` for page moves,
      - ``("filters", {checked …})`` to open the filter menu (caller re-shows
        this page; checks are preserved),
      - ``None`` if cancelled (Esc / Back — leaves the works picker).
    """
    preselected = preselected or set()
    items: list[SelectItem] = []
    work_item_indexes: list[int] = []
    any_partial = False
    for w in works:
        episodes = _role_episode_note(w.role)
        hint = w.subtitle
        description = ""
        if episodes:
            any_partial = True
            hint = f"{w.subtitle}  ◐ {episodes}" if w.subtitle else f"◐ {episodes}"
            description = (
                t("◐ {name} directed only specific episodes: {episodes}. The torrent search still covers the whole title.",
                  name=escape(entity.name), episodes=escape(episodes))
            )
        items.append(SelectItem(
            label=w.title, value=("work", w), toggled=(w.title in preselected),
            hint=hint, description=description,
        ))
        work_item_indexes.append(len(items) - 1)

    items.append(SelectItem(label=t("Select all"), value="all", is_action=True, hint="a"))
    items.append(SelectItem(label=t("Invert selection"), value="invert", is_action=True, hint="i"))
    items.append(SelectItem(label=t("Clear"), value="clear", is_action=True, hint="c"))
    prev_idx = next_idx = None
    if has_prev:
        items.append(SelectItem(
            label=t("Previous page"), value="prev", is_action=True, hint="p",
            description=t("Go back to the previous page of titles."),
        ))
        prev_idx = len(items) - 1
    if has_next:
        items.append(SelectItem(
            label=t("Next page"), value="next", is_action=True, hint="n",
            description=t("Load the next page of titles (ordered by popularity)."),
        ))
        next_idx = len(items) - 1
    items.append(SelectItem(
        label=t("Filters"), value="filters", is_action=True, hint="f",
        description=t("Set quality/preset filters — applied when the torrents are fetched."),
    ))
    filters_idx = len(items) - 1
    items.append(SelectItem(label=t("Confirm"), value="confirm", is_action=True, hint="w"))
    confirm_idx = len(items) - 1
    items.append(SelectItem(label=t("Back"), value="cancel", is_action=True))

    anchor = {"idx": None}

    def _work_set() -> set:
        return set(work_item_indexes)

    def _select_all(cursor, items_list):
        for i in work_item_indexes:
            items_list[i].toggled = True
        return True

    def _invert(cursor, items_list):
        for i in work_item_indexes:
            items_list[i].toggled = not items_list[i].toggled
        return True

    def _clear(cursor, items_list):
        for i in work_item_indexes:
            items_list[i].toggled = False
        return True

    def _confirm_now(cursor, items_list):
        return confirm_idx

    def _go_prev(cursor, items_list):
        return prev_idx if prev_idx is not None else True

    def _go_next(cursor, items_list):
        return next_idx if next_idx is not None else True

    def _go_filters(cursor, items_list):
        return filters_idx

    def _set_anchor(cursor, items_list):
        if cursor not in _work_set():
            return True
        if anchor["idx"] is not None and 0 <= anchor["idx"] < len(items_list):
            items_list[anchor["idx"]].marker = ""
        anchor["idx"] = cursor
        items_list[cursor].marker = theme.MARKER
        return True

    def _range_toggle(cursor, items_list):
        if anchor["idx"] is None:
            return _set_anchor(cursor, items_list)
        work_set = _work_set()
        lo, hi = sorted([anchor["idx"], cursor])
        target = not items_list[anchor["idx"]].toggled
        for i in range(lo, hi + 1):
            if i in work_set:
                items_list[i].toggled = target
        items_list[anchor["idx"]].marker = ""
        anchor["idx"] = None
        return True

    def _toggle_current(cursor, items_list):
        if cursor in _work_set():
            items_list[cursor].toggled = not items_list[cursor].toggled
        return True

    def on_action(idx, items_list):
        val = items_list[idx].value
        if val == "all":
            return _select_all(idx, items_list)
        if val == "invert":
            return _invert(idx, items_list)
        if val == "clear":
            return _clear(idx, items_list)
        return False

    key_actions = {
        "a": _select_all, "A": _select_all,
        "i": _invert, "I": _invert,
        "c": _clear, "C": _clear,
        "w": _confirm_now, "W": _confirm_now,
        "p": _go_prev, "P": _go_prev,
        "n": _go_next, "N": _go_next,
        "f": _go_filters, "F": _go_filters, readchar.key.CTRL_F: _go_filters,
        "v": _set_anchor, "V": _range_toggle,
        " ": _toggle_current,
    }

    if has_prev and has_next:
        nav = "  •  " + t("[warning]p[/warning] prev / [warning]n[/warning] next page")
    elif has_prev:
        nav = "  •  " + t("[warning]p[/warning] prev page")
    elif has_next:
        nav = "  •  " + t("[warning]n[/warning] next page")
    else:
        nav = ""
    footer = (
        t("↑/↓ nav  •  Space/Enter toggle  •  a all  •  i invert  •  c clear  •  w confirm") + nav + "  •  " + t("f filters  •  Esc back\nPick titles to search (none selected by default; a/i/c act on this page).")
    )
    if any_partial:
        footer += "\n" + t("[warn]◐ = director handled only some episodes (highlight a title for details)[/warn]")
    if note:
        footer += "\n[warn]" + escape(note) + "[/warn]"

    page_label = t("page {page}/{total}", page=page_no, total=total_pages) if total_pages else t("page {page}", page=page_no)
    result = arrow_select(
        items,
        title=f"{t(facet.label)} › {escape(entity.name)}",
        status=page_label,
        multi=True,
        banner=_make_banner_panel(),
        on_action=on_action,
        key_actions=key_actions,
        footer=footer,
    )

    if result is None:
        return None
    val = items[result].value
    checked = {items[i].value[1].title for i in work_item_indexes if items[i].toggled}
    if val in ("next", "prev", "confirm", "filters"):
        return (val, checked)
    return None


def _stop_paging(cache, error) -> None:
    """End a network-paged list at a failed page and say so under the picker.

    The list is marked partial, so leaving the picker drops it and opening it
    again fetches the whole list anew.
    """
    cache["net_more"] = False
    cache["partial"] = True
    cache["note"] = stopped_note(error, len(cache["all"]))


def _fill_to(cache, facet, entity, need):
    """Fetch network chunks into ``cache['all']`` until it covers ``need`` titles
    or the source is exhausted. Mutates ``cache``; used by network-paged facets
    (Jikan magazine). Eager facets (AniList, net_more=False) never call this.
    A failed chunk ends the paging with a note saying so (``_stop_paging``).
    """
    while len(cache["all"]) < need and cache["net_more"]:
        try:
            batch, net_more = facet.list_works(entity, cache["net_page"])
        except Exception as error:
            _stop_paging(cache, error)
            break
        have = {w.title for w in cache["all"]}
        cache["all"].extend(w for w in batch if w.title not in have)
        cache["net_page"] += 1
        cache["net_more"] = bool(net_more and batch)
        if is_partial(batch):
            _stop_paging(cache, batch.stopped)
        if not batch:
            break
    return True


def _start_prefetch(facet, entity, net_page, net_more, have_titles, target_total):
    """Background-fetch the next network page(s) into a *holder* (never the shared
    cache, so the worker and main thread don't mutate the same objects).
    ``_apply_prefetch`` merges the holder into the cache on the main thread.

    The holder keeps every chunk read before a failure. A chunk that raised
    (``failed``) leaves ``net_page`` on it, so the foreground fetch of that
    page tries again and reports what happens then; a chunk cut short
    (``stopped``, from a WorkList that says so) is final and is reported when
    the holder is merged.
    """
    holder = {"thread": None, "done": False, "works": [],
              "net_page": net_page, "net_more": net_more, "stopped": None, "failed": None}

    def work():
        seen = set(have_titles)
        np, more = net_page, net_more
        try:
            while len(have_titles) + len(holder["works"]) < target_total and more:
                batch, more = facet.list_works(entity, np)
                for w in batch:
                    if w.title not in seen:
                        seen.add(w.title)
                        holder["works"].append(w)
                np += 1
                more = bool(more and batch)
                holder["net_page"], holder["net_more"] = np, more
                if is_partial(batch):
                    holder["stopped"] = batch.stopped
                    break
        except Exception as error:  # retried, and then reported, by the foreground fetch
            holder["failed"] = error
        finally:
            holder["done"] = True

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    holder["thread"] = thread
    return holder


def _apply_prefetch(cache):
    """Join any in-flight prefetch and merge its results into the cache (main
    thread only). Shows a spinner only if the prefetch hasn't finished yet."""
    holder = cache.pop("prefetch", None)
    if holder is None:
        return
    if not holder["done"]:
        with console.status(t("[accent]Fetching more titles…[/accent]"), spinner=theme.SPINNER):
            holder["thread"].join()
    have = {w.title for w in cache["all"]}
    cache["all"].extend(w for w in holder["works"] if w.title not in have)
    cache["net_page"] = holder["net_page"]
    cache["net_more"] = holder["net_more"]
    if holder["stopped"] is not None:
        _stop_paging(cache, holder["stopped"])


def _name_input(provider, facet):
    """Prompt for a creator name. Returns the name, or None to go back (Esc).

    Always starts with an empty box (matching the keyword prompt): going back or
    retrying after "not found" doesn't keep the previously typed text. Ctrl+F
    opens the filter menu (filters apply to the eventual torrent results) and
    re-prompts with the in-progress text preserved.
    """
    typed = ""
    while True:
        hist = creator_history(provider.slug, facet.key)
        nav = "  •  " + t("↑/↓ past searches") if hist else ""
        render = input_screen(
            t("{provider} › search by {facet}", provider=t(provider.name), facet=t(facet.label).lower()),
            t("Type a {facet} name and press Enter.", facet=t(facet.label).lower()),
            escape(t(facet.note)) if facet.note else "",
            keys=t("Enter search  •  Ctrl+F filters") + nav + "  •  " + t("Esc back"),
        )
        try:
            name = get_query_with_shortcut(
                PROMPT, initial=typed, history=hist, filters_shortcut=True, screen_renderer=render,
            )
        except (EOFError, KeyboardInterrupt):
            return None
        # Ctrl+F → filters, then re-prompt keeping what was typed.
        if isinstance(name, tuple) and name and name[0] == "FILTERS":
            typed = name[1]
            filter_menu(provider)
            continue
        # Esc -> "GO_BACK", Tab -> ("ACTIONS", ...); both go back here, as does empty.
        if not isinstance(name, str) or name in ("GO_BACK", "") or not name.strip():
            return None
        return name.strip()


def creator_search_flow(provider, cli_filters, facet, browse_fn, initial_name=None):
    """Drive the full by-creator journey with step-back navigation.

    Stages: name → (disambiguation) → works → torrent results → download. Esc at
    any stage steps back one screen; backing out past the name prompt returns to
    the source screen. ``browse_fn(provider, results)`` runs the shared
    results + download UI and returns "back" (Esc'd the results) or "next" (a
    download completed). ``initial_name`` (from the ``--by``/``--name`` CLI flags)
    pre-seeds the first lookup, skipping the name prompt once; backing out of it
    re-prompts interactively.

    Returns "back" (user left the journey → source screen) or "next" (a download
    completed → caller shows "what's next?").
    """
    name = ""
    entities = None
    entity = None
    disambig_shown = False
    works_by_entity: dict = {}
    picked = None
    stage = "name"
    nothing_ticked = False
    seeded = bool(initial_name and initial_name.strip())

    while True:
        if stage == "name":
            if seeded:
                new_name = initial_name.strip()
                seeded = False  # only pre-seed the first pass
            else:
                new_name = _name_input(provider, facet)
            if new_name is None:
                return "back"
            if new_name != name:
                entities = None  # different query → re-resolve
            name = new_name
            stage = "resolve"

        elif stage == "resolve":
            if entities is None:
                cancelled, result = _run_cancellable(
                    _reporting(lambda: facet.search_entities(name), _lookup_failed),
                    t("Looking up {facet}…", facet=t(facet.label).lower()),
                )
                if cancelled:
                    stage = "name"
                    continue
                if result is None or isinstance(result, SearchError):
                    # The lookup failed (vs. a genuine empty result): say why
                    # (rate limit, rejected key, …). Leave `entities` None so
                    # retrying the name refetches instead of caching the failure.
                    _notice(_failure_text(result, facet))
                    stage = "name"
                    continue
                entities = result
            if not entities:
                _notice(t("No {facet} found for “{name}”.", facet=t(facet.label).lower(), name=name))
                stage = "name"
                continue
            stage = "entity"

        elif stage == "entity":
            if len(entities) == 1:
                entity = entities[0]
                disambig_shown = False
            else:
                entity = _pick_entity(entities, facet)
                if entity is None:
                    stage = "name"
                    continue
                disambig_shown = True
            stage = "works"

        elif stage == "works":
            cache = works_by_entity.get(entity.id)
            if cache is None:
                cancelled, res = _run_cancellable(
                    _reporting(lambda: facet.list_works(entity, 1), _lookup_failed),
                    t("Fetching titles for {name}…", name=entity.name),
                )
                if cancelled:
                    stage = "entity" if disambig_shown else "name"
                    continue
                if res is None or isinstance(res, SearchError):
                    # Say why, and cache nothing: coming back fetches again.
                    _notice(_failure_text(res, facet))
                    stage = "entity" if disambig_shown else "name"
                    continue
                batch, net_more = res
                note = incomplete_note(batch)  # why the list may be short, or ""
                if not batch:
                    _notice(" ".join(filter(None, (t("No titles found for {name}.", name=entity.name), note))))
                    stage = "entity" if disambig_shown else "name"
                    continue
                cache = {
                    "all": list(batch),  # all titles fetched so far (grows for Jikan)
                    "page_idx": 0,       # current page (0-based)
                    "net_page": 2,       # next network page to fetch
                    "net_more": net_more,
                    "toggled": set(),    # checked titles across all pages
                    "note": note,        # shown under the picker's keys
                    "partial": is_partial(batch),  # a failure cut it short: refetch next time
                }
                works_by_entity[entity.id] = cache
            _apply_prefetch(cache)  # merge any page prefetched in the background

            # Make sure the current page has data (network-paged facets fetch on
            # demand; eager AniList already has everything). Usually a no-op now —
            # the background prefetch has already covered it.
            need = (cache["page_idx"] + 1) * _WORKS_PAGE
            if len(cache["all"]) < need and cache["net_more"]:
                _run_cancellable(
                    lambda: _fill_to(cache, facet, entity, need),
                    t("Fetching more titles…"),
                )
            # Stepped past the end (e.g. a cancelled/empty fetch) → clamp back.
            while cache["page_idx"] > 0 and cache["page_idx"] * _WORKS_PAGE >= len(cache["all"]):
                cache["page_idx"] -= 1

            page = cache["page_idx"]
            window = cache["all"][page * _WORKS_PAGE:(page + 1) * _WORKS_PAGE]
            has_prev = page > 0
            has_next = len(cache["all"]) > (page + 1) * _WORKS_PAGE or cache["net_more"]
            total_pages = None if cache["net_more"] else (len(cache["all"]) + _WORKS_PAGE - 1) // _WORKS_PAGE

            # Prefetch the next page in the background so "Next page" feels instant
            # (network-paged facets only; eager AniList already has everything).
            nxt_need = (page + 2) * _WORKS_PAGE
            if cache["net_more"] and len(cache["all"]) < nxt_need:
                cache["prefetch"] = _start_prefetch(
                    facet, entity, cache["net_page"], cache["net_more"],
                    {w.title for w in cache["all"]}, nxt_need,
                )

            outcome = _works_select_prompt(
                window, entity, facet, preselected=cache["toggled"],
                page_no=page + 1, total_pages=total_pages, has_prev=has_prev, has_next=has_next,
                note="\n".join(filter(None, (t("Tick at least one title first.") if nothing_ticked else "",
                                             cache.get("note", "")))),
            )
            nothing_ticked = False
            if outcome is None:
                if cache.get("partial"):
                    works_by_entity.pop(entity.id, None)  # cut short by a failure: try it whole next time
                stage = "entity" if disambig_shown else "name"
                continue
            action, checked = outcome
            # Merge this page's checks into the global set (drop the page's titles
            # first so un-checks are honoured), then act on the chosen button.
            page_titles = {w.title for w in window}
            cache["toggled"] = (cache["toggled"] - page_titles) | checked
            if action == "filters":
                # Presets apply at fan-out; works list is unaffected → re-show page.
                filter_menu(provider)
                continue
            if action == "next":
                cache["page_idx"] += 1
                continue
            if action == "prev":
                cache["page_idx"] = max(0, page - 1)
                continue
            # action == "confirm"
            picked = [w for w in cache["all"] if w.title in cache["toggled"]]
            if not picked:
                nothing_ticked = True  # stay in the list, which says so
                continue
            stage = "results"

        elif stage == "results":
            cancel = threading.Event()
            cancelled, results = _run_cancellable(
                _reporting(lambda: fan_out(provider, picked, cli_filters, cancel_event=cancel),
                           lambda error: t("The search failed with an unexpected error: {error}", error=error)),
                tn("Searching {provider} for {n} title…", "Searching {provider} for {n} titles…", len(picked), provider=t(provider.name)),
                cancel=cancel,
            )
            if cancelled:
                stage = "works"
                continue
            if results is None or isinstance(results, SearchError):
                # A failed search is not an empty one: say what happened.
                _notice(str(results) if results is not None and str(results) else t("Search failed; try again later."))
                stage = "works"
                continue
            if not results and getattr(results, "session", None) is None:
                _notice(t("No torrents found for the selected title(s)."))
                stage = "works"
                continue
            provider.last_queries = results.session.queries if getattr(results, "session", None) else [w.title for w in picked]
            label = f"{facet.label}: {entity.name}"
            presets = [p.name for p in getattr(provider, "active_presets", [])]
            record_creator_search(provider.slug, facet.key, entity.name, presets)
            # Main history (re-runnable + ↑/↓ recall both derive from this entry).
            add_history_entry(label, provider.slug, presets, kind="creator",
                              facet=facet.key, name=entity.name)
            if browse_fn(provider, results) == "back":
                stage = "works"
                continue
            return "next"
