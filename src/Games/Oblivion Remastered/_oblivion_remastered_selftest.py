"""Self-test for Oblivion Remastered Data/Plugins.txt backup and restore.

Run: PYTHONPATH=src python3 "src/Games/Oblivion Remastered/_oblivion_remastered_selftest.py" -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# Handlers create their config dirs on import and construction; keep them out of ~/.config.
_CONFIG = tempfile.TemporaryDirectory()
os.environ["XDG_CONFIG_HOME"] = _CONFIG.name

_HERE = Path(__file__).resolve().parent
_SRC_ROOT = _HERE.parents[1]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

_SPEC = importlib.util.spec_from_file_location(
    "oblivion_remastered_handler_selftest",
    _HERE / "oblivion_remastered.py",
)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("Could not load oblivion_remastered.py")
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
OblivionRemastered = _MODULE.OblivionRemastered
_PLUGINS_TXT_GAME_REL = _MODULE._PLUGINS_TXT_GAME_REL


class _Harness:
    """Isolated Oblivion Remastered install + staging/profile directories."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.install = root / "steam"
        self.game_root = self.install / "OblivionRemastered"
        self.exe = (
            self.game_root / "Binaries" / "Win64"
            / "OblivionRemastered-Win64-Shipping.exe"
        )
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"MZ")

        self.data_dir = self.game_root / "Content" / "Dev" / "ObvData" / "Data"
        self.data_dir.mkdir(parents=True)
        self.plugins_txt = self.game_root / _PLUGINS_TXT_GAME_REL

        self.staging_root = root / "staging"
        self.profile_dir = self.staging_root / "profiles" / "default"
        self.mods_dir = self.staging_root / "mods"
        self.overwrite_dir = self.staging_root / "overwrite"
        for d in (self.profile_dir, self.mods_dir, self.overwrite_dir):
            d.mkdir(parents=True)
        (self.staging_root / "filemap.txt").write_text("", encoding="utf-8")

        self.game = OblivionRemastered()
        self.game._game_path = self.install
        self.game._staging_path = self.staging_root
        self.game._active_profile_dir = self.profile_dir
        self.game._settings_override = {"vfs_enabled": False}
        self.game._load_settings = lambda: {"vfs_enabled": False}

    def set_profile_plugins(self, content: str) -> None:
        (self.profile_dir / "plugins.txt").write_text(content, encoding="utf-8")

    def deploy(self, mod_entries=()):
        logs: list[str] = []
        legacy = [f"{e.legacy_rel}\t{e.mod_name}" for e in mod_entries]
        with (
            patch("Utils.filegraph.deploy.input_ready", return_value=True),
            patch("Utils.filegraph.deploy.legacy_lines", return_value=legacy),
            patch("Utils.filegraph.deploy.entries", return_value=iter(mod_entries)),
        ):
            self.game.deploy(profile="default", log_fn=logs.append)
        return logs

    def restore(self):
        logs: list[str] = []
        self.game.restore(log_fn=logs.append)
        return logs


class OblivionRemasteredPluginsTxtTests(unittest.TestCase):
    ORIGINAL_PLUGINS = (
        "Oblivion.esm\n"
        "DLCBattlehornCastle.esp\n"
        "DLCShiveringIsles.esp\n"
        "AltarESPMain.esp\n"
        "AltarDeluxe.esp\n"
        "AltarESPLocal.esp\n"
    )

    def test_preserves_preexisting_plugins_txt_across_deploy_restore_redeploy(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")

            # Pre-deploy restore (as run_deploy_pipeline does) must not delete original.
            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

            # Deploy -> replaces Data/Plugins.txt with profile list.
            h.deploy()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), "Oblivion.esm\nMyMod.esp\n")

            # Restore -> restores original Data/Plugins.txt instead of deleting it.
            h.restore()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

            # Repeated restore must leave original intact.
            h.restore()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

            # Re-deploy with updated plugins -> restore again preserves original.
            h.set_profile_plugins("Oblivion.esm\nAnotherMod.esp\n")
            h.deploy()
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nAnotherMod.esp\n",
            )
            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_repeated_deploy_does_not_clobber_original_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")

            h.set_profile_plugins("Oblivion.esm\nFirstMod.esp\n")
            h.deploy()
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nFirstMod.esp\n",
            )

            # Second deploy without restore must keep the true original backup.
            h.set_profile_plugins("Oblivion.esm\nSecondMod.esp\n")
            h.deploy()
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nSecondMod.esp\n",
            )

            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_cleans_up_when_no_original_plugins_txt_existed(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            self.assertFalse(h.plugins_txt.exists())
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")

            h.deploy()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nMyMod.esp\n",
            )

            # Repeated deploy without restore must still remember no original existed.
            h.set_profile_plugins("Oblivion.esm\nSecondMod.esp\n")
            h.deploy()
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nSecondMod.esp\n",
            )

            h.restore()
            self.assertFalse(h.plugins_txt.exists())
            self.assertFalse(
                (h.overwrite_dir / _PLUGINS_TXT_GAME_REL).exists(),
                "Deployed Plugins.txt must not be swept into overwrite/",
            )

            # Repeated restore after cleanup stays clean; if game later creates
            # a vanilla Plugins.txt while undeployed, restore must not delete it.
            h.restore()
            self.assertFalse(h.plugins_txt.exists())
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_preserves_lowercase_original_plugins_txt_casing(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            lower_target = h.data_dir / "plugins.txt"
            lower_target.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")

            h.deploy()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertFalse(lower_target.exists())

            h.restore()
            self.assertFalse(h.plugins_txt.exists())
            self.assertTrue(lower_target.is_file())
            self.assertEqual(lower_target.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_missing_profile_plugins_txt_leaves_preexisting_original_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")

            logs = h.deploy()
            self.assertTrue(any("skipping deploy" in line for line in logs))
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_legacy_amethyst_symlink_cleaned_without_touching_external_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")
            h.plugins_txt.symlink_to(h.profile_dir / "plugins.txt")

            h.restore()
            self.assertFalse(h.plugins_txt.exists() or h.plugins_txt.is_symlink())

            external = Path(tmp) / "user_plugins.txt"
            external.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.plugins_txt.symlink_to(external)
            h.restore()
            self.assertTrue(h.plugins_txt.is_symlink())

    def test_mod_shipped_plugins_txt_does_not_overwrite_vanilla_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")

            mod_file = h.mods_dir / "SomeMod" / "Data" / "Plugins.txt"
            mod_file.parent.mkdir(parents=True)
            mod_file.write_text("ModShipped.esp\n", encoding="utf-8")
            entry = types.SimpleNamespace(
                legacy_rel="Data/Plugins.txt",
                mod_name="SomeMod",
                source_path=mod_file,
            )

            h.deploy(mod_entries=[entry])
            self.assertEqual(
                h.plugins_txt.read_text(encoding="utf-8"),
                "Oblivion.esm\nMyMod.esp\n",
            )

            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_vfs_layer_populates_plugins_txt_without_modifying_real_game_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.set_profile_plugins("Oblivion.esm\nVfsMod.esp\n")

            private_layer = Path(tmp) / "vfs_layer"
            private_layer.mkdir()
            logs: list[str] = []
            h.game._vfs_populate_ue5_layer_files(private_layer, "default", logs.append)

            self.assertEqual(
                (private_layer / _PLUGINS_TXT_GAME_REL).read_text(encoding="utf-8"),
                "Oblivion.esm\nVfsMod.esp\n",
            )
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_refuses_overwrite_when_managed_original_backup_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.plugins_txt.write_text(self.ORIGINAL_PLUGINS, encoding="utf-8")
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")
            h.game._write_plugins_txt_state(had_original=True, original_name="Plugins.txt")

            with self.assertRaises(RuntimeError):
                h.deploy()
            self.assertEqual(h.plugins_txt.read_text(encoding="utf-8"), self.ORIGINAL_PLUGINS)

    def test_retains_state_when_cleanup_fails_and_retries_on_next_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")
            h.deploy()
            self.assertTrue(h.plugins_txt.is_file())

            with patch("Utils.plugins.remove_plugins_copy", return_value=None):
                h.restore()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertTrue(
                (h.game._plugins_txt_backup_dir() / h.game._PLUGINS_TXT_STATE_NAME).is_file()
            )

            h.restore()
            self.assertFalse(h.plugins_txt.exists())
            self.assertFalse(h.game._plugins_txt_backup_dir().exists())

    def test_retains_state_when_directory_unreadable_during_cleanup_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")
            h.deploy()
            self.assertTrue(h.plugins_txt.is_file())

            real_iterdir = Path.iterdir

            def _unreadable_data_dir(path_self: Path):
                if path_self == h.data_dir:
                    raise PermissionError("unreadable directory")
                return real_iterdir(path_self)

            with (
                patch("Utils.plugins.remove_plugins_copy", return_value=None),
                patch.object(Path, "iterdir", _unreadable_data_dir),
            ):
                h.restore()
            self.assertTrue(h.plugins_txt.is_file())
            self.assertTrue(
                (h.game._plugins_txt_backup_dir() / h.game._PLUGINS_TXT_STATE_NAME).is_file()
            )

            h.restore()
            self.assertFalse(h.plugins_txt.exists())
            self.assertFalse(h.game._plugins_txt_backup_dir().exists())

    def test_legacy_deployed_copy_migrated_on_restore_while_matching_unmanaged_stays_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            deployed_text = "Oblivion.esm\nLegacyMod.esp\n"
            h.set_profile_plugins(deployed_text)
            h.plugins_txt.write_text(deployed_text, encoding="cp1252")
            legacy_esp = h.data_dir / "LegacyMod.esp"
            legacy_esp.write_bytes(b"TES4")
            h.game._ue5_deployed_manifest_path().write_text(
                "Content/Dev/ObvData/Data/LegacyMod.esp\n", encoding="utf-8",
            )
            h.game._deploy_state_file.parent.mkdir(parents=True, exist_ok=True)
            h.game._deploy_state_file.write_text(
                json.dumps({"deploy_active": True, "last_deployed": "default"}),
                encoding="utf-8",
            )

            h.restore()
            self.assertFalse(h.plugins_txt.exists())

            # Even when an unmanaged Plugins.txt happens to match a profile's
            # non-vanilla payload, it must be preserved without corroborated
            # deployed mod-plugin ownership.
            h.plugins_txt.write_text(deployed_text, encoding="cp1252")
            h.game._ue5_deployed_manifest_path().write_text("", encoding="utf-8")
            h.restore()
            self.assertEqual(h.plugins_txt.read_text(encoding="cp1252"), deployed_text)

    def test_preserves_cp1252_and_crlf_bytes_on_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = _Harness(Path(tmp))
            raw_original = b"Oblivion.esm\r\nCaf\xe9.esp\r\n"
            h.plugins_txt.write_bytes(raw_original)
            h.set_profile_plugins("Oblivion.esm\nMyMod.esp\n")

            h.deploy()
            h.restore()
            self.assertEqual(h.plugins_txt.read_bytes(), raw_original)


if __name__ == "__main__":
    unittest.main()
