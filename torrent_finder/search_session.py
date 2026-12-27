"""Bounded, resumable search attempts shared by solo and combined searches.

Only the coordinator commits completed attempts. Abandoned workers cannot
change returned rows, pagination cursors or a subsequent retry.
"""

# i18n: converted
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import re
import threading
import time
from urllib.parse import urlsplit

from torrent_finder.filters import apply_filters
from torrent_finder.i18n import N_, t, tn
from torrent_finder.search_control import SearchControl, SearchInterrupted
from torrent_finder.search_diagnostics import ACCESS_STATUSES, Diagnostic, RequestTrace, main_failure
from torrent_finder.search_errors import SearchError
from torrent_finder.search_result import SearchResult, normalize_result
from torrent_finder.result_view import (digit_spelling, release_tag_hits, short_vowel_spelling, title_score,
                                        search_spelling, split_release_tags)
import requests

# Once the searches finish, wait at most this long for the Books author lookup.
_AUTHOR_LOOKUP_WAIT = 1.5
MAX_PAGE = 10
# Other spellings searched for one title that found nothing (digits, short
# vowels, catalog names): each runs the provider's engines once.
_MAX_OTHER_SPELLINGS = 4
MAX_PAGE_TASKS = 24


# A failed attempt, as opposed to one that searched and found nothing.
_FAILED_STATUSES = {"error", "timeout", "interrupted", "missing_login", "rejected_login", "login_error", "blocked"}
# When an engine's attempts (queries, spellings, pages) disagree, the first status here names it.
_STATUS_ORDER = ("searching", "results", "blocked", "missing_login", "rejected_login", "login_error",
                 "timeout", "interrupted", "error", "filtered", "empty", "auto", "skipped", "off")


def _engine_status(diagnostics) -> str:
    """One status for an engine from all its attempts: still searching wins, then rows, then failures."""
    statuses = {"searching" if d.status == "pending" else d.status for d in diagnostics}
    return next((status for status in _STATUS_ORDER if status in statuses), next(iter(statuses), "off"))


class PageRows(list):
    def __init__(self, rows=(), *, has_more=True):
        super().__init__(rows)
        self.has_more = has_more


class SearchResults(list):
    def __init__(self, rows=(), notices=(), *, session=None):
        super().__init__(rows)
        self.notices = tuple(notices)
        self.session = session


@dataclass(frozen=True)
class PageStatus:
    """Pagination identity and numbers; UI text must never decide availability."""

    provider: str
    engine: str
    query: str
    status: str
    number: int = 0


@dataclass
class _Task:
    group: int
    engine: object
    query: str
    page: int
    diagnostic: Diagnostic
    rows: list = field(default_factory=list)
    has_more: bool = True


class SearchSession:
    def __init__(self, providers, queries, cli_filters=None, *, combined=False,
                 result_filter=None, workers=6, work_titles=None, shared_summary="", work_authors=None):
        self.providers = list(providers)
        self.queries = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
        self.cli_filters = deepcopy(cli_filters)
        self.combined = combined
        self.result_filter = result_filter
        self.work_titles = work_titles or {}
        # query -> the requested work's authors (author search, Identify title,
        # or a lookup for plain searches); used to rank listings.
        self.work_authors = dict(work_authors or {})
        self.shared_summary = shared_summary
        self.workers = workers
        self._slots = threading.BoundedSemaphore(workers)
        self.tasks = []
        self.groups = []
        # Other spellings searched because a title found nothing: spelling -> typed query.
        self.alias_of = {}
        # The same for further typed titles it names too (a film and its remake): spelling -> typed queries.
        self._also_names = {}
        self.notes = []
        # The user ended the latest action (Enter or Esc) before every source answered.
        self.stopped_by_user = False
        self._busy = threading.Lock()
        # Engine -> whether it can search now (a saved login), asked once per session.
        self._availability = {}
        # Interleave providers before queries so a slow first provider doesn't
        # own the entire queue. On engines always precede their Auto fallbacks.
        for query in self.queries:
            for provider in self.providers:
                self._add_group(provider, query)

    def _add_group(self, provider, query):
        from torrent_finder.providers.combined_provider import provider_label
        group = len(self.groups)
        self.groups.append((provider, query))
        typed = provider.typed_preset(query)
        active = {e.name for e in provider.effective_engines} | set(typed.require_engines if typed else ())
        for engine in provider.listed_engines:
            if not self._is_available(engine):
                status = "off"  # e.g. no login saved: not searched, and not a failure
            else:
                status = "pending" if engine.name in active else "auto" if engine.mode == "auto" else "off"
            hint = ""
            if status == "off" and engine.off_hint:
                try:
                    hint = engine.off_hint()
                except Exception:
                    hint = ""  # advice is optional
            for expanded in provider.expand_queries(query):
                self.tasks.append(_Task(group, engine, expanded, engine.initial_page,
                                        Diagnostic(provider_label(provider), engine.name, expanded,
                                                   engine.initial_page, status, message=hint, hint=hint)))
        return group

    def _is_available(self, engine) -> bool:
        if engine.available is None:
            return True
        if id(engine) not in self._availability:
            try:
                self._availability[id(engine)] = bool(engine.available())
            except Exception:
                self._availability[id(engine)] = False
        return self._availability[id(engine)]

    @property
    def diagnostics(self):
        return tuple(t.diagnostic for t in self.tasks)

    @property
    def can_retry(self):
        return any(d.retryable for d in self.diagnostics)

    def _latest_pages(self):
        latest = {}
        for task in self.tasks:
            latest[task.group, task.engine.name, task.query] = task
        return list(latest.values())

    def page_states(self):
        pages = []
        for task in self._latest_pages():
            d = task.diagnostic
            if d.status == "off":
                continue
            number = 0
            if not task.engine.page_fn:
                status = "unavailable"
            elif d.status in {"auto", "skipped"}:
                status = "not_needed"
            elif d.retryable:
                status = "incomplete"
            elif task.page >= MAX_PAGE:
                status, number = "limit", MAX_PAGE
            elif not task.has_more:
                status = "exhausted"
            else:
                status, number = "next", task.page + 1
            pages.append(PageStatus(d.provider, d.engine, task.query, status, number))
        return tuple(pages)

    def _page_candidates(self):
        return [t for t in self._latest_pages() if t.engine.page_fn and t.has_more
                and t.page < MAX_PAGE and t.diagnostic.status in {"results", "empty", "filtered"}]

    @property
    def can_load_more(self):
        return bool(self._page_candidates())

    def _typed_for(self, query) -> list:
        """The typed titles *query* is searched for: itself, or those it is another spelling of."""
        return [self.alias_of.get(query, query), *self._also_names.get(query, ())]

    def _auto_ready(self):
        ready = []
        for group in range(len(self.groups)):
            tasks = [t for t in self.tasks if t.group == group]
            if not any(t.diagnostic.status == "auto" for t in tasks):
                continue  # nothing left to decide for this group
            primary = [t for t in tasks if t.diagnostic.status not in {"auto", "off", "skipped"}]
            if any(t.diagnostic.status == "pending" for t in primary):
                continue
            provider, query = self.groups[group]
            if provider.auto_needs_relevant_rows:
                authors = self.work_authors.get(self.alias_of.get(query, query), ())
                answered = all(any(self._score(provider.title_relevance, row, query, authors)
                                   >= provider.relevant_title_score
                                   and self._score(lambda row, query, _authors: provider.settles(row, query, typed), row, query)
                                   for t in primary for row in t.rows) for typed in self._typed_for(query))
                reason = t("On engines returned rows matching the title; Auto was not needed.")
            else:
                answered = any(t.rows for t in primary)
                reason = t("On engines returned rows before local filters; Auto was not needed.")
            for task in tasks:
                if task.diagnostic.status != "auto":
                    continue
                if answered:
                    task.diagnostic = replace(task.diagnostic, status="skipped", message=reason)
                else:
                    task.diagnostic = replace(task.diagnostic, status="pending")
                    ready.append(task)
        return ready

    def _execute(self, task, control, slots):
        provider, query = self.groups[task.group]
        started = time.monotonic()
        status, message, browse_url, rows, more, pages = "empty", "", "", [], True, []
        with RequestTrace() as trace:
            try:
                # Retrying the initial request repeats that request, including
                # its bounded source-specific fallback behavior.
                if task.page == task.engine.initial_page:
                    operation = lambda: task.engine.search_fn(task.query)
                else:
                    operation = lambda: task.engine.page_fn(task.query, task.page)
                raw = control.run_engine(operation, slots)
                more = getattr(raw, "has_more", None)
                listed = [SearchResult.from_mapping(dict(normalize_result(r))) for r in raw or []]
                pages = [r for r in listed if r.get("page_only")]
                listed = [r for r in listed if not r.get("page_only")]
                rows = [r for r in listed if r.info_hash]
                if query in self.alias_of and rows:
                    # APIBay retries a title with its longest word. For a name the user didn't type that
                    # only adds noise: "Record of a Wandering Mahjong Player" listed The Wandering Earth.
                    # The Archive has every film called "Drive", also when "Drive 2002" was typed.
                    rows = [r for r in rows if r.source != "Apibay" and not r.get("film_file")  # i18n: ignore — source identity
                            or any(self._names_work(provider, r, query, title) for title in self._typed_for(query))]
                    listed = rows
                fetched = datetime.now(timezone.utc).isoformat()
                for row in rows:
                    row.setdefault("fetched_at", row.get("apibay_cached_at") or fetched)
                status = "results" if rows else "empty"
                if trace.failures:
                    status, message = main_failure(trace.failures)
                    if rows:
                        message = t("{message} Received rows are retained; this search may be incomplete.", message=message)
                elif listed and not rows:
                    # Every row lacked a usable hash: the source answered in a shape the app no longer reads.
                    status, message = "error", t("{engine} sent rows the app could not read; its format may have changed.",
                                                 engine=task.engine.name)
                elif trace.skipped and not rows:
                    status, message = "skipped", trace.skipped
            except SearchInterrupted:
                status = "interrupted" if control.stopped() else "timeout"
                message = t("Stopped waiting; received results are retained.")
            except SearchError as error:
                message, browse_url = str(error), error.browse_url
                low = message.casefold()
                status = error.status or (
                    "missing_login" if "not logged in" in low else "rejected_login" if "rejected" in low
                    else "login_error" if "login" in low or "log in" in low else "error")
            except requests.Timeout:
                status, message = "timeout", t("Source request timed out.")
            except Exception:
                status, message = (main_failure(trace.failures) if trace.failures
                                   else ("error", t("Source search failed; try again later.")))
        try:
            kept, removed = provider.filter_with_reasons(rows, self.cli_filters, self.result_filter)
        except Exception:  # only the diagnostic counts depend on it; snapshot() filters the rows
            kept, removed = rows, []
        if rows and not kept and status == "results":
            status = "filtered"
        hint = ""
        if not rows and status == "empty":
            message = t("No matching rows returned by this search; source coverage is not established.")
            try:
                hint = task.engine.empty_hint(task.query) if task.engine.empty_hint else ""
            except Exception:
                hint = ""  # advice is optional
        typed = self.alias_of.get(query, query)
        page = None if rows else next((p for p in pages if self._names_work(provider, p, query, typed)), None)
        if page:  # listed, but without what a download needs
            browse_url = page.page_url
            hint = t("{site} lists “{name}”, but the app can't get its torrent. Open its page in your browser: {url}",
                     site=urlsplit(browse_url).netloc, name=page.name, url=browse_url)
        elif (task.engine.browse_fn and not browse_url and (task.engine.partial or not rows)
              and status not in {"interrupted", "skipped"}):
            # The typed title's search, once for all its spellings.
            browse_url = task.engine.browse_fn(typed)
            hint = hint or t("{site} may have more than the app lists. Search it in your browser: {url}",
                             site=urlsplit(browse_url).netloc, url=browse_url)
        descriptions = [provider.filter_summary()]
        for label, config in ((N_("Defaults"), provider.default_filters), ("CLI", self.cli_filters)):
            if config:
                parts = [f"{name}: {value}" for name, value in vars(config).items() if value and not callable(value)]
                if parts:
                    descriptions.append(t("{label}: {filters}", label=t(label), filters=", ".join(parts)))
        if self.shared_summary:
            descriptions.append(self.shared_summary)
        diagnostic = replace(task.diagnostic, status=status, raw=len(rows), kept=len(kept),
                             removed=tuple(removed), seconds=time.monotonic() - started, message=message,
                             cached=sum(bool(r.get("apibay_cached_at")) for r in rows),
                             requests=trace.requests, attempt=task.diagnostic.attempt + 1,
                             filters="; ".join(descriptions), hint=hint, browse_url=browse_url,
                             is_listing=page is not None,
                             site_search=task.engine.browse_fn(typed) if task.engine.partial and status != "skipped" else "")
        return rows, more, diagnostic

    def _commit(self, task, outcome):
        rows, more, diagnostic = outcome
        if more is None:
            more = not (task.page > task.engine.initial_page and not rows and not diagnostic.retryable)
        # Only identical consecutive catalog pages signal a stuck cursor. RSS
        # overlap with the first catalog page is normal and not exhaustion.
        previous = next((t for t in reversed(self.tasks) if t is not task and
                         (t.group, t.engine.name, t.query, t.page) ==
                         (task.group, task.engine.name, task.query, task.page - 1)), None)
        if previous and previous.page > task.engine.initial_page and rows and not diagnostic.retryable:
            if {(r.info_hash, r.name) for r in previous.rows} == {(r.info_hash, r.name) for r in rows}:
                more = False
                diagnostic = replace(diagnostic, message=t("Source repeated the previous page; pagination stopped."))
        # Keep earlier rows even when a repeat attempt is partial or empty.
        seen = {(r.info_hash, r.name) for r in rows}
        task.rows = rows + [r for r in task.rows if (r.info_hash, r.name) not in seen]
        task.has_more, task.diagnostic = more, diagnostic

    def snapshot(self):
        from torrent_finder.providers.combined_provider import provider_label, result_identity
        merged = {}
        provider_order = {p.slug: i for i, p in enumerate(self.providers)}
        # Specific providers first: a release a broad one found too is credited to them.
        deferred_to = {slug for p in self.providers for slug in p.defers_to}
        groups = sorted(enumerate(self.groups),
                        key=lambda item: (item[1][0].broad, item[1][0].slug not in deferred_to,
                                          provider_order[item[1][0].slug], item[0]))
        for group, (provider, query) in groups:
            # Rows found under another spelling belong to the title that was typed.
            origin, *others = self._typed_for(query)
            candidates = [r for t in self.tasks if t.group == group for r in t.rows]
            try:
                rows = provider._filter_search_results(candidates, query, self.cli_filters, self.result_filter)
            except Exception:
                # Unfiltered rows could break the user's filters; hide only this group's.
                self._note(t("{provider}: results could not be filtered (an internal error), so they are hidden.",
                             provider=provider_label(provider)))
                rows = []
            for raw in rows:
                row = SearchResult.from_mapping(dict(raw))
                key = result_identity(row)
                origins = [title for title in (origin, *others) if self._names_work(provider, row, query, title)] if others else []
                origins = origins or [origin]
                if key in merged:
                    existing = merged[key]
                    # The presets of the provider the listing is credited to decide, not another's.
                    own = existing.get("provider_slug", provider.slug) == provider.slug
                    judge = provider if own else next(
                        (p for p in self.providers if p.slug == existing.get("provider_slug")), provider)
                    gain = judge.preference_score(row) - judge.preference_score(existing)
                    # A saved APIBay row's seeders are as old as the cache: a live row wins.
                    stale = existing.get("apibay_cached_at") and not row.get("apibay_cached_at")
                    if own and gain > 0 or stale and gain >= 0:
                        credit = {field: existing[field] for field in ("matched_providers", "matched_queries", "provider_slug", "provider_label", "from_work") if field in existing}
                        existing.extra.pop("apibay_cached_at", None)  # the row brings its own, if saved
                        existing.update(dict(row))
                        existing.update(credit)
                        if self.combined:
                            existing["preference_score"] = judge.preference_score(row)
                    for field, value in (("matched_providers", provider.slug), *(("matched_queries", title) for title in origins)):
                        if field in existing and value not in existing[field]:
                            existing[field].append(value)
                    continue
                if self.combined or len(self.queries) > 1 or self.work_titles:
                    row["matched_queries"] = origins
                    row["matched_providers"] = [provider.slug]
                if self.combined:
                    row["provider_slug"] = provider.slug
                    row["provider_label"] = provider_label(provider)
                    row["preference_score"] = provider.preference_score(row)
                if len(self.queries) > 1 or self.work_titles:
                    row["from_work"] = self.work_titles.get(origins[0], origins[0])
                merged[key] = row
        ordered = list(merged.values())
        if not self.combined and self.providers:
            ordered = self.providers[0].rank_preferences(self.providers[0]._sort_results(ordered))
        typed = {p.slug: list({t.name: t for t in (p.typed_preset(q) for q in self.queries) if t}.values())
                 for p in self.providers}

        def typed_hits(row):
            """Presets typed after the title ("Berserk português") that the row matches."""
            presets = typed.get(row.get("provider_slug") or self.providers[0].slug, ())
            return sum(bool(apply_filters([row], preset.config)) for preset in presets)

        if self.queries and self.providers and (self.combined or self.providers[0].prefer_title_matches):
            relevance = {p.slug: p.title_relevance for p in self.providers}
            fallback = (self.providers[0].title_relevance if not self.combined
                        else lambda row, query, authors=(): title_score(row.name, query))
            owners = {p.slug: p for p in self.providers}

            def title_rank(row, query):
                typed_titles = self._typed_for(query)
                slug = row.get("provider_slug")
                score = self._score(relevance.get(slug, fallback), row, query, self.work_authors.get(typed_titles[0], ()))
                owner = owners.get(slug, None if self.combined else self.providers[0])
                # The typed year tells the film, under another spelling too: neither "The Deer (2010)"
                # nor "The Deer Hunter 1080p" is "The Deer 1974".
                return score - (score > 0 and owner is not None
                                and not any(self._names_work(owner, row, query, title) for title in typed_titles))

            # Equally good titles: releases carrying the tags typed with the
            # title first ("Finding Nemo pt-br"), then preferred presets.
            ordered.sort(key=lambda r: (max(title_rank(r, q) for q in self.queries),
                                        max(release_tag_hits(r.name, q) for q in self.queries) + typed_hits(r),
                                        r.get("preference_score", 0)), reverse=True)
        elif any(typed.values()):
            ordered.sort(key=typed_hits, reverse=True)
        notices = list(dict.fromkeys(d.notice() for d in self.diagnostics
                                     if d.retryable or d.status in ACCESS_STATUSES))
        notices += self.notes
        for slug, presets in typed.items():
            rows = [r for r in ordered if (r.get("provider_slug") or self.providers[0].slug) == slug]
            for preset in presets if rows else ():
                count = sum(bool(apply_filters([row], preset.config)) for row in rows)
                notices.append(tn("{n} result(s) carry a {filter} tag and come first among equally good matches; the title alone was searched too.",
                                  "{n} result(s) carry a {filter} tag and come first among equally good matches; the title alone was searched too.",
                                  count, filter=t(preset.name)) if count else
                               t("No result carries a {filter} tag; the title alone was searched too, so other releases are shown.", filter=t(preset.name)))
        if not ordered:  # source advice only when nothing at all was found
            searched = {p.slug for p in self.providers}
            notices += list(dict.fromkeys(
                [d.hint for d in self.diagnostics if d.hint]
                + [t(advice) for p in self.providers for slug, advice in p.empty_advice if slug not in searched]))
        return SearchResults(ordered, notices, session=self)

    def provider_progress(self, results):
        """Each provider's state, distinct results and engine statuses, for the progress screen."""
        from torrent_finder.providers.combined_provider import EngineProgress, ProviderProgress, provider_label
        lines = []
        for provider in self.providers:
            by_engine: dict = {}
            for task in self.tasks:
                if self.groups[task.group][0] is provider:
                    by_engine.setdefault(task.engine.name, []).append(task.diagnostic)
            engines = tuple(EngineProgress(name, _engine_status(diagnostics), sum(d.kept for d in diagnostics))
                            for name, diagnostics in by_engine.items())
            count = (sum((row.get("provider_slug") or provider.slug) == provider.slug for row in results)
                     if self.combined else len(results))
            statuses = {engine.status for engine in engines}
            if statuses & {"searching", "auto"}:  # the same rule as the finished count
                state = "running"
            elif count or "results" in statuses:
                state = "done"
            elif statuses & _FAILED_STATUSES:
                state = "failed"
            else:
                state = "done"
            lines.append(ProviderProgress(provider_label(provider), state, count, engines))
        return tuple(lines)

    def run(self, action="initial", *, cancel_event=None, finish_event=None,
            on_progress=None, on_results=None, timeout=30):
        if not self._busy.acquire(blocking=False):
            raise SearchError(t("This search is still running."))
        try:
            return self._run(action, cancel_event=cancel_event, finish_event=finish_event,
                             on_progress=on_progress, on_results=on_results, timeout=timeout)
        finally:
            self._busy.release()

    def _run(self, action, *, cancel_event, finish_event, on_progress, on_results, timeout):
        from torrent_finder.providers.combined_provider import SearchProgress, provider_label
        action_started = time.monotonic()
        control = SearchControl(timeout, cancel_event, finish_event)
        author_lookup = self._start_author_lookup() if action == "initial" else None
        # Reuse slots across actions: requests still finishing after a stop
        # continue to count against this session's concurrency allowance.
        slots = self._slots
        if action == "retry":
            selected = [t for t in self.tasks if t.diagnostic.retryable]
        elif action == "more":
            candidates = self._page_candidates()
            # A click never expands an unbounded number of query/engine pairs.
            candidates.sort(key=lambda t: (t.page, t.group, t.engine.name, t.query))
            selected = []
            for old in candidates[:MAX_PAGE_TASKS]:
                task = _Task(old.group, old.engine, old.query, old.page + 1,
                             replace(old.diagnostic, page=old.page + 1, status="pending", attempt=0,
                                     raw=0, kept=0, removed=(), seconds=0, cached=0, requests=0, message=""))
                self.tasks.append(task)
                selected.append(task)
        elif action == "initial":
            selected = [t for t in self.tasks if t.diagnostic.status == "pending"]
        else:
            raise ValueError("Unknown search action")  # i18n: ignore - programmer error
        for task in selected:
            task.diagnostic = replace(task.diagnostic, status="pending")
        selected += self._auto_ready()

        def publish():
            results = self.snapshot()
            if on_results is not None:
                on_results(results)
            if on_progress is not None:
                waiting = {self.groups[t.group][0].slug for t in self.tasks if t.diagnostic.status in {"pending", "auto"}}
                on_progress(SearchProgress(len(self.providers) - len(waiting), len(self.providers), len(results),
                                           tuple(provider_label(p) for p in self.providers if p.slug in waiting),
                                           self.provider_progress(results)))

        publish()
        executor = ThreadPoolExecutor(max_workers=self.workers)
        pending = {}
        try:
            if not control.stopped():
                # Give each provider/query one slot before a provider's extra
                # engines or preset spellings can monopolize the worker queue.
                positions = {}
                def fair_order(task):
                    position = positions.get(task.group, 0)
                    positions[task.group] = position + 1
                    return position
                selected.sort(key=fair_order)
                pending = {executor.submit(self._execute, t, control, slots): t for t in selected}
            spelling_round = action == "initial"
            while not control.stopped():
                if not pending:
                    if not spelling_round:
                        break
                    spelling_round = False  # one round: other spellings are not respelled
                    for task in self._other_spelling_tasks(control):
                        pending[executor.submit(self._execute, task, control, slots)] = task
                        selected.append(task)
                    if not pending:
                        break
                    publish()
                    continue
                done, _ = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                for future in done:
                    self._commit(pending.pop(future), future.result())
                for task in self._auto_ready():
                    selected.append(task)  # pending until it runs, or interrupted below
                    if not control.stopped():
                        pending[executor.submit(self._execute, task, control, slots)] = task
                if done:
                    publish()
        finally:
            # Freeze this action before an abandoned worker can finish. No
            # worker mutates tasks, and callbacks only run on this coordinator.
            executor.shutdown(wait=False, cancel_futures=True)
            by_user = control.finish.is_set() or control.cancel.is_set()
            self.stopped_by_user = by_user and any(task.diagnostic.status in {"pending", "interrupted"}
                                                   for task in selected)
            for task in self.tasks:
                if task.diagnostic.status == "pending":
                    reason = (t("stopped waiting; showing results received so far.") if by_user
                              else t("search time limit reached; showing results received so far."))
                    task.diagnostic = replace(task.diagnostic, status="interrupted", requests=None,
                                              seconds=time.monotonic() - action_started,
                                              attempt=task.diagnostic.attempt + 1,
                                              message=reason)
        if author_lookup is not None and not control.stopped():
            author_lookup.join(timeout=_AUTHOR_LOOKUP_WAIT)  # usually already done: it ran alongside
        publish()
        return self.snapshot()

    def _note(self, note: str) -> None:
        if note not in self.notes:
            self.notes.append(note)

    def _score(self, scorer, row, query, authors=()) -> int:
        """A row's title relevance. A scoring bug ranks the row last (with a
        note) instead of ending the whole search and losing every result."""
        try:
            return scorer(row, query, authors)
        except Exception:
            self._note(t("Some results could not be ranked (an internal error); they are listed last."))
            return 0

    def _names_work(self, provider, row, title, query) -> bool:
        """``provider.names_work``, with a bug in it counting as no match (see _score)."""
        return bool(self._score(lambda row, title, _authors: provider.names_work(row, title, query), row, title))

    def _respelled(self, provider, query):
        """*query* with its title as releases spell it (see search_spelling),
        keeping a typed preset word ("Akira (1988) dublado" → "Akira dublado");
        None when unchanged."""
        title, typed_word = self._split_typed(provider, query)
        spelled = search_spelling(title)
        return f"{spelled} {typed_word}".strip() if spelled else None

    @staticmethod
    def _split_typed(provider, query):
        """(title, the typed preset word or "") for *query*. typed_split joins
        the title's words with single spaces, so its length is no offset into
        *query* ("Monster    (manga) portugues")."""
        title, preset = provider.typed_split(query)
        return title, (query.split()[-1] if preset is not None else "")

    @staticmethod
    def _catalog_title(title):
        """The title a catalog knows: without a catalog's year, macrons or
        release tags ("Mahjong Hishōden (1991) 1080p" → "Mahjong Hishouden")."""
        return split_release_tags(search_spelling(title) or title)[0]

    def _lookup_title(self, provider, title):
        """The title *provider*'s catalog is asked for: ``_catalog_title``, with
        the typed year for films ("The Deer (1974)" → "The Deer 1974")."""
        plain = self._catalog_title(title)
        years = re.findall(r"\b(?:19|20)\d{2}\b", title) if provider.aliases_by_year else ()
        return f"{plain} {years[-1]}" if years and years[-1] not in plain else plain

    def _other_spelling_tasks(self, control):
        """Searches for other spellings of titles that found nothing matching.

        When a title's sources answered but no row matches it, for every
        provider: the title as releases spell it, without a catalog's year or
        kind and in plain letters ("Mahjong Hishōden (1991)" → "Mahjong
        Hishouden"), then its spelled-out numbers in digits ("Twenty First Century Boys"
        → "21st Century Boys"), its romanized long vowels written short
        ("Mahjong Hishouden" → "Mahjong Hishoden"), and the catalog's names for
        the work ("Yokohama Shopping Log" → "Yokohama Kaidashi Kikou"). Names
        come from providers that look up aliases and serve every provider of a
        combined search, since they name the work, not a release. One round. At
        most three titles are looked up, once per catalog.
        """
        wanted, archive_only = [], set()
        for group, (provider, query) in enumerate(list(self.groups)):
            if query in self.alias_of:
                continue
            tasks = [t for t in self.tasks if t.group == group]
            if not any(t.diagnostic.status in {"results", "empty", "filtered"} for t in tasks):
                continue  # the sources failed; other spellings would not help
            respelled = self._respelled(provider, query)
            base = respelled or query
            spellings = [s for s in dict.fromkeys((respelled, digit_spelling(base), short_vowel_spelling(base))) if s]
            matches = [row for t in tasks for row in t.rows
                       if any(self._names_work(provider, row, wanted_title, query) for wanted_title in (query, *spellings))]
            if any(provider.ends_lookup(row) for row in matches):
                continue  # found already, possibly under another spelling
            if matches:
                archive_only.add(query)
            wanted.append((provider, query, spellings))
        lookups, catalogs = {}, {}  # typed query -> the lookups that name its work
        for provider, query, _spellings in wanted:
            title = provider.typed_split(query)[0]  # "Berserk português": the catalog knows "Berserk"
            title = self._lookup_title(provider, title)
            key = (provider.alias_catalog or provider.slug, title)
            if provider.looks_up_aliases and (key in lookups or len(lookups) < 3):
                lookups.setdefault(key, provider)
                catalogs.setdefault(query, []).append(key)
        found = {}

        def look_up():
            from torrent_finder.resolvers.titles import last_failure
            for (catalog, title), provider in lookups.items():
                if control.stopped():
                    return
                try:
                    found[catalog, title] = tuple(provider.lookup_aliases(title))
                except Exception:
                    continue  # the search simply ends without other names
                failure = last_failure()  # this thread's lookup: AniList failed, not "no other names"
                if failure is not None:
                    note = t("Couldn't look up other names for “{title}”: {reason}", title=title, reason=str(failure))
                    if note not in self.notes:
                        self.notes.append(note)

        if lookups:
            thread = threading.Thread(target=look_up, daemon=True)
            thread.start()
            while thread.is_alive() and not control.stopped():
                thread.join(0.05)
        if control.stopped():
            return []
        added = []
        searched = {(p.slug, q) for p, q in self.groups}
        for provider, query, spellings in wanted:
            typed_word = self._split_typed(provider, query)[1]  # kept, so the typed preset still applies
            known = dict.fromkeys(alias for key in catalogs.get(query, ()) for alias in found.get(key, ()))
            aliases = [f"{alias} {typed_word}".strip() for alias in known]
            for name in (*spellings, *aliases):
                if (provider.slug, name) not in searched or self.alias_of.get(name, name) == query:
                    continue
                self._also_names.setdefault(name, {})[query] = None
                for task in self.tasks:  # an Auto engine another title didn't need may be needed for this one
                    if (self.groups[task.group] == (provider, name) and task.diagnostic.status == "skipped"
                            and not task.diagnostic.attempt):
                        task.diagnostic = replace(task.diagnostic, status="auto", message="")
            names = [name for name in dict.fromkeys((*spellings, *aliases))
                     if (provider.slug, name) not in searched][:_MAX_OTHER_SPELLINGS]
            for name in names:
                if name not in self.queries:
                    self.queries.append(name)
                if self.alias_of.setdefault(name, query) != query:  # another provider's, for another title
                    self._also_names.setdefault(name, {})[query] = None
                searched.add((provider.slug, name))
                group = self._add_group(provider, name)
                added += [t for t in self.tasks if t.group == group and t.diagnostic.status == "pending"]
            catalog_names = [alias for alias in aliases if alias in names and alias not in spellings]
            listed = ", ".join(f"“{alias}”" for alias in catalog_names)
            if query in archive_only:
                notes = [(t("Only the Internet Archive has “{query}”, so “{spelling}” was searched too.",
                            query=query, spelling=spelling), spelling in names) for spelling in spellings]
                notes.append((t("Only the Internet Archive has “{query}”, so its original title was searched too: {aliases}.",
                                query=query, aliases=listed), bool(catalog_names)))
            else:
                notes = [(t("Nothing matched “{query}”, so “{spelling}” was searched too.", query=query, spelling=spelling),
                          spelling in names) for spelling in spellings]
                notes.append((t("Nothing matched “{query}”, so its catalog title was searched too: {aliases}.",
                                query=query, aliases=listed), bool(catalog_names)))
            for note, shown in notes:
                if shown and note not in self.notes:
                    self.notes.append(note)
        # Groups whose engines are all Auto start now: they have no On engine to wait for.
        return added + self._auto_ready()

    def _start_author_lookup(self):
        """Find the requested work's authors for plain queries (Books), in parallel
        with the searches; rankings use them once known."""
        provider = next((p for p in self.providers if p.looks_up_authors), None)
        wanted = [q for q in self.queries if not self.work_authors.get(q)][:3]
        if provider is None or not wanted:
            return None

        def look_up():
            for query in wanted:
                try:
                    authors = provider.lookup_authors(query)
                except Exception:
                    continue  # ranking simply proceeds without authors
                if authors:
                    self.work_authors.setdefault(query, tuple(authors))

        thread = threading.Thread(target=look_up, daemon=True)
        thread.start()
        return thread


def search_many(provider, queries, cli_filters=None, *, cancel_event=None, finish_event=None,
                on_progress=None, timeout=30, work_titles=None, work_authors=None):
    """UI entry point: isolate settings before starting any source requests."""
    from torrent_finder.state import apply_provider_state, provider_snapshot
    if getattr(provider, "is_combined", False):
        return provider.search_many(queries, cli_filters, cancel_event, finish_event=finish_event,
                                    on_progress=on_progress, timeout=timeout, work_titles=work_titles,
                                    work_authors=work_authors)
    child = type(provider)()
    apply_provider_state(child, provider_snapshot(provider))
    return SearchSession([child], queries, cli_filters, work_titles=work_titles, work_authors=work_authors).run(
        cancel_event=cancel_event, finish_event=finish_event, on_progress=on_progress, timeout=timeout)
