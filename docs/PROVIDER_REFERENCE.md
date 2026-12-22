# Provider reference

What each provider searches today, how it ranks and falls back, and what to
expect from it. How to use them is in the
[user guide](guide.md#providers-and-sources).

The counts come from the [October 2026 audit](audits/2026-10-03/README.md) of
v0.7.0: live searches, whose raw evidence and method are kept there. Defaults,
ranking and several sources have changed since, so read the counts as what a
source held then, not as today's results. Later live checks are dated.

## Reading the counts

A **provider** is a category or dedicated source selected in the app. An
**engine** is one of the sources it searches. Several providers reuse the same
engine; those are not independent catalogs.

- **On:** searched normally. **Auto:** a fallback for when the On engines
  return no raw rows (Books and Mobile also when no raw row is the title; see
  their sections). **Off:** not searched by default. The only engine Auto by
  default is Mobile's APIBay; Knaben is On everywhere and can be set to Auto.
  Required or preferred presets, and a preset word typed after the title, can
  add engines to a search, even engines saved Off.
- Each provider received 32 queries: 24 titles, products or artists, seven
  variants and one synthetic negative. Counts use the **31 nonnegative
  queries**; several queries can refer to one work.
- A **title candidate** is a normalized title or alias match with known
  exclusions. It may still be the wrong work, edition, language or product.
  These numbers are not download success rates or catalog recall.
- Engine counts test each source alone, including engines that are Off. They
  cannot be added, because sources overlap. Provider counts replay the v0.7.0
  defaults, when Knaben was Auto. Online-Fix counts use a slower second pass.
- A blocked or skipped request is **unknown**, not proof of a missing title.
  Most SolidTorrents requests were skipped, so its counts say little.
- The audit did not download content, verify magnets or files, check peers or
  test installs.

## Changes since v0.8.1

What changed and when; the sections below describe the result.

- **v0.10.1 (2026-10-13): Knaben On by default** for Movies & Series, General
  Games, Anime, General Manga and Books, beside the other engines (Desktop and
  Mobile had it since v0.8.0). A saved Knaben Auto from before turns On once;
  an Auto chosen afterwards is kept.
- **v0.10.2 (2026-11-04): Madokami in General Manga**, and empty searches name
  the sources they left out.
- **v0.11.0:** a seed minimum no longer removes rows without a swarm (Madokami,
  FitGirl, Online-Fix), and Madokami results are not reused after a login
  change.
- **v0.12.1 (2026-11-29): titles as releases spell them**
  ([ADR-0033](adr/0033-other-spellings-retry.md)).
- **2026-12-09 (after v0.12.2): sources re-checked live.** Libgen's `get.php`
  rows, YTS's new address, SolidTorrents' numeric categories and seeders,
  FitGirl's and Madokami's page checks, RuTracker as its own provider with
  Jackett/Prowlarr in every category
  ([ADR-0035](adr/0035-rutracker-through-jackett-or-prowlarr.md)), and
  Podnapisi and TVsubtitles dropped from the subtitle sources.

## Overview

| Provider | Title-candidate queries, v0.7.0 defaults | Today |
|---|---:|---|
| [Movies & Series](#movies--series) | 30/31 | Strong discovery; Portuguese releases need the Portuguese title. |
| [General Games](#general-games) | 27/31 | Complementary sources: FitGirl and Knaben found the most. |
| [Online-Fix](#online-fix) | 24/31 | Its search is literal and slow (one every ten seconds). |
| [FitGirl](#fitgirl) | 24/31 | Spelling fallbacks cover most missed titles. |
| [Desktop Software](#desktop-software) | 26/31 | Knaben supplies much of the breadth. |
| [Mobile / Android](#mobile--android) | 21/31 | Several gaps; F-Droid (Off) fills free and open-source ones. |
| [RuTracker](#rutracker) | Unknown | Needs Jackett or Prowlarr: the site blocks programs. |
| [Anime](#anime) | 31/31 | Nyaa leads; categories and paging reach further. |
| [General Manga](#general-manga) | 28/31 | Language categories and alternate names help. |
| [Madokami](#madokami) | 27/31 | Needs a login; results are often folders. |
| [Books](#books) | 28/31 | Ranked by title and author. |

Enabling every engine added a candidate for only one extra query in the audit
(Books, 29/31). That does not show that optional engines add nothing: many
source cells were unknown, and further editions of a title already found do not
raise the count.

Every provider of public trackers also has a **Jackett/Prowlarr** engine: On,
but searched only while a feed is saved in Credentials, and only for the
provider's own Torznab categories. It was not part of the audit.

## In every provider

- **Other spellings.** When the sources answer but no row matches the title, one
  more round searches it as releases write it: without a catalog's year or kind
  (`(1991)`, `[1991]`, a bare past year, `(1997 TV series)`, `(manga)`; a year
  still to come stays), in plain letters (macrons and romanized circumflexes as
  long vowels, other accents dropped, curly quotes straight, full-width as
  ASCII), in digits for spelled-out numbers, and with short vowels for romanized
  long ones (`ou`, `oo`, `uu`). Anime, General Manga and Madokami add AniList's
  names, which serve every provider of a combined search. At most four names
  per title and three catalog lookups; release tags and a typed preset word
  stay on the search. A qualifier that still finds some matching releases
  (`Berserk (TV)`) is not retried.
- **Empty searches** name the sources left out: General Manga's Nyaa (Raw),
  Nyaa (Non-English) and Madokami, Mobile's F-Droid, and each dedicated
  provider's General or Desktop search.
- **Failures.** An anti-bot check (Cloudflare, DDoS-Guard) is reported as
  *blocked*; a page that is not a search result is a failure, not an empty
  search.
- **Combined searches** list a release several providers find under the most
  specific one: Anime before Movies & Series (whose Knaben TV category includes
  anime), FitGirl before General Games, Madokami before General Manga.

## Movies & Series

**Scope:** movie and television listings, as magnets.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| APIBay | On | 15 |
| Knaben | On | 30 |
| Nyaa, live action (`4_1`) | On | 9 |
| YTS | Off | 22 |
| SolidTorrents | Off | 2 observed; 30 cells skipped |

**Ranking.** Movies rank by `movie_title_score`: the film above its sequels and
remakes. Release tags typed with the title don't count against it, numbers match
words and roman numerals ("Part 2" = "Part Two"), a year in the query must
match, and each title of a `Матрица / The Matrix [...]` listing is scored.

**Portuguese releases** are usually named with the Portuguese title. Searching
`Procurando Nemo`, or adding it through Identify title, finds them; `Finding Nemo
pt-br` found none in the audit. A tagged query also searches the bare title, and
releases carrying the typed tags lead among equally good titles.

**Limits.** YTS added no query the default engines missed. Nyaa here is the
live-action English category, not a general movie index. Knaben and Nyaa have
**Load more**.

**YTS** is asked at `movies-api.accel.li` (yts.gg redirects to yts.pw); an
answer that is not its API is a failure. Torrent info asks `movie_details` by
the row's id.

## General Games

**Scope:** games across general indexes and two release sites. FitGirl picks
read the magnet from the post; Online-Fix picks open a `.torrent`.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| APIBay | On | 3 |
| Online-Fix | On | 12, slower pass |
| FitGirl | On | 24 |
| Knaben | On | 24 |
| SolidTorrents | Off | 1 observed; then failed or rate-limited |

FitGirl and Knaben were complementary. Native-script, platform and
repack-suffix queries were weak. Results are ordered by seeders, not by title.

**Source and platform words.** FitGirl and Online-Fix drop words such as
`fitgirl`, `repack`, `dodi`, `online-fix`, `linux` and `pc` before searching, so
`Cyberpunk 2077 fitgirl` finds its post. The general indexes still receive them,
because torrent names there often contain those words.

**Shared requests.** Both game providers share FitGirl's and Online-Fix's
searches: a concurrent identical search waits for the first, and the same title
within 30 seconds reuses its rows. A failed search is not reused.

Only Knaben has **Load more**. See [Online-Fix](#online-fix) and
[FitGirl](#fitgirl) for those sites' limits.

## Online-Fix

**Scope:** the site's multiplayer and co-op releases. Search and download need
no account. A pick saves the post's `.torrent`; a listed post is no proof that
multiplayer works.

**Engine:** Online-Fix (On), no **Load more**. **24/31** queries had a title
candidate in the slower pass.

- **Ten-second spacing.** The site refuses searches closer together. Searches
  from both game providers pass through one gate that spaces them, and its
  "wait N seconds" box is waited out once when the engine's time allows;
  otherwise it is a retryable failure (`r`).
- **Result blocks only.** Rows come from the search page's `news news-search`
  blocks, never its sidebar. HTTP errors and pages that are neither results nor
  the search form are failures.
- **Literal matching.** `Don't Starve Together` found nothing while `Starve`
  found the post, and Raft's exact listing was not in the first two search
  pages. There is no automatic shorter-title retry, because each extra search
  costs ten seconds of a 12-second budget: when a multi-word search finds
  nothing, the app suggests one distinctive word.

Evidence: [cooldown replay](audits/2026-10-03/cooldown-evidence.json) and
[source comparisons](audits/2026-10-03/source-comparisons.json.gz).

## FitGirl

**Scope:** FitGirl's own site; General Games searches the same one. A pick reads
the magnet from the post.

**Engine:** FitGirl (On), no **Load more** (a search reads up to two result
pages). **24/31** queries had a title candidate. Lethal Company and Portal 2
were not found.

- **Title checks ignore apostrophes**, so `Baldurs`, `Baldur's` and `Baldur’s`
  match each other.
- **Two spelling fallbacks** when no post matches the title: the final number
  written the other way (`Civilization VI` → `Civilization 6`, `Grand Theft
  Auto 5` → `Grand Theft Auto V`), then possessive endings dropped (`Baldurs
  Gate 3` → `Baldur Gate 3`). Posts found this way must still match the typed
  title.
- **DDoS-Guard** stands in front of the site and lets the app through for now. A
  page without WordPress's `search-results` or `search-no-results` body class is
  a failure.

## Desktop Software

**Scope:** desktop applications for Windows, macOS and Linux.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| APIBay | On | 8 |
| Knaben | On | 26 |
| SolidTorrents | Off | 1 observed; 30 cells skipped |

APIBay averaged 5.4 s per program and Knaben 0.8 s. APIBay stays On because most
of its rows were not among Knaben's 50 (VLC 0/93, DaVinci Resolve 8/92, Ableton
Live 21/88). SolidWorks, Ubuntu 24.04, Photoshop portable, `Office português`
and a Cyrillic Photoshop query had no candidate.

**Ranking.** A listing is the program itself when only details follow its name
(version, year, edition, platform, language, packaging). Another name word means
another product: Lightroom, Elements, bundles, plugin packs and AutoCAD LT rank
below the program searched.

**Platforms.** One typed after the name (`mac`, `windows`, `linux`, `portable`)
applies that preset for the search, searches the name alone too, and lists
tagged releases first.

Only Knaben has **Load more**. Versions, platforms and installability are what
the listings claim, not verified.

## Mobile / Android

**Scope:** Android apps and games, not iOS.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| Knaben | On | 21 |
| APIBay | Auto | 1 |
| SolidTorrents | Off | 2 observed; 30 cells skipped |
| F-Droid | Off | 5 of 24 titles, probed separately |

APIBay averaged 5.6 s and found only VLC, with rows Knaben also had. As the Auto
engine it runs when Knaben returns nothing, or only other apps naming the query.
Several games and apps stayed unresolved.

**Ranking.** The app itself (its name followed only by version, edition or
packaging details) ranks above look-alikes and add-ons. Names inside brackets
(`Pixel Gun 3D (Pocket Minecraft Edition)`) and "… for Minecraft" add-ons rank
below.

**Typed tags** (`Minecraft obb`, `… apk`, `… mod`) apply the matching preset for
the search, search the name alone too, and list tagged releases first. **APK
only** is usually better as Prefer than Require: requiring the word `apk`
removed all 21 Stardew Valley rows.

**F-Droid** searches the official repository's public API. It fills gaps for
free and open-source apps (Organic Maps, K-9 Mail and AnkiDroid were found
nowhere else) and has no commercial games.
- Rows show the exact package: `VLC [org.videolan.vlc]` ranks above
  `VlcFreemote`.
- A pick downloads the suggested version's APK from `https://f-droid.org/repo/`
  and refuses any other address. Some apps publish one build per CPU type: the
  done panel says so and links the package page.
- Android checks the APK's signature on install. F-Droid's PGP signature
  (`.apk.asc`) is linked, not checked.

Only Knaben has **Load more**.

## RuTracker

**Scope:** a general tracker with its own row on the main menu.

**Engines:** both On, and exactly one runs. **Jackett/Prowlarr** is searched
while a Torznab feed is saved in Credentials; the direct **RuTracker** engine
only while none is. Neither has **Load more**.

- **The site blocks programs.** On 2026-12-09 `login.php`, `tracker.php` and
  `viewtopic.php` returned 403 with Cloudflare's browser check, the mirror
  rutracker.net did the same, and the official API answered "Temporarily
  disabled". The app does not get around the check.
- **Through Jackett or Prowlarr**, the tool keeps the RuTracker login (and may
  need FlareSolverr)
  ([ADR-0035](adr/0035-rutracker-through-jackett-or-prowlarr.md)).
- **Directly**, a blocked search says so (not a password problem), ends with a
  link to the same search on rutracker.org, and is not attempted again for five
  minutes. A captcha waits five minutes too, since logging in once in a browser
  clears it. A rejected login is not retried until the credentials change.

Catalog coverage is **unknown**, not 0/31: the audit's five probes met the same
check and the other 27 cells were skipped.

## Anime

**Scope:** anime torrents. Nyaa searches `1_2` (English-translated) by default;
non-English, raw and all-anime categories can be chosen.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| Nyaa | On | 30 |
| Knaben | On | 28 |
| APIBay | Off | 9 |
| SolidTorrents | Off | 3 observed; 29 cells skipped |

**Ranking.** Matching titles come ahead of incidental word matches. This matters
for short titles: Knaben's first 50 rows for `Saki` were unrelated shows with
"Saki" inside a longer title. When Nyaa's recent feed has no exact match for a
short title, one catalog lookup adds its popular releases.

**Other names.** A title that matches nothing is retried under AniList's names,
as in [General Manga](#general-manga): `Mahjong Hishoden: Naki no Ryuu` finds
`[Orphan] Mahjong Hishouden Naki no Ryuu`.

**Paging and categories.** Nyaa and Knaben have **Load more**. Nyaa's second and
third pages for Saki held 75 and 60 releases the first lacked, and its
non-English and raw categories 123 and 150. A category is not proof of a
language track.

## General Manga

**Scope:** manga in translated, raw and non-English views.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| Nyaa (EN), category `3_1` | On | 26 |
| Nyaa (Raw), category `3_3` | Off | 22 |
| Nyaa (Non-English), category `3_2` | Off | 13 |
| APIBay | On | 2 |
| Knaben | On | 28 |
| Madokami | On, with a saved login | see [Madokami](#madokami) |

The three Nyaa categories are complementary. Results are ordered by seeders, not
by title. All Nyaa engines and Knaben have **Load more**; One Piece's second and
third English pages each held 75 releases the first lacked.

**Languages.** The Portuguese, Spanish, French, Italian and Raw presets rank or
require tagged names and search the matching Nyaa category even when it is saved
Off. A language typed after the title (`Berserk português`) applies its preset,
also searches the title alone, and says how many results carry the tag.

**Other names.** AniList's names for the work are searched when nothing matches,
only if AniList lists the typed text as a title or synonym (long vowels and
hyphens aside) or, for two words or more, its top match's title begins with it.
- `Yokohama Shopping Log` finds `Yokohama Kaidashi Kikou`; `Attack on Titan`
  maps to `Shingeki no Kyojin`.
- The names are the romaji title as releases write it, the English title, and
  synonyms the romaji contains. AniList finds only its own spelling, so up to
  three requests are made: as typed, with short vowels, and without the words
  that may hide a long vowel.
- AniList resolved all 11 ordinary English/romaji swaps tried, so no other
  catalog was added.

**Still empty:** `Shumatsu no Valkyrie`, because AniList's manga search doesn't
list that spelling, and `Shojo Shumatsu Ryoko`: a short spelling can't be
lengthened. With macrons, `Shōjo Shūmatsu Ryokō` finds releases.

## Madokami

**Scope:** a private direct-download manga library. An account is required.

**Engine:** Madokami (On), no **Load more**. **27/31** queries had a title
candidate.

- **Rows are named from the library path**: `One Piece [series folder]`, `One
  Piece › One Piece [Viz] [folder]`, `Berserk › Berserk v01.cbz [file]`. Other
  areas are named: `[Raws · series folder]`, `[Doujinshi · …]`,
  `[Oneshots · …]`, `[Novels · …]`.
- **Ranking.** The series named as searched, and everything inside it, comes
  first; then spin-offs and other areas, then titles that contain the words.
  Matches found only through other names or authors come last.
- **Other names.** A title that matches nothing is retried under AniList's
  names. The site search finds nothing when the query has punctuation such as
  `:`, so an empty search is retried once without it.
- **Folders** open in place, with file sizes; each is listed at most once per
  pick. Chapter, volume and language words are often missing from folder names:
  requiring `c001` removed every One Piece and Berserk folder.
- **Downloads.** Two or more files from one library folder share a folder named
  after it, and a later single file joins it. **Unpack page archives** can turn
  each archive into a folder of pages.
- **Login.** Only a 401 asking for Basic auth is a rejected login; any other
  refusal says the site refused access.

## Books

**Scope:** book/ebook listings, with some audiobook queries. Libgen contributes
direct-download listings; the other engines contribute torrent listings. The
sample included classics, recent fiction, technical books, Portuguese titles,
other languages and format variants.

| Engine | Default | Queries with a title candidate |
|---|---|---:|
| Libgen | On | 25 |
| APIBay | On | 8 |
| Knaben | Auto | 19 |
| SolidTorrents | Off | 3 observed; 29 cells skipped |

**What worked:** defaults supplied candidates for **28/31** queries; observed
all-On responses raised this to **29/31**. Libgen's selected repeat was stable.
Portuguese classics such as Dom Casmurro and the sampled Brás Cubas titles
returned candidates. Knaben exposes Load more; its Dune book pages two and three
were empty in the selected check.

**Confirmed relevance/fallback tradeoff:** Libgen returned other works for
`Tomorrow and Tomorrow and Tomorrow`, including Thomas Sweterlitsch's *Tomorrow
and Tomorrow*. Because primary engines had raw rows, Knaben Auto was skipped.
An independent Knaben search put Gabrielle Zevin's requested novel first.
Switching Knaben On recovered that title in replay.

The first five Libgen rows for *Pride and Prejudice* were derivatives/variations
rather than Austen's original. Title-word matches are therefore an optimistic
proxy for the intended book. Initial Libgen searches also had four timeouts;
APIBay had five. Their healthy and failed results are recorded separately.

**Decision:** improve work/author relevance and evaluate the raw-row Auto rule
carefully. A manual search with Knaben On is already a workaround. This is an
intentional fallback tradeoff, not a newly introduced regression; preserve
approximate matches and useful editions while improving ranking.

**Status (2026-10-04): implemented for Books only.**
- `book_title_score` reads "Title — Author", "Author - Title", "Title by Author"
  and "A / B" names. It compares word counts, allows author words in the query,
  and ignores format words ("epub", "audiobook").
- Books rank by it, and Libgen still leads among equally good matches. Nothing
  is filtered out.
- Knaben (Auto) now also runs when the On engines returned rows but none is
  the requested book itself (score 3, tightened in the final review below).
- Replaying the audit's rows: Austen's original editions now lead "Pride and
  Prejudice", ahead of "Variation" spin-offs. For "Tomorrow and Tomorrow and
  Tomorrow", Libgen's 16 rows score 0 and Apibay was empty, so Knaben runs, and
  its first row is Zevin's novel. (Since v0.10.1 Knaben is On by default and
  always runs; this rule applies when it is set to Auto.)
- Known limits: same-title different books ("The Name of the Rosé") and works
  named after the original can tie with it. Other providers except Mobile
  keep the raw-row Auto rule.

**Status (2026-10-13, v0.10.1): Knaben On.** Knaben now searches beside the other
engines by default; a saved Auto from before turned On once, and Auto chosen
later is kept. See [Changes since v0.8.1](#changes-since-v081).

**Status (2026-10-04): author-aware ranking (P13).**
- When the requested work's author is known, an exact title by that author
  ranks first. Libgen entries whose author field names a clearly different
  author drop below exact titles with an unknown author.
- Torrent names only gain from a match. Other scripts and missing authors stay
  neutral.
- Authors come from Search by Creator, Identify title, words typed in the query,
  or a parallel Open Library title lookup. The lookup counts only a clearly
  dominant work: at least 10 editions and 3× any same-title work by others.
- A live calibration returned Kafka, Stoker, Austen, Tolkien, Shelley, Frank
  Herbert and Zevin, and nothing for "The Name of the Rose" (Eco's work is
  catalogued under its Italian title).
- Replaying with authors puts Eco's listings above Christine Blum's "The Name of
  the Rosé" and Shelley's editions above the Junji Ito Frankenstein collection.

**Optional catalogs:** Gutenberg supplied verified originals for five sampled
works already observed through existing searches, plus a German Metamorphosis
route missed by `Die Verwandlung`. It is useful for a clean classics/language
route, but not necessary for general title breadth. Four Internet Archive probes
showed overlap, noisy/derivative matches and access restrictions; the measured
incremental value does not justify prioritizing a general integration.

## Shared engines

**APIBay** often answers falsely that it has nothing: in the audit, 224 searches
took 1,292 requests with retries and fallbacks. A search that worked before can
be shown again from the [cache](adr/0009-apibay-last-known-good-and-emergency-engines.md).

**SolidTorrents** answers as bitsearch.to and is asked by category number (2 and
3 Movies and TV, 4 Anime, 5 Software, 6 Games, 8 Books; 9 is adult and never
requested). An HTTP 429 pauses it for every provider for its `Retry-After`
(60 s when absent, at most 15 minutes), and the search says when it will be asked
again.

**Knaben** is a meta-index, asked through its v2 GET API as it requests, so its
edge server can cache searches. The client sends `sf=title`, seeders descending,
50 rows a page and the `dead` flag, which keeps zero-seed rows; v2's defaults
hide unsafe and XXX rows. v1 and v2 matched on 12 query and page pairs in October
2026.

## Still open

- Online-Fix: automatic shorter-title and deeper searches.
- Gutenberg, if a direct route to classics is wanted. It had verified originals
  for five sampled works, all found already, and a German *Metamorphosis* that
  `Die Verwandlung` missed.
- A general Internet Archive integration, or more broad indexers, only with
  evidence of titles the current sources lack.

## Evidence and updates

In the audit folder: [inventory.json](audits/2026-10-03/inventory.json) has the
v0.7.0 modes and category IDs,
[engine-results.csv](audits/2026-10-03/engine-results.csv) the engine counts and
timings, [cases.json](audits/2026-10-03/cases.json) every query, and
[manual-relevance.json](audits/2026-10-03/manual-relevance.json) 88 listings
judged by hand. That sample deliberately includes 50 misleading Knaben Saki rows;
its error rate says nothing about searches in general.

Source documentation: [F-Droid APIs](https://f-droid.org/docs/All_our_APIs/),
[Gutenberg catalogs](https://www.gutenberg.org/ebooks/offline_catalogs.html),
[Internet Archive](https://archive.org/developers/) and
[Knaben v2](https://knaben.org/api/v2/).

When a source or a default changes, edit the provider's section to say what is
true now, date any new live check, and add a line under
[Changes](#changes-since-v081). Leave the audit's files as they are.
