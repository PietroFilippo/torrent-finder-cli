# ADR-0036: Books adds open libraries, not another shadow library

Status: accepted (2026-12-22).

## Context

Anna's Archive went offline on 16 December 2026, when its operators lost
access to their servers. The app never searched it: it was looked at in July
2026 and left out, because its domains kept failing and it checked browsers.
But Books then depended on one direct-download site, Libgen, of the same kind.

Other shadow libraries share the problem: seized domains, mirrors that move,
browser checks. The libraries that publish books openly have interfaces meant
for programs. Checked on 2026-12-22:

- **Project Gutenberg** asks programs not to crawl its site and publishes its
  whole catalog as a weekly file (6 MB). Its older feed for programs (OPDS)
  also searches, but Gutenberg expects to end it in 2027. Gutendex, a
  third-party API over the same data, timed out.
- **Internet Archive** has a search API and a file list per item. Its community
  uploads include copies of current commercial books.
- **OAPEN and DOAB** (open-access academic books) refuse this address (HTTP 403).
- **Standard Ebooks** keeps its searchable feeds for patrons.

## Decision

- Books gets two engines, On by default, in `open_books.py`. Neither needs a
  login.
- **Project Gutenberg** is searched in the catalog file, kept beside the app's
  settings and renewed weekly in the background. Only a picked EPUB is
  requested.
- **Internet Archive** is limited to books scanned from partner libraries
  (American, Canadian and European Libraries, and the Archive's own scans).
  Lending copies and community uploads are never asked for. A scan gives a PDF
  row and an EPUB row.
- Among equally good title matches Gutenberg's proofread texts come first, then
  Libgen, then torrents by seeders, then the Archive's page scans.
- Libgen, Gutenberg and the Archive share one acquisition adapter
  (`BookAcquisition`).

## Consequences

- Classics and older books no longer depend on Libgen. Current commercial books
  still do, or on torrents: the open libraries don't have them.
- The first Books search downloads the catalog. If that takes longer than the
  engine's 12 seconds, the search says so and the download goes on.
- Each Books search sends one more request, to archive.org.
- `tests/test_open_books.py` pins the catalog's life cycle, the limits put on
  the Archive search, and that an answer that isn't a book is never saved.
