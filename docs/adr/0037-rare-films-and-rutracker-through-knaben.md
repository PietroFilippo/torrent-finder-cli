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
- Knaben lists RuTracker's torrents, current to a few hours and most with a hash,
  but marks all of them "unsafe". The app hides marked rows, so it never
  showed them. Their virus scores are like those of the rows it does show.
- Five of the 17 films an early run missed were there under their original title
  (*Memories of Prison* is *Memórias do Cárcere*).
- All of them are on archive.org, mostly as uploads by its users without a
  licence; one in 40 carries one. Two in five are among its community uploads,
  beside home videos and trailers. Half of a sample of 200 take about 15 GB or
  more, the largest 91.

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
- **The Internet Archive is a film source**: its film collections and its
  community uploads, whatever their licence. A first version listed only films
  marked public domain or Creative Commons. The user decided against that limit:
  the app already searches torrent sites, and the limit hid nearly every film of
  the list. (Books keeps its limit to library scans, ADR-0036.) A community upload
  counts when its title starts with the searched one and it has at least 300 MB,
  or when the typed year matches.
- **A pick downloads the item's largest video**, or every part of a film stored in
  parts. An item of several different films is left to its page. A dropped
  connection is resumed, and a film the disk can't hold is refused before it starts.
  Amended 2026-12-26, after two reviews found items saved by half: parts are told by
  their names however they are written (`_part_1`, `_A`, `1of2`), several episodes or
  films without such names go to the page, and only a file of the size the Archive
  lists counts as saved. Checked on some 580 real items; 36 of 36 files sent that size.
- **The Archive's copy doesn't end the search**: RuTracker and the original title
  are still asked, since a torrent may be smaller or have subtitles.
- **An empty search opens on archive.org** with **o**.
- **Hidden until they work again**: Jackett/Prowlarr (engines, Credentials row,
  hints) unless a feed is saved. The engine stays in the provider, unlisted, so a
  saved mode isn't lost. To be removed if that doesn't change.
- **The RuTracker login and direct search are gone** (amended 2026-12-25). They
  were hidden at first, but a login nothing uses is only a password on disk. The
  credential file drops a saved one, older credential backups still import, and
  results saved from the direct search point to their page. Checked first against
  RuTracker's own lists: Knaben has about 62% of its film and series torrents by
  hash (88% of this year's, 55 to 60% of those before 2019). The login found none
  of the rest, since the site still refuses programs. The app can't tell which are
  missing, so a RuTracker search opens on the site with **o** beside results too.
- **APIBay is not sent titles in letters it can't read.** It ignores everything
  but Latin and Cyrillic, and answered a Japanese title with the day's 100 most
  popular torrents.

## Consequences

- RuTracker works in the app again, without an account, as long as Knaben lists
  it. Knaben can lag, so the site's own search stays one key away. A listing
  without a hash can't be downloaded (Knaben refuses programs its own link), so an
  otherwise empty search names it and **o** opens its page.
- The same 90 films: 76 found among the torrents instead of 70, four of the new
  ones by their original title and two from RuTracker. With the Archive all 90 are,
  as they should be: the list was made from it.
- Users upload the Archive's films, and it removes what it is asked to: a listed
  film can be gone later.
- A film search that finds nothing sends up to two requests more for the title,
  then searches up to three names. A search that finds the film sends one more
  request than before, to archive.org.
- `tests/test_rare_films.py` pins the tracker filter, what each provider asks,
  the year rule, the title lookups, the limits put on the Archive search, and that a
  cut-off download resumes to the same bytes.
