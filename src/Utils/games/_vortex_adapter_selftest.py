"""Focused tests for the Vortex manifest -> custom-game adapter.

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.games._vortex_adapter_selftest -v
"""

from __future__ import annotations

import json
import tempfile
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

    def _bloodlines_rules(self):
        from Utils.games.routing_rules import validate_rule
        defn = definition_for_game("vampirebloodlines")["definition"]
        rules = []
        for row in defn["custom_routing_rules"]:
            rule_id = row.pop("rule_id", "")
            rule = validate_rule(row)
            rule.rule_id = rule_id
            rules.append(rule)
        return rules

    def _routed(self, paths, present):
        from Utils.deployment.custom_rules import compute_routed_destinations
        claims = compute_routed_destinations(paths, self._bloodlines_rules(),
                                             exists_present=present)
        return {k: v[0][1] for k, v in claims.items()}

    def test_bloodlines_caine_layouts_route_with_up_present(self):
        defn_strip = definition_for_game("vampirebloodlines")["definition"][
            "mod_folder_strip_prefixes"]
        got = self._routed([
            "loader/caine.vtm", "caine-licenses/LICENSE.txt",
            "bin/loader/caine.vtm", "bin/SDL3.dll",
            "shaders/psh/water.vcs", "materials/skin.vmt", "cfg/autoexec.cfg",
            "Unofficial_Patch/bin/engine.dll", "Patch_Extras/readme.txt",
            "Vampire/dlls/plugin.dll", "Docs/manual.txt",
            "Vampire.exe", "Vampire.exe.12", "Vampire-loader.txt",
            "Version.inf", "Bin/engine.dll", "README",
        ], present=True)
        # (a) loader/<name>.vtm -> Unofficial_Patch/bin/loader/
        self.assertEqual(got["loader/caine.vtm"], "Unofficial_Patch/bin/loader/caine.vtm")
        self.assertEqual(got["caine-licenses/license.txt"],
                         "Unofficial_Patch/bin/caine-licenses/LICENSE.txt")
        # (b) bin/** -> Unofficial_Patch/bin/**
        self.assertEqual(got["bin/loader/caine.vtm"], "Unofficial_Patch/bin/loader/caine.vtm")
        self.assertEqual(got["bin/sdl3.dll"], "Unofficial_Patch/bin/SDL3.dll")
        # (c) Source-engine content dirs -> Unofficial_Patch/<dir>/
        self.assertEqual(got["shaders/psh/water.vcs"], "Unofficial_Patch/shaders/psh/water.vcs")
        self.assertEqual(got["materials/skin.vmt"], "Unofficial_Patch/materials/skin.vmt")
        self.assertEqual(got["cfg/autoexec.cfg"], "Unofficial_Patch/cfg/autoexec.cfg")
        # Root-level archives deploy relative to the game root, not Vampire/.
        self.assertEqual(got["unofficial_patch/bin/engine.dll"],
                         "Unofficial_Patch/bin/engine.dll")
        self.assertEqual(got["patch_extras/readme.txt"], "Patch_Extras/readme.txt")
        # Vampire/-rooted files are NOT custom-routed (they would be swept
        # into Vampire_Core by move_to_core); the definition strips the top
        # Vampire/ segment at install so standard deploy lands them at
        # Vampire/dlls/plugin.dll with a clean Restore.
        self.assertNotIn("vampire/dlls/plugin.dll", got)
        self.assertEqual(defn_strip, ["Vampire"])
        self.assertEqual(got["docs/manual.txt"], "Docs/manual.txt")
        self.assertEqual(got["vampire.exe"], "Vampire.exe")
        self.assertEqual(got["vampire.exe.12"], "Vampire.exe.12")
        self.assertEqual(got["vampire-loader.txt"], "Vampire-loader.txt")
        self.assertEqual(got["version.inf"], "Version.inf")
        # No include_siblings drag on vtmb-loader: a loose README is not
        # pulled into Unofficial_Patch/bin/ (where Caine mods' READMEs
        # would collide); it falls through to the standard Vampire/ deploy.
        self.assertNotIn("readme", got)

    def test_bloodlines_caine_layouts_route_without_up(self):
        got = self._routed([
            "loader/caine.vtm", "bin/loader/caine.vtm", "bin/SDL3.dll",
            "shaders/psh/water.vcs", "materials/skin.vmt", "Bin/engine.dll",
        ], present=False)
        # Fallbacks: Bin/loader/, Bin/ (game root), Vampire/<dir>/.
        self.assertEqual(got["loader/caine.vtm"], "Bin/loader/caine.vtm")
        self.assertEqual(got["bin/loader/caine.vtm"].lower(), "bin/loader/caine.vtm")
        self.assertEqual(got["bin/sdl3.dll"].lower(), "bin/sdl3.dll")
        self.assertEqual(got["bin/engine.dll"].lower(), "bin/engine.dll")
        # exists_only: without UP the source-dirs rule claims nothing, so
        # these fall through to the standard Vampire/ deploy (the correct
        # Core/Restore lifecycle) rather than being custom-routed there.
        self.assertNotIn("shaders/psh/water.vcs", got)
        self.assertNotIn("materials/skin.vmt", got)
        source_rule = {r.rule_id: r for r in self._bloodlines_rules()}["vtmb-source-dirs"]
        self.assertTrue(source_rule.exists_only)

    def test_bloodlines_up_presence_probe(self):
        rules = {r.rule_id: r for r in self._bloodlines_rules()}
        loader = rules["vtmb-loader"]
        from Utils.deployment.custom_rules import condition_present
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            (game / "Unofficial_Patch").mkdir(parents=True)
            self.assertFalse(condition_present(loader, game))  # empty dir: Vortex test() is false
            (game / "Unofficial_Patch" / "bin").mkdir()
            self.assertTrue(condition_present(loader, game))
            self.assertFalse(condition_present(loader, root / "missing", root / "staging"))
            staging = root / "staging" / "Unofficial Patch"
            (staging / "unofficial_patch").mkdir(parents=True)
            (staging / "unofficial_patch" / "x.dll").write_text("x")
            self.assertTrue(condition_present(loader, root / "missing", root / "staging"))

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

    def test_executable_variants_become_alts_with_steam_primary(self):
        # fs-dependent executable() probes: Steam/default variant is the
        # primary, other store/platform variants are exe_name_alts.
        fallout3 = definition_for_game("fallout3")["definition"]
        self.assertEqual(fallout3["exe_name"], "fallout3.exe")
        self.assertIn("fallout3ng.exe", fallout3["exe_name_alts"])

        kenshi = definition_for_game("kenshi")["definition"]
        self.assertEqual(kenshi["exe_name"], "kenshi_x64.exe")
        self.assertIn("kenshi_GOG_x64.exe", kenshi["exe_name_alts"])

        kcd = definition_for_game("kingdomcomedeliverance")["definition"]
        self.assertEqual(kcd["exe_name"], "Bin/Win64/KingdomCome.exe")
        self.assertIn("Bin/Win64MasterMasterEpicPGO/KingdomCome.exe", kcd["exe_name_alts"])

        stardew = definition_for_game("stardewvalley")["definition"]
        self.assertEqual(stardew["exe_name"], "StardewValley")
        self.assertIn("Stardew Valley.exe", stardew["exe_name_alts"])

        ksp = definition_for_game("kerbalspaceprogram")["definition"]
        self.assertEqual(ksp["exe_name"], "KSP.x86_64")
        self.assertIn("KSP_x64.exe", ksp["exe_name_alts"])

    def test_nexus_domain_prefers_recorded_nexus_page_id(self):
        skyrimse = definition_for_game("skyrimse")
        self.assertEqual(skyrimse["definition"]["nexus_game_domain"], "skyrimspecialedition")
        self.assertFalse(any(w.startswith("nexus_domain_assumed") for w in skyrimse["warnings"]))
        falloutnv = definition_for_game("falloutnv")["definition"]
        self.assertEqual(falloutnv["nexus_game_domain"], "newvegas")

    def test_game_object_getpath_and_optional_registration_recorded(self):
        warthunder = load_manifest("warthunder")
        audio = {m["id"]: m for m in warthunder["mod_types"]}["warthunder-audio-modtype"]
        self.assertEqual(audio["path"]["status"], "recorded")
        self.assertEqual(audio["path"]["value"], "sound/mod")

        witcher3 = load_manifest("witcher3")
        self.assertTrue(witcher3["has_load_order"])
        self.assertEqual(witcher3["errors"], [])
        documents = {m["id"]: m for m in witcher3["mod_types"]}["witcher3menumoddocuments"]
        # Documents-folder destination stays bespoke, not guessed.
        self.assertEqual(documents["path"]["status"], "bespoke")

    def test_vortex_manifest_status_detects_stale_saved_definition(self):
        # #10: a definition saved before the Caine/UP routing rules shipped
        # must report stale against the bundled manifest; the fresh one not.
        from amethyst_backend.custom_games import vortex_manifest_status

        fresh = definition_for_game("vampirebloodlines")["definition"]
        status = vortex_manifest_status("vampirebloodlines", fresh)
        self.assertTrue(status["available"])
        self.assertFalse(status["stale"])

        old = json.loads(json.dumps(fresh))
        old["custom_routing_rules"] = [
            r for r in old.get("custom_routing_rules", [])
            if r.get("rule_id") == "vtmb-up-modtype"
        ]
        old.pop("mod_folder_strip_prefixes", None)
        status = vortex_manifest_status("vampirebloodlines", old)
        self.assertTrue(status["available"])
        self.assertTrue(status["stale"])

        status = vortex_manifest_status("no_such_game_xyz", {})
        self.assertFalse(status["available"])

    def test_failed_manifest_shape_is_rejected(self):
        bad = {"status": "failed", "game": None, "bespoke": []}
        with self.assertRaises(VortexAdapterError) as ctx:
            manifest_to_definition(bad)
        self.assertEqual(ctx.exception.reason, "manifest_failed")


if __name__ == "__main__":
    unittest.main()
