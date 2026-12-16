"""Focused selftest for the 4 native bespoke game handlers (issue #22):

- Factorio (native Linux ~/.factorio/mods + #21 Proton appdata:Factorio/mods)
- Microsoft Flight Simulator (UserCfg.opt InstalledPackagesPath/Community)
- Galactic Civilizations III (My Games/GC3Crusade or GalCiv3, Mods/ + Factions/)
- Neverwinter Nights 2 (Documents/Neverwinter Nights 2/{override,hak,modules})

Run from the source tree with::

    PYTHONPATH=src python3 -m Utils.games._native_bespoke_handlers_selftest -v
"""

from __future__ import annotations

import importlib
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

# Keep handler config dirs out of the user's real ~/.config during import/tests.
_TEST_XDG = tempfile.TemporaryDirectory(prefix="amethyst-native22-xdg-")
os.environ["XDG_CONFIG_HOME"] = _TEST_XDG.name
os.environ["XDG_DATA_HOME"] = _TEST_XDG.name
os.environ["XDG_CACHE_HOME"] = _TEST_XDG.name

from Utils.deployment import LinkMode  # noqa: E402
from Utils.filegraph.deploy import begin, current, finish  # noqa: E402
from Utils.filegraph.models import DeployEntry, DeploymentPlan  # noqa: E402
from Utils.games.discovery import discover_games, get_load_failures  # noqa: E402

Factorio = importlib.import_module("Games.Factorio.factorio").Factorio
msfs_mod = importlib.import_module(
    "Games.Microsoft Flight Simulator.microsoft_flight_simulator"
)
MicrosoftFlightSimulator = msfs_mod.MicrosoftFlightSimulator
GalacticCivilizations3 = importlib.import_module(
    "Games.Galactic Civilizations III.galactic_civilizations_3"
).GalacticCivilizations3
NeverwinterNights2 = importlib.import_module(
    "Games.Neverwinter Nights 2.neverwinter_nights_2"
).NeverwinterNights2


class _FakeProfileSession:
    def __init__(self, plan: DeploymentPlan):
        self.plan = plan

    def begin_deployment(self, _generation: int, _mode: str):
        return "selftest-tx", self.plan

    def update_deployment_phase(self, _tx: str, _phase: str) -> None:
        return None

    def commit_deployment(self, _tx: str) -> None:
        return None


def _strip_leading_prefixes(rel: str, strip_prefixes: set[str]) -> str:
    cur = rel
    while strip_prefixes and "/" in cur:
        head, tail = cur.split("/", 1)
        if head.lower() not in strip_prefixes:
            break
        cur = tail
    return cur


def _make_plan(
    staging: Path,
    mod_name: str,
    rel_paths: list[str],
    strip_prefixes: set[str] | None = None,
) -> DeploymentPlan:
    entries: list[DeployEntry] = []
    mod_root = staging / mod_name
    strips = {s.lower() for s in (strip_prefixes or ())}
    for idx, rel in enumerate(rel_paths, start=1):
        legacy_rel = _strip_leading_prefixes(rel, strips)
        entries.append(
            DeployEntry(
                candidate_id=idx,
                mod_name=mod_name,
                mod_key=mod_name.lower(),
                provider_kind="mod",
                target="data",
                destination_key=os.fsencode(legacy_rel),
                destination_display=legacy_rel,
                source_rel=os.fsencode(rel),
                source_display=rel,
                source_fingerprint=b"fp",
                legacy_root=False,
                legacy_rel=legacy_rel,
                source_root=mod_root,
            )
        )
    return DeploymentPlan(generation=1, inventory_generation=1, entries=tuple(entries))


def _run_deploy_and_restore(game, root: Path, mod_name: str, files: dict[str, str]):
    """Stage *files* under *mod_name*, run game.deploy(), return post-deploy state,
    then run game.restore()."""
    profile_root = root / "profile_root"
    staging = profile_root / "mods"
    profile_dir = profile_root / "profiles" / "default"
    overwrite_dir = profile_root / "overwrite"
    profile_dir.mkdir(parents=True, exist_ok=True)
    overwrite_dir.mkdir(parents=True, exist_ok=True)
    (profile_dir / "modlist.txt").write_text(f"+{mod_name}\n", encoding="utf-8")

    rel_paths: list[str] = []
    for rel, content in files.items():
        # Respect handler filemap_exclude_dirs just like build_filemap does.
        top = rel.split("/", 1)[0].lower()
        if top in (getattr(game, "filemap_exclude_dirs", None) or ()):
            dest = staging / mod_name / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            continue
        dest = staging / mod_name / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        rel_paths.append(rel)

    strip_prefixes = set(getattr(game, "mod_folder_strip_prefixes", None) or ())
    filemap_path = profile_root / "filemap.txt"
    filemap_path.write_text(
        "\n".join(
            f"{_strip_leading_prefixes(rel, {s.lower() for s in strip_prefixes})}\t{mod_name}"
            for rel in rel_paths
        ) + "\n",
        encoding="utf-8",
    )
    game._staging_path = profile_root
    game.set_active_profile_dir(profile_dir)

    plan = _make_plan(staging, mod_name, rel_paths, strip_prefixes=strip_prefixes)
    session = _FakeProfileSession(plan)
    begin(session, 1, "symlink")
    try:
        game.deploy(mode=LinkMode.SYMLINK, profile="default")
    finally:
        if current() is not None:
            finish(success=True)

    return profile_root


class NativeBespokeHandlersTest(unittest.TestCase):
    def test_discovery_loads_all_four_handlers_cleanly(self):
        games = discover_games()
        self.assertEqual(get_load_failures(), [])
        for name, gid, steam_id, domain in (
            ("Factorio (Native Linux)", "factorio_native", "427520", "factorio"),
            ("Microsoft Flight Simulator", "microsoft_flight_simulator", "1250410", "microsoftflightsimulator"),
            ("Galactic Civilizations III", "galactic_civilizations_3", "976210", "galacticcivilizations3"),
            ("Neverwinter Nights 2", "neverwinter_nights_2", "", "neverwinter2"),
        ):
            self.assertIn(name, games)
            g = games[name]
            self.assertEqual(g.game_id, gid)
            self.assertEqual(g.steam_id, steam_id)
            self.assertEqual(g.nexus_game_domain, domain)
            self.assertFalse(getattr(g, "is_custom", False))
            self.assertFalse(g.supports_profile_vfs)

    # ------------------------------------------------------------------
    # Factorio (native Linux + Proton #21 path)
    # ------------------------------------------------------------------

    def test_factorio_native_and_proton_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            game_dir = root / "game"
            (game_dir / "bin/x64").mkdir(parents=True)
            (game_dir / "bin/x64/factorio").write_bytes(b"elf")

            game = Factorio()
            game._game_path = game_dir
            game._prefix_path = None

            with mock.patch.object(Path, "home", return_value=fake_home):
                self.assertEqual(game.get_mod_data_path(), fake_home / ".factorio" / "mods")
                self.assertIsNone(game._find_prefix_for_load())
                self.assertEqual(game.preferred_launch_exe, "bin/x64/factorio")

            # Proton build (#21 path: appdata:Factorio/mods)
            pfx = root / "compatdata" / "427520" / "pfx"
            (pfx / "drive_c").mkdir(parents=True)
            (game_dir / "bin/x64/Factorio.exe").write_bytes(b"pe")
            game._prefix_path = pfx.parent  # parent normalizes to pfx/
            self.assertEqual(
                game.get_mod_data_path(),
                pfx / "drive_c/users/steamuser/AppData/Roaming/Factorio/mods",
            )
            self.assertEqual(game.preferred_launch_exe, "bin/x64/Factorio.exe")

            # Windows-only build without prefix fails clearly (never touches ~/.factorio)
            (game_dir / "bin/x64/factorio").unlink()
            game._prefix_path = None
            with mock.patch.object(Path, "home", return_value=fake_home):
                self.assertIsNone(game.get_mod_data_path())
                self.assertTrue(any("Proton prefix" in e for e in game.validate_install()))
                with self.assertRaises(RuntimeError) as ctx:
                    game.deploy()
                self.assertIn("Proton prefix", str(ctx.exception))

    def test_factorio_native_deploy_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            mods_dir = fake_home / ".factorio" / "mods"
            saves_dir = fake_home / ".factorio" / "saves"
            mods_dir.mkdir(parents=True)
            saves_dir.mkdir(parents=True)
            (mods_dir / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")
            (saves_dir / "factory.zip").write_bytes(b"save")

            game_dir = root / "game"
            (game_dir / "bin/x64").mkdir(parents=True)
            (game_dir / "bin/x64/factorio").write_bytes(b"elf")

            game = Factorio()
            game._game_path = game_dir
            game._prefix_path = None

            with mock.patch.object(Path, "home", return_value=fake_home):
                _run_deploy_and_restore(
                    game, root, "SpaceMod",
                    {"SpaceMod_1.0.0/info.json": '{"name":"SpaceMod"}'},
                )
                self.assertTrue((mods_dir / "SpaceMod_1.0.0/info.json").is_file())
                self.assertTrue((mods_dir / "mod-list.json").is_file())
                self.assertEqual((saves_dir / "factory.zip").read_bytes(), b"save")

                game.restore()
                self.assertFalse((mods_dir / "SpaceMod_1.0.0").exists())
                self.assertEqual((mods_dir / "mod-list.json").read_text(), '{"mods":[]}')
                self.assertEqual((saves_dir / "factory.zip").read_bytes(), b"save")

    def test_factorio_proton_deploy_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "compatdata" / "427520" / "pfx"
            mods_dir = pfx / "drive_c/users/steamuser/AppData/Roaming/Factorio/mods"
            mods_dir.mkdir(parents=True)
            (mods_dir / "mod-list.json").write_text('{"mods":[]}', encoding="utf-8")

            game_dir = root / "game"
            (game_dir / "bin/x64").mkdir(parents=True)
            (game_dir / "bin/x64/Factorio.exe").write_bytes(b"pe")

            game = Factorio()
            game._game_path = game_dir
            game._prefix_path = pfx

            _run_deploy_and_restore(
                game, root, "SpaceMod",
                {"SpaceMod_1.0.0/info.json": '{"name":"SpaceMod"}'},
            )
            self.assertTrue((mods_dir / "SpaceMod_1.0.0/info.json").is_file())
            game.restore()
            self.assertFalse((mods_dir / "SpaceMod_1.0.0").exists())
            self.assertEqual((mods_dir / "mod-list.json").read_text(), '{"mods":[]}')

    # ------------------------------------------------------------------
    # Microsoft Flight Simulator (UserCfg.opt -> InstalledPackagesPath/Community)
    # ------------------------------------------------------------------

    def test_msfs_usercfg_parsing_and_missing_failures(self):
        self.assertEqual(
            msfs_mod.parse_installed_packages_path(
                'Version 66\nInstalledPackagesPath "D:\\MSFS\\Packages"\n'
            ),
            r"D:\MSFS\Packages",
        )
        self.assertEqual(
            msfs_mod.parse_installed_packages_path(
                "installedpackagespath 'C:/Users/steamuser/Packages'\n"
            ),
            "C:/Users/steamuser/Packages",
        )
        with self.assertRaises(RuntimeError):
            msfs_mod.parse_installed_packages_path("Version 66\n")
        with self.assertRaises(RuntimeError):
            msfs_mod.parse_installed_packages_path('InstalledPackagesPath ""\n')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "pfx"
            (pfx / "drive_c/users/steamuser/AppData/Roaming/Microsoft Flight Simulator").mkdir(parents=True)
            (pfx / "dosdevices").mkdir(parents=True)
            os.symlink("../drive_c", pfx / "dosdevices/c:")

            game = MicrosoftFlightSimulator()
            game._game_path = root / "game"
            game._game_path.mkdir()
            game._prefix_path = pfx

            # Missing UserCfg.opt fails clearly
            self.assertIsNone(game.get_mod_data_path())
            with self.assertRaises(RuntimeError) as ctx:
                game.deploy()
            self.assertIn("UserCfg.opt", str(ctx.exception))

            # Unreadable UserCfg.opt (directory or PermissionError) fails clearly
            cfg = pfx / "drive_c/users/steamuser/AppData/Roaming/Microsoft Flight Simulator/UserCfg.opt"
            cfg.mkdir()
            with self.assertRaises(RuntimeError) as ctx:
                game.deploy()
            self.assertIn("UserCfg.opt", str(ctx.exception))
            cfg.rmdir()

            # Unmapped drive letter fails clearly
            cfg.write_text('InstalledPackagesPath "X:\\Nowhere\\Packages"\n', encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx:
                game.deploy()
            self.assertIn("X:", str(ctx.exception))

            # Mapped D: drive resolves at deploy time
            ext_packages = root / "external_ssd" / "MSFS"
            (ext_packages / "Official").mkdir(parents=True)
            (ext_packages / "Official" / "base.bgl").write_text("official", encoding="utf-8")
            os.symlink(root / "external_ssd", pfx / "dosdevices/d:")
            cfg.write_text('InstalledPackagesPath "D:\\MSFS"\n', encoding="utf-8")

            self.assertEqual(game.get_mod_data_path(), ext_packages / "Community")

            _run_deploy_and_restore(
                game, root, "A32NX",
                {"flybywire-aircraft-a320-neo/manifest.json": '{"title":"A32NX"}'},
            )
            self.assertTrue((ext_packages / "Community/flybywire-aircraft-a320-neo/manifest.json").is_file())
            self.assertEqual((ext_packages / "Official/base.bgl").read_text(), "official")

            game.restore()
            self.assertFalse((ext_packages / "Community/flybywire-aircraft-a320-neo").exists())
            self.assertEqual((ext_packages / "Official/base.bgl").read_text(), "official")

    def test_msfs_store_localcache_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "pfx"
            local_cache = (
                pfx
                / "drive_c/users/steamuser/AppData/Local/Packages"
                / "Microsoft.FlightSimulator_8wekyb3d8bbwe/LocalCache"
            )
            local_cache.mkdir(parents=True)
            (pfx / "dosdevices").mkdir(parents=True)
            os.symlink("../drive_c", pfx / "dosdevices/c:")
            (local_cache / "UserCfg.opt").write_text(
                'InstalledPackagesPath "C:\\MSFS_Data"\n',
                encoding="utf-8",
            )
            game = MicrosoftFlightSimulator()
            game._prefix_path = pfx
            self.assertEqual(game.get_mod_data_path(), pfx / "drive_c/MSFS_Data/Community")

    # ------------------------------------------------------------------
    # Galactic Civilizations III (GC3Crusade vs GalCiv3; Mods/ + Factions/)
    # ------------------------------------------------------------------

    def test_galciv3_folder_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "compatdata" / "976210" / "pfx"
            my_games = pfx / "drive_c/users/steamuser/Documents/My Games"
            my_games.mkdir(parents=True)

            game = GalacticCivilizations3()
            game._prefix_path = pfx.parent  # normalizes to pfx/

            # Neither exists -> GalCiv3 default, mod_data_path is Mods/ (not root)
            self.assertEqual(game.resolve_user_data_dir(), my_games / "GalCiv3")
            self.assertEqual(game.get_mod_data_path(), my_games / "GalCiv3/Mods")

            # Only GalCiv3 exists -> GalCiv3
            (my_games / "GalCiv3").mkdir()
            self.assertEqual(game.resolve_user_data_dir(), my_games / "GalCiv3")

            # Both exist -> GC3Crusade wins
            (my_games / "GC3Crusade").mkdir()
            self.assertEqual(game.resolve_user_data_dir(), my_games / "GC3Crusade")
            self.assertEqual(game.get_mod_data_path(), my_games / "GC3Crusade/Mods")

    def test_galciv3_deploys_mods_and_factions_without_touching_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "pfx"
            user_data = pfx / "drive_c/users/steamuser/Documents/My Games/GC3Crusade"
            (user_data / "Save").mkdir(parents=True)
            (user_data / "Save/autosave.gc3sav").write_text("save-data", encoding="utf-8")
            (user_data / "Prefs.ini").write_text("[Video]\n", encoding="utf-8")
            (user_data / "Mods").mkdir()
            (user_data / "Mods/vanilla.txt").write_text("existing-mod", encoding="utf-8")
            (user_data / "Factions").mkdir()
            (user_data / "Factions/Custom.faction").write_text("existing-faction", encoding="utf-8")

            game = GalacticCivilizations3()
            game._game_path = root / "game"
            game._game_path.mkdir()
            game._prefix_path = pfx

            _run_deploy_and_restore(
                game,
                root,
                "CrusadePack",
                {
                    "Mods/SuperShips/Game/ShipDefs.xml": "<Ships/>",
                    "Factions/TerranUnion.faction": "<Faction/>",
                    "Factions/Logos/Terran.png": "png",
                    "LooseEmpire.faction": "<Faction/>",
                },
            )

            self.assertTrue((user_data / "Mods/SuperShips/Game/ShipDefs.xml").is_file())
            self.assertTrue((user_data / "Mods/vanilla.txt").is_file())
            self.assertTrue((user_data / "Factions/TerranUnion.faction").is_file())
            self.assertTrue((user_data / "Factions/Logos/Terran.png").is_file())
            self.assertTrue((user_data / "Factions/LooseEmpire.faction").is_file())
            self.assertTrue((user_data / "Factions/Custom.faction").is_file())
            # Factions never leaked into Mods/
            self.assertFalse((user_data / "Mods/TerranUnion.faction").exists())
            self.assertFalse((user_data / "Mods/LooseEmpire.faction").exists())
            # Whole user-data root was never moved to *_Core and saves/prefs stayed untouched
            self.assertFalse((user_data.parent / "GC3Crusade_Core").exists())
            self.assertEqual((user_data / "Save/autosave.gc3sav").read_text(), "save-data")
            self.assertEqual((user_data / "Prefs.ini").read_text(), "[Video]\n")

            game.restore()
            self.assertFalse((user_data / "Mods/SuperShips").exists())
            self.assertFalse((user_data / "Factions/TerranUnion.faction").exists())
            self.assertFalse((user_data / "Factions/LooseEmpire.faction").exists())
            self.assertEqual((user_data / "Mods/vanilla.txt").read_text(), "existing-mod")
            self.assertEqual((user_data / "Factions/Custom.faction").read_text(), "existing-faction")
            self.assertEqual((user_data / "Save/autosave.gc3sav").read_text(), "save-data")
            self.assertEqual((user_data / "Prefs.ini").read_text(), "[Video]\n")

    # ------------------------------------------------------------------
    # Neverwinter Nights 2 (override/, hak/, modules/; saves/ + localvault/ untouched)
    # ------------------------------------------------------------------

    def test_nwn2_deploys_three_folders_and_never_touches_saves_or_localvault(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pfx = root / "pfx"
            nwn2_root = pfx / "drive_c/users/steamuser/Documents/Neverwinter Nights 2"
            (nwn2_root / "saves").mkdir(parents=True)
            (nwn2_root / "localvault").mkdir(parents=True)
            (nwn2_root / "override").mkdir(parents=True)
            (nwn2_root / "hak").mkdir(parents=True)
            (nwn2_root / "modules").mkdir(parents=True)

            (nwn2_root / "saves/Slot1.sav").write_text("user-save", encoding="utf-8")
            (nwn2_root / "localvault/Hero.bic").write_text("user-char", encoding="utf-8")
            (nwn2_root / "nwn2.ini").write_text("[Display]\n", encoding="utf-8")
            (nwn2_root / "override/vanilla.2da").write_text("orig-2da", encoding="utf-8")
            (nwn2_root / "hak/base.hak").write_text("orig-hak", encoding="utf-8")
            (nwn2_root / "modules/base.mod").write_text("orig-mod", encoding="utf-8")

            game = NeverwinterNights2()
            game._game_path = root / "game"
            game._game_path.mkdir()
            game._prefix_path = pfx

            self.assertEqual(game.get_mod_data_path(), nwn2_root / "override")

            _run_deploy_and_restore(
                game,
                root,
                "NWN2Overhaul",
                {
                    "override/weapons.2da": "mod-2da",
                    "hak/custom.hak": "mod-hak",
                    "modules/campaign.mod": "mod-module",
                    "loose.hak": "loose-hak",
                    "loose.mod": "loose-mod",
                    "loose_tex.dds": "loose-override",
                    # Even if a mod ships saves/ or localvault/, they must be excluded.
                    "saves/Slot1.sav": "bad-save",
                    "localvault/Hero.bic": "bad-char",
                },
            )

            self.assertTrue((nwn2_root / "override/weapons.2da").is_file())
            self.assertTrue((nwn2_root / "override/loose_tex.dds").is_file())
            self.assertTrue((nwn2_root / "override/vanilla.2da").is_file())
            self.assertTrue((nwn2_root / "hak/custom.hak").is_file())
            self.assertTrue((nwn2_root / "hak/loose.hak").is_file())
            self.assertTrue((nwn2_root / "hak/base.hak").is_file())
            self.assertTrue((nwn2_root / "modules/campaign.mod").is_file())
            self.assertTrue((nwn2_root / "modules/loose.mod").is_file())
            self.assertTrue((nwn2_root / "modules/base.mod").is_file())

            # Whole folder never moved to *_Core; saves/localvault/ini untouched
            self.assertFalse((nwn2_root.parent / "Neverwinter Nights 2_Core").exists())
            self.assertFalse((nwn2_root / "saves_Core").exists())
            self.assertFalse((nwn2_root / "localvault_Core").exists())
            self.assertEqual((nwn2_root / "saves/Slot1.sav").read_text(), "user-save")
            self.assertEqual((nwn2_root / "localvault/Hero.bic").read_text(), "user-char")
            self.assertEqual((nwn2_root / "nwn2.ini").read_text(), "[Display]\n")

            game.restore()
            self.assertFalse((nwn2_root / "override/weapons.2da").exists())
            self.assertFalse((nwn2_root / "override/loose_tex.dds").exists())
            self.assertFalse((nwn2_root / "hak/custom.hak").exists())
            self.assertFalse((nwn2_root / "hak/loose.hak").exists())
            self.assertFalse((nwn2_root / "modules/campaign.mod").exists())
            self.assertFalse((nwn2_root / "modules/loose.mod").exists())
            self.assertEqual((nwn2_root / "override/vanilla.2da").read_text(), "orig-2da")
            self.assertEqual((nwn2_root / "hak/base.hak").read_text(), "orig-hak")
            self.assertEqual((nwn2_root / "modules/base.mod").read_text(), "orig-mod")
            self.assertEqual((nwn2_root / "saves/Slot1.sav").read_text(), "user-save")
            self.assertEqual((nwn2_root / "localvault/Hero.bic").read_text(), "user-char")
            self.assertEqual((nwn2_root / "nwn2.ini").read_text(), "[Display]\n")


if __name__ == "__main__":
    unittest.main()
