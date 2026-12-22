"""A Windows Terminal profile that shows the app in its own colours, painting and font.

Terminals draw background pictures; an app cannot. On Windows the app can add
a "torrent-finder" profile to Windows Terminal with a JSON fragment: a folder
Windows Terminal reads whenever it loads its settings, %LOCALAPPDATA%\\Microsoft\\
Windows Terminal\\Fragments\\torrent-finder. It loads them when it starts and
when its settings.json changes, so after rewriting the fragment the app updates
that file's modification time (``refresh``) and open tabs take the new look at
once; the settings themselves are never edited. The profile starts the app with the
theme's page and text as its colour scheme, the Athanor painting (recoloured
in the colourway's ink) as its background picture, and the PxPlus IBM VGA
8x16 font, installed for the current user. Nothing is written until the user
asks; afterwards the profile follows their appearance choices, and removing
it deletes the folder. Windows Terminal 1.24 and later load a fragment's
pictures from its own folder; earlier versions show the colours and font
without the picture.

Python from the Microsoft Store runs in an app container that keeps the
folders it creates under AppData in a private copy (%LOCALAPPDATA%\\Packages\\
<its package>\\LocalCache\\Local\\…), which Windows Terminal never reads. Files
written into a folder that exists outside the container do land there, and
child processes are not redirected, so the folders are made with ``cmd``
and a private copy left by an earlier version is removed. See
docs/adr/0022-athanor-design.md.
"""

from __future__ import annotations

# i18n: converted
import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from torrent_finder import paintings
from torrent_finder.i18n import N_, t

APP = NAME = "torrent-finder"
FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
_FONTS_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"  # i18n: ignore -- font name, unit or Windows identity

PIXEL_SCALES = (1, 1.5, 2, 3)        # a pixel font's sizes: screen pixels per font pixel at 100% scaling
POINT_SIZES = (10, 12, 14, 16, 20)   # an outline font's sizes, in points


@dataclass(frozen=True)
class Font:
    """A font the profile can draw the app in.

    Athanor's are pixel fonts bundled with the app (*file*), installed for
    the user; their sizes are multiples of the *cell*, so every font pixel
    stays square. Simple's come with Windows or Windows Terminal, and suit
    Athanor too, for whoever prefers ordinary letters there (*design* is the
    design a font is made for; ``suits`` says where it may be chosen).
    """

    key: str
    face: str      # the family name Windows Terminal asks DirectWrite for
    design: str
    note: str
    file: str = ""
    cell: tuple[int, int] = (0, 0)   # a pixel font's character cell, in pixels

    @property
    def pixel(self) -> bool:
        return bool(self.cell[1])

    def suits(self, design: str) -> bool:
        """Whether *design* may use this font: its own, and any design for a font that isn't pixel art."""
        return design == self.design or not self.pixel

    @property
    def sizes(self) -> tuple:
        return PIXEL_SCALES if self.pixel else POINT_SIZES

    @property
    def default_size(self) -> float:
        return 1 if self.pixel else 12

    def points(self, size: "float | None" = None) -> float:
        """The size in points: 12 pt is 16 pixels at 100% scaling, one font pixel per screen pixel."""
        size = size if size in self.sizes else self.default_size
        return self.cell[1] * 0.75 * size if self.pixel else float(size)

    def size_label(self, size: float) -> str:
        shown = f"{round(self.points(size), 1):g} pt"  # i18n: ignore -- font name, unit or Windows identity
        return f"×{size:g} · {shown}" if self.pixel else shown


FONTS: dict[str, Font] = {font.key: font for font in (
    Font("ibm-vga-8x16", "PxPlus IBM VGA 8x16", "athanor", N_("The IBM PC's VGA text mode: the classic letters."),  # i18n: ignore -- font name, unit or Windows identity
         "PxPlus_IBM_VGA_8x16.ttf", (8, 16)),
    Font("ibm-vga-9x16", "PxPlus IBM VGA 9x16", "athanor",  # i18n: ignore -- font name, unit or Windows identity
         N_("VGA with its ninth column: wider letters with more space between them."),
         "PxPlus_IBM_VGA_9x16.ttf", (9, 16)),
    Font("toshiba-txl1", "PxPlus ToshibaTxL1 8x16", "athanor", N_("A Toshiba laptop's: thin strokes, a lighter page."),  # i18n: ignore -- font name, unit or Windows identity
         "PxPlus_ToshibaTxL1_8x16.ttf", (8, 16)),
    Font("ast-premium-exec", "PxPlus AST PremiumExec", "athanor", N_("A tall cell: more air between the lines."),  # i18n: ignore -- font name, unit or Windows identity
         "PxPlus_AST_PremiumExec.ttf", (8, 19)),
    Font("ibm-xga-12x20", "PxPlus IBM XGA-AI 12x20", "athanor",  # i18n: ignore -- font name, unit or Windows identity
         N_("XGA's high-resolution letters: larger and finer, for big screens."),
         "PxPlus_IBM_XGA-AI_12x20.ttf", (12, 20)),
    Font("cascadia-mono", "Cascadia Mono", "simple", N_("Windows Terminal's own font.")),  # i18n: ignore -- font name, unit or Windows identity
    Font("cascadia-code", "Cascadia Code", "simple",  # i18n: ignore -- font name, unit or Windows identity
         N_("Cascadia with programming ligatures: pairs such as -> and != drawn as one sign.")),
    Font("consolas", "Consolas", "simple", N_("Windows' long-standing programming font.")),  # i18n: ignore -- font name, unit or Windows identity
    Font("lucida-console", "Lucida Console", "simple", N_("The classic console font: wide and plain.")),  # i18n: ignore -- font name, unit or Windows identity
)}
DEFAULT_FONTS = {"athanor": "ibm-vga-8x16", "simple": "cascadia-mono"}


def fonts(design: str) -> list[Font]:
    """The fonts that suit *design*: its own first (the default leading), then the others it may use."""
    return ([font for font in FONTS.values() if font.design == design]
            + [font for font in FONTS.values() if font.design != design and font.suits(design)])


def default_font(design: str) -> Font:
    return FONTS[DEFAULT_FONTS.get(design, "cascadia-mono")]

# Windows Terminal names fragment profiles by two UUIDv5 steps from its own
# namespace: the app's folder name, then the profile name, both as UTF-16LE.
_TERMINAL_NAMESPACE = uuid.UUID("f65ddb7e-706b-4499-8a50-40313caf510a")


def profile_guid(app: str, name: str) -> str:
    def utf16(text: str) -> str:
        return text.encode("utf-16-le").decode("ascii")
    return "{%s}" % uuid.uuid5(uuid.uuid5(_TERMINAL_NAMESPACE, utf16(app)), utf16(name))


PROFILE_GUID = profile_guid(APP, NAME)
# The version of the profile's look: it ends the names of its pictures (Windows
# Terminal caches pictures by path) and its icon, so a version that draws them
# differently gets new files, and a profile written before it is redrawn once
# at start (``stale``).
LOOK_VERSION = "v4"

# Windows Terminal's default scheme, for the Simple palettes' named colours.
CAMPBELL = {
    "black": "#0C0C0C", "red": "#C50F1F", "green": "#13A10E", "yellow": "#C19C00",
    "blue": "#0037DA", "magenta": "#881798", "cyan": "#3A96DD", "white": "#CCCCCC",
    "bright_black": "#767676", "bright_red": "#E74856", "bright_green": "#16C60C", "bright_yellow": "#F9F1A5",
    "bright_blue": "#3B78FF", "bright_magenta": "#B4009E", "bright_cyan": "#61D6D6", "bright_white": "#F2F2F2",
}


def supported(environ=None) -> bool:
    """Windows, where Windows Terminal reads fragments from the local app data folder."""
    environ = os.environ if environ is None else environ
    return sys.platform == "win32" and bool(environ.get("LOCALAPPDATA"))


def folder(environ=None) -> Path:
    environ = os.environ if environ is None else environ
    return Path(environ["LOCALAPPDATA"]) / "Microsoft" / "Windows Terminal" / "Fragments" / APP  # i18n: ignore -- font name, unit or Windows identity


def fragment_path(environ=None) -> Path:
    return folder(environ) / f"{APP}.json"


def installed(environ=None) -> bool:
    """Whether the user added the profile where Windows Terminal reads it."""
    if not (supported(environ) and fragment_path(environ).is_file()):
        return False
    private = _private_copy(fragment_path(environ), environ)
    return private is None or not private.exists()  # a copy only this Python sees is not installed


# --- the Microsoft Store's Python ----------------------------------------------------------

@lru_cache(maxsize=1)
def _package_family() -> str:
    """The app package this Python runs in, or "" outside one."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        get = ctypes.windll.kernel32.GetCurrentPackageFamilyName
        length = ctypes.c_uint32(0)
        if get(ctypes.byref(length), None) != 122:  # ERROR_INSUFFICIENT_BUFFER means there is a package
            return ""
        name = ctypes.create_unicode_buffer(length.value)
        return name.value if get(ctypes.byref(length), name) == 0 else ""
    except (AttributeError, OSError):
        return ""


def _private_copy(path: Path, environ=None) -> "Path | None":
    """Where the app container keeps its own copy of *path* (under LOCALAPPDATA); None outside one."""
    family = _package_family()
    if not family:
        return None
    environ = os.environ if environ is None else environ
    local = Path(environ["LOCALAPPDATA"])
    try:
        relative = path.relative_to(local)
    except ValueError:
        return None
    return local / "Packages" / family / "LocalCache" / "Local" / relative  # i18n: ignore -- font name, unit or Windows identity


def _make_folder(target: Path) -> None:
    """Create *target* where other programs see it: inside a container, cmd makes it."""
    if _package_family():
        subprocess.run(["cmd", "/d", "/c", "mkdir", str(target)], capture_output=True, check=False)
    target.mkdir(parents=True, exist_ok=True)


def _drop_private_copy(path: Path, environ=None) -> None:
    """Delete what an earlier write left in the container's private copy, and its empty parents."""
    private = _private_copy(path, environ)
    if private is None or not private.exists():
        return
    if private.is_dir():
        shutil.rmtree(private)
    else:
        private.unlink()
    environ = os.environ if environ is None else environ
    root = _private_copy(Path(environ["LOCALAPPDATA"]), environ)
    for parent in private.parents:
        if parent == root:
            break
        try:
            parent.rmdir()
        except OSError:
            break


def _check_real(path: Path, environ=None) -> None:
    """Raise when Windows kept *path* in the container's private copy, out of other programs' sight."""
    private = _private_copy(path, environ)
    if private is not None and private.exists():
        raise OSError(t("Windows kept {name} in Python's private folder ({folder}), where "
                        "Windows Terminal cannot see it; Python from python.org does not have this limit",
                        name=path.name, folder=private.parent))


def in_profile(environ=None) -> bool:
    """Whether this run is inside the profile's own tab."""
    environ = os.environ if environ is None else environ
    return environ.get("WT_PROFILE_ID", "").casefold() == PROFILE_GUID.casefold()


def command() -> list[str]:
    """How the profile starts the app: this binary, the installed command, or this Python."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    launcher = shutil.which(APP)
    return [launcher] if launcher else [sys.executable, "-m", "torrent_finder"]


def in_other_tab(environ=None) -> bool:
    """Whether this run is in a Windows Terminal tab of another profile."""
    environ = os.environ if environ is None else environ
    return bool(environ.get("WT_SESSION")) and not in_profile(environ)


def open_tab(args: list[str]) -> bool:
    """Start the app in a torrent-finder tab of this Windows Terminal window, with *args*; False when that failed.

    Windows Terminal keeps pictures and fonts in profiles, and no escape
    sequence lets a running program change them in its own tab: the profile's
    look needs the profile's tab.
    """
    terminal = shutil.which("wt")
    if not terminal:
        return False
    tab = [terminal, "-w", "0", "new-tab", "-p", NAME]
    if args:
        # The profile's own command, with the arguments; ";" would start Windows Terminal's next command.
        tab += [*command(), *(arg.replace(";", "\\;") for arg in args)]
    try:
        subprocess.Popen(tab, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
    except OSError:
        return False
    return True


def _hex(colour: str, fallback: str) -> str:
    if colour.startswith("#"):
        return colour
    return CAMPBELL.get(colour, fallback)


def scheme(palette) -> dict:
    """A colour scheme with the palette's page and text, and its states where the ANSI colours go."""
    dark = not palette.light
    text = palette.text or ("#CCCCCC" if dark else "#24292F")
    good = _hex(palette.good, CAMPBELL["green"])
    warn = _hex(palette.warn, CAMPBELL["yellow"])
    bad = _hex(palette.bad, CAMPBELL["red"])
    accent = _hex(palette.accent, CAMPBELL["bright_blue"])
    sky = _hex(palette.sky, CAMPBELL["bright_cyan"])
    steel = _hex(palette.steel, CAMPBELL["bright_black"])
    return {
        "name": f"{NAME} {palette.name}",
        "background": palette.page, "foreground": text,
        "cursorColor": accent, "selectionBackground": _hex(palette.deep, CAMPBELL["blue"]),
        "black": _hex(palette.fill, CAMPBELL["black"]), "red": bad, "green": good, "yellow": warn,
        "blue": steel, "purple": CAMPBELL["magenta"], "cyan": sky, "white": text,
        "brightBlack": steel, "brightRed": bad, "brightGreen": good, "brightYellow": accent,
        "brightBlue": sky, "brightPurple": CAMPBELL["bright_magenta"], "brightCyan": sky,
        "brightWhite": sky if dark else "#000000",
    }


def _number(value: float) -> "int | float":
    return int(value) if float(value).is_integer() else round(value, 2)


# How Windows Terminal places the picture for each painting placement (stretch mode, alignment).
_PICTURE_PLACEMENT = {"right": ("uniform", "right"), "left": ("uniform", "left"),
                      "facing": ("uniformToFill", "center"), paintings.ACROSS: ("uniformToFill", "center")}

# The profile's icon: a lantern (the Hermit's, the seeker's), drawn on a 16x16
# grid: metal (m), the glass's glow (g) and the flame (f); the rest is clear.
_LANTERN = (
    "......mmmm......",
    ".....m....m.....",
    "......mmmm......",
    ".......mm.......",
    "....mmmmmmmm....",
    "...mmmmmmmmmm...",
    "....mggggggm....",
    "....mggffggm....",
    "....mggffggm....",
    "....mgffffgm....",
    "....mgffffgm....",
    "....mggffggm....",
    "....mggggggm....",
    "...mmmmmmmmmm...",
    "....mmmmmmmm....",
    "................",
)
ICON_SCALE = 4  # 64 pixels square: Windows Terminal shrinks it to the tab row's size


def icon(palette) -> bytes:
    """The lantern as a PNG in *palette*'s colours on a clear ground: steel for the metal,
    and of its accent and sky the brighter for the flame, the other for the glass's glow."""
    metal = _hex(palette.steel, CAMPBELL["bright_black"])
    glow, flame = sorted((_hex(palette.accent, CAMPBELL["bright_blue"]), _hex(palette.sky, CAMPBELL["bright_cyan"])),
                         key=lambda colour: sum(paintings._rgb(colour)))
    values = {".": "00", "m": "01", "g": "10", "f": "11"}
    rows = []
    for line in _LANTERN:
        bits = "".join(values[cell] * ICON_SCALE for cell in line)
        rows += [int(bits, 2).to_bytes(len(bits) // 8, "big")] * ICON_SCALE
    size = len(_LANTERN) * ICON_SCALE
    colours = ((0, 0, 0), *(paintings._rgb(colour) for colour in (metal, glow, flame)))
    return paintings.write_png(size, size, rows, colours, depth=2, transparent=True)


def _write_icon(palette, target: Path) -> Path:
    path = target / f"{APP}-icon-{palette.key}-{LOOK_VERSION}.png"
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(icon(palette))
    temporary.replace(path)
    return path


def fragment(palette, image: "Path | None", font: "Font | None", launch: list[str], starting: str,
             size: "float | None" = None, *, plain: bool = False,
             placement: str = paintings.DEFAULT_PLACEMENT, icon_path: "Path | None" = None) -> dict:
    """The fragment: one profile and its colour scheme; *font* at *size* when Windows has it.

    A *plain* profile keeps Windows Terminal's own page and font: no scheme,
    picture or font, as the app looks in any other tab. *placement* says
    where the picture goes: fitted to the right or the left of the window, or
    (a spread of two plates, or a wide work) covering it. *icon_path* names
    the tab's icon, in either look.
    """
    colours = scheme(palette)
    profile = {
        "guid": PROFILE_GUID,
        "name": NAME,
        "commandline": subprocess.list2cmdline(launch),
        "startingDirectory": starting,
        "colorScheme": colours["name"],
        "tabTitle": NAME,
    }
    if icon_path:
        profile["icon"] = icon_path.name  # a bare name, beside the fragment, like the picture
    if plain:
        del profile["colorScheme"]
        return {"profiles": [profile], "schemes": []}
    if image:
        # A bare file name: Windows Terminal looks for it beside the fragment.
        stretch, alignment = _PICTURE_PLACEMENT.get(placement, _PICTURE_PLACEMENT["right"])
        profile.update(backgroundImage=image.name, backgroundImageStretchMode=stretch,
                       backgroundImageAlignment=alignment, backgroundImageOpacity=1.0)
    if font:
        profile["font"] = {"face": font.face, "size": _number(font.points(size))}
        if font.pixel:
            # Pixel letters stay square only unsmoothed. They have no bold, and Windows
            # Terminal's made-up bold smears them, so bold text keeps its weight.
            profile.update(antialiasingMode="aliased", intenseTextStyle="bright")
    return {"profiles": [profile], "schemes": [colours]}


def _registered_fonts() -> set[str]:
    """The font names Windows lists, for this user and for everyone (" (TrueType)" removed)."""
    try:
        import winreg
    except ImportError:
        return set()
    names = set()
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, _FONTS_KEY) as key:
                index = 0
                while True:
                    names.add(winreg.EnumValue(key, index)[0].rsplit(" (", 1)[0])
                    index += 1
        except OSError:
            continue
    return names


def font_installed(font: "Font | None" = None) -> bool:
    """Whether Windows has *font* (the default pixel font when None); fonts the app does not bundle always count."""
    font = font or default_font("athanor")
    return not font.file or font.face in _registered_fonts()


def install_font(font: "Font | None" = None, environ=None) -> Path:
    """Install a bundled font for the current user, as Windows' own Install does."""
    import ctypes
    import winreg
    font = font or default_font("athanor")
    environ = os.environ if environ is None else environ
    target = Path(environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts" / font.file  # i18n: ignore -- font name, unit or Windows identity
    _make_folder(target.parent)
    shutil.copyfile(FONT_DIR / font.file, target)
    _check_real(target, environ)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _FONTS_KEY) as key:
        winreg.SetValueEx(key, f"{font.face} (TrueType)", 0, winreg.REG_SZ, str(target))  # i18n: ignore -- font name, unit or Windows identity
    try:
        ctypes.windll.gdi32.AddFontResourceW(str(target))  # usable now, without signing out
    except (AttributeError, OSError):
        pass
    return target


def missing_fonts() -> list[Font]:
    """The bundled fonts Windows does not have yet."""
    return [font for font in FONTS.values() if font.file and not font_installed(font)]


def install_fonts(environ=None) -> list[Font]:
    """Install every bundled font Windows lacks; returns the ones installed now.

    All at once, because an open Windows Terminal tab only finds fonts that
    were installed before it first drew: afterwards switching between them
    takes effect at once.
    """
    installed = []
    for font in missing_fonts():
        install_font(font, environ)
        installed.append(font)
    return installed


def write(palette, painting: str, environ=None, *, font: "Font | None" = None, size: "float | None" = None,
          add_font: bool = False, plain: bool = False, placement: str = paintings.DEFAULT_PLACEMENT,
          companion: str = "") -> Path:
    """Write (or rewrite) the profile for *palette*, *painting* and *font* at *size*; returns the fragment's path.

    The painting shows only with an Athanor colourway, at *placement* (see
    ``paintings.PLACEMENTS``); *font* defaults to the design's own. With
    *add_font* the bundled fonts Windows lacks are installed first. A font
    Windows does not have is left out, so the profile keeps Windows Terminal's.
    """
    target = folder(environ)
    _drop_private_copy(target, environ)
    _make_folder(target)
    if add_font:
        install_fonts(environ)
    font = font or default_font(palette.design)
    image = None
    if palette.design == "athanor" and painting in paintings.catalog() and not plain:
        placement = paintings.placed(painting, placement)
        image = paintings.export(painting, palette, target, placement=placement, version=LOOK_VERSION,
                                 companion=companion)
    lantern = _write_icon(palette, target)
    launch = command()
    starting = str(Path(__file__).resolve().parent.parent) if launch[1:2] == ["-m"] else "%USERPROFILE%"
    data = fragment(palette, image, font if font_installed(font) else None, launch, starting, size, plain=plain,
                    placement=placement, icon_path=lantern)
    path = fragment_path(environ)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    _check_real(path, environ)
    # Only now that the fragment names the new pictures do the old ones go (Windows Terminal
    # caches pictures by path, so each look has its own file).
    for old in target.glob(f"{APP}-*.png"):
        if old not in (image, lantern):
            try:
                old.unlink()
            except OSError:
                pass  # held open (a virus scan, a tab still showing it): the next write removes it
    return path


def stale(environ=None) -> bool:
    """Whether the installed profile was written before this version's look (its icon's
    name carries the look's version), so it should be redrawn from the saved choices."""
    try:
        data = json.loads(fragment_path(environ).read_text(encoding="utf-8"))
        name = data["profiles"][0].get("icon", "")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return False
    return not (isinstance(name, str) and name.endswith(f"-{LOOK_VERSION}.png"))


# Windows Terminal's settings: the Store's stable, Preview and Canary builds keep
# them in their package, unpackaged builds (winget, zip) in the shared folder.
_TERMINAL_PACKAGES = ("Microsoft.WindowsTerminal_8wekyb3d8bbwe", "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe",
                      "Microsoft.WindowsTerminalCanary_8wekyb3d8bbwe")


def settings_files(environ=None) -> list[Path]:
    """The settings.json of every Windows Terminal build on this account."""
    environ = os.environ if environ is None else environ
    local = Path(environ["LOCALAPPDATA"])
    paths = [local / "Packages" / package / "LocalState" / "settings.json" for package in _TERMINAL_PACKAGES]  # i18n: ignore -- font name, unit or Windows identity
    paths.append(local / "Microsoft" / "Windows Terminal" / "settings.json")  # i18n: ignore -- font name, unit or Windows identity
    return [path for path in paths if path.is_file()]


def refresh(environ=None) -> bool:
    """Make running Windows Terminals load the profile again now; False when none was found.

    Windows Terminal reloads its settings, fragments included, when settings.json's
    modification time changes, and open tabs of the profile take the new colours,
    painting and font. Only that time changes; the file is not written.
    """
    told = False
    for path in settings_files(environ):
        try:
            os.utime(path)
            told = True
        except OSError:
            continue
    return told


def remove(environ=None) -> None:
    """Delete the profile's folder; Windows Terminal drops the profile when it next loads its settings."""
    target = folder(environ)
    _drop_private_copy(target, environ)
    if target.exists() and _package_family():
        subprocess.run(["cmd", "/d", "/c", "rmdir", "/s", "/q", str(target)], capture_output=True, check=False)
    if target.exists():
        _remove_tree(target)


def _remove_tree(target: Path) -> None:
    """Delete *target*; a file that went away meanwhile (a finished rename, a virus scan) is fine."""
    def gone(error: BaseException) -> None:
        if not isinstance(error, FileNotFoundError):
            raise error

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=lambda _function, _path, error: gone(error))
    else:
        shutil.rmtree(target, onerror=lambda _function, _path, info: gone(info[1]))
