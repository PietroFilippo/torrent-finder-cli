"""Fetch torrent file list from a magnet link using aria2c."""

# i18n: converted

import base64
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass


@dataclass
class TorrentFile:
    index: int  # 1-based (matches aria2 --select-file indexing)
    name: str
    size_bytes: int


@dataclass
class TorrentMetadata:
    name: str  # info.name — root folder (multi-file) or filename (single-file)
    files: list[TorrentFile]
    piece_length: int = 0


# File lists fetched this session, by info hash (see unpicked_cleanup).
_known: dict[str, TorrentMetadata] = {}
# What was picked this session: (torrent and folder, file number), 0 for the whole
# torrent, and the real path of each picked file, whichever torrent it is from.
_picked: set = set()


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def has_aria2() -> bool:
    return shutil.which("aria2c") is not None


def _terminate(proc: subprocess.Popen) -> None:
    """Best-effort stop of an aria2c child and whatever it started: a launcher
    (pip's aria2c.exe, a package manager's shim) runs the real aria2c as its
    own child, which would go on looking for peers for good."""
    from torrent_finder.downloader import _kill_process_tree
    try:
        _kill_process_tree(proc)
    except Exception:
        pass


def fetch_file_list(magnet: str, timeout: int = 120, cancel_event=None) -> TorrentMetadata | None:
    """Fetch torrent metadata via aria2c and return its file list.

    aria2c `--show-files` only operates on `.torrent` files, not magnets,
    so we run aria2c with `--bt-metadata-only` + `--bt-save-metadata`,
    which fetches metadata over DHT/peers, writes `<infohash>.torrent`,
    and exits. We then parse that file with a minimal bencode decoder —
    the file order in `info.files` is what aria2 uses for `--select-file`
    indexing (1-based).

    ``cancel_event`` (a ``threading.Event``) lets a caller abort a slow DHT
    fetch — on low-peer torrents this can otherwise block for the full
    ``timeout``. We poll instead of using ``subprocess.run``'s blocking wait so
    the event is observed within ~0.2s; on cancel the aria2c child is killed
    and ``None`` is returned. The caller distinguishes cancel from failure by
    checking ``cancel_event.is_set()``.

    Returns None on missing aria2c, invalid magnet, timeout, cancel, or parse
    failure.
    """
    if not has_aria2():
        return None

    info_hash = _extract_info_hash(magnet)
    if not info_hash:
        return None

    # A killed aria2c may hold its folder a moment longer on Windows.
    with tempfile.TemporaryDirectory(prefix="tmeta_", ignore_cleanup_errors=True) as td:
        try:
            proc = subprocess.Popen(
                [
                    "aria2c",
                    "--bt-metadata-only=true",
                    "--bt-save-metadata=true",
                    "--follow-torrent=false",
                    "--seed-time=0",
                    "--summary-interval=0",
                    "--console-log-level=warn",
                    "-d", td,
                    magnet,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=os.name != "nt",  # its own process group, for _terminate
            )
        except OSError:
            return None

        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if (cancel_event is not None and cancel_event.is_set()) or time.monotonic() > deadline:
                    _terminate(proc)
                    return None
                time.sleep(0.2)
        except KeyboardInterrupt:
            # Ctrl+C is operation cancellation here, not application exit.
            # Mark it exactly like the Esc listener and do not orphan aria2c.
            if cancel_event is not None:
                cancel_event.set()
            _terminate(proc)
            return None

        torrent_path = os.path.join(td, f"{info_hash}.torrent")
        if not os.path.exists(torrent_path):
            return None

        try:
            with open(torrent_path, "rb") as f:
                data, _ = _bdecode(f.read(), 0)
        except Exception:
            return None

    metadata = _metadata_from_torrent_dict(data)
    if metadata is not None:
        _known[info_hash] = metadata
    return metadata


def _extract_info_hash(magnet: str) -> str | None:
    """Pull the info hash from a magnet URI, returning lowercase hex (40 chars)."""
    m = re.search(r"urn:btih:([A-Fa-f0-9]{40}|[A-Za-z2-7]{32})", magnet)
    if not m:
        return None
    val = m.group(1)
    if len(val) == 32:  # base32 → hex
        try:
            return base64.b16encode(base64.b32decode(val.upper())).decode("ascii").lower()
        except Exception:
            return None
    return val.lower()


def _bdecode(data: bytes, pos: int):
    """Minimal bencode decoder. Returns (value, next_pos). Strings stay as bytes."""
    c = data[pos:pos + 1]
    if c == b"i":
        end = data.index(b"e", pos)
        return int(data[pos + 1:end]), end + 1
    if c == b"l":
        result = []
        pos += 1
        while data[pos:pos + 1] != b"e":
            val, pos = _bdecode(data, pos)
            result.append(val)
        return result, pos + 1
    if c == b"d":
        result = {}
        pos += 1
        while data[pos:pos + 1] != b"e":
            key, pos = _bdecode(data, pos)
            val, pos = _bdecode(data, pos)
            result[key] = val
        return result, pos + 1
    # byte-string: "<length>:<bytes>"
    colon = data.index(b":", pos)
    length = int(data[pos:colon])
    start = colon + 1
    return data[start:start + length], start + length


def _metadata_from_torrent_dict(data: dict) -> TorrentMetadata | None:
    info = data.get(b"info")
    if not isinstance(info, dict):
        return None
    # Old torrents name files in a local encoding and add a UTF-8 copy, which aria2c and webtorrent use.
    name_raw = info.get(b"name.utf-8") or info.get(b"name", b"unknown")
    torrent_name = (
        name_raw.decode("utf-8", errors="replace") if isinstance(name_raw, bytes) else str(name_raw)
    )
    files: list[TorrentFile] = []
    multi = info.get(b"files")
    if isinstance(multi, list):
        for i, entry in enumerate(multi, 1):
            if not isinstance(entry, dict):
                continue
            parts = entry.get(b"path.utf-8") or entry.get(b"path", [])
            path = "/".join(
                p.decode("utf-8", errors="replace") if isinstance(p, bytes) else str(p)
                for p in parts
            )
            length = entry.get(b"length", 0)
            files.append(TorrentFile(index=i, name=path, size_bytes=int(length)))
    else:
        length = info.get(b"length", 0)
        files.append(TorrentFile(index=1, name=torrent_name, size_bytes=int(length)))
    piece_length = info.get(b"piece length", 0)
    return TorrentMetadata(name=torrent_name, files=files,
                           piece_length=piece_length if isinstance(piece_length, int) else 0)


def unpicked_cleanup(magnet: str, folder: str, select):
    """Call before aria2c downloads only *select* (1-based) into *folder*; returns
    a function to call once it has finished, which removes the unpicked files
    that download created.

    Pieces cross file borders, so aria2c also writes parts of the files next to
    a picked one. Its own --bt-remove-unselected-file deletes every unpicked
    file, including those an earlier pick from the same torrent downloaded, and
    leaves their pieces marked as present, so picking one again gives an empty
    or damaged file. Here a file that already existed is kept, as is one that any
    other pick of the session chose (both may be queued before either exists),
    and the pieces of a removed one are cleared in aria2c's control file. A link
    in the torrent's folder is never followed. Does nothing when the file list
    was not fetched this session.
    """
    info_hash = _extract_info_hash(magnet)
    folder = os.path.abspath(folder)
    here = (info_hash or magnet, _real(folder))
    _picked.update((here, index) for index in select or (0,))
    metadata = _known.get(info_hash or "")
    if metadata is None:
        return lambda: None
    root = os.path.normpath(os.path.join(folder, metadata.name))
    if os.path.dirname(root) != folder:
        return lambda: None  # a name that leads out of the download folder
    real_root = os.path.join(here[1], os.path.normcase(os.path.basename(root)))
    created, offset = [], 0
    for item in metadata.files:
        start, offset = offset, offset + item.size_bytes
        # Names are the torrent's: "..\\" or "C:\\" in one may lead out of its folder.
        path = os.path.normpath(os.path.join(root, *item.name.split("/")))
        if not path.startswith(root + os.sep):
            continue
        plain = real_root + os.path.normcase(path[len(root):])  # its real path when no link is on the way
        if not select or item.index in select:
            _picked.add(plain)
        elif not os.path.lexists(path):
            created.append((item.index, path, plain, start, offset))
    if not created or not metadata.piece_length:
        return lambda: None

    def cleanup() -> None:
        written = [(path, start, end) for index, path, plain, start, end in created
                   if not {(here, index), (here, 0), plain} & _picked and os.path.isfile(path) and _real(path) == plain]
        if written and _forget_pieces(root + ".aria2", info_hash, metadata.piece_length,
                                      [(start, end) for _path, start, end in written]):
            for path, _start, _end in written:
                try:
                    os.remove(path)
                except OSError:
                    pass  # in use: it stays, and a later pick downloads its pieces again
    return cleanup


def _forget_pieces(control: str, info_hash: str, piece_length: int, spans) -> bool:
    """Mark the pieces that cover the byte *spans* as missing in an aria2c control
    file (https://aria2.github.io/manual/en/html/technical-notes.html). False
    when it can't be done: then the files must stay as the control file says."""
    try:
        with open(control, "rb") as file:
            data = bytearray(file.read())
        hash_length = int.from_bytes(data[6:10], "big")
        pos = 10 + hash_length
        if (data[:2] != b"\0\1" or data[10:pos].hex() != info_hash
                or int.from_bytes(data[pos:pos + 4], "big") != piece_length):
            return False
        bits = pos + 24  # after the piece, total and upload lengths and the bitfield's own
        if len(data) < bits + int.from_bytes(data[bits - 4:bits], "big"):
            return False
        for start, end in spans:
            for piece in range(start // piece_length, (end + piece_length - 1) // piece_length):
                data[bits + piece // 8] &= ~(0x80 >> piece % 8) & 0xFF
        with open(control + ".tmp", "wb") as file:
            file.write(data)
        os.replace(control + ".tmp", control)
    except (OSError, IndexError):
        return False
    return True


def extract_episode_number(filename: str) -> str | None:
    """Best-effort extraction of an episode number from an anime filename."""
    basename = os.path.basename(filename)
    stem = os.path.splitext(basename)[0]
    # Bare-number filename (e.g. `01.ass` in a `Subs/` folder)
    if stem.isdigit():
        return stem.lstrip("0") or "0"
    for pat in (
        r"[Ss]\d+[Ee](\d{1,4})",
        r" - (\d{1,4})(?:v\d+)?(?=\D)",
        r"\[(\d{1,4})(?:v\d+)?\]",
        r"Episode\s*(\d{1,4})",
        # Standalone E-prefixed episode (e.g. ``Show - E09 [1080p].mkv``).
        # Word-boundary guards prevent matching mid-word junk like "RE001".
        r"(?:^|[\s._\-\[(])[Ee](\d{1,4})(?=\D|$)",
    ):
        m = re.search(pat, basename, re.IGNORECASE)
        if m:
            return m.group(1).lstrip("0") or "0"
    return None


# "S02E01", "Show S2 - 01", "Season 2/01.mkv"
_SEASON = re.compile(r"(?<![A-Za-z0-9])S(?:eason)?[ ._]?(\d{1,2})(?=E\d|[^A-Za-z0-9]|$)", re.IGNORECASE)


def _season_number(path: str) -> int | None:
    """The season a file's name gives, or else its folders'; None when unnamed."""
    found = _SEASON.findall(path)
    return int(found[-1]) if found else None


VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".webm", ".ts", ".m2ts", ".wmv", ".flv"}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
ENGLISH_LANG_TAGS = {"en", "eng", "english"}


def is_video_file(name: str) -> bool:
    """True if *name* has a common video container extension."""
    ext = os.path.splitext(name.lower())[1]
    return ext in VIDEO_EXTENSIONS


def video_files(files: list[TorrentFile]) -> list[TorrentFile]:
    """Filter a file list down to video containers (skips .nfo / .txt / samples)."""
    return [f for f in files if is_video_file(f.name)]


def is_subtitle_file(name: str) -> bool:
    """True if *name* has a known subtitle extension."""
    ext = os.path.splitext(name.lower())[1]
    return ext in SUBTITLE_EXTENSIONS


def subtitle_files(files: list[TorrentFile]) -> list[TorrentFile]:
    """Filter a file list down to subtitle files."""
    return [f for f in files if is_subtitle_file(f.name)]


def match_subtitles_for(video_path: str, files: list[TorrentFile]) -> list[TorrentFile]:
    """Find subtitle files inside a torrent that pair with *video_path*.

    A subtitle whose name or folder says another season never matches. Match
    rules, in priority order:
    1. Same basename (stem) — e.g. ``Show.S01E01.mkv`` ↔ ``Show.S01E01.srt``.
    2. Same stem plus a language tag — e.g. ``Show.S01E01.en.srt``.
    3. Subs sitting in the same parent folder as the video, with an extractable
       episode number matching the video's. Catches anime batches where the
       ``Subs/`` folder houses ``01.ass``, ``02.ass``, … alongside videos
       named ``[Group] Show - 01.mkv``.

    English-tagged candidates float to the front of the returned list so the
    caller's primary sub pick is English when one is available.
    """
    if not video_path or not files:
        return []

    v_dir = os.path.dirname(video_path)
    v_stem = os.path.splitext(os.path.basename(video_path))[0]
    v_ep = extract_episode_number(video_path)
    v_season = _season_number(video_path)

    exact: list[TorrentFile] = []
    tagged: list[TorrentFile] = []
    episode: list[TorrentFile] = []

    for f in subtitle_files(files):
        f_season = _season_number(f.name)
        if v_season is not None and f_season is not None and f_season != v_season:
            continue  # "Season 2/01.srt" is no match for "Season 1/01.mkv"
        f_base = os.path.basename(f.name)
        f_stem = os.path.splitext(f_base)[0]
        if f_stem == v_stem:
            exact.append(f)
            continue
        if f_stem.startswith(v_stem + "."):
            tagged.append(f)
            continue
        if v_ep is not None:
            f_ep = extract_episode_number(f.name)
            f_dir = os.path.dirname(f.name)
            # accept subs under a sibling folder (e.g. Subs/) too — anime norm
            same_branch = (
                f_dir == v_dir
                or f_dir.startswith(v_dir + "/")
                or v_dir.startswith(f_dir + "/")
            )
            if f_ep == v_ep and (same_branch or not v_dir):
                episode.append(f)

    ordered = exact + tagged + episode

    def _eng_first(f: TorrentFile) -> int:
        stem = os.path.splitext(os.path.basename(f.name))[0].lower()
        parts = set(stem.replace("-", ".").split("."))
        return 0 if (parts & ENGLISH_LANG_TAGS) else 1

    return sorted(ordered, key=_eng_first)


def is_multi_episode(files: list[TorrentFile]) -> bool:
    """Treat the torrent as a multi-episode release whenever it carries
    ≥2 video files. Enables the n/b episode-navigation hotkeys for any
    multi-video torrent the user picked without an explicit file selection.

    Trade-off: a single-movie torrent with 2+ tiny extra clips (trailer,
    behind-the-scenes) is now classified as multi-episode. The user can
    use the file picker to pin a single video when that's wrong.
    """
    return len(video_files(files)) >= 2


def sort_episodes(files: list[TorrentFile]) -> list[TorrentFile]:
    """Return video files sorted by season, then episode number, name as tiebreaker.
    Specials (season 0) follow the seasons.

    Files without an extractable episode number sort to the end but retain
    their original relative order via the filename fallback.
    """
    def key(f: TorrentFile):
        ep = extract_episode_number(f.name)
        ep_num = int(ep) if ep and ep.isdigit() else 1_000_000
        season = _season_number(f.name)
        return (ep_num == 1_000_000, 1 if season is None else season or 1000, ep_num, f.name.lower())
    return sorted(video_files(files), key=key)


def format_size(size_bytes: int) -> str:
    for unit, factor in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if size_bytes >= factor:
            return f"{size_bytes / factor:.2f} {unit}"
    return f"{size_bytes} B"


def compact_ranges(indexes: list[int]) -> str:
    """Convert a sorted list of ints into aria2c --select-file syntax (e.g. '1,3,5-7')."""
    if not indexes:
        return ""
    sorted_idx = sorted(set(indexes))
    ranges = []
    start = prev = sorted_idx[0]
    for n in sorted_idx[1:]:
        if n == prev + 1:
            prev = n
            continue
        ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = prev = n
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ",".join(ranges)
