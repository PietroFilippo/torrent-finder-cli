"""The Athanor paintings: the catalogue, the 1-bit PNG codec, recolouring and the Appearance rows."""

import io
import struct
import tempfile
import unittest
import warnings
import zlib
from pathlib import Path
from unittest.mock import patch

warnings.filterwarnings("ignore", module=".*requests.*")
warnings.filterwarnings("ignore", message=".*urllib3.*")

import isolation  # noqa: F401  # redirects saved settings before anything reads them
from isolation import isolate_store
from readchar import key as K
from rich.console import Console

from torrent_finder import paintings, settings_backup, state
from torrent_finder.ui import appearance, selector, theme


def chunks(blob: bytes) -> dict:
    """A PNG's chunks by type, checking every CRC on the way."""
    found, position = {}, 8
    while position < len(blob):
        length, kind = struct.unpack(">I4s", blob[position:position + 8])
        body = blob[position + 8:position + 8 + length]
        (crc,) = struct.unpack(">I", blob[position + 8 + length:position + 12 + length])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, kind
        found.setdefault(kind, b"")
        found[kind] += body
        position += 12 + length
    return found


class CatalogTests(unittest.TestCase):
    def test_every_painting_is_public_domain_credited_and_present(self):
        catalog = paintings.catalog()
        self.assertGreaterEqual(len(catalog), 10)
        self.assertEqual(next(iter(catalog)), paintings.DEFAULT)
        self.assertGreaterEqual(sum(entry.artist == "Gustave Doré" for entry in catalog.values()), 6)
        for key, entry in catalog.items():
            with self.subTest(key=key):
                self.assertEqual(entry.licence, "Public domain")
                self.assertTrue(entry.source.startswith("https://commons.wikimedia.org/"))
                width, height, rows = paintings.bitmap(key)
                self.assertEqual(height, 1080)  # about a window's height: drawn one dot per pixel
                self.assertLessEqual(width, 1890 if entry.wide else 1080)
                self.assertEqual(entry.wide, width > height)  # wide works are landscape, plates are not
                self.assertEqual(len(rows), height)
                self.assertIn(entry.year, entry.credit_label())

    def test_no_painting_keeps_a_band_of_paper_at_its_edges(self):
        """Printed margins are cropped away at build time: a solid lit band at an
        edge would survive the dissolve as a straight line (ADR-0031)."""
        for key in paintings.catalog():
            width, height, rows = paintings.bitmap(key)
            bits = ["".join(f"{byte:08b}" for byte in row)[:width] for row in rows]
            edges = {
                "top": [bits[y].count("1") / width for y in range(4)],
                "bottom": [bits[height - 1 - y].count("1") / width for y in range(4)],
                "left": [sum(row[x] == "1" for row in bits) / height for x in range(4)],
                "right": [sum(row[width - 1 - x] == "1" for row in bits) / height for x in range(4)],
            }
            for side, shares in edges.items():
                with self.subTest(key=key, side=side):
                    # Paper is near solid (96-100% lit); a pale sky (the Sea of Ice: ~71%) is not paper.
                    self.assertLess(sum(share > 0.9 for share in shares), 3)

    def test_wide_works_always_fill_the_window(self):
        wide = [key for key, entry in paintings.catalog().items() if entry.wide]
        self.assertGreaterEqual(len(wide), 3)
        for key in wide:
            for placement in (*paintings.PLACEMENTS, "nonsense"):
                self.assertEqual(paintings.placed(key, placement), paintings.ACROSS)
        self.assertEqual(paintings.placed("dore-raven", "left"), "left")
        self.assertEqual(paintings.placed("dore-raven", "nonsense"), paintings.DEFAULT_PLACEMENT)

    def test_keys_are_known_paintings_or_none(self):
        self.assertEqual(paintings.painting_key("dore-raven"), "dore-raven")
        self.assertEqual(paintings.painting_key("none"), "none")
        self.assertIsNone(paintings.painting_key("mona-lisa"))
        self.assertIsNone(paintings.painting_key(3))


class PngTests(unittest.TestCase):
    ROWS = [bytes([0b10100000]), bytes([0b01000000])]  # a 3x2 checker

    def test_written_pngs_read_back(self):
        blob = paintings.write_png(3, 2, self.ROWS, ((0, 0, 0), (255, 255, 255)))
        self.assertEqual(paintings.read_png(blob), (3, 2, self.ROWS))
        found = chunks(blob)
        self.assertEqual(struct.unpack(">IIBB", found[b"IHDR"][:10]), (3, 2, 1, 3))  # 1-bit, palette
        self.assertEqual(found[b"PLTE"], bytes([0, 0, 0, 255, 255, 255]))

    def test_scaling_makes_each_dot_a_block(self):
        width, height, rows = paintings.scale(3, 2, self.ROWS, 2)
        self.assertEqual((width, height), (6, 4))
        self.assertEqual(rows, [bytes([0b11001100])] * 2 + [bytes([0b00110000])] * 2)

    def test_a_painting_is_recoloured_in_the_colourway(self):
        palette = theme.THEMES["rubedo"]
        found = chunks(paintings.render("dore-raven", palette.ink, palette.page, factor=2))
        plate = paintings.faint(palette.ink, palette.page, paintings.PLATE_INK)
        self.assertEqual(found[b"PLTE"].hex(), palette.page[1:].lower() + plate[1:].lower())
        width, height = struct.unpack(">II", found[b"IHDR"][:8])
        self.assertEqual((width, height), tuple(2 * n for n in paintings.bitmap("dore-raven")[:2]))

    def test_a_plate_behind_the_text_keeps_less_ink(self):
        palette = theme.THEMES["citrinitas"]
        for placement, keep in (("left", paintings.FAINT), ("right", paintings.PLATE_INK)):
            found = chunks(paintings.render("dore-raven", palette.ink, palette.page, placement=placement))
            self.assertEqual(found[b"PLTE"][3:].hex(), paintings.faint(palette.ink, palette.page, keep)[1:].lower())
        found = chunks(paintings.render("martin-deluge", palette.ink, palette.page, placement="right"))
        self.assertEqual(found[b"PLTE"][3:].hex(),
                         paintings.faint(palette.ink, palette.page, paintings.ACROSS_INK)[1:].lower())

    def test_export_writes_a_named_png(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = paintings.export("smith-hermit", theme.THEMES["albedo"], Path(folder) / "out")
            self.assertEqual(path.name, "torrent-finder-smith-hermit-albedo.png")
            versioned = paintings.export("smith-hermit", theme.THEMES["albedo"], Path(folder) / "out", version="v9")
            self.assertEqual(versioned.name, "torrent-finder-smith-hermit-albedo-v9.png")
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
            self.assertFalse(list(path.parent.glob("*.tmp")))  # no temporary file left behind

    def test_a_spread_puts_the_faded_companion_left_and_the_plate_right(self):
        palette = theme.THEMES["citrinitas"]
        with patch.object(paintings, "bitmap", side_effect=lambda key: {
                "a": (2, 2, [bytes([0b11000000])] * 2), "b": (1, 2, [bytes([0b10000000])] * 2)}[key]), \
             patch.object(paintings, "dissolve", side_effect=lambda width, height, bits, *rest: bits):
            blob = paintings.spread("b", "a", palette.ink, palette.page, factor=1, aspect=3)
        found = chunks(blob)
        self.assertEqual(struct.unpack(">IIBB", found[b"IHDR"][:10]), (6, 2, 2, 3))  # 2-bit, palette, 3:1
        faint = paintings.faint(palette.ink, palette.page)
        plate = paintings.faint(palette.ink, palette.page, paintings.PLATE_INK)
        self.assertEqual(found[b"PLTE"].hex(), (palette.page[1:] + plate[1:] + faint[1:]).lower())
        rows = zlib.decompress(found[b"IDAT"])
        # Each row: a filter byte, then 6 pixels of 2 bits: companion (2) twice, page (0) three times, plate (1).
        self.assertEqual(rows, bytes([0, 0b10100000, 0b00010000]) * 2)
        self.assertEqual(paintings.faint("#3A3026", "#16120E", 1), "#3A3026")
        self.assertEqual(paintings.faint("#3A3026", "#16120E", 0), "#16120E")

    def test_the_facing_placement_exports_the_spread_under_its_own_name(self):
        palette = theme.THEMES["citrinitas"]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = paintings.export("flammarion", palette, folder, placement="facing")
            self.assertEqual(path.name, "torrent-finder-flammarion+smith-hermit-citrinitas.png")
            width, height = struct.unpack(">II", chunks(path.read_bytes())[b"IHDR"][:8])
            self.assertEqual(width, round(height * paintings.SPREAD_ASPECT))
            # Left and right fade toward different sides, so each has its own picture.
            self.assertEqual(paintings.export("flammarion", palette, folder, placement="left").name,
                             "torrent-finder-flammarion-left-citrinitas.png")
            self.assertEqual(paintings.export("martin-council", palette, folder, placement="facing").name,
                             "torrent-finder-martin-council-citrinitas.png")  # a wide work has no spread

    def test_the_left_plate_can_be_chosen(self):
        self.assertEqual(paintings.left_plate("dore-satan"), "dore-despair")  # its usual companion
        self.assertEqual(paintings.left_plate("dore-satan", "flammarion"), "flammarion")
        for unusable in ("dore-satan", "martin-deluge", "mona-lisa"):  # itself, a wide work, unknown
            self.assertEqual(paintings.left_plate("dore-satan", unusable), "dore-despair")
        self.assertEqual(paintings.companion_key(""), "")
        self.assertIsNone(paintings.companion_key("martin-deluge"))
        palette = theme.THEMES["citrinitas"]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = paintings.export("dore-satan", palette, folder, placement="facing", companion="flammarion")
            self.assertEqual(path.name, "torrent-finder-dore-satan+flammarion-citrinitas.png")

    def test_placements_and_companions(self):
        self.assertEqual(list(paintings.PLACEMENTS), ["right", "left", "facing"])
        self.assertEqual(paintings.placement_key("left"), "left")
        self.assertIsNone(paintings.placement_key("middle"))
        for key in (key for key in paintings.catalog() if not paintings.is_wide(key)):
            with self.subTest(key=key):
                companion = paintings.facing(key)
                self.assertIn(companion, paintings.catalog())
                self.assertNotEqual(companion, key)
                self.assertEqual(paintings.facing(companion), key)  # pairs face each other


class DissolveTests(unittest.TestCase):
    """The edges toward the text break up into the page; the edge at the window's side stays whole."""

    @staticmethod
    def lit(rows, x0, x1):
        return sum(row[x0:x1].count("1") for row in rows)

    def test_the_named_side_thins_out_and_the_others_stay(self):
        full = ["1" * 100] * 40
        faded = paintings.dissolve(100, 40, full, "l", side=0.4)
        self.assertEqual(self.lit(faded, 0, 4), 0)  # at the edge: nothing left
        self.assertLess(self.lit(faded, 10, 20), self.lit(faded, 30, 40))  # thicker inward
        self.assertEqual(self.lit(faded, 40, 100), 60 * 40)  # past the fade: untouched
        self.assertEqual(paintings.dissolve(100, 40, full, ""), full)
        ends = paintings.dissolve(100, 40, full, "tb", end=0.1)
        self.assertEqual(ends[0].count("1"), 0)
        self.assertEqual(ends[20], "1" * 100)  # the middle row stays whole

    def test_unlit_dots_stay_unlit_and_rows_keep_their_width(self):
        rows = ["0101" * 25] * 16
        faded = paintings.dissolve(100, 16, rows, "lrtb")
        self.assertTrue(all(len(row) == 100 for row in faded))
        self.assertTrue(all(old == "1" or new == "0" for before, after in zip(rows, faded)
                            for old, new in zip(before, after)))

    def test_a_plate_on_the_right_fades_on_its_left(self):
        palette = theme.THEMES["citrinitas"]
        width, height, _ = paintings.bitmap("dore-charon")
        found = chunks(paintings.render("dore-charon", palette.ink, palette.page, factor=1))
        raw = zlib.decompress(found[b"IDAT"])
        stride = (width + 7) // 8 + 1
        rows = ["".join(f"{byte:08b}" for byte in raw[y * stride + 1:(y + 1) * stride])[:width]
                for y in range(height)]
        middle = rows[height // 4:3 * height // 4]
        self.assertLess(self.lit(middle, 0, width // 10), self.lit(middle, width - width // 10, width))


class PaintingChoiceTests(unittest.TestCase):
    def setUp(self):
        isolate_store(self)
        theme.apply("citrinitas", focus="bar", density="comfortable")

    def capture(self) -> list:
        captured = []
        with patch("torrent_finder.ui.selector.arrow_select", side_effect=lambda items, **kw: captured.append(items)):
            appearance.appearance_menu()
        return captured[0]

    def downs_to(self, value) -> list:
        """The ↓ presses from the applied colourway's row to *value*'s (headings are skipped)."""
        items = self.capture()
        start = next(i for i, item in enumerate(items) if item.value == ("theme", theme.PALETTE.key))
        target = next(i for i, item in enumerate(items) if item.value == value)
        return [K.DOWN] * sum(item.enabled for item in items[start + 1:target + 1])

    def run_menu(self, keys):
        screen = Console(file=io.StringIO(), width=100, height=40, color_system=None)
        with patch.object(selector, "console", screen), \
             patch.object(selector, "_render", return_value=True), \
             patch.object(selector.sys, "stdout", io.StringIO()), \
             patch.object(selector.readchar, "readkey", side_effect=keys):
            appearance.appearance_menu()

    def test_athanor_lists_the_paintings_apart_from_the_colours(self):
        items = self.capture()
        labels = [item.label for item in items]
        self.assertIn("─── Painting ───", labels)
        rows = [item for item in items if isinstance(item.value, tuple) and item.value[0] == "painting"]
        plates = [key for key, entry in paintings.catalog().items() if not entry.wide]
        wide = [key for key, entry in paintings.catalog().items() if entry.wide]
        self.assertEqual([row.value[1] for row in rows], ["none", *plates, *wide])
        self.assertEqual(rows[1].marker, "●")  # the default painting, after None
        self.assertIn("Paradise Lost", rows[1].description)
        # The wide works sit under their own heading, oldest first.
        heading = labels.index("─── Wide paintings ───")
        self.assertEqual([item.value[1] for item in items[heading + 1:heading + 1 + len(wide)]], wide)
        years = [int(paintings.catalog()[key].year) for key in wide]
        self.assertEqual(years, sorted(years))
        self.assertEqual((len(plates), len(wide)), (10, 10))
        self.assertIn(("export", None), [item.value for item in items])
        theme.apply("quiet")
        self.assertNotIn("─── Painting ───", [item.label for item in self.capture()])  # Simple has none

    def test_choosing_a_painting_keeps_the_colours_and_saves_both(self):
        self.run_menu(self.downs_to(("painting", "dore-raven")) + [K.ENTER, K.ESC])
        self.assertEqual(theme.PALETTE.key, "citrinitas")
        self.assertEqual(appearance.painting(), "dore-raven")
        self.assertEqual(appearance.saved()["painting"], "dore-raven")
        appearance.save("rubedo", "bar", "comfortable")  # a colour change keeps the painting
        self.assertEqual(appearance.saved()["painting"], "dore-raven")

    def test_saving_the_painting_as_an_image(self):
        holder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # Windows may still hold the PNG
        self.addCleanup(holder.cleanup)
        folder = Path(holder.name)
        with patch.object(paintings, "export_folder", return_value=folder):
            self.run_menu(self.downs_to(("export", None)) + [K.ENTER, K.ESC])
        self.assertEqual([p.name for p in folder.iterdir()], ["torrent-finder-dore-satan-citrinitas.png"])
        self.assertIsNone(state.load_setting(appearance.SETTING))  # saving an image changes no setting

    def test_the_painting_side_is_chosen_beside_the_painting(self):
        items = self.capture()
        labels = [item.label for item in items]
        self.assertLess(labels.index("─── Painting ───"), labels.index("─── Painting side ───"))
        self.assertLess(labels.index("─── Painting side ───"), labels.index("─── Font ───") if "─── Font ───" in labels
                        else labels.index("─── Focus ───"))
        rows = [item for item in items if isinstance(item.value, tuple) and item.value[0] == "placement"]
        self.assertEqual([(row.label, row.value[1]) for row in rows],
                         [("Right", "right"), ("Left", "left"), ("Both sides", "facing")])
        self.assertEqual([row.marker for row in rows], ["●", "○", "○"])  # right is the default
        self.assertIn("Satan's despair", rows[2].description)  # the default painting's companion
        self.run_menu(self.downs_to(("placement", "facing")) + [K.ENTER, K.ESC])
        self.assertEqual(appearance.placement(), "facing")
        self.assertEqual(appearance.saved()["placement"], "facing")
        appearance.save("rubedo", "bar", "comfortable")  # a colour change keeps the side
        self.assertEqual(appearance.saved()["placement"], "facing")
        self.run_menu(self.downs_to(("painting", "martin-deluge")) + [K.ENTER, K.ESC])
        self.assertNotIn("─── Painting side ───", [item.label for item in self.capture()])  # it fills the window
        self.assertEqual(appearance.saved()["placement"], "facing")  # kept for the next plate
        self.run_menu(self.downs_to(("painting", "none")) + [K.ENTER, K.ESC])
        self.assertNotIn("─── Painting side ───", [item.label for item in self.capture()])  # no painting, no side

    def painting_rows(self):
        return {item.value[1]: item for item in self.capture()
                if isinstance(item.value, tuple) and item.value[0] == "painting"}

    def test_both_sides_chooses_the_left_painting_in_the_same_list(self):
        appearance.save("citrinitas", "bar", "comfortable", "dore-satan", placement_name="facing")
        items = self.capture()
        self.assertNotIn("─── Left painting ───", [item.label for item in items])  # no second list
        rows = self.painting_rows()
        self.assertEqual((rows["dore-satan"].marker, rows["dore-despair"].marker), ("●", "◐"))  # its usual pair
        self.assertTrue(rows["dore-satan"].hint.startswith("right side"))
        self.assertTrue(rows["dore-despair"].hint.startswith("left side"))
        self.assertIn("L on the left", rows["flammarion"].description)
        # L on Flammarion puts it on the left; Enter elsewhere still picks the right painting.
        self.run_menu(self.downs_to(("painting", "flammarion")) + ["L", K.ESC])
        self.assertEqual((appearance.painting(), appearance.companion()), ("dore-satan", "flammarion"))
        self.assertEqual(appearance.saved()["companion"], "flammarion")
        rows = self.painting_rows()
        self.assertEqual((rows["flammarion"].marker, rows["dore-despair"].marker), ("◐", "○"))
        self.assertIn("The Flammarion engraving", next(
            item for item in self.capture() if item.value == ("placement", "facing")).description)
        # L on the right painting itself, or on a wide work, changes nothing.
        self.run_menu(self.downs_to(("painting", "dore-satan")) + ["L", K.ESC])
        self.run_menu(self.downs_to(("painting", "martin-deluge")) + ["L", K.ESC])
        self.assertEqual(appearance.companion(), "flammarion")
        # Making the left painting the right one: its usual pair stands in on the left.
        appearance.save("citrinitas", "bar", "comfortable", "flammarion", placement_name="facing")
        rows = self.painting_rows()
        self.assertEqual((rows["flammarion"].marker, rows["smith-hermit"].marker), ("●", "◐"))
        # Another side: no left markers, L does nothing, the choice is kept for next time.
        appearance.save("citrinitas", "bar", "comfortable", "dore-satan", placement_name="right")
        self.assertNotIn("◐", [row.marker for row in self.painting_rows().values()])
        self.run_menu(self.downs_to(("painting", "dore-raven")) + ["L", K.ESC])
        self.assertEqual(appearance.saved()["companion"], "flammarion")

    def test_settings_validate_and_back_up_the_painting(self):
        self.assertEqual(appearance.normalize({"painting": "none"})["painting"], "none")
        self.assertEqual(appearance.normalize({"painting": "mona-lisa"})["painting"], paintings.DEFAULT)
        self.assertEqual(appearance.normalize({"placement": "left"})["placement"], "left")
        self.assertEqual(appearance.normalize({"placement": "top"})["placement"], "right")
        self.assertEqual(appearance.normalize({"companion": "flammarion"})["companion"], "flammarion")
        self.assertEqual(appearance.normalize({"companion": "martin-deluge"})["companion"], "")  # wide: no
        settings_backup.validate_payload({"settings": {"appearance": {"companion": "flammarion"}}})
        with self.assertRaises(ValueError):
            settings_backup.validate_payload({"settings": {"appearance": {"companion": 3}}})
        settings_backup.validate_payload({"settings": {"appearance": {"theme": "rubedo", "painting": "flammarion",
                                                                      "placement": "facing"}}})
        with self.assertRaises(ValueError):
            settings_backup.validate_payload({"settings": {"appearance": {"painting": 7}}})


if __name__ == "__main__":
    unittest.main()
