# ADR-0037: RuTracker through Knaben, and more ways to a rare film

Status: accepted (2026-12-23). Replaces ADR-0035's engines for RuTracker; its
Jackett/Prowlarr bridge stays, hidden unless a feed is saved.

## Context

A search for a 1984 Japanese film found nothing anywhere. RuTracker, where such
films often are, could only be opened in the browser: Cloudflare's check stops
the app, and Jackett and Prowlarr too (ADR-0035). The user asked whether other
sources would help with rare films, torrents or not.

90 films picked at random from a list of 1,766 art-house and older films were
searched on 2026-12-23, by title and by title with year:

- The app's film engines found 70. YTS and Torrents-CSV added none; SolidTorrents
  and BT4G refused most requests, and Rutor added none.
- Knaben lists RuTracker's torrents, current to the hour and nine in ten with a
  hash, but marks all of them "unsafe". The app hides marked rows, so it never
  showed them. Their virus scores are like those of the rows it does show.
- Five of the 17 films an early run missed were there under their original title
  (*Memories of Prison* is *Memórias do Cárcere*).
- All of them are on archive.org, mostly uploaded by people who don't say what
  allows it. One in 40 carries a licence.

## Decision

- **RuTracker is searched through Knaben** (`knaben.search(tracker="rutracker")`),
  whose API documents the tracker filter. Only that search asks for marked rows:
  RuTracker is moderated, while other trackers' marked rows include fakes. Its
  magnets carry RuTracker's own trackers. No login is used.
- **It backs up Movies & Series, Anime, Manga and Books** as an Auto engine, in
  each one's Knaben categories. Games and Software don't get it: their downloads
  are programs, and Knaben doesn't vouch for these rows. The RuTracker row
  searches every category.
- **Movies & Series asks Auto engines when no row is the film, or nobody shares
  it**, and a typed year must match, give or take one.
- **A film no source lists is searched by its original title**: TMDB's when its
  key is saved, which knows more obscure films, otherwise Wikidata's.
- **The Internet Archive is a film source, for films marked free**: its film
  collections, in the public domain and not dated after 1977, or under a Creative
  Commons licence. The mark is the uploader's word, and on newer films it is
  usually wrong. Picks download directly. Everything else there stays out of the
  app, as in Books (ADR-0036); a search that finds nothing opens on archive.org
  with **o**.
- **Hidden until they work again**: Jackett/Prowlarr (engines, Credentials row,
  hints) unless a feed is saved, and RuTracker's login and direct search
  (`rutracker.SITE_BLOCKED`). To be removed if that doesn't change.
- **APIBay is not sent titles in letters it can't read.** It ignores everything
  but Latin and Cyrillic, and answered a Japanese title with the day's 100 most
  popular torrents.

## Consequences

- RuTracker works in the app again, without an account, as long as Knaben lists
  it. Knaben can lag, so the site's own search stays one key away. A listing
  without a hash can't be downloaded (Knaben refuses programs its own link), so an
  otherwise empty search names it and **o** opens its page.
- The same 90 films, through the finished search: 76 found instead of 70. Four
  of the new ones came by their original title and two from RuTracker; one more is
  named with its RuTracker page.
- A film search that finds nothing sends up to two requests more for the title,
  then searches up to three names. A search that finds the film sends one more
  request than before, to archive.org.
- `tests/test_rare_films.py` pins the tracker filter, what each provider asks,
  the year rule, the title lookups and the limits put on the Archive search.
