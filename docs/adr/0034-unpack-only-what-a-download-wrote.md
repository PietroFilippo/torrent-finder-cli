# ADR-0034: Unpacking touches only files the download wrote

Status: accepted (2026-11-29, v0.12.1).

## Context

**Unpack page archives** (off by default) turns a finished download's
page-only `.zip`, `.cbz`, `.rar`, `.cbr`, `.7z` and `.cb7` files into folders
of pages and then deletes the archive. Deleting is only safe for files the
download produced.

Background jobs know their files from aria2's own list, and a torrent whose
file list was fetched knows its paths. A foreground aria2c batch, and a single
download whose file list could not be fetched, knew only the magnet's display
name, and took everything under a folder of that name. A pre-release review
found the hazard: a folder named like the torrent may already hold the user's
own archives, which unpacking would extract and delete.

## Decision

`unpack.torrent_files` finds a download's files from, in order:

1. the torrent's file list (only the picked files), never a path outside the
   download folder;
2. otherwise, the files under the magnet's name that were **modified since the
   download started** (a `time.time()` taken before it begins, with 2 seconds
   of slack for FAT and exFAT timestamps).

Background jobs keep using aria2's file list. Archives that are not only
pages, or that no installed tool can read, stay packed.

## Consequences

- Files already in the folder are never unpacked or deleted.
- A downloader that leaves an already complete file untouched (re-downloading
  a torrent you have) leaves that file packed, since nothing shows it came
  from this download.
- `tests/test_download_folders.py` pins both ways of finding the files.
