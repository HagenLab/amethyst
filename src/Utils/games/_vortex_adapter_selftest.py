"""Focused tests for the Vortex manifest -> custom-game adapter.

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.games._vortex_adapter_selftest -v
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from Utils.games.vortex_adapter import (
    VortexAdapterError,
    adaptable_game_ids,
    definition_for_game,
    load_index,
    load_manifest,
    manifest_to_definition,
)


class VortexAdapterSelfTest(unittest.TestCase):
    def test_bloodlines_matches_survey_worked_example(self):
        # docs/vortex-bridge-survey.md section 4, worked example.
        result = definition_for_game("vampirebloodlines")
        defn = result["definition"]
        self.assertEqual(defn["game_id"], "vampirebloodlines")
        self.assertEqual(defn["exe_name"], "Vampire.exe")
        self.assertEqual(defn["deploy_type"], "standard")
        self.assertEqual(defn["mod_data_path"], "Vampire")
        self.assertEqual(defn["steam_id"], "2600")
        self.assertEqual(defn["nexus_game_domain"], "vampirebloodlines")
        self.assertEqual(
            defn["vortex_mod_types"],
            {"vtmb-up-modtype": {"dest": "Unofficial_Patch"}},
        )
        self.assertIn("Bloodlines", defn["name"])
        # The opaque mod-type test() and version.inf reader stay flagged.
        kinds = {item["kind"] for item in result["bespoke"]}
        self.assertIn("mod_type_test", kinds)
        self.assertIn("get_game_version", kinds)
        # Q1 stays open: no archive-derived matcher is invented here.
        self.assertTrue(any(w.startswith("bespoke:") for w in result["warnings"]))

    def test_every_manifest_loads_and_index_matches_files(self):
        index = load_index()
        self.assertEqual(index["game_count"], 85)
        self.assertEqual(len(index["games"]), 85)
        for entry in index["games"]:
            manifest = load_manifest(entry["game_id"])
            self.assertEqual(manifest["source"]["extension_dir"], entry["extension_dir"])
            self.assertTrue(manifest["attribution"]["notice"])
            self.assertIn("GPL-3", manifest["attribution"]["license"])

    def test_manifests_validate_against_committed_schema(self):
        # tools/vortex-shim/schema.json is the contract; CI installs
        # jsonschema for a full check, bare checkouts get the essentials.
        schema_path = Path(__file__).resolve().parents[3] / "tools" / "vortex-shim" / "schema.json"
        if not schema_path.is_file():
            self.skipTest("source tree not available (installed manifests only)")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        for entry in load_index()["games"]:
            manifest = load_manifest(entry["game_id"])
            if jsonschema is not None:
                jsonschema.Draft202012Validator(schema).validate(manifest)
            else:
                for key in ("schema_version", "source", "attribution", "status", "game", "bespoke"):
                    self.assertIn(key, manifest)
                self.assertTrue(manifest["attribution"]["license"].startswith("GPL-3"))

    def test_stub_extensions_are_flagged_not_adapted(self):
        # Placeholder registerGameStub extensions upstream: no executable.
        with self.assertRaises(VortexAdapterError) as ctx:
            definition_for_game("starfield")
        self.assertEqual(ctx.exception.reason, "stub_only_no_executable")

    def test_documents_mod_path_is_bespoke_not_guessed(self):
        # BG3 installs mods under Documents, outside the game folder; a
        # generic standard/root definition cannot express that.
        with self.assertRaises(VortexAdapterError) as ctx:
            definition_for_game("baldursgate3")
        self.assertEqual(ctx.exception.reason, "query_mod_path_bespoke")

    def test_oblivion_classic_definition(self):
        defn = definition_for_game("oblivion")["definition"]
        self.assertEqual(defn["exe_name"], "oblivion.exe")
        self.assertEqual(defn["mod_data_path"], "Data")
        self.assertEqual(defn["steam_id"], "22330")

    def test_adaptable_coverage_is_reported(self):
        ok, skipped = adaptable_game_ids()
        self.assertIn("vampirebloodlines", ok)
        self.assertIn("starfield", skipped)
        # Oblivion Remastered has no extension in the pinned vortex-games
        # tree (game-oblivion is the classic, Steam 22330); Amethyst ships a
        # native handler for Remastered, so it must not appear here at all.
        self.assertNotIn("oblivionremastered", ok)
        self.assertNotIn("oblivionremastered", skipped)

    def test_failed_manifest_shape_is_rejected(self):
        bad = {"status": "failed", "game": None, "bespoke": []}
        with self.assertRaises(VortexAdapterError) as ctx:
            manifest_to_definition(bad)
        self.assertEqual(ctx.exception.reason, "manifest_failed")


if __name__ == "__main__":
    unittest.main()
