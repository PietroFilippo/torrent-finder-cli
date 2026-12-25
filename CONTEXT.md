# CONTEXT.md — domain model

The vocabulary this codebase is written in. Code comments point here
(`torrent_session.py`, `providers/__init__.py`); decisions with history live in
[docs/adr/](docs/adr/). The [code map](#code-map) at the end lists every module;
user-facing behaviour is described in the [user guide](docs/guide.md).

## Provider

A content vertical the user picks on the first screen: what they're looking
for, not where it comes from. One instance of a `BaseProvider` subclass
(`providers/*_provider.py`), registered once in the flat `PROVIDERS` list
(`providers/__init__.py`).

- **`slug` is the identity key** — immutable, lowercase (`movies`, `games`,
  `online-fix`, `fitgirl`, `software`, `mobile`, `rutracker`, `anime`, `manga`,
  `madokami`, `books`, `all`). Persistence (history, stats, settings), the `-t` CLI flag, and
  all lookups resolve against it. See [ADR-0001](docs/adr/0001-provider-slug-identity.md).
- **`name` is a display label** — free to change (`"Movies & Series"`,
  `"General"`), never used for identity. Duplicate names across providers are
  fine (both game and manga "General").
- **CLI choices come from the registry** — every Provider's canonical `slug`
  is accepted by `-t`; optional `cli_aliases` preserve older spellings
  (`movie`, `game`, `book`). The `--by` choices are the unique union of registered
  Providers' `creator_facets`. See
  [ADR-0004](docs/adr/0004-provider-registry-drives-cli-choices.md).
- A provider declares capabilities as class attributes (`supports_subtitles`,
  `supports_episode_picker`, `supports_streaming`), default filters, presets,
  and optional creator-search facets.
- Search behaviour is declared the same way: `typed_presets` maps words typed
  after a title to a preset for that search (`typed_split`: "Berserk português"
  is the title "Berserk" plus Portuguese; General Manga, Desktop, Mobile);
  `looks_up_aliases` / `alias_catalog` let an empty search retry under the
  catalog's names (Anime, Manga, Madokami); `looks_up_authors` (Books) and
  `nyaa_title_discovery` (Anime) add their lookups; `prefer_title_matches`
  ranks by title. In a combined search a row several providers find is
  credited first to a provider another `defers_to` (General Manga defers to
  Madokami), last to `broad` ones (Movies & Series, General Games).

**ProviderGroup** is display-only nesting on the Select Provider screen
(Games, Software, Manga umbrellas). It changes menu shape, never identity —
group children stay in flat `PROVIDERS` with their own slugs.

**CombinedProvider** (`slug="all"`) orchestrates a selection of concrete
providers. It creates independent provider instances for its settings profile
and for each search invocation; it never borrows mutable registry instances.
Named profiles live under `settings.search_profiles`, with stable IDs, unique
display names, an active ID, and independent combined snapshots. Each remembers
selected slugs, per-provider engine modes/required and preferred presets,
shared name include/exclude rules, and result order. The former
`settings.combined_search` is read as Default until an explicit save migrates it;
it then mirrors the active profile for older versions. Initial settings
copy solo settings except Anime resolution presets. No fresh Anime search
requires a resolution; explicitly saved resolution choices remain respected.
The profile editor commits all nested drafts together. History replay is detached
from named profiles; saving its settings creates a separate History search profile.
CLI `--profile` and `--providers` select/override a session without changing saved
settings. See [ADR-0013](docs/adr/0013-combined-provider-search.md) and
[ADR-0015](docs/adr/0015-named-profiles-and-preset-preferences.md).

Searches retain provider/category boundaries. `SearchSession` owns attempts keyed
by provider/query group, engine, expanded query and page. One coordinator commits
completed attempts; six engine invocations share its request budget. Initial
tasks are interleaved across provider/query groups so one provider's extra
engines cannot occupy the entire queue. `SearchControl` limits each initial,
retry or pagination action to 30 seconds and scopes shorter request deadlines
to engine threads. `search_request` leaves calls outside search sessions and
downloads unchanged. Partial results survive a deadline or Enter (show results
now). Esc discards an initial search; stopping a retry/page action retains
received rows. Late workers cannot mutate a completed action.
Progress reports providers finished, distinct results ready, and pending names.
Shared rules run before per-provider hash deduplication through `result_filter`;
they match names only. Search errors become notices alongside partial results.
History's optional `search_profile` snapshots reproduce combined settings.
Creator facets stay on concrete providers. Keyword, creator and alternate-title
flows share the session executor. `SearchResults` is a list with notices and a
session reference. The result table can show an empty list while keeping
diagnostics and retry available.
See [ADR-0014](docs/adr/0014-bounded-combined-search.md) for the latency correction
to ADR-0013's original coordinator scheduling.

**Other spellings.** When a group's sources answer but no row matches its
title, `SearchSession._other_spelling_tasks` runs one more round, once:
the title as releases spell it (`result_view.search_spelling`: no catalog year
or bracketed kind, plain letters), digits for spelled-out numbers, short
romanized vowels, and the catalog names of providers that look up aliases
(they serve every provider of a combined search). At most four names per title
and three catalog lookups; a notice names each one searched. See
[ADR-0033](docs/adr/0033-other-spellings-retry.md).

## Engine

A search backend inside a provider (`SearchEngine` in `providers/base.py`):
Apibay, Knaben, Nyaa (per-category), or a site-specific scraper. A
provider fans a query out to all On engines concurrently, filters release
variants before merging on `info_hash`, and orders by title relevance for
providers that set `prefer_title_matches` (Movies & Series, Anime, Books,
Desktop, Mobile, Madokami), otherwise by seeders. This preserves
language tags when indexers give the same hash different names. Engines are mode-configurable per
provider; the mode persists under the provider's slug.

Modes are explicit: **On** participates in every fan-out, **Auto** runs only
when all On engines produced zero raw rows before filtering (or, for providers
with `auto_needs_relevant_rows`, when no raw row reaches `relevant_title_score`:
Books 3, Mobile 2), and **Off** is not contacted unless an active preset, or a
preset word typed after the title, requires it for that search.
An Auto engine also runs when there are no primary engines. APIBay
additionally keeps a bounded
last-known-good result set per normalized provider/query. Live search always
runs first; cached rows preserve `source="Apibay"` for acquisition routing
and carry presentation-only cache provenance. See
[ADR-0009](docs/adr/0009-apibay-last-known-good-and-emergency-engines.md)
and [ADR-0010](docs/adr/0010-knaben-and-explicit-engine-modes.md).

Knaben is On by default for every public-tracker provider (Mobile's Auto
engine is APIBay); where it used to be Auto, a saved Auto from before v0.10.1
turns On once (`state._knaben_on_by_default`). Each provider
maps to Knaben's normalized categories; the adapter makes one bounded v2 GET
request (unsafe/XXX rows stay hidden by v2's defaults, except in a RuTracker
search, `tracker="rutracker"`; zero-seed rows are kept with `dead`), accepts only valid 40-character info hashes, and
keeps the originating tracker as result provenance. `SearchEngine.page_fn` and
`initial_page` opt into deeper retrieval. Nyaa's RSS covers catalog page 1;
subsequent requests use chronological catalog pages. Knaben pages by 50 source
hits, before adapter filtering. `PageRows.has_more` drives exhaustion. Sessions
retain failed page cursors for targeted retry and cap each click at 24 pages,
with ten pages per source/query. Other engines explicitly report deeper
retrieval unavailable. UI refresh maps cursor and checkboxes by result identity,
then reapplies the current refinement and ordering.

`search_diagnostics.py` scopes request evidence to each engine worker through a
context variable. Transport errors swallowed by legacy adapters still appear
as search failures. Diagnostics distinguish results, empty/filtered responses,
missing or rejected login, other login errors, access blocked by an anti-bot
check (`blocked`, not retryable; `search_diagnostics.challenge` recognises
Cloudflare and DDoS-Guard pages for every source, and names the host), source
errors, timeouts, skipped engines and Off engines. An engine with nothing to
search marks itself skipped (`mark_skipped`); rows that arrive without a usable
hash make the attempt an error; a later `raise_for_status` never replaces a
failure already recorded for the same response. The empty results screen
(`ui/table.empty_search`) tells no answers (failed), some failed (incomplete),
a search the user stopped and a real empty apart. Counts describe normalized rows before dedup and
first exclusion at each ordered filter stage. A response with rows plus failed
requests remains retryable; earlier rows are retained. Generic errors never
include request URLs, headers or credential values. Credential configuration
status is labelled separately from verification, using the existing registry.
See [ADR-0017](docs/adr/0017-resumable-search-and-title-identification.md).

An engine whose `available` check fails (Manga › General's Madokami engine
without a saved login) counts as Off for that search: not contacted, not a
failure, and absent from `effective_engines`. When a whole search finds
nothing, the notices add each engine's `empty_hint` (searched, no rows) and
`off_hint` (not searched: what it covers, how to add it), plus each provider's
`empty_advice` for a sibling provider that was not part of the search. See
[ADR-0030](docs/adr/0030-empty-search-advice-and-credentialed-engines.md).

## Result

What a search returns: a `SearchResult` (`search_result.py`) per row. Common
fields are explicit: `name`, `info_hash`, `seeders`, `leechers`, `size`
(bytes), `source`, `page_url`, and optional `from_work` provenance for
multi-title / creator searches. `seeders`, `leechers`, and `size` are normalized
to integers at construction.

Source-specific acquisition identifiers live in `SearchResult.handle`:
`rt_topic_id` (RuTracker, only in results saved before v0.14.0), `fg_post_url` (FitGirl), `of_post_url` (Online-Fix),
`mdk_path` (Madokami), `lg_md5` (Libgen), `pg_book` (Project Gutenberg),
`ia_item` (Internet Archive, books and films), `fd_package` (F-Droid),
`tz_torrent_url` (Jackett/Prowlarr, stored with its API key emptied). During migration, `SearchResult` still behaves like a
mapping, so legacy reads such as `result.get("rt_topic_id")` continue to work.

Combined rows additionally carry `provider_slug`, `provider_label`,
`matched_providers`, and `matched_queries` in `extra`. Copies protect cached
source rows from these annotations. Real 40-digit hex hashes deduplicate across
providers; other identifiers are scoped by source and URL/handle. The first
matching provider in registry order supplies the row, and all origins are kept;
providers marked `broad` come last (Movies & Series, whose Knaben TV category
includes anime, and General Games, which also searches FitGirl and Online-Fix),
so a release found by a more specific provider is credited to it.
`provider_for_result` selects download capabilities and pick statistics; the
unchanged source still selects the acquisition adapter. Recommended order uses
title relevance, then the number of preferred presets matched in the originating
provider, preserving provider ordering for equal scores. Explicit result sorts
override that ranking without changing acquisition indexes.

## Acquisition

How a picked result becomes files on disk. Four styles exist, each an adapter
in `acquisition.py` behind one interface
(see [ADR-0003](docs/adr/0003-acquisition-seam.md)):

1. **magnet-direct** — result carries a real `info_hash`; build a magnet
   (Apibay, Knaben, SolidTorrents, Nyaa, YTS — and any unregistered source).
2. **magnet-lazy-resolve** (a resolver that knows why it failed raises
   `SearchError`, and the pick prints that reason) — hash lives on the topic/post page, fetched on
   demand (`fitgirl.resolve_info_hash`), or in
   a Jackett/Prowlarr row's `.torrent` (`torznab.resolve_info_hash`; rows that
   list an infohash or magnet need no request).
3. **torrent-file-handoff** — no public magnet; fetch the `.torrent` and open
   it in the system client (Online-Fix; file host is referer-gated).
4. **direct-download** — no torrent at all; stream files straight to the
   download folder (Madokami, login required; Libgen, Project Gutenberg and
   Internet Archive, one `BookAcquisition` adapter; F-Droid, whose APKs come
   only from `https://f-droid.org/repo/`).

Madokami saves two or more files from one library folder together in a folder
named after it (`madokami.download_folders`; batch items through
`acquisition.batch_download_dir`). With the `unpack_page_archives` setting on,
`unpack.py` turns downloaded archives that hold only images into folders of
pages after Madokami downloads and in-app torrent downloads (`torrent_files`
finds what a torrent wrote from its file list, or else the files under the
magnet's name modified since the download started; see
[ADR-0034](docs/adr/0034-unpack-only-what-a-download-wrote.md)). Unpacking
works in a scratch folder and deletes the archive only once the pages are in
place; any other archive is left alone.

The adapter is chosen by `result.source` via `acquisition.for_result()` —
keyed per source, not per provider, because one provider merges engines with
different styles (Games mixes Apibay, Online-Fix, and FitGirl rows). Every
consumer path drives the same interface: `magnet()` (silent; copy-magnets and
batch-aria2), `pick()` (interactive single pick), `batch_item()` (batch
handoff). A new non-standard source is one adapter plus one registry line.

## Background downloads

`downloads.py` owns session-only aria2 jobs; `manager()` is lazy and `busy()`
is the update/quit guard. `JobManager.enqueue_aria2` captures the prepared
download folder and file selection. One hidden `Aria2Engine` (`aria2_rpc.py`)
serves two concurrent torrents, with one RPC poller following magnet metadata
to its payload GID. A separate finisher optionally unpacks RPC's exact
selected paths and records a method completion once per standalone job or
successful batch group. Use a fresh group ID and `with jobs.batch():` around
batch enrollment. Failed/stopped members keep the group from counting even
if their rows are removed. Snapshots are copies, summaries are immutable,
and `on_change` signals redraws without workers writing to the console.
Stop preserves partial data; shutdown stops jobs, reaps aria2 and joins
workers. `busy()` stays true until a stopped finisher returns as well.
Files next to a picked one that a download only partly wrote are removed by
`torrent_meta.unpicked_cleanup`, never by aria2's
`--bt-remove-unselected-file`: that option also deletes files an earlier pick
of the same torrent downloaded.
The current unpack may finish, but no further archives or stats run
after cancellation. `ui/downloads.py` owns the status figure, Downloads screen,
completion notices and quit prompt; `main.py` queues single and batch jobs.
Direct downloads (Madokami, the book libraries, F-Droid) run as direct jobs
(`enqueue_direct`: a `fetch` on two workers, the same finisher, no aria2c),
from each adapter's `background_fetch`. The saved
`settings.background_downloads` switch is on by default (`ui/downloads.DEFAULT_ENABLED`;
the test baseline turns it off) and covers aria2c and direct downloads. Jobs
do not persist after exit.
See [ADR-0029](docs/adr/0029-background-downloads.md).

## Session

`TorrentSession` (`torrent_session.py`): post-pick state owner, constructed
once per torrent the user picks, alive for the download-method menu loop. It
tracks selected files (episode picker) and subtitle choice. The file list is
fetched only through the cancellable `fetch_files_meta`, before browsing or
streaming. Esc/Ctrl+C there starts nothing, a found list is kept for the
session, and a failed attempt is retried by the next explicit fetch. **Rule:
stream adapters consume the session directly; download adapters take
`session.magnet` + `session.download_indexes` projections and stay
session-unaware.**

Each streamed episode owns the VLC window it opens (`_StreamPlayer` in
`downloader.py`): leaving the episode (`n`/`b`, Ctrl+C, the backend exiting)
closes only that window, `v` reopens only it, and no delayed launch happens
after the episode ends. Other VLC playback is never
looked up or closed by process name. Keys during a stream are read by
`_read_stream_keys`: the Windows console, or the POSIX terminal in cbreak mode,
restored before `_KeyListener.set()` returns so the next menu reads keys
normally; arrow and function keys are skipped whole. The child gets
`stdin=DEVNULL`. Stream adapters return `ended`, `failed`,
`cancelled` or `unavailable`. Each torrent streams into its own folder under
`streams_folder()`, which `_stream_files_done` removes at the end when
`settings.delete_streams` is on (off by default). The backend's stderr goes to a small log in the
temp folder, so a nonzero exit is reported with its last lines.

On Windows, npm's `.cmd` wrappers for webtorrent / peerflix are resolved by
`_cli_command` and run as `node <script>`, never through cmd.exe. cmd.exe would
split a magnet at `&`, dropping `--port`/`--select`/`--out` and running the
pieces as commands. Terminal downloads wait in short steps
(`_wait_interruptibly`) because a plain `proc.wait()` holds Ctrl+C back until a
detached child exits. `build_magnet` percent-encodes the display name.

## Filters & Presets

`FilterConfig` (`filters.py`) structures result filtering (size/seeders/
keywords, plus optional `include_regex` and a name-only `name_predicate`).
Applied in order: provider defaults → required presets → CLI flags.
A `FilterPreset` is a named config with an Off / Require / Prefer selection.
`active_presets` retains required presets for compatibility; `preferred_presets`
scores matching rows without excluding others. Old active presets remain required.
Preferences choose the best alias before hash deduplication and break relevance
ties in relevance-ranked providers and combined searches, after rows carrying
tags typed with the title. A required language filter is never relaxed by a
preference. Provider settings also persist `result_sort`; combined profiles have
their own overall sort. The table's `f` refinement changes only that result view.
See [ADR-0015](docs/adr/0015-named-profiles-and-preset-preferences.md).

A required or preferred preset may also shape the search itself, not just the rows it returns
(see [ADR-0011](docs/adr/0011-presets-may-shape-the-search.md)):
`query_terms` fans one query out over extra spellings (`Toy Story` →
`Toy Story dublado`), and `require_engines` forces named engines On for the
duration of that search only — never persisted, never written back to the
engine's saved mode. Both are bounded in `providers/base.py`. This exists
because language is not a property of rows an English query returns: the
indexers file Portuguese releases under Portuguese release names, so
**Dublado (PT-BR)** has to ask different questions, not filter better answers.
APIBay retries keep the full title when a preset term is appended, so a
fallback never searches only for `dublado` or `pt-br`. `effective_engines`
is the shared source for the primary search and the search-screen status.

`language_tags.py` owns the Portuguese name predicates. Audio and subtitle
labels are interpreted separately; uploader names are not audio evidence.
The Brazilian preset requires explicit regional audio tags: `PT-BR`,
`Português Brasileiro`, etc. Generic Portuguese/dub tags and Brazilian subtitle
tags alone do not qualify. Tags remain a heuristic, not proof of track contents.

`NameRules` (`name_rules.py`) is the portable, name-only user rule contract:
all/any normalized words, a consecutive-word phrase, and excluded words. It
runs before hash deduplication in both solo and combined searches. Preset
`FilterConfig` keeps its existing source-aware semantics for repack presets.
Anime's `nyaa_category` is a saved source scope; Manga expresses scopes through
separate EN / Non-English / Raw engines (`3_1` / `3_2` / `3_3`).

`result_view.py` owns title matching and index-preserving result refinement.
The table's `f` menu filters fetched rows and sorts them without changing their
acquisition identity. `uploaded_at` is a UTC epoch timestamp (0 = unknown),
provided by sources with an upload/publication date; last-seen is not upload time.
Relevance-ranked providers prefer exact, then prefix title matches, each with
its own scorer (e.g. sequels below the original film, a program above add-ons
containing its name). `nyaa.py` supplements short queries
with one popular-catalog page when RSS contains no exact title, optionally
excluding dominant unrelated title prefixes. Original RSS rows are retained.
FitGirl and Online-Fix require query words in their parsed title.

## Resolver (creator and title search)

The resolver layer (`resolvers/`) translates a person/company name into works
to search for (AniList, TMDB, IGDB, Jikan, Open Library and keyless fallbacks). A provider opts in by
declaring `creator_facets` (e.g. anime director/studio). Facet key + creator
name persist in history as `kind="creator"` entries. Entity and works lookups
raise `resolvers.failures.CatalogError` (a `SearchError` saying why: rate
limited, unreachable, rejected key…) instead of returning an empty list, and
works may come back as a `WorkList` that records why it is short (a later page
failed, a catalog cap). Failures are never cached. After a 429, AniList calls
fail at once until its `Retry-After` passes. The `None`-returning helpers
(`_post`, `_get`) remain for the title and topic catalogs;
`titles.find_aliases` / `last_failure` report an alias lookup that AniList
failed, and the search session notes it.

`resolvers/titles.py` identifies individual works using AniList (Anime/Manga),
TMDB (Movies/Series), IGDB (Games), or Open Library (Books). `TitleMatch` pairs a
catalog-local ID with the existing `Work` contract. Year, format, author/platform
hints and ID keep same-name works selectable separately. One selected work's
extra names are fetched on demand; lookup errors are distinct from no matches.
The UI offers applicable catalogs for the selected providers, retains explicit
credential requirements, and permits manual names for every provider. Users
review at most six chosen aliases before release search; catalogs are capped
at three user-requested pages. Unicode/whitespace/case normalization removes
duplicate names without inventing translations. The chosen query list persists
in keyword history's optional `queries` field and survives settings transfer;
ordinary keyword entries with the same display title remain distinct. Creator
fan-out also bounds aliases per Work to six and preserves their title provenance.

`resolvers/topics.py` maps a keyword phrase to explicit catalog vocabulary, then
retrieves matching `TitleMatch` works. AniList term descriptions can match a phrase
whose words differ from the label (time travel → Time Manipulation). The picker
requires the user to choose the catalog term. AniList tags require 60% relevance;
all chosen genres/tags are checked on returned rows too. TMDB movie/TV discovery
uses genre/keyword IDs; IGDB combines genre/theme/mode/keyword IDs with AND.
Open Library uses a single subject. Failed or malformed responses are errors,
not empty matches. Software purpose discovery is unsupported.

`ui/discovery.py` bounds a journey to three catalog pages, three selected works,
two names per work, and an explicit release-query review. Combined searches clone
the profile and intersect its selected providers with catalog compatibility;
the original selection is unchanged. The review names the effective providers.
Searches use the existing session executor and persist exact queries in history.
See [ADR-0018](docs/adr/0018-client-handoff-and-topic-discovery.md).

## Torrent client

`qbittorrent.py` implements optional WebUI API v2 authentication, duplicate
checks, additions and read-only client progress. URL/login values belong to the
credential registry and separate credential transfer. Each explicit flow owns a
cookie session (qBittorrent 5.2+ answers with other status codes and JSON
counts), uses eight-second requests, validates the endpoint response and
does not follow redirects or automatically retry mutations. Acquisition adapters
expose `client_payload` for magnets or torrent files; direct downloads have none.
Torrent identities hash the original bencoded info bytes. An acknowledgement
without client confirmation stays pending, and ambiguous failures advise checking
the client. Existing torrents are never moved or recategorized. The UI sends full
torrents after destination review and shows timestamped client snapshots with R
to refresh. Client API progress is separate from method-completion statistics.

## Store

`bookmarks.py` stores search snapshots or complete result mappings under the
top-level `bookmarks` list. Stable IDs identify saved entries; canonical result
identity prevents duplicates and gates refresh updates. Missing refreshed rows
retain their old handles and fetched time. Reopening uses the acquisition seam;
comparison uses the existing table and original result indexes. `result_details`
provides offline listing metadata and separately labelled filename hints.

`store.py` is the single owner of `filter_state.json`: machine-stable location,
legacy-copy consolidation, in-memory view, inter-process lock and saving.
Everything above it (`state.py` engine modes/settings/history, `stats.py`
counters, bookmarks, profiles, imports) changes state through operations and
never touches the file. `store.update(op)` is best-effort, saved in the
background about a second later and at exit;
`store.commit(op)` is an explicit action saved at once. Each save locks, re-reads
the file, replays this session's operations onto it, writes/fsyncs a sibling
temporary file and atomically replaces it. Another window's changes are kept,
and `store.read()` picks them up. A commit failure raises, preserving the prior
file and view so the UI can report it and keep the draft. An unreadable file
makes the store unavailable: nothing is written until retry or a set-aside at the
startup prompt (`ui/storage.py`), which uses the file instead when another
window has repaired it meanwhile. Saved values of the wrong kind are skipped or
fall back to their defaults. See
[ADR-0019](docs/adr/0019-operation-based-settings-and-safe-direct-downloads.md).

`settings_backup.py` validates versioned transfer documents, allowlists portable
settings, prepares detached merge/replace candidates and previews, and excludes
credentials from normal exports. Separate credential documents go through the
credential store's atomic writer. Import resets omitted runtime provider options
before reloading persisted preferences. See
[ADR-0016](docs/adr/0016-portable-settings-and-saved-results.md),
[ADR-0002](docs/adr/0002-single-store-for-persistence.md) and
[ADR-0006](docs/adr/0006-machine-stable-state-path.md).

## Launcher

`torrent-finder` is the canonical package command. `launcher_alias.py` owns the
fixed quick-command presets, install-aware forwarding targets, collision and
ownership checks, and optional Windows user-PATH update. `ui/launcher.py` owns
the selector and confirmation flow. See
[ADR-0007](docs/adr/0007-managed-terminal-command-presets.md).

## Terminal Layout

Main and What's Next menus expose general quick actions, which contain bookmarks.
`main._quick_actions_flow` receives an optional provider: search-specific actions
choose a scope only when it is absent. A provider-bound entry keeps that scope.
`_bookmarks_flow` shares reopening, saved searches, comparison and refresh across
these entry points. Expanded result rows retain the normal background and use
the cursor bar and bold for focus. Random tips (`arrow_select(tip=...)`, at
most 180 characters) sit under the keys only when the window has rows to spare,
so they never cost list rows. What's Next has unique case-insensitive letter
shortcuts (M stays an alias of P, choose provider) and Tab for quick actions;
its key bar names only what its rows do not show.

`ui.prompts.download_complete_prompt` offers Continue or Back after actions from
the download menu. Back (including Esc/Ctrl+C) returns to the same `TorrentSession`
or batch selection; it never repeats a handoff. Summary text stays in the selector
context so compact layouts retain it. `_batch_handoff` and `_batch_aria2` return
the navigation choice to `_batch_flow`. A partial client handoff offers retry of
failed or unattempted items only. Failed downloads keep their error output
until acknowledged, then return to download options.

A viewport is the terminal's current width and height, which may change while
an interactive screen is open. `ui/layout.py` owns terminal-cell-aware
cropping and marquee primitives. Selectable rows remain one physical line so
cursor movement and height windowing are stable; contextual hints,
descriptions, footers, result metadata and torrent info may wrap by terminal
cells. `ui/keyboard.py` reads Windows console key events so a typed `à` is not
mistaken for the prefix of a special key.

The result table progressively removes columns as the viewport narrows and
shows the selected result's full name and hidden fields below it. Selectors and the
result table watch live size changes. Streaming headers reserve their measured
wrapped height before subprocess output begins. See
[ADR-0008](docs/adr/0008-responsive-terminal-layout.md).

Every frame follows the Quiet layout of `ui/theme.py`: a header line naming the
screen (continued on a second line when long) with an optional status on the
right, two-cell margins, a cursor bar, aligned state and hint columns, and one
key bar parsed from the footer string; prose in a footer is shown above the
keys. Main-screen logs start at column 0. Short viewports drop the spacer lines.
Windowed selectors show position in the header instead of extra “more
above/below” rows and accept PgUp/PgDn/Home/End. Action-only menus scroll too.
See [ADR-0020](docs/adr/0020-quiet-terminal-design.md). In the Athanor design,
`ui/chrome.py` puts that content in a double-line frame whose top edge carries
the header, with a message line above and a status line below; Simple shows
announcements on a notice line above the keys. Windows under 30×8 draw one
"Enlarge the window" line. Section headings stay with their first row.
Screens ask `theme.view_height()` for their rows. See
[ADR-0022](docs/adr/0022-athanor-design.md).
Search notices collapse to one line in short windows; `n` opens a notice
browser without resetting the result selection. Mixed results show provider
labels and selected-row provenance even when columns collapse.

A **theme** is a `theme.Palette`: one colour per fixed role (accent, sky,
steel, deep, fill, good/warn/bad), belonging to a **design**: Athanor (framed,
five colourways that add page, text, ink, frame and bar colours) or Simple. `theme.apply()` rebinds the roles and the
consoles' markup styles; screens read roles at render time and name roles in
markup, never colours. The appearance also has a focus style (cursor bar or
filled row) and a density (compact keeps the short-window layout at every
size via `theme.roomy`). Startup resolves `--theme`, `TORRENT_FINDER_THEME`,
the saved `settings.appearance`, then Citrinitas; Settings › Appearance
previews and saves. See [ADR-0021](docs/adr/0021-themes.md). Athanor's
**painting** is a separate saved choice, recoloured by the colourway; the
terminal shows it, through the Windows Terminal profile or an exported image.
The saved painting side chooses right (default), left or both sides, the last
with a faded plate on the left: its usual companion (`paintings.FACING`) or the
saved `appearance.companion` (`paintings.left_plate`), chosen with **L** in the
painting list. Paintings are about a window's height in dots (1080) and drawn
one dot per pixel. A **wide** work always goes
across the window (`paintings.placed`). Edges toward the text dissolve into the
page (`paintings.dissolve`); paintings are cropped and screened at build time.
The profile's tab icon is a lantern in the palette's colours; the look's
version (`terminal_profile.LOOK_VERSION`) ends every picture name, and a stale
profile is redrawn at start. See
[ADR-0031](docs/adr/0031-paintings-without-frames.md).
Each design also keeps the profile's **font** and **text size** (bundled pixel
fonts for Athanor, Windows' own for Simple; `terminal_profile.FONTS`). The
profile is a fragment Windows Terminal re-reads whenever its settings.json
changes; `terminal_profile.refresh()` updates that file's modification time
after each write so open tabs follow at once. See
[ADR-0026](docs/adr/0026-profile-fonts.md). Athanor's profile has a full or a plain
look (no scheme, picture or font), and "Open from other tabs" makes the
command started in another Windows Terminal tab hand over to a profile tab
(`terminal_profile.open_tab`, `main._opened_in_profile_tab`). See
[ADR-0027](docs/adr/0027-profile-look-and-other-tabs.md).

Rows may carry styled labels and hints; an `intro` summary sits under a
header; `?` lists a screen's keys. A selector is a **work block**
(`selector.columns`): a list column as wide as its rows, from the first row,
with its help, notices, rule and keys right under it; the rest of the window
is left to the painting. From 120 columns a selector whose rows have help
shows an **inspector pane** for the focused row (its help, then
`SelectItem.inspect` lines; the main menu's come from `ui/inspector.py`) right
beside the list. Rows kept for the longest help keep the keys steady while the
focus moves. When the pane does not fit, the focused row's `inspect` lines
follow its help, never costing list rows. See
[ADR-0032](docs/adr/0032-work-blocks.md), which amends
[ADR-0023](docs/adr/0023-inspector-pane.md) and
[ADR-0025](docs/adr/0025-tall-windows.md). The main menu groups CONTINUE (the newest
search; a plain keyword search reopens the field with its query), SEARCH and
TOOLS, with hints saying what each row will search, and a header status for
the version, a pending update and this session's network verdict. Search
progress has a line per provider (`SearchProgress.providers`); the focused
result shows `result_details.release_tags` and, under Recommended order,
`result_view.ranking_notes`.

## Credentials

Optional per-site logins/API keys, read from environment variables or
`subtitle_credentials.json` with environment taking precedence.

`credential_registry.py` is the integration seam: each `CredentialSpec` owns
typed fields, required/optional rules, display metadata, status/save/clear
semantics, and one lazy verifier adapter. `credentials.py` owns generic
environment/file storage; `ui/credentials.py` owns rendering and interaction.
See [ADR-0005](docs/adr/0005-credential-registry-owns-integration-metadata.md).

The credential file uses the same machine-stable directory as settings. Legacy
copies migrate only when the destination is absent, per integration, with newest
fields kept together. Read failures never become a writable empty store; writes
use an atomic replacement, and the file is read again when another window has
saved it. Existing stable files, including explicit clears,
win over legacy copies. Logins no integration has any more (`RETIRED_CREDENTIALS`)
leave the file at the next start. Madokami refreshes its session when credentials
change. `SearchError` carries actionable login failures through search fan-out
to the UI. See [ADR-0012](docs/adr/0012-stable-credentials-and-safe-updates.md).

## Updates

Updates run in the app's own terminal (see
[ADR-0024](docs/adr/0024-in-place-updates.md)). A copy counts as a checkout only
when `torrent_finder/` is at the top of its Git repository. `updates.run_update` runs each
installer command hidden (`CREATE_NO_WINDOW` on Windows, a new session
elsewhere), writes its output to update.log and parses it into stages for the
display; Ctrl+C during a command only shows a note. pip and pipx installs run
this Python's `pip install --upgrade --progress-bar raw`, whose `Progress <done>
of <total>` lines give the download percentage, then `pipx upgrade` to refresh
pipx's records and command; pipx alone updates when its venv has no pip or it
tracks a file, URL or git source. A nonzero exit from the command that installs
is a failure; pipx failing only to refresh after pip leaves the update in place
with a note.

On Windows the running launcher cannot be replaced but can be renamed. The
update reads all metadata first, clears Python's metadata cache (which keeps the
launcher zip open), renames in-use launchers to `<name>.exe.<8 hex>.old`, and
refuses to start pip while any installed file is held open, because pip does
not restore files it already moved when a later move fails. Launchers the
installer did not replace are put back; moved ones still running go into the
`moved_launchers` setting and are deleted at a later startup. A successful
package or checkout update raises `RestartRequested` after a key press;
`main()` records the session, flushes the store and starts the app again the
way it was started (exec on POSIX; on Windows the old process waits for the new
one). `consume_update_report` still reports results that versions before this
recorded in update-status.json.

`ui/update_progress.py` renders the stage, a bar (the download percentage and
bytes while pip reports them, a pulse otherwise, full only on success), elapsed
time and the detail text; binaries open Releases.
`--preview-update [success|failure]` bypasses normal startup, settings loading,
usage stats, and installers. `scripts/preview_update.py` exports a browser replay
from the same renderer for visual QA. Neither preview changes update status or
opens the application.

## Languages

The **interface language** translates what screens draw; the English text is
the key. `i18n.t("Back")`, `i18n.tn("{n} result", "{n} results", count)`
and `i18n.N_()` (marks text defined at import time) look a message up when
a screen draws, never at import, so a run can switch language; a missing
translation shows the English. A **context** (`ctx="engine mode"`) tells
identical English apart: engine mode Off is *Nunca*, preset state Off is
*Não*. Identity never sees a translation: comparisons, persisted values and
lookups keep English or a key (a translated label would unmask the IP in
`security.py`'s warning).

**Catalogues** are the JSON files in `assets/locales/<code>/`, all merged;
English needs none. Shipped: `en` and `pt-BR`; `qps` is a pseudo-locale for
development that brackets, accents and pads every message. Startup resolves
`--lang`, `TORRENT_FINDER_LANG`, the saved `settings.language` (`auto`, `en`
or `pt-BR`), then the system's **display language** (not its regional
format, which only suggests a language), then English. Tests run in English.
`scripts/i18n.py` extracts messages, lists what a language lacks and runs
the checks `tests/test_i18n.py` enforces; `docs/i18n/pt-BR.md` is the style
guide. See [ADR-0028](docs/adr/0028-interface-languages.md).

## Code map

Everything lives in the `torrent_finder/` package; `torrent-finder` and
`torrent` both map to `torrent_finder.main:main`. Paths are relative to the
package. The sections above explain the concepts.

**Entry and startup.** `__init__.py` (version from Git tags in a checkout,
built version elsewhere). `main.py` (argparse and the top-level flows: search loop,
quick actions, bookmarks, What's Next; `_available_facets` hides a creator facet
whose credential is missing when it has no keyless fallback). `__main__.py`
(`python -m torrent_finder` and the PyInstaller binary). `torrent.bat` (repo
root, Windows launcher for a clone). `terminal_check.py` (plain-ASCII advisory
for terminals without VT processing or `TERM=dumb`, with the `winget` and
`VirtualTerminalLevel` fixes). `security.py` (network exposure warning through
`ip-api.com`, or `ipinfo.io` when that fails). `constants.py` (shared console, trackers, `user_data_dir()`,
`machine_state_dir()`, legacy-location discovery, `get_download_dir()`).
`utils.py` (formatting, seed colours, the Esc listener, `build_magnet`).

**Providers and search.** `providers/`: the registry with `ProviderGroup` and
CLI choices (`__init__.py`), `base.py` (`BaseProvider`, `SearchEngine`, engine
modes, preset query shaping, the APIBay, Nyaa RSS, Knaben and SolidTorrents
calls, and the Nyaa/Knaben paging hooks),
`movie_provider.py`, `game_provider.py`, `online_fix_provider.py`,
`fitgirl_provider.py`, `software_provider.py`, `mobile_provider.py`,
`rutracker_provider.py`, `anime_provider.py`, `manga_provider.py`,
`madokami_provider.py`, `book_provider.py` (YTS lives in the movie provider),
and `combined_provider.py`. A provider may set
`nyaa_category`, `creator_facets`, `prefer_title_matches` with `title_relevance`,
and `_sort_results` for ties (Books: Gutenberg, Libgen, torrents, then scans; Madokami: a series folder
before its contents). Search runs in `search_session.py`, `search_control.py`
(deadlines, Retry-After pauses), `search_diagnostics.py` and `search_errors.py`;
rows are `search_result.py`; `search_profiles.py` holds named profiles. Source
clients: `knaben.py`, `apibay_cache.py`, `nyaa.py` (catalog supplement),
`fitgirl.py`, `online_fix.py` (RuTracker has no client: its provider and the
`backs_up_with_rutracker` engines ask Knaben's listing;
[ADR-0037](docs/adr/0037-rare-films-and-rutracker-through-knaben.md)), `torznab.py`
(the user's Jackett/Prowlarr, an engine only while its feed is saved;
[ADR-0035](docs/adr/0035-rutracker-through-jackett-or-prowlarr.md)),
`madokami.py`, `libgen.py`
(mirror failover, keyed download link, chunked download), `open_books.py`
(Project Gutenberg's catalog file and the Internet Archive's library scans;
[ADR-0036](docs/adr/0036-open-libraries-for-books.md)), `open_films.py` (the
Archive's films: search rules, parts, resumed downloads), `fdroid.py`.
Filtering and ranking: `filters.py`, `language_tags.py`, `name_rules.py`,
`result_view.py`, `result_details.py` (listing metadata, filename hints,
`release_tags`).

**Resolvers.** `resolvers/__init__.py` re-exports the common types;
`resolvers/types.py` defines `CreatorFacet`, `Entity` and `Work`; facets
expose `search_entities(name)` and `list_works(entity, page)` → `(works,
has_more)`. `failures.py` holds `CatalogError` and `WorkList`. `anilist.py` (anime director and studio, manga writer), `jikan.py`
(manga magazines), `wikidata.py` (keyless movie and game fallback),
`openlibrary.py` (authors, works by edition count), `tmdb.py`, `igdb.py`, and
`movies.py` / `games.py`, which pick TMDB or IGDB when configured and Wikidata
otherwise. `titles.py` and `topics.py` serve alternate titles and discovery;
the package-level `creator_search.py` runs the picked works through the
search session.

**Acquisition and downloads.** `acquisition.py`, `torrent_session.py`,
`torrent_meta.py` (file list through aria2c, episode numbers, video and
subtitle classification, `match_subtitles_for`, `--select-file` ranges),
`torrent_info.py` (source-page details for Nyaa, APIBay and YTS),
`downloader.py` (aria2c, webtorrent, peerflix, VLC and quiet mode),
`downloads.py` (session job manager), `aria2_rpc.py` (hidden aria2 engine),
`direct_download.py` (safe names, `.part` files, numbered names), `unpack.py`,
`qbittorrent.py`, `subtitles.py` (subliminal) and `jimaku.py`.

**Persistence.** `store.py`, `state.py` (settings and history operations,
including the migrations from boolean engine toggles and display-name keys),
`stats.py`, `bookmarks.py`, `settings_backup.py`, `credentials.py` and
`credential_registry.py`.

**Appearance, languages, launcher and updates.** `paintings.py` (catalogue in
`assets/paintings`, a dependency-free 1-bit PNG reader and writer, recolouring,
export; `scripts/build_paintings.py` rebuilds the assets), `terminal_profile.py`,
`i18n.py` (interface languages: lookup, catalogues in `assets/locales`,
startup resolution, the `qps` pseudo-locale; `scripts/i18n.py` extracts and
checks), `launcher_alias.py`, `updates.py`.

**UI (`ui/`).** `__init__.py` marks the UI package. Frame and layout:
`display.py` (alternate screen, flicker-free frames), `theme.py`, `chrome.py`,
`layout.py`, `selector.py`, `inspector.py`,
`keyboard.py` (Windows key events), `selection.py` (shared multi-select mechanics).
Screens: `prompts.py` (menus, download method, confirmations, provider source
menu), `table.py`, `result_filters.py`, `search_progress.py`,
`search_diagnostics.py`, `streaming.py`, `appearance.py`, `history.py`,
`stats.py`, `tips.py` and `tips_page.py`, `creator.py`, `titles.py`,
`discovery.py`, `combined.py`, `name_rules.py`, `bookmarks.py`, `backup.py`,
`credentials.py`, `qbittorrent.py`, `launcher.py`, `storage.py` (unreadable
settings at startup), `downloads.py` (background jobs) and `update_progress.py`.
