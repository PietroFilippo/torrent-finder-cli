"""Presets match the tags releases write, not letters inside title words
(search audit, 2026-12-22)."""

import unittest

import isolation  # noqa: F401  # redirected settings and the shared test baseline
from torrent_finder.filters import apply_filters
from torrent_finder.providers.anime_provider import AnimeProvider
from torrent_finder.providers.game_provider import GameProvider
from torrent_finder.providers.manga_provider import MangaProvider
from torrent_finder.providers.mobile_provider import MobileProvider
from torrent_finder.providers.movie_provider import MovieProvider


class PresetWordTests(unittest.TestCase):
    def check(self, provider, preset_name, kept, dropped):
        preset = next(p for p in provider.presets if p.name == preset_name)
        for name in (*kept, *dropped):
            with self.subTest(preset=preset_name, name=name):
                self.assertEqual(bool(apply_filters([{"name": name, "seeders": 1}], preset.config)), name in kept)

    def test_games(self):
        pc = ("Borderlands 3 (v1.0) [FitGirl Repack]", "Escape from Tarkov", "Apex Legends PC")
        consoles = ("Pokemon Emerald GBA ROM", "Mario Kart DS [NDS]", "Zelda TOTK.nsp", "God of War PS4-DUPLEX",
                    "Halo 3 XBOX360", "Mario Kart 8 WiiU")
        self.check(GameProvider(), "PC Only", pc, consoles)
        self.check(GameProvider(), "ROM Only", consoles[:3], pc)
        self.check(GameProvider(), "Scene", ("Elden.Ring-RUNE", "Hades.II-PLAZA"), ("RuneScape Classic", "Prune"))

    def test_movies(self):
        self.check(MovieProvider(), "HDR",
                   ("Dune 2021 2160p HDR10+ x265", "Dune.2021.DV.2160p", "Dune.2021.Dolby.Vision.2160p"),
                   ("Dune 2021 DVDRip XviD", "The Adventures of Tintin 1080p", "Dune 2021 HDRip"))
        self.check(MovieProvider(), "With Subtitles", ("Dune 2021 1080p ESubs", "Dune 2021 [Multi-Sub]", "Dune 2021 Subtitles.srt"),
                   ("The Substance 2024 1080p", "Submarine 2010 720p"))
        self.check(MovieProvider(), "Trusted Uploaders", ("Dune.2021.1080p-EVO", "Dune.2021.x265-GalaxyRG265"),
                   ("Matrix Revolutions CAM", "Guardians of the Galaxy HDCAM"))
        self.check(MovieProvider(), "x265 / HEVC", ("Dune 2021 HEVC", "Dune.2021.WEB-DL.H.265-FLUX"), ("Dune 2021 x264",))

    def test_anime_manga_and_mobile(self):
        self.check(AnimeProvider(), "Dual Audio", ("SPY.x.FAMILY.S01.1080p.BluRay.Dual-Audio", "[X] Saki (Dual Audio)"),
                   ("Individual Audiobook",))
        self.check(MangaProvider(), "By Volume", ("One Piece v001-105 (Digital)", "Berserk Vol 1", "Naruto Volumes 1-72"),
                   ("Evolution c001-010", "One Piece 1100 (Digital)"))
        self.check(MobileProvider(), "MOD / Patched", ("Minecraft 1.21 MOD APK", "Nova Launcher Pro"),
                   ("Modern Combat 5 APK", "Project Zomboid"))
        self.check(MobileProvider(), "With OBB / Data", ("GTA SA APK+DATA",), ("Database Browser",))


if __name__ == "__main__":
    unittest.main()
