"""Focused tests for FOMOD destination-conflict reporting (#28).

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.fomod._conflicts_selftest -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from amethyst_backend.fomod import (
    _default_conflicts_from_resolve, destination_conflicts, staging_file_owners)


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

    def test_dot_and_empty_components_match(self):
        for raw in ("./vampire/hud.xml", "vampire//hud.xml", "vampire/./hud.xml"):
            conflicts = destination_conflicts(
                [{"path": raw, "folder": False}], self.owners)
            self.assertEqual(conflicts["mods"], ["CaineHud"], raw)

    def test_empty_folder_destination_matches_whole_tree(self):
        conflicts = destination_conflicts(
            [{"path": "", "folder": True}], self.owners)
        self.assertEqual(conflicts["mods"], ["CaineHud", "CaineSub"])
        self.assertEqual(conflicts["file_count"], 3)

    def test_empty_file_destination_uses_source_basename(self):
        owners = {"hud.xml": {"RootMod"}}
        conflicts = destination_conflicts(
            [{"path": "", "folder": False, "source": "core\\hud.xml"}], owners)
        self.assertEqual(conflicts["mods"], ["RootMod"])
        # Without a source there is nothing to match on (kept separate).
        conflicts = destination_conflicts(
            [{"path": "", "folder": False}], owners)
        self.assertEqual(conflicts["file_count"], 0)

    def test_file_destination_trailing_separator_uses_source_basename(self):
        conflicts = destination_conflicts(
            [{"path": "vampire/", "folder": False, "source": "core/hud.xml"}],
            self.owners)
        self.assertEqual(conflicts["mods"], ["CaineHud"])
        self.assertEqual(conflicts["file_count"], 1)


class DefaultConflictsFromResolveTest(unittest.TestCase):
    owners = {"vampire/hud.xml": {"CaineHud"}}

    def test_required_files_count(self):
        from Utils.fomod.parser import FileInstall

        def cfg(dest):
            return SimpleNamespace(
                required_files=[FileInstall(
                    source="optional/hud.xml", destination=dest,
                    priority=0, is_folder=False)],
                steps=[], conditional_file_installs=[])

        context = (set(), None, None)
        self.assertTrue(_default_conflicts_from_resolve(
            cfg("vampire/hud.xml"), {}, context, self.owners))
        self.assertFalse(_default_conflicts_from_resolve(
            cfg("other/hud.xml"), {}, context, self.owners))
        self.assertFalse(_default_conflicts_from_resolve(
            cfg("vampire/hud.xml"), {}, context, {}))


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

    def test_absent_modlist_counts_all_empty_modlist_counts_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / "staging"
            (staging / "CaineHud" / "Vampire").mkdir(parents=True)
            (staging / "CaineHud" / "Vampire" / "hud.xml").write_text("x")
            (staging / "Other" / "Vampire").mkdir(parents=True)
            (staging / "Other" / "Vampire" / "hud.xml").write_text("y")
            profile = root / "profile"
            profile.mkdir()
            game = SimpleNamespace(get_mod_staging_path=lambda: staging)

            # No modlist.txt: read_modlist returns [] without raising, but an
            # absent file must not read as "no mods enabled".
            owners = staging_file_owners(game, profile)
            self.assertEqual(owners["vampire/hud.xml"], {"CaineHud", "Other"})

            # A present-but-empty modlist legitimately enables none.
            (profile / "modlist.txt").write_text("")
            self.assertEqual(staging_file_owners(game, profile), {})


if __name__ == "__main__":
    unittest.main()
