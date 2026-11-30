# ADR-0033: An empty search retries the title under other spellings

Status: accepted (2026-10-04, v0.8.0); extended 2026-11-29 (v0.12.1) with the
title as releases spell it. Amends [ADR-0017](0017-resumable-search-and-title-identification.md),
whose reviewed identification flow stands.

## Context

Sources match the characters they hold, and every word typed. A title found
nothing whenever the user wrote it differently from the release:
`Mahjong Hishoden` against Nyaa's `Hishouden`, `Twenty First Century Boys`
against `21st Century Boys`, `Yokohama Shopping Log` against the romaji
`Yokohama Kaidashi Kikou`. In v0.12.1 the report was
`Naki no Ryuu: Hiryuu no Shou (1991)`: the year copied from a catalog is in no
release name, so Nyaa returned nothing although the OVA is there. Live checks
found the same for macrons (`Shōjo Shūmatsu Ryokō`), curly quotes
(`Kino’s Journey`), full-width letters and bracketed kinds
(`Berserk (1997 TV series)`).

ADR-0017 had kept every extra name reviewed by the user (alternate-title
search). Asking the user to retype a spelling the app can derive is worse;
searching every variant up front would multiply requests for the common case,
where the typed title works.

## Decision

When a provider/query group's sources answered (results, empty or filtered)
but no row matches its title, `SearchSession._other_spelling_tasks` runs one
more round, once per search, without review:

1. **The title as releases spell it** (`result_view.search_spelling`): without
   a catalog's year or kind, in brackets or a bare past year (a year still to
   come stays part of the title, as does a title that is a year), and in plain
   letters: macrons and romanized circumflexes as long vowels, other accents
   dropped, curly quotes straight, full-width forms as ASCII. Release tags and
   a typed preset word typed after the title stay.
2. **Digits** for spelled-out numbers, and **short vowels** for romanized long
   ones, both derived from that spelling.
3. **Catalog names** from providers that look up aliases (AniList for Anime,
   Manga and Madokami), asked for the plain title. They name the work, so in a
   combined search they serve every provider.

At most four names per title and three catalog lookups. Each name searched is
named in a notice. Results rank against the name that found them.

## Consequences

- An empty search costs at most one more round of requests; a search that
  finds its title costs nothing extra.
- A qualifier that still finds some matching releases (`Berserk (TV)`) is not
  retried: the round only follows an empty match.
- Spelling rules are guesses: `ō` is written `ou` (`Kōshinryō` →
  `Koushinryou`), and titles that releases spell `oo` are reached through the
  short spelling or the catalog's names.
- `tests/test_name_spellings.py` pins the helpers and the round.
