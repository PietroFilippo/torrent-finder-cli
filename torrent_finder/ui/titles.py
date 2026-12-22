"""Identify one catalog work, review its names, then search selected providers."""

# i18n: converted
import threading

from rich.markup import escape

from torrent_finder.i18n import t
from torrent_finder.resolvers.titles import (MAX_ALIASES, MAX_CATALOG_PAGES, TitleMatch,
                                           catalogs_for, distinct_names, search_titles, resolve_names)
from torrent_finder.resolvers.types import Work
from torrent_finder.search_errors import SearchError
from torrent_finder.search_session import search_many
from torrent_finder.ui.creator import _notice, _run_cancellable
from torrent_finder.ui.prompts import PROMPT, _make_banner_panel, clear_screen, get_query_with_shortcut, input_screen
from torrent_finder.ui.selector import SelectItem, arrow_select
from torrent_finder.ui.layout import ellipsize_cells


def pick_names(match, kept=None):
    """The names to search, or None to go back. *kept*, a dict, remembers this work's
    names (typed ones too) and ticks for coming back from its results."""
    kept = {} if kept is None else kept
    names = kept.get("names") or distinct_names((match.work.title, *match.work.alt_titles))
    selected = set(names[:MAX_ALIASES]) if "selected" not in kept else kept["selected"]
    message = ""
    if match.note and not kept:
        from torrent_finder.ui.search_diagnostics import read_details
        read_details(match.note, t("Catalog notice"))
    while True:
        items = [SelectItem(name, toggled=name in selected, value=name,
                            description=escape(ellipsize_cells(match.work.subtitle, 60)) or t("Space toggles this name.")) for name in names]
        items += [SelectItem(t("Add a name manually"), value="add", is_action=True),
                  SelectItem(t("Search selected names"), value="search", is_action=True),
                  SelectItem(t("Back to titles"), value="back", is_action=True)]
        def toggle_name(cursor, rows):
            if cursor < len(names):
                rows[cursor].cycle_toggle()
            return True
        index = arrow_select(items, title=t("Names to search (up to {limit})", limit=MAX_ALIASES), multi=True,
                             banner=_make_banner_panel(),
                             footer=escape(message) if message else t("Space toggle • w search • Esc back"),
                             key_actions={"w": lambda *_: len(names) + 1, "W": lambda *_: len(names) + 1,
                                          " ": toggle_name})
        selected = {item.value for item in items[:len(names)] if item.toggled}
        kept.update(names=names, selected=selected)
        if index is None or items[index].value == "back":
            return None
        if items[index].value == "add":
            value = get_query_with_shortcut(PROMPT, screen_renderer=input_screen(
                t("Additional title"), t("Another name to search together with the others."),
                keys=t("Enter confirm  •  Esc cancel")))
            if isinstance(value, str) and value.strip() and value != "GO_BACK":
                names = distinct_names([*names, value])
                if len(selected) < MAX_ALIASES:  # a name already listed is ticked where it is
                    selected.add(next(name for name in names if len(distinct_names([name, value])) == 1))
        else:
            queries = [name for name in names if name in selected]
            if 1 <= len(queries) <= MAX_ALIASES:
                return queries
            message = t("Choose between 1 and {limit} names.", limit=MAX_ALIASES)


def title_search_flow(provider, cli_filters, browse_fn, initial=""):
    catalogs = catalogs_for(provider)
    while True:
        items = [SelectItem(t(c.label), value=c,
                            description=(t("Needs {credentials}. Configure in Credentials.", credentials=", ".join(c.missing_credentials()))
                                         if c.missing_credentials() else t("Identify a work by year/type, then choose its release names."))) for c in catalogs]
        items.append(SelectItem(t("Enter known names manually"), value="manual",
                                description=t("Use names you know. Catalogs are unavailable for Desktop/Mobile Software; manual names work with every provider.")))
        items.append(SelectItem(t("Back"), value=None, is_action=True))
        picked = arrow_select(items, title=t("Alternate-title search"), banner=_make_banner_panel(),
                              footer=t("Catalog identifies works; release availability varies."))
        if picked is None or items[picked].value is None:
            return "back"
        catalog = items[picked].value
        if catalog != "manual" and catalog.missing_credentials():
            _notice(t("Configure {credentials} in Credentials.", credentials=", ".join(catalog.missing_credentials())))
            continue
        query = get_query_with_shortcut(PROMPT, initial=initial, screen_renderer=input_screen(
            t("Identify title"), keys=t("Enter confirm  •  Esc cancel")))
        initial = ""
        if not isinstance(query, str) or query == "GO_BACK" or not query.strip():
            continue
        page, pages, kept, start = 1, {}, {}, 0
        while True:
            if catalog == "manual":
                matches, more = [TitleMatch("manual", "", Work(query.strip()))], False
            else:
                if page not in pages:
                    cancelled, value = _run_cancellable(lambda: search_titles(catalog, query, page), t("Looking up catalog titles…"))
                    if not cancelled and (isinstance(value, SearchError) or value is None):
                        _notice(str(value) if value else t("Catalog lookup failed; try again later."))
                        cancelled = True
                    if cancelled:
                        if page == 1:
                            break
                        page -= 1  # the page it was asked from is still here
                        continue
                    pages[page] = value
                matches, more = pages[page]
            choices = [SelectItem(m.work.title, value=m, hint=ellipsize_cells(m.work.subtitle, 60),
                                  description=escape(t("{catalog} · ID {id}", catalog=m.catalog, id=m.id))) for m in matches]
            if not matches:
                choices.append(SelectItem(t("No catalog matches on this page"), passive=True))
            if page > 1:
                choices.append(SelectItem(t("Previous catalog page"), value="prev", is_action=True))
            if more:
                choices.append(SelectItem(t("Next catalog page"), value="next", is_action=True))
            choices.append(SelectItem(t("Back"), value=None, is_action=True))
            index = (0 if catalog == "manual" else arrow_select(
                choices, start_index=start, title=t("Choose work"), status=t("page {page} of up to {limit}", page=page, limit=MAX_CATALOG_PAGES),
                banner=_make_banner_panel(),
                footer=t("Check year/type to distinguish sequels and adaptations.")))
            if index is None or choices[index].value is None:
                break
            choice = choices[index].value
            if choice in ("prev", "next"):
                page += 1 if choice == "next" else -1
                start = 0
                continue
            start = index
            cancelled, match = _run_cancellable(lambda: resolve_names(choice), t("Reading alternate names…"))
            if cancelled:
                continue
            if not isinstance(match, TitleMatch):
                _notice(t("Could not read the selected work's names. Try again."))
                continue
            queries = pick_names(match, kept.setdefault((match.catalog, match.id), {}))
            if not queries:
                if catalog == "manual":
                    break
                continue
            cancel = threading.Event()
            cancelled, results = _run_cancellable(
                lambda: search_many(provider, queries, cli_filters, cancel_event=cancel,
                                    work_titles={q: match.work.title for q in queries},
                                    work_authors={q: match.work.authors for q in queries if match.work.authors}),
                t("Searching selected names (30s limit)…"), cancel=cancel)
            if cancelled:
                continue
            if results is None or isinstance(results, SearchError):
                _notice(str(results) if results else t("Search failed; try again later."))
                continue
            provider.last_queries = queries
            from torrent_finder.state import add_history_entry
            from torrent_finder.stats import record_search
            presets = [p.name for p in provider.active_presets]
            extra = {"search_profile": provider.snapshot()} if getattr(provider, "is_combined", False) else {}
            # The exact chosen query list survives history and bookmark replay;
            # replays do not silently ask the catalog for different names.
            add_history_entry(match.work.title, provider.slug, presets, queries=queries, **extra)
            record_search(provider.slug, match.work.title, presets)
            clear_screen()
            if browse_fn(provider, results, note=t("Names searched: {names}", names="; ".join(queries))) == "next":
                return "next"
