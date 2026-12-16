"""Focused tests for the Vortex manifest -> custom-game adapter.

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.games._vortex_adapter_selftest -v
"""

from __future__ import annotations

import json
import os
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

    # Pinned vortex-games (84 game-* dirs, minus the dmc5/re2remake/
    # re3remake/palworld registerGameStub placeholders replaced by community
    # extensions) + every ChemBoy1 game-* extension + the standalone
    # Nexus-Mods extension repos in community-extensions.pin.json.
    MANIFEST_COUNT = 390

    def test_every_manifest_loads_and_index_matches_files(self):
        index = load_index()
        self.assertEqual(index["game_count"], self.MANIFEST_COUNT)
        self.assertEqual(len(index["games"]), self.MANIFEST_COUNT)
        self.assertGreaterEqual(index["game_count"], 250)
        self.assertEqual(len({e["game_id"] for e in index["games"]}), self.MANIFEST_COUNT)
        for entry in index["games"]:
            manifest = load_manifest(entry["game_id"])
            self.assertEqual(manifest["source"]["extension_dir"], entry["extension_dir"])
            self.assertTrue(manifest["attribution"]["notice"])
            self.assertIn("GPL-3", manifest["attribution"]["license"])

    def test_community_manifests_keep_source_and_attribution(self):
        # Every community manifest names its pinned repo/commit, the GPL-3
        # license, its copyright holder and the extension's info.json author.
        pin_path = (Path(__file__).resolve().parents[3] / "tools" / "vortex-shim"
                    / "community-extensions.pin.json")
        if not pin_path.is_file():
            self.skipTest("source tree not available (installed manifests only)")
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
        by_dir = {e["dir"]: e for e in pin["extensions"]}
        index = load_index()
        community = [e for e in index["games"] if e["extension_dir"] in by_dir
                     and e.get("source_repo")]
        self.assertEqual(len(community), len(by_dir))
        chemboy = [e for e in community if e["source_repo"] == pin["repo"]]
        self.assertGreaterEqual(len(chemboy), 300)
        for entry in community:
            with self.subTest(game_id=entry["game_id"]):
                ext = by_dir[entry["extension_dir"]]
                manifest = load_manifest(entry["game_id"])
                source = manifest["source"]
                self.assertEqual(source["repo"], ext.get("repo", pin["repo"]))
                self.assertEqual(source["commit"], ext.get("commit", pin["commit"]))
                self.assertEqual(source.get("nexus_extension"), ext.get("nexus_extension"))
                self.assertEqual(manifest["attribution"]["license"], "GPL-3.0-only")
                self.assertIn(ext.get("copyright", pin["copyright"]),
                              manifest["attribution"]["copyright"])
                if source["repo"] == pin["repo"]:
                    self.assertIn("ChemBoy1", source["info_author"])
        sources = {(s["repo"], s["commit"]) for s in index["community_sources"]}
        self.assertIn((pin["repo"], pin["commit"]), sources)

    def test_community_extensions_replace_vortex_games_stubs(self):
        # vortex-games' game-dmc5/re2remake/re3remake are registerGameStub
        # placeholders; ChemBoy1's real extensions replace them.
        for game_id, dir_ in (("devilmaycry5", "game-devilmaycry5"),
                              ("residentevil22019", "game-residentevil22019"),
                              ("residentevil32020", "game-residentevil32020")):
            with self.subTest(game_id=game_id):
                manifest = load_manifest(game_id)
                self.assertEqual(manifest["source"]["repo"], "ChemGuy1611/ChemBoy1-Vortex-Games")
                self.assertEqual(manifest["source"]["extension_dir"], dir_)
                self.assertFalse(manifest["game"]["stub_only"])
                defn = definition_for_game(game_id)["definition"]
                self.assertTrue(defn["exe_name"].lower().endswith(".exe"))
                self.assertTrue(defn["steam_id"])

    def test_template_placeholder_executable_refused(self):
        # Extensions published from ChemBoy1's template with XXX still in
        # place have no executable to match: refused, not guessed.
        for game_id in ("armoredcore6firesofrubicon", "xcom"):
            with self.subTest(game_id=game_id):
                with self.assertRaises(VortexAdapterError) as ctx:
                    definition_for_game(game_id)
                self.assertEqual(ctx.exception.reason, "executable_placeholder")
        manifest = json.loads(json.dumps(load_manifest("alienisolation")))
        manifest["game"]["executable"]["value"] = "Binaries/XXX.exe"
        with self.assertRaises(VortexAdapterError) as ctx:
            manifest_to_definition(manifest)
        self.assertEqual(ctx.exception.reason, "executable_placeholder")
        # Not a placeholder: XXX only as part of a name.
        manifest["game"]["executable"]["value"] = "XXXGame.exe"
        self.assertEqual(manifest_to_definition(manifest)["definition"]["exe_name"], "XXXGame.exe")

    def test_placeholder_mod_type_destination_skipped(self):
        manifest = json.loads(json.dumps(load_manifest("alienisolation")))
        manifest["mod_types"] = [
            {"id": "ph", "supported_for_game": True,
             "path": {"status": "recorded", "value": "XXX/CookedPC"}},
            {"id": "real", "supported_for_game": True,
             "path": {"status": "recorded", "value": "Data/Mods"}},
        ]
        result = manifest_to_definition(manifest)
        self.assertEqual(result["definition"]["vortex_mod_types"], {"real": {"dest": "Data/Mods"}})
        self.assertTrue(any(w.startswith("mod_type_skipped:ph") for w in result["warnings"]))

    def test_shared_xbox_launcher_is_never_an_exe_alt(self):
        # Node-fs probing (virtualized by the shim) harvests the Xbox build's
        # gamelaunchhelper.exe; it identifies no game, so it is dropped while
        # real store variants stay alternates.
        manifest = load_manifest("alienisolation")
        self.assertIn("gamelaunchhelper.exe", manifest["game"]["executable"]["alternates"])
        result = definition_for_game("alienisolation")
        self.assertEqual(result["definition"]["exe_name"], "AI.exe")
        self.assertEqual(result["definition"].get("exe_name_alts", []), [])
        self.assertTrue(any(w.startswith("exe_alt_skipped:gamelaunchhelper.exe")
                            for w in result["warnings"]))
        plague = definition_for_game("aplaguetalerequiem")["definition"]
        self.assertEqual(plague["exe_name_alts"], ["APT2_WinStore.x64.Submission.exe"])
        borderlands = definition_for_game("borderlands")["definition"]
        self.assertIn("Binaries/Win64/BorderlandsGOTY.exe", borderlands["exe_name_alts"])
        manifest = json.loads(json.dumps(manifest))
        manifest["game"]["executable"]["alternates"] = ["Sub/GameLaunchHelper.exe", "AI_Epic.exe"]
        self.assertEqual(manifest_to_definition(manifest)["definition"]["exe_name_alts"], ["AI_Epic.exe"])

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

    # --- queryModPath outside the game folder (known Windows user folders) --

    # Every game fixed by the known-folder rule, with what its pinned
    # extension's queryModPath() builds (shim-recorded, not hand-written).
    KNOWN_FOLDER_GAMES = {
        "divinityoriginalsin2": ("documents", "Larian Studios/Divinity Original Sin 2/Mods"),
        "dragonage2": ("documents", "BioWare/Dragon Age 2/packages/core/override"),
        "teso": ("documents", "Elder Scrolls Online/live/Addons"),
        "torchlight2": ("documents", "My Games/runic games/torchlight 2/mods"),
        "battletech": ("documents", "My Games/BattleTech/mods"),
        # path.resolve(getPath('appData'), '..', 'Local', ...) -> AppData/Local
        "prisonarchitect": ("localappdata", "Introversion/Prison Architect/mods"),
        "survivingmars": ("appdata", "Surviving Mars/mods"),
        "grimrock": ("documents", "Almost Human/Legend of Grimrock/Dungeons"),
    }
    # Recorded as a known folder by the shim, but refused by the adapter:
    # NWN2 mods ship override/, hak/, modules/, campaigns/... relative to
    # this folder, which also holds saves/, localvault/ and nwn2player.ini.
    WHOLE_USER_FOLDER_GAMES = {
        "neverwinter2": ("documents", "Neverwinter Nights 2"),
    }

    def test_known_folder_recorded_by_shim(self):
        # Rule: shim records folder kind + relative remainder, not bespoke.
        for game_id, (base, rel) in {**self.KNOWN_FOLDER_GAMES,
                                     **self.WHOLE_USER_FOLDER_GAMES}.items():
            with self.subTest(game_id=game_id):
                manifest = load_manifest(game_id)
                qmp = manifest["game"]["query_mod_path"]
                self.assertEqual(qmp, {"value": rel, "status": "known_folder", "base": base})
                self.assertNotIn("query_mod_path", {b["kind"] for b in manifest["bespoke"]})

    def test_known_folder_maps_to_mod_data_base(self):
        # Rule: adapter maps the recorded kind 1:1 onto mod_data_base.
        for game_id, (base, rel) in self.KNOWN_FOLDER_GAMES.items():
            with self.subTest(game_id=game_id):
                result = definition_for_game(game_id)
                defn = result["definition"]
                self.assertEqual(defn["deploy_type"], "standard")
                self.assertEqual(defn["mod_data_base"], base)
                self.assertEqual(defn["mod_data_path"], rel)
                self.assertIn(f"mod_data_in_prefix:{base}/{rel} (deploys inside the game's "
                              "Proton/Wine prefix; a prefix must be configured)",
                              result["warnings"])
        dos2 = definition_for_game("divinityoriginalsin2")["definition"]
        self.assertEqual(dos2["exe_name"], "bin/SupportTool.exe")
        self.assertEqual(dos2["steam_id"], "435150")
        da2 = definition_for_game("dragonage2")["definition"]
        self.assertEqual(da2["exe_name"], "bin_ship/dragonage2.exe")

    def test_whole_user_folder_is_refused(self):
        # Rule: a known-folder mod path with a single component is the
        # game's whole user-data folder (saves, settings); deploy/restore
        # would move it aside and sweep new saves out, so it is refused.
        with self.assertRaises(VortexAdapterError) as ctx:
            definition_for_game("neverwinter2")
        self.assertEqual(ctx.exception.reason, "query_mod_path_whole_user_folder")
        self.assertIn("documents/Neverwinter Nights 2", ctx.exception.detail)
        self.assertIn("saves", ctx.exception.detail)
        for base in ("documents", "appdata", "localappdata", "home"):
            with self.subTest(base=base):
                with self.assertRaises(VortexAdapterError) as ctx:
                    manifest_to_definition(self._known_folder_manifest(base, "Some Game"))
                self.assertEqual(ctx.exception.reason, "query_mod_path_whole_user_folder")
                with self.assertRaises(VortexAdapterError) as ctx:
                    manifest_to_definition(self._known_folder_manifest(base, "./Some Game/"))
                self.assertEqual(ctx.exception.reason, "query_mod_path_whole_user_folder")
                defn = manifest_to_definition(self._known_folder_manifest(base, "Some Game/mods"))
                self.assertEqual(defn["definition"]["mod_data_path"], "Some Game/mods")
        # Trailing whitespace is stripped by validate_definition; the count
        # must see the stored path ("Some Game/ " -> "Some Game").
        with self.assertRaises(VortexAdapterError) as ctx:
            manifest_to_definition(self._known_folder_manifest("documents", "Some Game/ "))
        self.assertEqual(ctx.exception.reason, "query_mod_path_whole_user_folder")
        # Every fixed game deploys into a dedicated subfolder.
        for game_id, (_base, rel) in self.KNOWN_FOLDER_GAMES.items():
            self.assertGreater(len(rel.split("/")), 1, game_id)

    def test_platform_keyed_mod_path_adapts_to_proton_build(self):
        # Rule: Factorio's queryModPath() is ~/.factorio/mods on Linux and
        # AppData/Factorio/mods on Windows, picked only by process.platform.
        # The shim records both; the adapter takes the Windows folder (inside
        # the Proton prefix) with the Windows exe only, and never the host
        # ~/.factorio or the native exe (a native install is not matched).
        manifest = load_manifest("factorio")
        qmp = manifest["game"]["query_mod_path"]
        self.assertEqual(qmp, {"value": None, "status": "platform_known_folder", "platforms": {
            "linux": {"base": "home", "value": ".factorio/mods"},
            "win32": {"base": "appdata", "value": "Factorio/mods"}}})
        self.assertEqual(manifest["game"]["executable"]["platforms"],
                         {"linux": ["bin/x64/factorio"], "win32": ["bin/x64/Factorio.exe"]})
        result = definition_for_game("factorio")
        defn = result["definition"]
        self.assertEqual(defn["exe_name"], "bin/x64/Factorio.exe")
        self.assertEqual(defn["exe_name_alts"], [])
        self.assertEqual(defn["mod_data_base"], "appdata")
        self.assertEqual(defn["mod_data_path"], "Factorio/mods")
        self.assertEqual(defn["deploy_type"], "standard")
        self.assertEqual(defn["steam_id"], "427520")
        proton = [w for w in result["warnings"] if w.startswith("proton_only:")]
        self.assertEqual(len(proton), 1, result["warnings"])
        self.assertIn("linux: home:.factorio/mods", proton[0])
        self.assertIn("bin/x64/factorio", proton[0])

    def _platform_manifest(self, win32, exes):
        manifest = json.loads(json.dumps(load_manifest("factorio")))
        manifest["game"]["query_mod_path"]["platforms"]["win32"] = win32
        manifest["game"]["executable"]["platforms"] = exes
        return manifest

    def test_platform_keyed_mod_path_unsafe_variants_refused(self):
        # Rule: the win32 variant passes the same known-folder checks, and
        # it needs exactly one recorded win32 .exe to identify the build.
        linux_exe = ["bin/x64/factorio"]
        good = {"base": "appdata", "value": "Factorio/mods"}
        cases = (
            ({"base": "appdata", "value": "Factorio"}, {"linux": linux_exe, "win32": ["a.exe"]},
             "query_mod_path_whole_user_folder"),
            ({"base": "documents", "value": "My Games/Factorio"}, {"linux": linux_exe, "win32": ["a.exe"]},
             "query_mod_path_whole_user_folder"),
            ({"base": "appdata", "value": "../x/mods"}, {"linux": linux_exe, "win32": ["a.exe"]},
             "query_mod_path_bespoke"),
            ({"base": "desktop", "value": "Factorio/mods"}, {"linux": linux_exe, "win32": ["a.exe"]},
             "query_mod_path_bespoke"),
            (good, {"linux": linux_exe, "win32": []}, "query_mod_path_bespoke"),
            (good, {"linux": linux_exe, "win32": ["a.exe", "b.exe"]}, "query_mod_path_bespoke"),
            (good, {"linux": linux_exe, "win32": ["bin/x64/factorio"]}, "query_mod_path_bespoke"),
            (good, None, "query_mod_path_bespoke"),
        )
        for win32, exes, reason in cases:
            with self.subTest(win32=win32, exes=exes):
                with self.assertRaises(VortexAdapterError) as ctx:
                    manifest_to_definition(self._platform_manifest(win32, exes))
                self.assertEqual(ctx.exception.reason, reason)
        # Native .x86_64 required files are not offered as alternates either.
        manifest = self._platform_manifest(good, {"linux": linux_exe, "win32": ["bin/x64/Factorio.exe"]})
        manifest["game"]["required_files"] = ["bin/x64/factorio.x86_64", "bin/x64/Launcher.exe"]
        defn = manifest_to_definition(manifest)["definition"]
        self.assertEqual(defn["exe_name_alts"], ["bin/x64/Launcher.exe"])

    def test_fs_dependent_mod_path_stays_bespoke(self):
        # Rule: GalCiv3 picks GC3Crusade or GalCiv3 by statSync - not guessed.
        with self.assertRaises(VortexAdapterError) as ctx:
            definition_for_game("galacticcivilizations3")
        self.assertEqual(ctx.exception.reason, "query_mod_path_bespoke")
        self.assertIn("documents:My Games/GalCiv3 | documents:My Games/GC3Crusade",
                      ctx.exception.detail)
        # Either candidate alone is still the game's whole user-data folder
        # (Save/, prefs, Mods/, Factions/), so picking one would be refused.
        for value in ("My Games/GalCiv3", "My Games/GC3Crusade", "my games/GalCiv3/"):
            with self.subTest(value=value):
                with self.assertRaises(VortexAdapterError) as ctx:
                    manifest_to_definition(self._known_folder_manifest("documents", value))
                self.assertEqual(ctx.exception.reason, "query_mod_path_whole_user_folder")
                self.assertIn("under documents/My Games", ctx.exception.detail)
        # Only Documents/My Games is the convention; elsewhere two components
        # are a dedicated folder, and deeper My Games paths are fine.
        defn = manifest_to_definition(self._known_folder_manifest("appdata", "My Games/Mods"))
        self.assertEqual(defn["definition"]["mod_data_path"], "My Games/Mods")
        defn = manifest_to_definition(self._known_folder_manifest("documents", "My Games/GalCiv3/Mods"))
        self.assertEqual(defn["definition"]["mod_data_path"], "My Games/GalCiv3/Mods")

    def test_opaque_mod_path_stays_bespoke_with_reason(self):
        # Rule: MSFS reads process.env.LOCALAPPDATA, probes candidate
        # folders and parses UserCfg.opt for the user-chosen
        # InstalledPackagesPath at runtime; no static folder is sound, and
        # the probe error is carried into the adapter's failure detail.
        with self.assertRaises(VortexAdapterError) as ctx:
            definition_for_game("microsoftflightsimulator")
        self.assertEqual(ctx.exception.reason, "query_mod_path_bespoke")
        self.assertIn('"path" argument must be of type string', ctx.exception.detail)

    def _known_folder_manifest(self, base, value):
        manifest = json.loads(json.dumps(load_manifest("dragonage2")))
        manifest["game"]["query_mod_path"] = {"value": value, "status": "known_folder", "base": base}
        return manifest

    def test_known_folder_unsafe_values_rejected(self):
        # Rule: a bare user folder, '..', absolute paths and unknown kinds
        # never become a definition.
        for base, value in (("documents", ""), ("documents", "."), ("appdata", "../x"),
                            ("documents", "/etc"), ("desktop", "Mods"), (None, "Mods")):
            with self.subTest(base=base, value=value):
                with self.assertRaises(VortexAdapterError) as ctx:
                    manifest_to_definition(self._known_folder_manifest(base, value))
                self.assertEqual(ctx.exception.reason, "query_mod_path_bespoke")

    def test_mod_data_base_definition_validation(self):
        from Utils.games.custom_definitions import definition_schema, validate_definition
        base = {"name": "Prefix Game", "exe_name": "game.exe", "deploy_type": "standard",
                "mod_data_path": "My Games/Prefix Game/mods"}
        for kind in ("game", "documents", "appdata", "localappdata", "home"):
            with self.subTest(kind=kind):
                self.assertEqual(validate_definition({**base, "mod_data_base": kind})["mod_data_base"], kind)
        self.assertNotIn("mod_data_base", validate_definition(base))
        self.assertEqual(validate_definition({**base, "mod_data_base": ""})["mod_data_base"], "game")
        bad = (
            {**base, "mod_data_base": "desktop"},
            {**base, "mod_data_base": "documents", "mod_data_path": "/home/user/mods"},
            {**base, "mod_data_base": "documents", "mod_data_path": "../outside"},
            {**base, "mod_data_base": "documents", "mod_data_path": "C:/Users/x"},
            {**base, "mod_data_base": "documents", "mod_data_path": ""},
            {**base, "mod_data_base": "documents", "mod_data_path": "./"},
            {**base, "mod_data_base": "documents", "deploy_type": "root"},
            {**base, "mod_data_base": "appdata", "deploy_type": "ue5"},
        )
        for defn in bad:
            with self.subTest(defn=defn):
                with self.assertRaises(ValueError):
                    validate_definition(defn)
        try:
            import jsonschema
        except ImportError:
            return
        validator = jsonschema.Draft202012Validator(definition_schema())
        validator.validate({**base, "mod_data_base": "documents"})
        with self.assertRaises(jsonschema.ValidationError):
            validator.validate({**base, "mod_data_base": "desktop"})

    def _prefix_game(self, game_id="divinityoriginalsin2"):
        from Games.Custom.custom_game import make_custom_game
        from Utils.games.custom_definitions import validate_definition
        defn = validate_definition(definition_for_game(game_id)["definition"])
        return make_custom_game(defn)

    def test_mod_data_base_resolves_inside_fake_prefix(self):
        from Utils.wine.prefix import WINE_USER_FOLDERS
        game = self._prefix_game()
        self.assertFalse(game.supports_profile_vfs)
        self.assertIsNone(game.runtime_snapshot_exclude_dirs())
        with tempfile.TemporaryDirectory() as tmp:
            pfx = Path(tmp) / "compatdata" / "435150" / "pfx"
            (pfx / "drive_c").mkdir(parents=True)
            game._game_path = Path(tmp) / "game"
            game._prefix_path = pfx
            want = pfx / "drive_c/users/steamuser/Documents/Larian Studios/Divinity Original Sin 2/Mods"
            self.assertEqual(game.get_mod_data_path(), want)
            # A hand-typed compatdata/<id> parent resolves to the same pfx/.
            game._prefix_path = pfx.parent
            self.assertEqual(game.get_mod_data_path(), want)
            self.assertIn(("Proton prefix", pfx.parent), game.get_hardlink_deploy_targets())
            for kind, sub in (("appdata", "AppData/Roaming"), ("localappdata", "AppData/Local"),
                              ("home", "")):
                game._defn = {**game._defn, "mod_data_base": kind}
                self.assertEqual(game.get_mod_data_path(),
                                 (pfx / "drive_c/users/steamuser" / sub
                                  / "Larian Studios/Divinity Original Sin 2/Mods"))
        # The Sims (native handler) resolves Documents from the same table.
        self.assertEqual(WINE_USER_FOLDERS["documents"], "drive_c/users/steamuser/Documents")

    def test_mod_data_base_without_prefix_fails_readably(self):
        game = self._prefix_game("dragonage2")
        with tempfile.TemporaryDirectory() as tmp:
            game._game_path = Path(tmp) / "game"
            game._game_path.mkdir()
            game._prefix_path = None
            self.assertIsNone(game.get_mod_data_path())
            for action, call in (("deploy", game.deploy), ("restore", game.restore)):
                with self.subTest(action=action):
                    with self.assertRaises(RuntimeError) as ctx:
                        call()
                    msg = str(ctx.exception)
                    self.assertIn(f"Cannot {action} Dragon Age 2", msg)
                    self.assertIn("documents/BioWare/Dragon Age 2/packages/core/override", msg)
                    self.assertIn("no prefix is configured", msg)
            # Nothing was created in the game folder (or anywhere else here).
            self.assertEqual(list(Path(tmp).rglob("*")), [game._game_path])

    def test_file_loaded_dot_only_prefix_path_never_resolves(self):
        # Definitions read from disk bypass validate_definition: "." or ""
        # under a user folder must not resolve to Documents itself.
        from Games.Custom.custom_game import make_custom_game
        with tempfile.TemporaryDirectory() as tmp:
            pfx = Path(tmp) / "pfx"
            (pfx / "drive_c").mkdir(parents=True)
            for rel in (".", "./", "", "../x", "/abs"):
                with self.subTest(rel=rel):
                    game = make_custom_game({"name": "Dot Game", "exe_name": "g.exe",
                                             "mod_data_base": "documents",
                                             "mod_data_path": rel})
                    game._game_path = Path(tmp) / "game"
                    game._prefix_path = pfx
                    self.assertIsNone(game.get_mod_data_path())
                    with self.assertRaises(RuntimeError) as ctx:
                        game.deploy()
                    self.assertIn("must name a folder inside documents", str(ctx.exception))
            game = make_custom_game({"name": "Dot Game", "exe_name": "g.exe",
                                     "mod_data_base": "documents", "mod_data_path": "./Mods/"})
            game._prefix_path = pfx
            self.assertEqual(game.get_mod_data_path(),
                             pfx / "drive_c/users/steamuser/Documents/Mods")

    def test_catalog_projection_through_symlinked_prefix(self):
        # custom: targets are catalogued resolved; restore passes the
        # prefix path, which may reach the same folder through a symlink.
        import os
        from types import SimpleNamespace
        from Utils.filegraph.deploy import entry_relative_to
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real" / "Documents" / "Mods"
            real.mkdir(parents=True)
            link = Path(tmp) / "link"
            os.symlink(Path(tmp) / "real", link)
            entry = SimpleNamespace(target="custom:" + str(real.resolve()),
                                    destination="pak/a.pak")
            self.assertEqual(entry_relative_to(None, entry, link / "Documents" / "Mods", {}),
                             "pak/a.pak")
            self.assertEqual(entry_relative_to(None, entry, real, {}), "pak/a.pak")
            # Path boundary kept: a sibling folder never matches.
            sibling = Path(tmp) / "real" / "Documents" / "Mo"
            self.assertIsNone(entry_relative_to(None, entry, sibling, {}))

    def test_mod_data_base_deploy_and_restore_target_prefix_folder(self):
        # Deploy/restore run the standard Core-backup path (as The Sims do)
        # on the prefix folder, never on the game folder.
        from unittest import mock
        import Games.Custom.custom_game as cg
        game = self._prefix_game("dragonage2")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game._game_path = root / "game"
            game._game_path.mkdir()
            pfx = root / "pfx"
            (pfx / "drive_c").mkdir(parents=True)
            game._prefix_path = pfx
            target = pfx / "drive_c/users/steamuser/Documents/BioWare/Dragon Age 2/packages/core/override"
            seen = {}

            def fake_deploy_filemap(filemap, data_dir, staging, **kw):
                seen["deploy"] = data_dir
                seen["core"] = kw.get("core_dir")
                return 0, set()

            def fake_restore_data_core(data_dir, **kw):
                seen["restore"] = data_dir
                return 0

            with mock.patch("Utils.filegraph.deploy.input_ready", return_value=True), \
                    mock.patch.object(cg, "deploy_filemap", side_effect=fake_deploy_filemap), \
                    mock.patch.object(cg, "deploy_core", return_value=0), \
                    mock.patch.object(cg, "move_to_core"), \
                    mock.patch.object(cg, "restore_custom_rules"), \
                    mock.patch.object(cg, "cleanup_custom_deploy_dirs"), \
                    mock.patch("Utils.vfs.has_deployment_state", return_value=False), \
                    mock.patch.object(cg, "restore_data_core", side_effect=fake_restore_data_core), \
                    mock.patch.object(type(game), "get_profile_root", return_value=root / "profiles"), \
                    mock.patch.object(type(game), "get_effective_filemap_path", return_value=root / "filemap.txt"), \
                    mock.patch.object(type(game), "get_effective_mod_staging_path", return_value=root / "mods"), \
                    mock.patch.object(type(game), "get_effective_overwrite_path", return_value=root / "overwrite"):
                game.deploy()
                game.restore()
            self.assertEqual(seen["deploy"], target)
            self.assertEqual(seen["core"], target.parent / "override_Core")
            self.assertEqual(seen["restore"], target)
            self.assertTrue(target.is_dir())
            self.assertEqual(list(game._game_path.iterdir()), [])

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
        # Oblivion Remastered comes from the standalone Nexus-Mods/
        # game-oblivionremastered extension (game-oblivion in vortex-games is
        # the classic, Steam 22330); it adapts alongside the native handler.
        self.assertIn("oblivionremastered", ok)
        obr = load_manifest("oblivionremastered")
        self.assertEqual(obr["source"]["repo"], "Nexus-Mods/game-oblivionremastered")
        self.assertEqual(obr["game"]["steam_app_ids"], ["2623190"])
        self.assertEqual(load_manifest("oblivion")["game"]["steam_app_ids"], ["22330"])
        self.assertEqual(skipped["xcom"], "executable_placeholder")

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
        self.assertEqual(report["total"], self.MANIFEST_COUNT)
        # vortex-games (86 -> 75 passes): known_folder fixed the 8 games in
        # KNOWN_FOLDER_GAMES plus the 4 with native handlers (baldursgate3,
        # dragonage, thesims3, thesims4); platform_known_folder adapts
        # factorio (Proton build); neverwinter2 is refused (whole
        # Documents/NWN2 folder); galacticcivilizations3 and
        # microsoftflightsimulator stay bespoke. Community extensions: the
        # dmc5/re2/re3 stubs are replaced by ChemBoy1's real extensions;
        # every other ChemBoy1 and standalone Nexus-Mods extension adapts
        # except the two published with template XXX executables.
        self.assertEqual(counts["pass"], 377)
        self.assertEqual(counts["pass_with_bespoke_handler"], 3)
        self.assertEqual(counts["passing_total"], 380)
        self.assertEqual(counts["fail"], 10)
        self.assertEqual(counts["fail_by_reason"], {
            "executable_placeholder": 2,
            "query_mod_path_bespoke": 2,
            "query_mod_path_whole_user_folder": 1,
            "stub_only_no_executable": 5,
        })

        by_id = {row["game_id"]: row for row in report["rows"]}
        self.assertEqual(by_id["vampirebloodlines"]["result"], "pass-with-bespoke-handler")
        self.assertNotIn("mod_type_test", by_id["vampirebloodlines"]["bespoke_kinds_unhandled"])
        self.assertEqual(by_id["deusex"]["result"], "pass-with-bespoke-handler")
        self.assertEqual(by_id["palworld"]["result"], "pass-with-bespoke-handler")
        self.assertNotIn("installer", by_id["deusex"]["bespoke_kinds_unhandled"])
        self.assertEqual(by_id["factorio"]["result"], "pass")
        self.assertEqual(by_id["galacticcivilizations3"]["failure_reason"], "query_mod_path_bespoke")
        self.assertEqual(by_id["microsoftflightsimulator"]["failure_reason"], "query_mod_path_bespoke")
        self.assertEqual(by_id["divinityoriginalsin2"]["result"], "pass")
        self.assertEqual(by_id["dragonage2"]["result"], "pass")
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
        self.assertIn(f"### All manifests ({self.MANIFEST_COUNT})", md)
        self.assertIn("Bespoke Documents / non-game-folder group", md)
        self.assertIn("`query_mod_path_whole_user_folder`", md)
        self.assertEqual(by_id["neverwinter2"]["failure_reason"], "query_mod_path_whole_user_folder")
        self.assertIn("whole user-data folder", by_id["neverwinter2"]["failure_detail"])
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
        # The re2/re3 vortex-games stubs (no Steam id; native match through
        # the Nexus domain) are replaced by ChemBoy1's real extensions: now
        # adapter passes whose recorded Steam id matches the native handler.
        for game_id, handler_id in (
            ("residentevil22019", "resident_evil_2"),
            ("residentevil32020", "resident_evil_3"),
        ):
            self.assertEqual(by_id[game_id]["result"], "pass")
            self.assertEqual(by_id[game_id]["native_match"], "steam_app_id")
            self.assertEqual([h["handler_id"] for h in by_id[game_id]["native_handlers"]], [handler_id])
            self.assertFalse(by_id[game_id]["failure_reason"])
        # A remaining stub with a native handler keeps its failure reason.
        cyberpunk = by_id["cyberpunk2077"]
        self.assertEqual(cyberpunk["result"], NATIVE_RESULT)
        self.assertEqual(cyberpunk["failure_reason"], "stub_only_no_executable")
        # Dragon Age: Origins now also adapts (Documents known folder), so it
        # is an adapter pass that still records its native-handler match.
        dao = by_id["dragonage"]
        self.assertEqual(dao["result"], "pass")
        self.assertEqual(dao["native_match"], "nexus_domain")
        self.assertEqual([h["handler_id"] for h in dao["native_handlers"]], ["dragon_age_origins"])
        self.assertEqual(by_id["dragonage2"]["native_handlers"], [])
        # Issue #22 native handlers cover the remaining bespoke/whole-folder games.
        for game_id, handler_id in (
            ("microsoftflightsimulator", "microsoft_flight_simulator"),
            ("galacticcivilizations3", "galactic_civilizations_3"),
            ("neverwinter2", "neverwinter_nights_2"),
        ):
            self.assertEqual(by_id[game_id]["result"], NATIVE_RESULT)
            self.assertEqual([h["handler_id"] for h in by_id[game_id]["native_handlers"]], [handler_id])
        self.assertEqual(by_id["factorio"]["result"], "pass")
        self.assertEqual([h["handler_id"] for h in by_id["factorio"]["native_handlers"]], ["factorio_native"])
        self.assertEqual(counts["covered_by_native_handler"], 8)
        self.assertEqual(counts["not_covered"], 2)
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

    def test_prefix_custom_game_vfs_and_prefix_cleared_persistence(self):
        from Games.Custom.custom_game import make_custom_game
        from Utils.games.custom_definitions import validate_definition

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_keys = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                        "XDG_CACHE_HOME", "AMETHYST_OPERATION_LOCK_DIR")
            saved = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["HOME"] = str(root / "home")
                os.environ["XDG_CONFIG_HOME"] = str(root / "cfg")
                os.environ["XDG_DATA_HOME"] = str(root / "data")
                os.environ["XDG_STATE_HOME"] = str(root / "state")
                os.environ["XDG_CACHE_HOME"] = str(root / "cache")
                os.environ["AMETHYST_OPERATION_LOCK_DIR"] = str(root / "locks")

                factorio_defn = validate_definition(definition_for_game("factorio")["definition"])
                factorio = make_custom_game(factorio_defn)
                self.assertFalse(factorio.supports_profile_vfs)
                self.assertFalse(factorio.supports_vfs_deploy)

                std_defn = validate_definition({
                    "name": "Std Game",
                    "exe_name": "game.exe",
                    "deploy_type": "standard",
                    "mod_data_path": "Data",
                })
                std_game = make_custom_game(std_defn)
                self.assertTrue(std_game.supports_profile_vfs)
                self.assertTrue(std_game.supports_vfs_deploy)

                # set_prefix_path(None) sets _prefix_path_cleared and persists across reload.
                game_dir = root / "game"
                game_dir.mkdir()
                pfx = root / "pfx"
                (pfx / "drive_c").mkdir(parents=True)
                factorio._game_path = game_dir
                factorio.set_prefix_path(pfx)
                self.assertFalse(factorio._prefix_path_cleared)
                factorio.set_prefix_path(None)
                self.assertTrue(factorio._prefix_path_cleared)

                reloaded = make_custom_game(factorio_defn)
                self.assertIsNone(reloaded.get_prefix_path())
                self.assertTrue(reloaded.is_prefix_path_cleared())
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_known_folder_and_platform_known_folder_service_lifecycle(self):
        import time
        import zipfile
        from amethyst_backend import AmethystService, ServiceError

        def run_job(svc, method, params, *, allow_failure=False):
            res = svc.call(method, params)
            job_id = res["job"]["id"]
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                snap = svc.call("jobs.get", {"job_id": job_id})["job"]
                if snap["state"] in ("succeeded", "failed", "cancelled"):
                    if snap["state"] != "succeeded" and not allow_failure:
                        self.fail(f"{method} failed: {json.dumps(snap, indent=2)}")
                    return snap
                time.sleep(0.01)
            self.fail(f"{method} timed out")

        def make_zip(path: Path, files: dict[str, str]):
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(path, "w") as zf:
                for k, v in files.items():
                    zf.writestr(k, v)

        try:
            from Utils.filegraph.native import require_native
            require_native()
            has_filegraph = True
        except Exception:
            has_filegraph = False

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            decoy_files = {
                fake_home / ".factorio/mods/host_decoy.txt": "host-factorio",
                fake_home / "Documents/BioWare/Dragon Age/packages/core/override/host_decoy.txt": "host-dao",
                fake_home / ".local/share/Larian Studios/Baldur's Gate 3/Mods/host_decoy.pak": "host-bg3",
            }
            for path, text in decoy_files.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")

            env_keys = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                        "XDG_CACHE_HOME", "AMETHYST_OPERATION_LOCK_DIR")
            saved = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["HOME"] = str(fake_home)
                os.environ["XDG_CONFIG_HOME"] = str(root / "cfg")
                os.environ["XDG_DATA_HOME"] = str(root / "data")
                os.environ["XDG_STATE_HOME"] = str(root / "state")
                os.environ["XDG_CACHE_HOME"] = str(root / "cache")
                os.environ["AMETHYST_OPERATION_LOCK_DIR"] = str(root / "locks")

                scenarios = [
                    {
                        "manifest_id": "factorio",
                        "appid": "427520",
                        "exe_rel": "bin/x64/Factorio.exe",
                        "mod_rel": "drive_c/users/steamuser/AppData/Roaming/Factorio/mods",
                        "mod_file": "testmod_1.0.0/info.json",
                        "mod_content": '{"name":"testmod"}',
                        "pass_compat_parent": True,
                        "override_name": None,
                    },
                    {
                        "manifest_id": "dragonage",
                        "appid": "17450",
                        "exe_rel": "bin_ship/daorigins.exe",
                        "mod_rel": "drive_c/users/steamuser/Documents/BioWare/Dragon Age/packages/core/override",
                        "mod_file": "dao_mod/patch.uti",
                        "mod_content": "uti-bytes",
                        "pass_compat_parent": False,
                        "override_name": None,
                    },
                    {
                        "manifest_id": "baldursgate3",
                        "appid": "1086940",
                        "exe_rel": "bin/bg3_dx11.exe",
                        "mod_rel": "drive_c/users/steamuser/AppData/Local/Larian Studios/Baldur's Gate 3/Mods",
                        "mod_file": "bg3_mod/Test.pak",
                        "mod_content": "pak-bytes",
                        "pass_compat_parent": False,
                        # Native handler owns "Baldur's Gate 3"; custom save avoids name collision.
                        "override_name": "Baldur's Gate 3 (Vortex)",
                    },
                ]

                for sc in scenarios:
                    with self.subTest(game=sc["manifest_id"]):
                        sub_cfg = root / "sub_cfg" / sc["manifest_id"]
                        sub_data = root / "sub_data" / sc["manifest_id"]
                        sub_state = root / "sub_state" / sc["manifest_id"]
                        sub_cache = root / "sub_cache" / sc["manifest_id"]
                        os.environ["XDG_CONFIG_HOME"] = str(sub_cfg)
                        os.environ["XDG_DATA_HOME"] = str(sub_data)
                        os.environ["XDG_STATE_HOME"] = str(sub_state)
                        os.environ["XDG_CACHE_HOME"] = str(sub_cache)

                        gid = sc["manifest_id"]
                        game_dir = root / "games" / gid
                        (game_dir / sc["exe_rel"]).parent.mkdir(parents=True, exist_ok=True)
                        (game_dir / sc["exe_rel"]).write_bytes(b"MZ" + b"\x00" * 64)
                        compat_dir = root / "steam" / "compatdata" / sc["appid"]
                        pfx_dir = compat_dir / "pfx"
                        # Fresh prefix: only drive_c exists; intermediate AppData/Documents
                        # parents do not exist yet.
                        (pfx_dir / "drive_c").mkdir(parents=True, exist_ok=True)
                        staging_dir = root / "staging" / gid

                        svc = AmethystService()
                        try:
                            vortex_res = svc.call("games.custom.vortex.definition", {"game": gid})
                            raw_defn = dict(vortex_res["definition"])
                            if sc["override_name"]:
                                raw_defn["name"] = sc["override_name"]
                            validated = svc.call("games.custom.validate",
                                                 {"definition": raw_defn})
                            plan = svc.call("games.custom.save.plan",
                                            {"definition": validated["definition"]})
                            save_job = run_job(svc, "games.custom.save.start", {
                                "definition": validated["definition"],
                                "revision": plan["revision"],
                                "confirm": True,
                            })
                            self.assertTrue(save_job["result"]["saved"])

                            # VFS deploy mode must be rejected for prefix-folder custom games.
                            vfs_err = run_job(svc, "games.configure.start", {
                                "game": gid,
                                "game_path": str(game_dir),
                                "prefix_path": str(pfx_dir),
                                "staging_path": str(staging_dir),
                                "deploy_mode": "vfs",
                            }, allow_failure=True)
                            self.assertEqual(vfs_err["state"], "failed")
                            self.assertEqual(vfs_err["error"]["name"], "game_deploy_mode_unsupported")

                            passed_pfx = str(compat_dir if sc["pass_compat_parent"] else pfx_dir)
                            cfg_res = run_job(svc, "games.configure.start", {
                                "game": gid,
                                "game_path": str(game_dir),
                                "prefix_path": passed_pfx,
                                "staging_path": str(staging_dir),
                            })["result"]
                            self.assertEqual(cfg_res["prefix_path"], str(pfx_dir))

                            ginfo = svc.call("games.get", {"game": gid})["game"]
                            self.assertTrue(ginfo["configured"])
                            self.assertFalse(ginfo["features"]["vfs_deploy"])

                            opts = svc.call("games.options.get", {"game": gid, "profile": "default"})["options"]
                            deploy_opt = next(o for o in opts if o["key"] == "deploy_mode")
                            self.assertNotIn("vfs", [c["value"] for c in deploy_opt["choices"]])

                            with self.assertRaises(ServiceError) as ctx:
                                svc.call("games.reconfigure.plan", {
                                    "game": gid,
                                    "profile": "default",
                                    "deploy_mode": "vfs",
                                })
                            self.assertEqual(ctx.exception.name, "game_deploy_mode_unsupported")

                            if has_filegraph:
                                archive = root / "archives" / f"{gid}.zip"
                                make_zip(archive, {sc["mod_file"]: sc["mod_content"]})
                                run_job(svc, "downloads.install.start", {
                                    "game": gid,
                                    "profile": "default",
                                    "archive_path": str(archive),
                                    "name": f"{gid}_mod",
                                })
                                run_job(svc, "mods.set_enabled.start", {
                                    "game": gid,
                                    "profile": "default",
                                    "changes": [{"name": f"{gid}_mod", "enabled": True}],
                                })
                                run_job(svc, "deploy.start", {"game": gid, "profile": "default"})
                                deployed = pfx_dir / sc["mod_rel"] / sc["mod_file"]
                                self.assertTrue(deployed.is_file(), f"Missing deployed file: {deployed}")
                        finally:
                            svc.close()

                        # Fresh session reload against the same XDG_* dirs.
                        svc2 = AmethystService()
                        try:
                            ginfo2 = svc2.call("games.get", {"game": gid})["game"]
                            self.assertTrue(ginfo2["configured"])
                            self.assertFalse(ginfo2["features"]["vfs_deploy"])
                            reloaded_game = svc2._resolve_game(gid)
                            self.assertEqual(reloaded_game.get_prefix_path(), pfx_dir)
                            self.assertEqual(reloaded_game.get_mod_data_path(), pfx_dir / sc["mod_rel"])
                            self.assertEqual(reloaded_game.mod_data_base,
                                             validated["definition"]["mod_data_base"])

                            if has_filegraph:
                                self.assertTrue(ginfo2["deploy_active"])
                                run_job(svc2, "restore.start", {"game": gid, "profile": "default"})
                                deployed = pfx_dir / sc["mod_rel"] / sc["mod_file"]
                                self.assertFalse(deployed.exists())
                                ginfo3 = svc2.call("games.get", {"game": gid})["game"]
                                self.assertFalse(ginfo3["deploy_active"])
                            else:
                                reconf = svc2.call("games.reconfigure.plan", {
                                    "game": gid,
                                    "profile": "default",
                                    "deploy_mode": "symlink",
                                })["plan"]
                                self.assertEqual(reconf["current"]["prefix_path"], str(pfx_dir))
                        finally:
                            svc2.close()

                # Host $HOME decoy files remain untouched and nothing new was written there.
                actual_home_files = {p: p.read_text(encoding="utf-8")
                                     for p in fake_home.rglob("*") if p.is_file()}
                self.assertEqual(actual_home_files, decoy_files)
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def _merge_mods_manifest(self, *, merge_mods=True, omit_merge_mods=False,
                             mod_path="Mods", game_id="merge_test"):
        game = {
            "id": game_id,
            "name": f"Test {game_id}",
            "stub_only": False,
            "executable": {"value": "Game.exe", "status": "recorded", "alternates": []},
            "required_files": ["Game.exe"],
            "query_mod_path": {"value": mod_path, "status": "recorded"},
            "steam_app_ids": ["123456"],
        }
        if not omit_merge_mods:
            game["merge_mods"] = merge_mods
        return {
            "schema_version": 1,
            "status": "ok",
            "game": game,
            "mod_types": [],
            "bespoke": [],
        }

    def test_merge_mods_false_sets_mod_folder_per_mod(self):
        sr = definition_for_game("shadowrunreturns")["definition"]
        self.assertTrue(sr["mod_folder_per_mod"])
        self.assertEqual(sr["deploy_type"], "standard")
        self.assertEqual(sr["mod_data_path"], "Shadowrun_Data/StreamingAssets/ContentPacks")

        poe2 = definition_for_game("pillarsofeternity2")["definition"]
        self.assertTrue(poe2["mod_folder_per_mod"])
        self.assertEqual(poe2["deploy_type"], "standard")
        self.assertEqual(poe2["mod_data_path"], "PillarsOfEternityII_Data/override")

        std_false = manifest_to_definition(
            self._merge_mods_manifest(merge_mods=False, mod_path="Mods", game_id="std_false")
        )["definition"]
        self.assertTrue(std_false["mod_folder_per_mod"])

        root_false = manifest_to_definition(
            self._merge_mods_manifest(merge_mods=False, mod_path=".", game_id="root_false")
        )["definition"]
        self.assertEqual(root_false["deploy_type"], "root")
        self.assertTrue(root_false["mod_folder_per_mod"])

        oblivion = definition_for_game("oblivion")["definition"]
        self.assertFalse(oblivion.get("mod_folder_per_mod", False))
        explicit_true = manifest_to_definition(
            self._merge_mods_manifest(merge_mods=True, game_id="std_true")
        )["definition"]
        self.assertFalse(explicit_true.get("mod_folder_per_mod", False))
        omitted = manifest_to_definition(
            self._merge_mods_manifest(omit_merge_mods=True, game_id="std_default")
        )["definition"]
        self.assertFalse(omitted.get("mod_folder_per_mod", False))

    def test_custom_definition_mod_folder_per_mod_validation(self):
        from Utils.games.custom_definitions import validate_definition

        base = {"name": "Per Mod Game", "exe_name": "Game.exe", "mod_data_path": "Mods"}
        self.assertTrue(validate_definition({**base, "mod_folder_per_mod": True})["mod_folder_per_mod"])
        self.assertFalse(validate_definition({**base, "mod_folder_per_mod": False})["mod_folder_per_mod"])
        with self.assertRaises(ValueError):
            validate_definition({**base, "mod_folder_per_mod": "yes"})
        with self.assertRaises(ValueError):
            validate_definition({**base, "deploy_type": "ue5", "mod_folder_per_mod": True})
        self.assertFalse(
            validate_definition({**base, "deploy_type": "ue5", "mod_folder_per_mod": False})["mod_folder_per_mod"]
        )

    def _adapter_routes_for_mods(self, defn, mod_files, modlist_text, custom_deploy=None):
        from Games.Custom.custom_game import make_custom_game
        from Utils.filegraph.adapter import GameCandidateAdapter

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            profile_dir = root / "profiles" / "profiles" / "default"
            staging = root / "profiles" / "mods"
            game_dir.mkdir(parents=True)
            profile_dir.mkdir(parents=True)
            staging.mkdir(parents=True)
            (game_dir / defn["exe_name"]).write_text("exe", encoding="utf-8")
            (profile_dir / "modlist.txt").write_text(modlist_text, encoding="utf-8")
            if custom_deploy:
                from Utils.profiles.state import write_separator_deploy_paths
                resolved_custom = {
                    sep: (
                        {**spec, "path": str(root / spec["path"])}
                        if spec.get("path") else dict(spec)
                    )
                    for sep, spec in custom_deploy.items()
                }
                write_separator_deploy_paths(profile_dir, resolved_custom)
            for mod_name, files in mod_files.items():
                mod_root = staging / mod_name
                for rel in files:
                    p = mod_root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(f"{mod_name}:{rel}", encoding="utf-8")

            game = make_custom_game(defn)
            game._game_path = game_dir
            adapter = GameCandidateAdapter(game, profile_dir, staging_dir=staging)
            routes = {}
            for mod_name, files in mod_files.items():
                built = adapter._routes_for_manifest(mod_name, files, set())
                routes[mod_name] = {
                    k: [r.destination_display for r in v]
                    for k, v in built.items()
                }
            return adapter, routes

    def test_merge_mods_false_adapter_routes_and_skips_unsafe_or_explicit(self):
        sr_defn = definition_for_game("shadowrunreturns")["definition"]
        mod_files = {
            "PackA": ["project.cpack.bytes", "art/portrait.png"],
            "PackB": ["PackB/project.cpack.bytes"],
            "Life on a Limb": [
                "Shadowrun Identity - Life on a Limb-17-0-5275/project.cpack.bytes",
                "Shadowrun Identity - Life on a Limb-17-0-5275/art/limb.png",
            ],
            "MultiDir": ["art/a.png", "data/b.bytes"],
            "PackDisabled": ["project.cpack.bytes"],
            "CustomMod": ["override.bytes"],
            "RawMod": ["raw.bytes"],
            "../escape": ["bad.bytes"],
        }
        modlist = (
            "+PackA\n"
            "+PackB\n"
            "+Life on a Limb\n"
            "+MultiDir\n"
            "-PackDisabled\n"
            "-CustomSep_separator\n"
            "+CustomMod\n"
            "-RawSep_separator\n"
            "+RawMod\n"
            "+[Overwrite]\n"
            "+../escape\n"
        )
        adapter, routes = self._adapter_routes_for_mods(
            sr_defn, mod_files, modlist,
            custom_deploy={
                "CustomSep_separator": {"path": "CustomDest"},
                "RawSep_separator": {"raw": True},
            },
        )
        self.assertEqual(
            routes["PackA"]["project.cpack.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/PackA/project.cpack.bytes"],
        )
        self.assertEqual(
            routes["PackA"]["art/portrait.png"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/PackA/art/portrait.png"],
        )
        self.assertEqual(
            routes["PackB"]["packb/project.cpack.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/PackB/project.cpack.bytes"],
        )
        self.assertEqual(
            routes["Life on a Limb"]["shadowrun identity - life on a limb-17-0-5275/project.cpack.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/Shadowrun Identity - Life on a Limb-17-0-5275/project.cpack.bytes"],
        )
        self.assertEqual(
            routes["Life on a Limb"]["shadowrun identity - life on a limb-17-0-5275/art/limb.png"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/Shadowrun Identity - Life on a Limb-17-0-5275/art/limb.png"],
        )
        self.assertEqual(
            routes["MultiDir"]["art/a.png"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/MultiDir/art/a.png"],
        )
        self.assertEqual(
            routes["MultiDir"]["data/b.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/MultiDir/data/b.bytes"],
        )
        # Disabled, explicit separator destination, raw deploy, special and unsafe names stay un-namespaced.
        self.assertEqual(
            routes["PackDisabled"]["project.cpack.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/project.cpack.bytes"],
        )
        self.assertNotIn("PackDisabled", adapter._per_mod_subdirs)
        self.assertNotIn("[Overwrite]", adapter._per_mod_subdirs)
        self.assertNotIn("../escape", adapter._per_mod_subdirs)
        self.assertEqual(
            routes["CustomMod"]["override.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/override.bytes"],
        )
        self.assertEqual(
            routes["RawMod"]["raw.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/raw.bytes"],
        )
        self.assertNotIn(
            "RawMod",
            adapter.game._mod_folder_subdirs(adapter.profile_dir),
        )
        self.assertNotIn(
            "CustomMod",
            adapter.game._mod_folder_subdirs(adapter.profile_dir),
        )

        # Bare file matching the mod name ("PackA" inside mod "PackA") needs a
        # directory boundary before skipping the prefix, and toggle refresh
        # updates _per_mod_subdirs even with refresh_rules=False.
        bare_adapter, bare_routes = self._adapter_routes_for_mods(
            sr_defn,
            {"PackA": ["PackA", "sub/file.txt"]},
            "+PackA\n",
        )
        self.assertEqual(
            bare_routes["PackA"]["packa"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/PackA/PackA"],
        )
        self.assertEqual(
            bare_routes["PackA"]["sub/file.txt"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/PackA/sub/file.txt"],
        )
        with tempfile.TemporaryDirectory() as toggle_tmp:
            from Games.Custom.custom_game import make_custom_game
            from Utils.filegraph.adapter import GameCandidateAdapter
            troot = Path(toggle_tmp)
            tgame_dir = troot / "game"
            tprofile = troot / "profiles" / "profiles" / "default"
            tstaging = troot / "profiles" / "mods"
            for d in (tgame_dir, tprofile, tstaging):
                d.mkdir(parents=True)
            (tgame_dir / sr_defn["exe_name"]).write_text("exe", encoding="utf-8")
            (tprofile / "modlist.txt").write_text("-PackA\n", encoding="utf-8")
            tgame = make_custom_game(sr_defn)
            tgame._game_path = tgame_dir
            tadapter = GameCandidateAdapter(tgame, tprofile, staging_dir=tstaging)
            self.assertNotIn("PackA", tadapter._per_mod_subdirs)
            v_disabled = tadapter.variant_key("PackA")
            (tprofile / "modlist.txt").write_text("+PackA\n", encoding="utf-8")
            tadapter.prepare_profile_rules(refresh_rules=False)
            self.assertEqual(tadapter._per_mod_subdirs.get("PackA"), "PackA")
            self.assertNotEqual(tadapter.variant_key("PackA"), v_disabled)

        # Default (merge_mods: true) keeps flat mod_data_path deployment.
        flat_defn = manifest_to_definition(
            self._merge_mods_manifest(
                merge_mods=True,
                mod_path="Shadowrun_Data/StreamingAssets/ContentPacks",
                game_id="sr_flat",
            )
        )["definition"]
        _flat_adapter, flat_routes = self._adapter_routes_for_mods(
            flat_defn,
            {"PackA": ["project.cpack.bytes"]},
            "+PackA\n",
        )
        self.assertEqual(
            flat_routes["PackA"]["project.cpack.bytes"],
            ["Shadowrun_Data/StreamingAssets/ContentPacks/project.cpack.bytes"],
        )

    def _run_deploy_and_restore_cycle(self, defn, mod_files, modlist_text, vanilla_files,
                                      custom_deploy=None):
        import os
        from types import SimpleNamespace
        from unittest import mock
        from Games.Custom.custom_game import make_custom_game
        from Utils.deployment.shared import LinkMode
        from Utils.filegraph.adapter import GameCandidateAdapter
        from Utils.filegraph.deploy import begin, current, finish
        from Utils.filegraph.models import DeployEntry, DeploymentPlan

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            profile_root = root / "profiles"
            profile_dir = profile_root / "profiles" / "default"
            staging = profile_root / "mods"
            overwrite = profile_root / "overwrite"
            for d in (game_dir, profile_dir, staging, overwrite):
                d.mkdir(parents=True)
            (game_dir / defn["exe_name"]).write_text("exe", encoding="utf-8")
            (profile_root / "filemap.txt").write_text("", encoding="utf-8")
            (profile_dir / "modlist.txt").write_text(modlist_text, encoding="utf-8")
            if custom_deploy:
                from Utils.profiles.state import write_separator_deploy_paths
                resolved_custom = {
                    sep: (
                        {**spec, "path": str((game_dir / spec["path"]).resolve())}
                        if spec.get("path") else dict(spec)
                    )
                    for sep, spec in custom_deploy.items()
                }
                write_separator_deploy_paths(profile_dir, resolved_custom)

            for rel, content in vanilla_files.items():
                vp = game_dir / rel
                vp.parent.mkdir(parents=True, exist_ok=True)
                vp.write_text(content, encoding="utf-8")

            for mod_name, files in mod_files.items():
                for rel, content in files.items():
                    mp = staging / mod_name / rel
                    mp.parent.mkdir(parents=True, exist_ok=True)
                    mp.write_text(content, encoding="utf-8")

            game = make_custom_game(defn)
            game._game_path = game_dir
            game._staging_path = profile_root
            game._deploy_mode = LinkMode.COPY
            game.set_active_profile_dir(profile_dir)

            def make_plan():
                adapter = GameCandidateAdapter(game, profile_dir, staging_dir=staging)
                entries = []
                cid = 0
                for mod_name, files in mod_files.items():
                    built = adapter._routes_for_manifest(mod_name, list(files), set())
                    for _k, route_list in built.items():
                        for route in route_list:
                            cid += 1
                            entries.append(DeployEntry(
                                candidate_id=cid,
                                mod_name=mod_name,
                                mod_key=mod_name.lower(),
                                provider_kind="mod",
                                target=route.target,
                                destination_key=route.destination_key,
                                destination_display=route.destination_display,
                                source_rel=os.fsencode(route.legacy_rel),
                                source_display=route.legacy_rel,
                                source_fingerprint=b"fp",
                                legacy_root=False,
                                legacy_rel=route.legacy_rel,
                                source_root=staging / mod_name,
                            ))
                return DeploymentPlan(1, len(entries), tuple(entries))

            class _Session:
                def __init__(self, plan):
                    self.plan = plan
                def begin_deployment(self, _gen, _mode):
                    return "tx", self.plan
                def update_deployment_phase(self, _tx, _phase):
                    pass
                def commit_deployment(self, _tx):
                    pass

            def run_deploy():
                plan = make_plan()
                begin(_Session(plan), 1, "COPY")
                try:
                    with mock.patch.object(type(game), "get_profile_root", return_value=profile_root), \
                            mock.patch.object(type(game), "get_effective_filemap_path", return_value=profile_root / "filemap.txt"), \
                            mock.patch.object(type(game), "get_effective_mod_staging_path", return_value=staging), \
                            mock.patch.object(type(game), "get_effective_overwrite_path", return_value=overwrite):
                        game.deploy(mode=LinkMode.COPY, profile="default")
                finally:
                    if current() is not None:
                        finish(success=True)

            def run_restore():
                import threading
                with mock.patch.object(type(game), "get_profile_root", return_value=profile_root), \
                        mock.patch.object(type(game), "get_effective_filemap_path", return_value=profile_root / "filemap.txt"), \
                        mock.patch.object(type(game), "get_effective_mod_staging_path", return_value=staging), \
                        mock.patch.object(type(game), "get_effective_overwrite_path", return_value=overwrite):
                    game.restore()
                for thread in threading.enumerate():
                    if thread.name == "mm-restore-trash":
                        thread.join(timeout=5.0)

            def snapshot_tree(*, include_core: bool = True):
                return {
                    rel: p.read_text(encoding="utf-8")
                    for p in sorted(game_dir.rglob("*"))
                    if p.is_file()
                    and (include_core or "_Core/" not in p.relative_to(game_dir).as_posix())
                    and (rel := p.relative_to(game_dir).as_posix())
                }

            run_deploy()
            after_deploy = snapshot_tree(include_core=False)
            # Update a staged file and redeploy (restoring first for standard
            # Core-backup games, or directly for root-deploy games) — neither
            # path may nest <pack>/<pack>/.
            if defn.get("deploy_type", "standard") == "standard":
                run_restore()
            first_mod = next(iter(mod_files))
            first_rel = next(iter(mod_files[first_mod]))
            (staging / first_mod / first_rel).write_text("updated", encoding="utf-8")
            run_deploy()
            after_redeploy = snapshot_tree(include_core=False)
            run_restore()
            after_restore = snapshot_tree(include_core=True)
            return after_deploy, after_redeploy, after_restore

    def test_merge_mods_false_standard_deploy_restore_redeploy_consistent(self):
        sr_defn = definition_for_game("shadowrunreturns")["definition"]
        prefix = "Shadowrun_Data/StreamingAssets/ContentPacks"
        after_deploy, after_redeploy, after_restore = self._run_deploy_and_restore_cycle(
            sr_defn,
            mod_files={
                "PackA": {
                    "project.cpack.bytes": "packA-v1",
                    "art/portrait.png": "pngA",
                },
                "PackB": {
                    "PackB/project.cpack.bytes": "packB-v1",
                },
                "Life on a Limb": {
                    "Shadowrun Identity - Life on a Limb-17-0-5275/project.cpack.bytes": "limb-v1",
                },
            },
            modlist_text="+PackA\n+PackB\n+Life on a Limb\n",
            vanilla_files={f"{prefix}/DeadMansSwitch/project.cpack.bytes": "vanilla"},
        )
        pack_limb = "Shadowrun Identity - Life on a Limb-17-0-5275"
        self.assertEqual(after_deploy, {
            "Shadowrun.exe": "exe",
            f"{prefix}/.mm_deployed": "",
            f"{prefix}/DeadMansSwitch/project.cpack.bytes": "vanilla",
            f"{prefix}/PackA/art/portrait.png": "pngA",
            f"{prefix}/PackA/project.cpack.bytes": "packA-v1",
            f"{prefix}/PackB/project.cpack.bytes": "packB-v1",
            f"{prefix}/{pack_limb}/project.cpack.bytes": "limb-v1",
        })
        # Redeploy updated PackA without creating PackA/PackA or PackB/PackB.
        self.assertEqual(after_redeploy, {
            "Shadowrun.exe": "exe",
            f"{prefix}/.mm_deployed": "",
            f"{prefix}/DeadMansSwitch/project.cpack.bytes": "vanilla",
            f"{prefix}/PackA/art/portrait.png": "pngA",
            f"{prefix}/PackA/project.cpack.bytes": "updated",
            f"{prefix}/PackB/project.cpack.bytes": "packB-v1",
            f"{prefix}/{pack_limb}/project.cpack.bytes": "limb-v1",
        })
        # Restore removes exactly what was deployed and keeps vanilla intact.
        self.assertEqual(after_restore, {
            "Shadowrun.exe": "exe",
            f"{prefix}/DeadMansSwitch/project.cpack.bytes": "vanilla",
        })

    def test_merge_mods_false_root_deploy_restore_redeploy_consistent(self):
        root_defn = manifest_to_definition(
            self._merge_mods_manifest(merge_mods=False, mod_path=".", game_id="root_false")
        )["definition"]
        after_deploy, after_redeploy, after_restore = self._run_deploy_and_restore_cycle(
            root_defn,
            mod_files={
                "ModA": {"mod.txt": "modA-v1"},
                "ModB": {"ModB/mod.txt": "modB-v1"},
                "Loader": {"winmm.dll": "loader"},
            },
            modlist_text="+ModA\n+ModB\n-RootSep_separator\n+Loader\n",
            vanilla_files={},
            custom_deploy={"RootSep_separator": {"path": "."}},
        )
        self.assertEqual(after_deploy, {
            "Game.exe": "exe",
            "ModA/mod.txt": "modA-v1",
            "ModB/mod.txt": "modB-v1",
            "winmm.dll": "loader",
        })
        self.assertEqual(after_redeploy, {
            "Game.exe": "exe",
            "ModA/mod.txt": "updated",
            "ModB/mod.txt": "modB-v1",
            "winmm.dll": "loader",
        })
        self.assertEqual(after_restore, {
            "Game.exe": "exe",
        })


if __name__ == "__main__":
    unittest.main()
