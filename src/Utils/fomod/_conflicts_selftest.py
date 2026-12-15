"""Focused tests for FOMOD destination-conflict reporting (#28).

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.fomod._conflicts_selftest -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from amethyst_backend.fomod import destination_conflicts, staging_file_owners


class DestinationConflictsTest(unittest.TestCase):
    owners = {
        "vampire/hud.xml": {"CaineHud"},
        "vampire/subtitles.xml": {"CaineSub"},
        "docs/readme.txt": {"CaineHud"},
    }

    def test_file_destination_exact_match(self):
        conflicts = destination_conflicts(
            [{"path": "Vampire\\HUD.xml", "folder": False}], self.owners)
        self.assertEqual(conflicts["mods"], ["CaineHud"])
        self.assertEqual(conflicts["file_count"], 1)

    def test_folder_destination_prefix_match(self):
        conflicts = destination_conflicts(
            [{"path": "vampire", "folder": True}], self.owners)
        self.assertEqual(conflicts["mods"], ["CaineHud", "CaineSub"])
        self.assertEqual(conflicts["file_count"], 2)

    def test_no_overlap(self):
        conflicts = destination_conflicts(
            [{"path": "other/file.txt", "folder": False}], self.owners)
        self.assertEqual(conflicts, {"mods": [], "file_count": 0, "files": []})


class StagingOwnersTest(unittest.TestCase):
    def test_enabled_only_and_exclude_self(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / "staging"
            (staging / "CaineHud" / "Vampire").mkdir(parents=True)
            (staging / "CaineHud" / "Vampire" / "hud.xml").write_text("x")
            (staging / "DisabledMod" / "Vampire").mkdir(parents=True)
            (staging / "DisabledMod" / "Vampire" / "hud.xml").write_text("y")
            (staging / "ModernUI").mkdir(parents=True)
            (staging / "ModernUI" / "Vampire").mkdir(parents=True)
            (staging / "ModernUI" / "Vampire" / "hud.xml").write_text("old")
            profile = root / "profile"
            profile.mkdir()
            (profile / "modlist.txt").write_text("+CaineHud\n-DisabledMod\n+ModernUI\n")
            game = SimpleNamespace(get_mod_staging_path=lambda: staging)

            owners = staging_file_owners(game, profile)
            self.assertEqual(owners["vampire/hud.xml"], {"CaineHud", "ModernUI"})

            owners = staging_file_owners(game, profile, exclude_mod="ModernUI")
            self.assertEqual(owners["vampire/hud.xml"], {"CaineHud"})


if __name__ == "__main__":
    unittest.main()
