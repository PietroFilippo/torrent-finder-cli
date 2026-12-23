# ADR-0035: RuTracker through the user's Jackett or Prowlarr

Status: accepted (2026-12-09). Amended 2026-12-23: Cloudflare's check now stops
Jackett and Prowlarr too, unless a helper gets past it, so the browser link is
the way that works today. It needs no login in the app, and **o** opens it.
Replaced for RuTracker the same day by ADR-0037: its torrents are searched through
Knaben, and Jackett/Prowlarr is hidden unless a feed is saved.

## Context

RuTracker shows Cloudflare's browser check ("Just a moment…", HTTP 403 with
`cf-mitigated: challenge`) to programs on `login.php`, `tracker.php` and
`viewtopic.php`, and has since at least the October 2026 audit. The mirror
rutracker.net does the same, rutracker.nl serves an invalid certificate, and
the official API (`api.rutracker.cc`) answers "Temporarily disabled" for
topic data. The app's own login-and-scrape client therefore cannot search,
and the audit decided not to bypass the check (the search reports it as
*blocked*, not as a wrong password). A user with a RuTracker account asked for RuTracker to work
again.

Getting past the check from the app would mean imitating a browser to defeat
the site's bot protection. Jackett and Prowlarr are tools many users already
run for exactly this: they hold tracker logins, deal with each site
themselves (FlareSolverr for Cloudflare, when the user sets it up), and
answer the standard Torznab API.

## Decision

- **A Jackett / Prowlarr credential** holds a Torznab feed URL (as "Copy
  Torznab Feed" gives it) and the API key; saving it asks the feed for its
  capabilities (`t=caps`). `torznab.py` is the client.
- **The RuTracker provider gets a second engine**, Jackett/Prowlarr, available
  only while that feed is saved; the direct RuTracker engine is available
  only while it is not, so exactly one runs and a blocked site adds no noise.
  A feed for Jackett's `all` indexer searches every indexer the user added.
- **Rows** carry their info hash when the feed lists one (an `infohash` or
  magnet attribute); otherwise their download link is read when picked
  (`TorznabAcquisition`, a lazy resolve). The API key never stays in a row:
  download links keep the parameter empty and get the saved key back when used,
  so history and bookmarks don't hold it.
- **Failures are failures**: a stopped Jackett, a slow one (the search's
  request cap), a rejected key, a non-feed answer and the indexer's own error
  (with its description) each raise `SearchError` with their status, never an
  empty list.
- **Without a feed**, a blocked or captcha'd direct search ends with a link to
  the same search on rutracker.org, which a browser can open, and an empty
  search's advice names Jackett/Prowlarr.
- **RuTracker is its own main-menu provider**, not a Software source: it is a
  general tracker. Its slug stays `rutracker`.
- **Every category searches the feed too.** A provider's `torznab_categories`
  (standard Torznab numbers: Movies & Series 2000 and 5000, Anime 5070, Manga
  7030, Books 7000 and 3030, Games 1000 and 4050, Desktop 4000, Mobile 4070)
  adds a Jackett/Prowlarr engine that asks the feed for those categories, On
  and available only while a feed is saved. Without a feed, Filters & engines
  marks it *not searched now* and its help and the empty-search advice say what
  it needs.
- The app still never gets around an anti-bot check itself.

## Consequences

- RuTracker works again for users who run Jackett or Prowlarr; others get a
  one-click way to the same search in their browser.
- The bridge is generic Torznab, so other trackers come along through the same
  feed (Jackett's `all`), in the RuTracker provider and in each category.
- A feed adds one request to each category search; a slow Jackett is reported
  as a timeout for that engine while the others' results stay.
- `tests/test_torznab.py` pins the feed URL forms, the three row shapes, every
  failure, the pick-time resolve and the engine switch, with fixtures only.
