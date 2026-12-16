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

    # --- Deus Ex: community extension game-deusex + bespoke installer port --

    def test_deusex_definition_from_community_manifest(self):
        manifest = load_manifest("deusex")
        pin_path = Path(__file__).resolve().parents[3] / "tools" / "vortex-shim" / "community-extensions.pin.json"
        if pin_path.is_file():
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["source"]["repo"], pin["repo"])
            self.assertEqual(manifest["source"]["commit"], pin["commit"])
        self.assertEqual(manifest["source"]["extension_dir"], "game-deusex")
        self.assertIn("ChemBoy1", manifest["attribution"]["copyright"])
        self.assertTrue(manifest["attribution"]["license"].startswith("GPL-3"))

        result = definition_for_game("deusex")
        defn = result["definition"]
        self.assertEqual(defn["game_id"], "deusex")
        self.assertEqual(defn["name"], "Deus Ex")
        self.assertEqual(defn["exe_name"], "System/DeusEx.exe")
        self.assertEqual(defn["deploy_type"], "root")
        self.assertEqual(defn["steam_id"], "6910")
        self.assertEqual(defn["nexus_game_domain"], "deusex")
        self.assertFalse(any(w.startswith("nexus_domain_assumed") for w in result["warnings"]))
        self.assertEqual(defn["vortex_mod_types"], {
            "deusex-launcher": {"dest": "System"},
            "deusex-mod": {"dest": ""},
            "deusex-root": {"dest": ""},
            "deusex-binaries": {"dest": "System"},
        })
        self.assertTrue(defn["mod_install_as_is_if_no_match"])
        self.assertEqual([r["rule_id"] for r in defn["custom_install_rules"]],
                         ["deusex-game-folders", "deusex-binaries"])
        # The extension's setup() (Deus Exe auto-download) stays flagged.
        self.assertIn("setup", {item["kind"] for item in result["bespoke"]})

    def _deusex_stage(self, files):
        """Run the real non-FOMOD staging pipeline for a Deus Ex archive."""
        from unittest import mock
        from Games.Custom.custom_game import make_custom_game
        from Utils.mods.install import stage_file_list
        game = make_custom_game(definition_for_game("deusex")["definition"])
        with tempfile.TemporaryDirectory() as tmp:
            extract = Path(tmp) / "extract"
            for rel in files:
                target = extract / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("x")
            # Keep any user install_rules.json overrides out of the test.
            with mock.patch("Utils.games.install_rules._path",
                            return_value=Path(tmp) / "no-overrides.json"):
                staged = stage_file_list(game, str(extract), mod_name="Test Mod")
        self.assertIsNotNone(staged)
        return {src.replace("\\", "/"): dst.replace("\\", "/") for src, dst, _ in staged}

    def test_deusex_launcher_layout_goes_to_system(self):
        # Kentie's DeusExe-v8.1.zip: loose deusex.exe + DeusExe.u
        # (Vortex deusex-launcher: its folder's files -> System/).
        got = self._deusex_stage(["deusex.exe", "DeusExe.u"])
        self.assertEqual(got, {"deusex.exe": "System/deusex.exe",
                               "DeusExe.u": "System/DeusExe.u"})
        wrapped = self._deusex_stage(["DeusExe-v8.1/deusex.exe", "DeusExe-v8.1/DeusExe.u"])
        self.assertEqual(sorted(wrapped.values()), ["System/DeusExe.u", "System/deusex.exe"])

    def test_deusex_renderer_binaries_drag_their_folder_into_system(self):
        # Vortex deusex-binaries: files beside the matched binary keep their
        # path relative to it, under System/.
        got = self._deusex_stage([
            "D3D10Drv/D3D10Drv.dll", "D3D10Drv/D3D10Drv.int",
            "D3D10Drv/shaders/complexsurface.fx",
        ])
        self.assertEqual(got["D3D10Drv/D3D10Drv.dll"], "System/D3D10Drv.dll")
        self.assertEqual(got["D3D10Drv/D3D10Drv.int"], "System/D3D10Drv.int")
        self.assertEqual(got["D3D10Drv/shaders/complexsurface.fx"],
                         "System/shaders/complexsurface.fx")
        # rtx.conf is one of the extension's named binary files.
        got = self._deusex_stage(["d3d9.dll", "rtx.conf"])
        self.assertEqual(got, {"d3d9.dll": "System/d3d9.dll", "rtx.conf": "System/rtx.conf"})

    def test_deusex_game_root_folders_strip_wrappers(self):
        # Vortex deusex-root: parents above System/Maps/Textures/... dropped.
        got = self._deusex_stage([
            "GMDX v10/System/GMDX.u", "GMDX v10/Maps/01_NYC_UNATCOIsland.dx",
            "GMDX v10/Textures/GMDXUI.utx", "GMDX v10/Music/Title.umx",
        ])
        self.assertEqual(got["GMDX v10/System/GMDX.u"], "System/GMDX.u")
        self.assertEqual(got["GMDX v10/Maps/01_NYC_UNATCOIsland.dx"], "Maps/01_NYC_UNATCOIsland.dx")
        self.assertEqual(got["GMDX v10/Textures/GMDXUI.utx"], "Textures/GMDXUI.utx")
        self.assertEqual(got["GMDX v10/Music/Title.umx"], "Music/Title.umx")
        # Lowercase archive folders deploy under the game's own casing on a
        # case-sensitive filesystem (no parallel system/ next to System/).
        got = self._deusex_stage(["system/Foo.u", "textures/Foo.utx"])
        self.assertEqual(got, {"system/Foo.u": "System/Foo.u",
                               "textures/Foo.utx": "Textures/Foo.utx"})

    def test_deusex_root_folders_win_over_binaries(self):
        # deusex-root (27) outranks deusex-binaries (49): System/*.dll stays
        # in System/, never System/System/.
        got = self._deusex_stage(["Mod/System/Render.dll", "Mod/System/Mod.u", "Mod/Maps/M.dx"])
        self.assertEqual(got["Mod/System/Render.dll"], "System/Render.dll")
        self.assertEqual(got["Mod/System/Mod.u"], "System/Mod.u")
        self.assertEqual(got["Mod/Maps/M.dx"], "Maps/M.dx")

    def test_deusex_community_update_keeps_its_folder(self):
        # Vortex deusex-mod (25): strip to the "Community Update" folder and
        # keep it, even though it contains a System/ folder of its own.
        got = self._deusex_stage([
            "DXCU/Community Update/System/Deus Ex Community Update.exe",
            "DXCU/Community Update/System/DeusEx.u",
        ])
        self.assertEqual(sorted(got.values()), [
            "Community Update/System/Deus Ex Community Update.exe",
            "Community Update/System/DeusEx.u",
        ])

    def test_deusex_unrecognised_layout_installs_as_is(self):
        # Vortex fallback (default installer): as-is to the game root; no
        # prefix prompt from the headless install path.
        got = self._deusex_stage(["Extras/Readme.txt", "Extras/Foo.u"])
        self.assertEqual(got, {"Extras/Readme.txt": "Extras/Readme.txt",
                               "Extras/Foo.u": "Extras/Foo.u"})

    # --- Palworld: Nexus-Mods/game-palworld replaces the vortex-games stub --

    def test_palworld_definition_from_community_manifest(self):
        manifest = load_manifest("palworld")
        pin_path = Path(__file__).resolve().parents[3] / "tools" / "vortex-shim" / "community-extensions.pin.json"
        if pin_path.is_file():
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            entry = next(e for e in pin["extensions"] if e["dir"] == "game-palworld")
            self.assertEqual(manifest["source"]["repo"], entry["repo"])
            self.assertEqual(manifest["source"]["commit"], entry["commit"])
            self.assertTrue(entry["replaces_vortex_games_stub"])
        self.assertEqual(manifest["source"]["repo"], "Nexus-Mods/game-palworld")
        self.assertEqual(manifest["source"]["extension_file"], "src/index.ts")
        self.assertIn("Nexus-Mods/game-palworld", manifest["attribution"]["copyright"])
        self.assertTrue(manifest["attribution"]["license"].startswith("GPL-3"))
        self.assertFalse(manifest["game"].get("stub_only"))
        # The folders come from the recorded extension, not from memory.
        recorded = {m["id"]: m["path"]["value"] for m in manifest["mod_types"]}
        self.assertEqual(recorded["palworld-pak-modtype"], "Pal/Content/Paks/~mods")
        self.assertEqual(recorded["palworld-blueprint-modtype"], "Pal/Content/Paks/LogicMods")
        self.assertEqual(recorded["palworld-lua-modtype-v2"], "Pal/Binaries/Win64/ue4ss")

        result = definition_for_game("palworld")
        defn = result["definition"]
        self.assertEqual(defn["game_id"], "palworld")
        self.assertEqual(defn["name"], "Palworld")
        self.assertEqual(defn["exe_name"], "Palworld.exe")
        self.assertEqual(defn["exe_name_alts"], ["gamelaunchhelper.exe"])
        self.assertEqual(defn["deploy_type"], "ue5")
        self.assertEqual(defn["mod_data_path"], "Pal")
        self.assertEqual(defn["steam_id"], "1623730")
        self.assertEqual(defn["nexus_game_domain"], "palworld")
        self.assertEqual(defn["mod_folder_strip_prefixes"], ["Pal"])
        self.assertFalse(any(w.startswith("nexus_domain_assumed") for w in result["warnings"]))
        self.assertEqual(defn["vortex_mod_types"]["palworld-pak-modtype"], {"dest": "Content/Paks/~mods"})
        self.assertEqual(defn["vortex_mod_types"]["palworld-blueprint-modtype"], {"dest": "Content/Paks/LogicMods"})
        self.assertEqual(defn["vortex_mod_types"]["palworld-lua-modtype-v2"], {"dest": "Binaries/Win64/ue4ss"})
        self.assertNotIn("palworld-palschema-submodule-modtype", defn["vortex_mod_types"])
        self.assertEqual([r["rule_id"] for r in defn["custom_routing_rules"]], [
            "palworld-ue4ss-loader", "palworld-ue4ss", "palworld-logicmods", "palworld-paks",
            "palworld-ue4ss-mods", "palworld-lua-scripts", "palworld-cpp-dlls", "palworld-ue4ss-enabled",
        ])
        self.assertIn("setup", {item["kind"] for item in result["bespoke"]})

    def _palworld_routed(self, files):
        """Stage a Palworld archive, then resolve it through the UE5 deploy."""
        from unittest import mock
        from Games.Custom.custom_game import make_custom_game
        from Utils.mods.install import stage_file_list
        game = make_custom_game(definition_for_game("palworld")["definition"])
        with tempfile.TemporaryDirectory() as tmp:
            extract = Path(tmp) / "extract"
            for rel in files:
                target = extract / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("x")
            with mock.patch("Utils.games.install_rules._path",
                            return_value=Path(tmp) / "no-overrides.json"):
                staged = stage_file_list(game, str(extract), mod_name="Test Mod")
        self.assertIsNotNone(staged)
        entries = [(dst.replace("\\", "/"), "Test Mod") for _src, dst, _ in staged]
        return {rel: f"{dest}/{final}" if dest else final
                for rel, _mod, dest, final in game._resolve_filemap_entries(entries)}

    def test_palworld_pak_mods_land_in_tilde_mods(self):
        # palworld-pak-modtype (Pal/Content/Paks/~mods): loose, wrapped and
        # Pal/-rooted (palworld-root-mod) paks; IoStore companions ride along.
        self.assertEqual(sorted(self._palworld_routed(
            ["MyMod/MyMod_P.pak", "MyMod/MyMod_P.utoc", "MyMod/MyMod_P.ucas"]).values()),
            ["Content/Paks/~mods/MyMod_P.pak", "Content/Paks/~mods/MyMod_P.ucas",
             "Content/Paks/~mods/MyMod_P.utoc"])
        self.assertEqual(list(self._palworld_routed(
            ["Pal/Content/Paks/~mods/MyMod_P.pak"]).values()),
            ["Content/Paks/~mods/MyMod_P.pak"])

    def test_palworld_logicmods_keep_their_folder(self):
        # palworld-blueprint-modtype (Pal/Content/Paks/LogicMods).
        for layout in (["LogicMods/BP_P.pak"], ["Pal/Content/Paks/LogicMods/BP_P.pak"]):
            self.assertEqual(list(self._palworld_routed(layout).values()),
                             ["Content/Paks/LogicMods/BP_P.pak"])

    def test_palworld_ue4ss_mods_go_under_ue4ss_mods(self):
        # palworld-lua/cppmod-installer: <name>/Scripts|dlls -> ue4ss/Mods/<name>,
        # a Mods/ segment is kept from there on.
        got = self._palworld_routed(["CoolMod/Scripts/main.lua", "CoolMod/enabled.txt"])
        self.assertEqual(sorted(got.values()), [
            "Binaries/Win64/ue4ss/Mods/CoolMod/Scripts/main.lua",
            "Binaries/Win64/ue4ss/Mods/CoolMod/enabled.txt"])
        self.assertEqual(list(self._palworld_routed(["CppMod/dlls/main.dll"]).values()),
                         ["Binaries/Win64/ue4ss/Mods/CppMod/dlls/main.dll"])
        for layout in ("Mods/CoolMod/Scripts/main.lua",
                       "Pal/Binaries/Win64/ue4ss/Mods/CoolMod/Scripts/main.lua"):
            self.assertEqual(list(self._palworld_routed([layout]).values()),
                             ["Binaries/Win64/ue4ss/Mods/CoolMod/Scripts/main.lua"])

    def test_palworld_ue4ss_itself_splits_loader_and_payload(self):
        # palworld-ue4ss: proxy loader beside the game binary, payload in ue4ss/.
        got = self._palworld_routed(["dwmapi.dll", "ue4ss/UE4SS.dll", "ue4ss/UE4SS-settings.ini"])
        self.assertEqual(sorted(got.values()), [
            "Binaries/Win64/dwmapi.dll", "Binaries/Win64/ue4ss/UE4SS-settings.ini",
            "Binaries/Win64/ue4ss/UE4SS.dll"])

    def test_every_manifest_loads_and_index_matches_files(self):
        index = load_index()
        self.assertEqual(index["game_count"], 86)
        self.assertEqual(len(index["games"]), 86)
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
        self.assertIn("deusex", ok)
        self.assertIn("palworld", ok)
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

    def test_coverage_runner_validates_all_manifests(self):
        from Utils.games._vortex_coverage import collect_coverage, format_markdown
        from Utils.games.custom_definitions import definition_schema

        report = collect_coverage()
        counts = report["counts"]
        self.assertEqual(report["total"], 86)
        self.assertEqual(counts["pass"], 59)
        self.assertEqual(counts["pass_with_bespoke_handler"], 3)
        self.assertEqual(counts["passing_total"], 62)
        self.assertEqual(counts["fail"], 24)
        self.assertEqual(counts["fail_by_reason"], {
            "query_mod_path_bespoke": 16,
            "stub_only_no_executable": 8,
        })

        by_id = {row["game_id"]: row for row in report["rows"]}
        self.assertEqual(by_id["vampirebloodlines"]["result"], "pass-with-bespoke-handler")
        self.assertNotIn("mod_type_test", by_id["vampirebloodlines"]["bespoke_kinds_unhandled"])
        self.assertEqual(by_id["deusex"]["result"], "pass-with-bespoke-handler")
        self.assertEqual(by_id["palworld"]["result"], "pass-with-bespoke-handler")
        self.assertNotIn("installer", by_id["deusex"]["bespoke_kinds_unhandled"])
        self.assertEqual(by_id["baldursgate3"]["failure_reason"], "query_mod_path_bespoke")
        self.assertEqual(by_id["starfield"]["failure_reason"], "stub_only_no_executable")

        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        if jsonschema is not None:
            validator = jsonschema.Draft202012Validator(definition_schema())
            for row in report["rows"]:
                if not row["failure_reason"]:
                    validator.validate(definition_for_game(row["game_id"])["definition"])

        md = format_markdown(report)
        self.assertIn("### All manifests (86)", md)
        self.assertIn("Bespoke Documents / non-game-folder group", md)
        for row in report["rows"]:
            self.assertIn(f"`{row['game_id']}`", md)

    def test_native_handler_classification(self):
        from Utils.games._vortex_coverage import (
            NATIVE_RESULT,
            collect_coverage,
            format_markdown,
            match_native_handler,
        )

        handlers = [
            {"handler_id": "re2", "name": "Resident Evil 2", "steam_app_ids": ["883710"],
             "nexus_domains": ["residentevil22019"]},
            {"handler_id": "sf", "name": "Starfield", "steam_app_ids": ["1716740"],
             "nexus_domains": ["starfield"]},
            {"handler_id": "da", "name": "Dragon Age Origins", "steam_app_ids": ["47810"],
             "nexus_domains": ["dragonage"]},
        ]

        def ids(hit):
            return (hit["match"], [h["handler_id"] for h in hit["handlers"]])

        # Steam app id wins and shows its match kind.
        self.assertEqual(ids(match_native_handler(["883710"], "Something Else", handlers, "other")),
                         ("steam_app_id", ["re2"]))
        # Exact case-insensitive name only when the manifest has no Steam id.
        self.assertEqual(ids(match_native_handler([], "STARFIELD", handlers)), ("name", ["sf"]))
        # Nexus domain: manifest game id (case-insensitive), also with another
        # edition's Steam id recorded and a differing name.
        self.assertEqual(
            ids(match_native_handler([], "Resident Evil 2 (2019)", handlers, "residentevil22019")),
            ("nexus_domain", ["re2"]))
        self.assertEqual(
            ids(match_native_handler(["17450"], "Dragon Age: Origins", handlers, "DragonAge")),
            ("nexus_domain", ["da"]))
        # A recorded nexusPageId domain string is a key too.
        self.assertEqual(
            ids(match_native_handler([], "Unrelated", handlers, "x", "starfield")),
            ("nexus_domain", ["sf"]))
        # Nexus domain beats the name fallback; Steam id beats the Nexus domain.
        self.assertEqual(
            ids(match_native_handler([], "Starfield", handlers, "residentevil22019")),
            ("nexus_domain", ["re2"]))
        self.assertEqual(
            ids(match_native_handler(["1716740"], "x", handlers, "residentevil22019")),
            ("steam_app_id", ["sf"]))
        # No fuzzy matching: a near-miss domain, a remaster name, or a manifest
        # with Steam ids and no id/domain hit never falls back to its name.
        self.assertEqual(match_native_handler([], "Resident Evil 2 (2019)", handlers, "residentevil2")["match"], "none")
        self.assertEqual(match_native_handler([], "Resident Evil 2 (2019)", handlers)["match"], "none")
        self.assertEqual(match_native_handler(["17450"], "Dragon Age Origins", handlers, "dragonage2")["match"], "none")

        report = collect_coverage()
        counts = report["counts"]
        by_id = {row["game_id"]: row for row in report["rows"]}
        # Native-covered games keep their adapter failure reason.
        starfield = by_id["starfield"]
        self.assertEqual(starfield["result"], NATIVE_RESULT)
        self.assertEqual(starfield["failure_reason"], "stub_only_no_executable")
        self.assertEqual(starfield["native_match"], "nexus_domain")
        self.assertEqual(by_id["baldursgate3"]["native_match"], "steam_app_id")
        # Same game, different name/Steam id: matched through the Nexus domain.
        for game_id, handler_id in (
            ("residentevil22019", "resident_evil_2"),
            ("residentevil32020", "resident_evil_3"),
            ("dragonage", "dragon_age_origins"),
        ):
            self.assertEqual(by_id[game_id]["result"], NATIVE_RESULT)
            self.assertEqual(by_id[game_id]["native_match"], "nexus_domain")
            self.assertEqual([h["handler_id"] for h in by_id[game_id]["native_handlers"]], [handler_id])
            self.assertTrue(by_id[game_id]["failure_reason"])
        self.assertEqual(by_id["dragonage2"]["native_handlers"], [])
        # Adapter passes are never relabelled; the three totals partition all rows.
        self.assertEqual(by_id["vampirebloodlines"]["result"], "pass-with-bespoke-handler")
        self.assertEqual(
            counts["passing_total"] + counts["covered_by_native_handler"] + counts["not_covered"],
            report["total"],
        )
        self.assertEqual(counts["fail"], counts["covered_by_native_handler"] + counts["not_covered"])
        md = format_markdown(report)
        self.assertIn("| Native handler |", md)
        self.assertIn(f"### Not covered ({counts['not_covered']})", md)


if __name__ == "__main__":
    unittest.main()
