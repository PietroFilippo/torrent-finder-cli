# Development

## Setup

Clone and install in editable mode as the [README](../README.md#install)
shows. Run the app with `torrent-finder`, `python -m torrent_finder` or `torrent.bat`
(Windows). An editable install keeps pointing at your clone, so `git pull`
updates it.

Start with [CONTEXT.md](../CONTEXT.md) for the domain vocabulary and a map of
the code, and [the ADRs](adr/) for decisions with history.

## Tests

The suite is headless and never touches public network services, your real
settings or your logins: `tests/isolation.py` redirects saved data to a
temporary folder, clears credential variables, and fails any test that asks for
a real host. The qBittorrent tests talk to a local HTTP server, and when aria2c
is installed one test downloads from one. Run it from the repository root, since
some tests import `scripts`; pytest is not a dependency (`pip install pytest`):

```bash
python -m unittest discover -s tests
python -m pytest
```

The release workflow, the only CI, runs on tag pushes and manual runs. It runs
unittest on Linux under Python 3.10 and the newest Python, with the newest
versions of the unpinned dependencies. Keep code 3.10-compatible, run both
runners locally, and before a release also try the newest Rich and Python 3.10.
The oldest supported Rich is 13.7 and readchar 4.0.2: older ones break the menus
or the keys.

Every `tests/test_*.py` imports `isolation` first (`conftest.py` covers pytest
only). It starts each test from one baseline: the Simple design, English, no
terminal variables such as `NO_COLOR` or `TERM`, and downloads that hold the
screen. `isolate_store` gives a test its own settings file;
`tests/fake_downloads.py` has a fake background download manager. The
`tests/capture_*.py` and `tests/credentials_i18n_snapshots.py` scripts are
manual snapshot tools, not tests.

## Live source checks

These scripts contact real sources and are never run by the tests or CI.

**APIBay** can answer HTTP 200 with a false "No results returned", so its live
behaviour is checked separately. The harness runs known movie, book and game
queries one after another and reports success rate, cache use, request
amplification and latency:

```bash
python scripts/stress_apibay.py --rounds 3
```

A count ending in `*` came from the last-known-good cache (`apibay_cache.json`,
at most 128 queries); live searches always run first.

**Knaben** has its own matrix:

```bash
python scripts/stress_knaben.py --rounds 1
```

Its default delay is deliberate: it is a smoke test, not a load generator.

Both accept `--delay SECONDS` between searches and `--strict`, which exits
nonzero when any query returns no usable rows.

The provider audit (`python -m scripts.provider_audit --run`) is an opt-in,
resumable live audit; [REPRODUCING.md](audits/2026-10-03/REPRODUCING.md)
explains how to rebuild the October 2026 audit's results offline from its
saved evidence.

## UI checks

- `python scripts/ui_snapshots.py capture NAME` records every screen as text at
  several sizes; `compare A B` lists what changed, `check NAME` reports overflow,
  and `themes` covers every theme.
- `python -m torrent_finder --preview-update [failure]` plays the update screen
  in the terminal without installing anything. `python -m scripts.preview_update`
  exports a browser replay, with success, failure and compact-terminal controls,
  to `dist/update-preview/index.html`. Both use the real renderer and change
  nothing.
- `python scripts/build_paintings.py` rebuilds the Athanor paintings from
  Wikimedia Commons (needs Pillow and the network). It also rewrites
  `catalog.json` and `CREDITS.md` in `torrent_finder/assets/paintings/`, so
  edit the script's catalogue, not those files; `--credits` rewrites only the
  credits.

## Translating

Screens write English and ask for it in the interface language when they
draw ([ADR-0028](adr/0028-interface-languages.md)):

```python
from torrent_finder.i18n import N_, t, tn

HELP = N_("Shows the painting behind the app.")      # module level: marked, not translated

def footer(count, name):
    return "\n".join([
        t(HELP),                                      # translated when drawn
        t("Saved {name}", name=name),                 # named placeholders only
        tn("{n} result", "{n} results", count),
        t("Off", ctx="engine mode"),                  # one English word, two meanings
        t("Age", ctx="column"),  # i18n: budget=5     (illustrative: a width limit)
    ])
```

No message carries a width budget yet, so keep column headers and badges at
least as short as the English.

Never call `t()` at import time (module level, class body, default values):
the check fails. Comparisons and saved values keep English or a key.

Converting a module:

1. `python scripts/i18n.py bare torrent_finder/ui/x.py` lists the literals
   that read as UI text. Wrap them in `t()`/`tn()`, or `N_()` where they are
   defined at import time; mark a line that stays English `# i18n: ignore`.
2. Add a `# i18n: converted` line to the module: from then on a bare UI
   literal in it fails the tests.
3. `python scripts/i18n.py todo pt-BR --files torrent_finder/ui/x.py` lists
   the new messages with the code around them, any width budget, the glossary
   terms they contain and a JSON skeleton. Translate into a `.json` file in
   `torrent_finder/assets/locales/pt-BR/`: every file there is merged, so a new
   file for a piece of work avoids edit conflicts; shared words go in
   `common.json`. Follow [the style guide](i18n/pt-BR.md).
4. `python scripts/i18n.py check pt-BR` must say "No problems"; so must the
   tests, which run the same checks. `python scripts/i18n.py stats` counts
   messages and translations per module.

To see it, run with `--lang pt-BR` (or `TORRENT_FINDER_LANG=pt-BR`), or
`--lang qps`: the pseudo-locale brackets, accents and pads every converted
message, so English left on screen is unconverted and a frame that overflows
needs room for longer text.

Adding a language: add its code and its own name to `i18n.LANGUAGES`
(`"es": "Español"`), create `torrent_finder/assets/locales/<code>/`, write
`docs/i18n/<code>.md` and `<code>.glossary.json` (a missing glossary is read
as empty), and give `i18n._plural` its plural rule if "one for 1, other
otherwise" does not fit. Add its spellings to `i18n._ALIASES` and its own words
to `i18n.OWN_WORDS`; yes/no prompts accept a language's own letters only where
the code lists them (Portuguese S/sim in `ui/prompts.py` and
`ui/credentials.py`). `check` then reports every message the language lacks.

## Releasing

See [releasing.md](releasing.md).
