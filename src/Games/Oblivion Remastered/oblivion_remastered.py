"""
oblivion_remastered.py
Game handler for Oblivion Remastered (Unreal Engine 5).

Mod structure
-------------
Mods ship files destined for multiple locations in the game root:

  .esp / .esm         → OblivionRemastered/Content/Dev/ObvData/Data/
  .pak / .utoc / .ucas → OblivionRemastered/Content/Paks/
  ue4ss/ folder        → OblivionRemastered/Binaries/Win64/
  .lua files           → OblivionRemastered/Binaries/Win64/ue4ss/Mods/
  OBSE/ folder         → OblivionRemastered/Binaries/Win64/
  .bk2 cutscenes       → OblivionRemastered/Content/Movies/Modern/
  Loose files (no rule) → game root (OblivionRemastered/)

The game root itself lives inside the Steam install directory:
  <steam_install>/OblivionRemastered/

Plugins.txt is managed by the plugin panel (extensions: .esp, .esm).
"""

from __future__ import annotations

import filecmp
import json
import os
import shutil
import tempfile
from pathlib import Path

from Games.ue5_game import UE5Game, UE5Rule, _VANILLA_BACKUP_DIR
from Games.Bethesda.bethesda_ini import _read_ini_key, _set_ini_key
from Utils.deployment import CustomRule, LinkMode
from Utils.config_paths import get_profiles_dir
from Utils.atomic_write import write_atomic, write_atomic_text

# Plugins.txt lives here inside the game root (OblivionRemastered/)
_PLUGINS_TXT_GAME_REL = Path("Content/Dev/ObvData/Data/Plugins.txt")

_PROFILES_DIR = get_profiles_dir()

# Game root subfolder inside the Steam install directory
_GAME_SUBDIR = "OblivionRemastered"


class OblivionRemastered(UE5Game):

    supports_script_extender_swap = False

    vanilla_plugins = [
        "Oblivion.esm",
        "DLCBattlehornCastle.esp", "DLCFrostcrag.esp", "DLCHorseArmor.esp",
        "DLCMehrunesRazor.esp", "DLCOrrery.esp", "DLCShiveringIsles.esp",
        "DLCSpellTomes.esp", "DLCThievesDen.esp", "DLCVileLair.esp",
        "Knights.esp",
        "AltarESPMain.esp", "AltarDeluxe.esp", "AltarESPLocal.esp",
    ]

    # Data-folder mods (often ported from original Oblivion) can still be
    # authored as BAIN packages, so keep the picker despite the UE5 base.
    @property
    def supports_bain(self) -> bool:
        return True

    # -----------------------------------------------------------------------
    # Identity
    # -----------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "Oblivion Remastered"

    @property
    def game_id(self) -> str:
        return "oblivion_remastered"

    @property
    def exe_name(self) -> str:
        return "OblivionRemastered/Binaries/Win64/OblivionRemastered-Win64-Shipping.exe"

    @property
    def steam_id(self) -> str:
        return "2623190"

    @property
    def nexus_game_domain(self) -> str:
        return "oblivionremastered"

    @property
    def plugin_extensions(self) -> list[str]:
        return [".esp", ".esm"]

    @property
    def plugins_use_star_prefix(self) -> bool:
        return False

    @property
    def plugins_include_vanilla(self) -> bool:
        return True
    
    @property
    def mod_required_top_level_folders(self) -> set[str]:
        return {"OblivionRemastered", "Content", "Paks", "~mods", "Binaries", "Win64","ue4ss","Mods"}

    @property
    def mod_auto_strip_until_required(self) -> bool:
        return True

    @property
    def mod_install_as_is_if_no_match(self) -> bool:
        return True

    @property
    def mod_folder_strip_prefixes_post(self) -> set[str]:
        return {"OblivionRemastered", "Content", "Paks", "~mods", "Binaries", "Win64","ue4ss","Mods"}
    
    @property
    def conflict_ignore_filenames(self) -> set[str]:
        return {"*.html","*.md","*.jpeg","*.png","*.jpg","*.rar","*read*.txt","*.docx","*install*.txt","*guide*.txt"}
    
    @property
    def loot_sort_enabled(self) -> bool:
        return True
    
    @property
    def loot_game_type(self) -> str:
        return "OblivionRemastered"
    
    @property
    def frameworks(self) -> dict[str, str]:
        return {
            "Script Extender": "Binaries/Win64/obse64_loader.exe",
            "UE4SS": "Binaries/Win64/dwmapi.dll"
            }

    @property
    def _script_extender_exe(self) -> str:
        return "Binaries/Win64/obse64_loader.exe"

    @property
    def wine_dll_overrides(self) -> dict[str, str]:
        return {"dwmapi": "native,builtin", "winmm": "native,builtin"}

    @property
    def framework_launch_exes(self) -> dict[str, str]:
        return {"Script Extender": self._script_extender_exe}

    def get_launch_handoff(self, profile: str | None = None):
        if self.vfs_launch_enabled:
            return super().get_launch_handoff(profile)
        paths = self._script_extender_paths()
        if paths is None or not paths[0].is_file():
            return None
        from Utils.launchers.handoff import LaunchHandoff, LaunchHandoffField
        command = (
            "bash -c 'exec \"${@/OblivionRemastered.exe/"
            "OblivionRemastered/Binaries/Win64/obse64_loader.exe}\"' "
            "-- %command%"
        )
        return LaunchHandoff(
            launcher_id="steam-obse64",
            launcher_name="Steam",
            instructions=(
                "Open Properties → General and paste this into Launch Options."
            ),
            fields=(LaunchHandoffField("Launch Options", command),),
            note=(
                "Set this once to make Steam launch the deployed OBSE64 loader. "
                "Amethyst's obse64_loader.exe Run entry launches it directly "
                "and does not require this setting."
            ),
        )

    def _script_extender_paths(self) -> tuple[Path, Path, Path] | None:
        game_path = self.get_game_path()
        if game_path is None:
            return None
        bin_dir = game_path / "Binaries" / "Win64"
        runtime = bin_dir / "OblivionRemastered-Win64-Shipping.exe"
        backup = runtime.with_name(runtime.stem + ".bak")
        return bin_dir / "obse64_loader.exe", runtime, backup

    def _script_extender_runtime_ini_path(self) -> Path | None:
        game_path = self.get_game_path()
        if game_path is None:
            return None
        from Utils.games.frameworks import resolve_file_ci
        relative = Path("Binaries/Win64/OBSE/obse.ini")
        return resolve_file_ci(game_path, relative) or game_path / relative

    def _remove_script_extender_runtime_override(self, log_fn) -> None:
        paths = self._script_extender_paths()
        ini_path = self._script_extender_runtime_ini_path()
        if paths is None or ini_path is None:
            return
        _loader, _runtime, backup = paths
        if (not backup.is_file()
                or _read_ini_key(
                    ini_path, "Loader", "RuntimeName",
                    case_insensitive=True) != backup.name):
            return
        if ini_path.is_symlink():
            write_atomic(ini_path, ini_path.read_bytes())
        _set_ini_key(ini_path, "Loader", "RuntimeName", None,
                     case_insensitive=True)
        log_fn("  Removed Amethyst RuntimeName from "
               "Binaries/Win64/OBSE/obse.ini.")

    def _materialize_script_extender_loader(self, log_fn=None) -> None:
        _log = log_fn or (lambda _: None)
        paths = self._script_extender_paths()
        if paths is None or self.vfs_launch_enabled:
            return
        loader, _runtime, _backup = paths
        if not loader.is_symlink():
            return
        if not loader.is_file():
            raise FileNotFoundError(
                f"OBSE64 loader symlink is broken: {loader}")
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{loader.name}.amethyst-", dir=loader.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            shutil.copy2(loader, temp_path)
            os.replace(temp_path, loader)
        finally:
            temp_path.unlink(missing_ok=True)
        _log("  Materialized Binaries/Win64/obse64_loader.exe so OBSE64 "
             "resolves the game runtime from the deployed directory.")

    def post_deploy(self, log_fn=None) -> None:
        super().post_deploy(log_fn=log_fn)
        try:
            self._materialize_script_extender_loader(log_fn)
        except Exception:
            self.add_deploy_warning(
                "OBSE64 could not be prepared as a real file in Binaries/Win64; "
                "direct script-extender launch may fail. See the deploy log.")
            raise

    def _restore_launcher(self, log_fn=None) -> None:
        _log = log_fn or (lambda _: None)
        paths = self._script_extender_paths()
        if paths is None:
            return
        loader, runtime, backup = paths
        if not backup.is_file():
            return
        ini_path = self._script_extender_runtime_ini_path()
        override_matches = (
            _read_ini_key(
                ini_path, "Loader", "RuntimeName", case_insensitive=True)
            == backup.name
            if ini_path is not None else False
        )
        try:
            runtime_matches = (
                runtime.is_file()
                and loader.is_file()
                and filecmp.cmp(runtime, loader, shallow=False)
            )
        except OSError:
            runtime_matches = False
        if not (override_matches or runtime_matches):
            _log("  WARN: an existing Oblivion Remastered runtime backup was "
                 "not created by Amethyst's legacy launcher swap; leaving it "
                 "intact.")
            return
        self._remove_script_extender_runtime_override(_log)
        if runtime.is_file() or runtime.is_symlink():
            runtime.unlink()
        backup.rename(runtime)
        _log(f"  Restored {runtime.name} from {backup.name}.")
    
    @property
    def loot_masterlist_repo(self) -> str:
        return "oblivion-remastered"

    # -----------------------------------------------------------------------
    # Routing rules
    # -----------------------------------------------------------------------
    # Game-root file routing is declared via ``custom_routing_rules``
    # (CustomRule), the same mechanism Marvel Rivals uses.  Rules are evaluated
    # in order; the first match wins.

    @property
    def custom_routing_rules(self) -> list[CustomRule]:
        return [
            CustomRule(rule_id='oblivion_remastered:a29bfe0724f8', dest="Unused",
                        folders=["wingdk", "src", "True Oblivion.ini Merger"]),

            CustomRule(rule_id='oblivion_remastered:9263ebc4d543', dest="Unused",
                        filenames=["Altar.ini"],
                        flatten=True),
            
            # Required as our strip prefix rules do not apply to fomods
            CustomRule(rule_id='oblivion_remastered:9ce48fc8b0c6', dest="",
                        folders=["Content", "Binaries"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:dda20ad01a5c', dest="Binaries/Win64",
                        filenames=["*obse64_*.*"],
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:d3bf2f7c409b', dest="Content/Paks",
                        folders=["LogicMods"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:b077042f79b7', dest="Binaries/Win64",
                        folders=["ue4ss", "obse", "GameSettings",
                                "MadConfigs", "SkipMessages"],
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:752aa4de93bc', dest="Content/Paks/~mods",
                        extensions=[".pak"],
                        companion_extensions=[".ucas", ".utoc"],
                        include_siblings=True),

            CustomRule(rule_id='oblivion_remastered:594071d285ce', dest="Binaries/Win64/ue4ss/Mods",
                        folders=["scripts", "dlls"], 
                        include_siblings=True),
        
            CustomRule(rule_id='oblivion_remastered:6b67352ff5e5', dest="Binaries/Win64/ue4ss/Mods",
                        filenames=["enabled.txt"], 
                        include_siblings=True),

            CustomRule(rule_id='oblivion_remastered:8351e32126f3', dest="Binaries/Win64/ue4ss/Mods",
                        filenames=["mods.txt"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:669935429391', dest="Content/Dev/ObvData/Data",
                        extensions=[".esm", ".esp"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:5acfe5b620ba', dest="Content/Dev/ObvData/Data",
                        folders=["bashtags","SyncMap","sound"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:5acfe5b620bb', dest="Content/Dev/ObvData",
                        folders=["Data"], 
                        loose_only=True),

            CustomRule(rule_id='oblivion_remastered:83e3d5ba62a2', dest="Content/Movies/Modern",
                        extensions=[".bk2"],
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:b5431a066309', dest="Binaries/Win64/ue4ss/Mods",
                        folders=["shared", "NPCAppearanceManager"], 
                        flatten=True),

            CustomRule(rule_id='oblivion_remastered:e29749d3df09', dest="Unused",
                        extensions=[".txt"], 
                        loose_only=True),
        ]

    @property
    def _ue5_post_passthrough_rules(self) -> list[UE5Rule]:
        # Trailing UE5 fallbacks (same as Ue5CustomGame's defaults) - applied
        # before the custom_routing_rules - Used to apply the ue4ss base structure
        return [
            UE5Rule(
                dest="Binaries/Win64",
                filenames=["dwmapi.dll"],
            ),
            UE5Rule(
                dest="Binaries/Win64/ue4ss",
                filenames=["ue4ss.dll", "ue4ss.pdb", "ue4ss-settings.ini"],
            ),
        ]

    # -----------------------------------------------------------------------
    # Paths
    # -----------------------------------------------------------------------

    def get_vanilla_plugins_path(self) -> Path | None:
        game_path = self.get_game_path()
        if game_path is None:
            return None
        return game_path / _PLUGINS_TXT_GAME_REL.parent

    def get_game_path(self) -> Path | None:
        """Resolve the project directory from an install or direct project path."""
        if self._game_path is None:
            return None
        from Utils.games.frameworks import resolve_file_ci

        runtime_rel = Path(self.exe_name).relative_to(_GAME_SUBDIR)
        if ((self._game_path / runtime_rel).is_file()
                or resolve_file_ci(self._game_path, runtime_rel) is not None):
            return self._game_path
        # Exact match first
        sub = self._game_path / _GAME_SUBDIR
        if sub.is_dir():
            return sub
        # Case-insensitive scan (handles lowercase 'oblivionremastered' on Linux)
        needle = _GAME_SUBDIR.lower()
        try:
            for child in self._game_path.iterdir():
                if child.is_dir() and child.name.lower() == needle:
                    return child
        except OSError:
            pass
        # Fallback: user pointed directly at the subfolder
        return self._game_path

    def get_wabbajack_game_path(self) -> Path | None:
        return self.get_vfs_game_root()

    def get_root_deploy_path(self, profile_dir: Path | None = None) -> Path | None:
        from Utils.profiles.state import read_profile_settings
        profile_dir = profile_dir or self._active_profile_dir
        if profile_dir and read_profile_settings(profile_dir).get("wabbajack_install_id"):
            return self.get_vfs_game_root()
        return self.get_game_path()

    @property
    def vfs_root_payload_targets_data(self) -> bool:
        return self.get_root_deploy_path() == self.get_game_path()

    def get_mod_staging_path(self) -> Path:
        if self._staging_path is not None:
            return self._staging_path / "mods"
        return _PROFILES_DIR / self.name / "mods"

    # -----------------------------------------------------------------------
    # Deploy / restore (manages Data/Plugins.txt with original backup)
    # -----------------------------------------------------------------------

    _PLUGINS_TXT_BACKUP_DIR = "oblivion_plugins_txt_backup"
    _PLUGINS_TXT_STATE_NAME = "state.json"
    _PLUGINS_TXT_ORIGINAL_NAME = "original"

    def _plugins_txt_target(self) -> Path | None:
        game_path = self.get_game_path()
        if game_path is None:
            return None
        return game_path / _PLUGINS_TXT_GAME_REL

    def _plugins_txt_backup_dir(self) -> Path:
        return self.get_profile_root() / self._PLUGINS_TXT_BACKUP_DIR

    def _read_plugins_txt_state(self) -> dict | None:
        state_path = self._plugins_txt_backup_dir() / self._PLUGINS_TXT_STATE_NAME
        if not state_path.is_file():
            return None
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _write_plugins_txt_state(
        self, *, had_original: bool, original_name: str | None,
    ) -> None:
        backup_dir = self._plugins_txt_backup_dir()
        backup_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "managed": True,
            "had_original": had_original,
            "original_name": original_name,
        }
        write_atomic_text(
            backup_dir / self._PLUGINS_TXT_STATE_NAME,
            json.dumps(payload, indent=2) + "\n",
        )

    def _clear_plugins_txt_backup_state(self) -> None:
        backup_dir = self._plugins_txt_backup_dir()
        # Remove state.json before original so an interrupted cleanup cannot
        # leave a managed+had_original marker without its backup file.
        (backup_dir / self._PLUGINS_TXT_STATE_NAME).unlink(missing_ok=True)
        (backup_dir / self._PLUGINS_TXT_ORIGINAL_NAME).unlink(missing_ok=True)
        try:
            if backup_dir.is_dir() and not any(backup_dir.iterdir()):
                backup_dir.rmdir()
        except OSError:
            pass

    @staticmethod
    def _has_plugins_variants(
        directory: Path, filename: str, *, exclude: Path | None = None,
    ) -> bool:
        wanted = filename.lower()
        try:
            for entry in directory.iterdir():
                if entry.name.lower() != wanted:
                    continue
                if exclude is not None and entry == exclude:
                    continue
                return True
        except FileNotFoundError:
            return False
        except OSError:
            # Conservatively treat an unreadable directory as potentially
            # still containing variants so restore state stays retryable.
            return True
        return False

    @staticmethod
    def _find_existing_plugins_txt(directory: Path, filename: str) -> Path | None:
        exact = directory / filename
        if exact.is_file() and not exact.is_symlink():
            return exact
        wanted = filename.lower()
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return None
        for entry in entries:
            if entry.name.lower() == wanted and entry.is_file() and not entry.is_symlink():
                return entry
        return None

    def _ue5_owns_plugins_txt(self) -> bool:
        """True if UE5Game.deploy already placed or backed up Data/Plugins.txt."""
        rel_lower = _PLUGINS_TXT_GAME_REL.as_posix().lower()
        manifest_path = self._ue5_deployed_manifest_path()
        try:
            if manifest_path.is_file():
                for line in manifest_path.read_text(encoding="utf-8").splitlines():
                    if line.strip().replace("\\", "/").lower() == rel_lower:
                        return True
        except OSError:
            pass
        game_path = self.get_game_path()
        if game_path is not None:
            vanilla_backup_dir = (self._game_path or game_path) / _VANILLA_BACKUP_DIR
            if (vanilla_backup_dir / _PLUGINS_TXT_GAME_REL).is_file():
                return True
            from Utils.games.frameworks import resolve_file_ci
            if resolve_file_ci(vanilla_backup_dir, _PLUGINS_TXT_GAME_REL) is not None:
                return True
        return False

    @staticmethod
    def _copy_file_atomic(src: Path, dest: Path) -> None:
        """Copy *src* over *dest* via a same-directory temp file and os.replace."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{dest.name}.amethyst-",
            dir=dest.parent,
        )
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            shutil.copy2(src, temp_path)
            os.replace(temp_path, dest)
        finally:
            temp_path.unlink(missing_ok=True)

    def _backup_plugins_txt_if_needed(self, target: Path, log_fn) -> None:
        """Back up any pre-existing non-managed Data/Plugins.txt before overwriting."""
        backup_dir = self._plugins_txt_backup_dir()
        backup_file = backup_dir / self._PLUGINS_TXT_ORIGINAL_NAME
        state = self._read_plugins_txt_state()
        if state is not None and state.get("managed"):
            if not state.get("had_original"):
                return
            if backup_file.is_file():
                return
            raise RuntimeError(
                "Managed Plugins.txt state expects an original backup, but "
                f"{backup_file} is missing; refusing to overwrite {target}."
            )
        if self._ue5_owns_plugins_txt():
            return

        existing = self._find_existing_plugins_txt(target.parent, target.name)
        if existing is not None:
            self._copy_file_atomic(existing, backup_file)
            self._write_plugins_txt_state(
                had_original=True, original_name=existing.name,
            )
            log_fn(f"  Backed up existing {existing.name} → {backup_file}")
        else:
            backup_file.unlink(missing_ok=True)
            self._write_plugins_txt_state(
                had_original=False, original_name=None,
            )

    def _legacy_deployed_plugins_payload(
        self, legacy_ctx: dict | None,
    ) -> bytes | None:
        """Return the legacy deployed plugins.txt bytes only when active deployment
        state and ue5_deployed.txt mod plugins corroborate ownership."""
        if not legacy_ctx:
            return None
        profile = legacy_ctx.get("profile")
        deployed_plugins = legacy_ctx.get("deployed_plugins") or set()
        if not profile or not deployed_plugins:
            return None

        from Utils.plugins import _plugins_txt_encoding, read_plugins

        source = self.get_profile_root() / "profiles" / profile / "plugins.txt"
        if not source.is_file():
            return None
        try:
            content = source.read_text(encoding="utf-8")
            entries = read_plugins(source, star_prefix=self.plugins_use_star_prefix)
        except OSError:
            return None
        vanilla_lower = {name.lower() for name in self.vanilla_plugins}
        if not any(
            entry.name.lower() in deployed_plugins
            and entry.name.lower() not in vanilla_lower
            for entry in entries
        ):
            return None
        return content.encode(_plugins_txt_encoding(content))

    def _capture_legacy_restore_context(self) -> dict | None:
        """Capture active deployment + UE5 plugin ownership before super().restore()."""
        manifest_path = self._ue5_deployed_manifest_path()
        if not manifest_path.is_file():
            return None
        try:
            state_file = self._deploy_state_file
            if not state_file.is_file():
                return None
            deploy_state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(deploy_state, dict) or not deploy_state.get("deploy_active"):
            return None
        profile = deploy_state.get("last_deployed")
        if not profile or not isinstance(profile, str):
            return None

        data_rel_prefix = _PLUGINS_TXT_GAME_REL.parent.as_posix().lower() + "/"
        plugin_exts = tuple(ext.lower() for ext in self.plugin_extensions)
        deployed_plugins: set[str] = set()
        try:
            for raw in manifest_path.read_text(encoding="utf-8").splitlines():
                rel = raw.strip().replace("\\", "/")
                rel_lower = rel.lower()
                if rel_lower.startswith(data_rel_prefix) and rel_lower.endswith(plugin_exts):
                    deployed_plugins.add(Path(rel).name.lower())
        except OSError:
            return None
        if not deployed_plugins:
            return None
        return {"profile": profile, "deployed_plugins": deployed_plugins}

    def _remove_legacy_plugins_txt_artifacts(
        self,
        directory: Path,
        filename: str,
        log_fn,
        *,
        legacy_ctx: dict | None = None,
    ) -> None:
        wanted = filename.lower()
        try:
            profile_root = self.get_profile_root().resolve()
        except OSError:
            profile_root = self.get_profile_root()
        try:
            entries = list(directory.iterdir())
        except OSError:
            return
        legacy_payload = self._legacy_deployed_plugins_payload(legacy_ctx)
        for entry in entries:
            if entry.name.lower() != wanted:
                continue
            if entry.is_symlink():
                try:
                    resolved = Path(os.path.realpath(entry))
                    in_profile = (
                        resolved == profile_root
                        or profile_root in resolved.parents
                    )
                except OSError:
                    in_profile = False
                if not in_profile:
                    continue
                try:
                    entry.unlink()
                    log_fn(f"  Removed legacy {entry.name} symlink: {entry}")
                except OSError as exc:
                    log_fn(f"  WARN: could not remove {entry}: {exc}")
                continue
            if legacy_payload is not None and entry.is_file():
                try:
                    if entry.read_bytes() == legacy_payload:
                        entry.unlink()
                        log_fn(f"  Removed legacy deployed {entry.name}: {entry}")
                except OSError as exc:
                    log_fn(f"  WARN: could not remove {entry}: {exc}")

    def _symlink_plugins_txt(self, profile: str, log_fn) -> None:
        _log = log_fn
        target = self._plugins_txt_target()
        if target is None:
            return
        source = self.get_profile_root() / "profiles" / profile / "plugins.txt"
        if not source.is_file():
            _log(f"  WARN: plugins.txt not found at {source} - skipping deploy.")
            return
        self._backup_plugins_txt_if_needed(target, _log)
        from Utils.plugins import deploy_plugins_copy
        content = source.read_text(encoding="utf-8")
        deploy_plugins_copy(target.parent, target.name, content, _log)

    def _remove_plugins_txt_symlink(self, log_fn) -> None:
        from Utils.deployment.missing_installation import archive_if_missing
        from Utils.plugins import remove_plugins_copy, sweep_plugins_variants

        _log = log_fn
        target = self._plugins_txt_target()
        if target is None:
            return
        backup_dir = self._plugins_txt_backup_dir()
        backup_file = backup_dir / self._PLUGINS_TXT_ORIGINAL_NAME
        state_path = backup_dir / self._PLUGINS_TXT_STATE_NAME
        if archive_if_missing(target, backup_file, state_path):
            return

        state = self._read_plugins_txt_state()
        if backup_file.is_file():
            original_name = (
                state.get("original_name")
                if isinstance(state, dict) and state.get("original_name")
                else target.name
            )
            restore_target = target.parent / str(original_name)
            self._copy_file_atomic(backup_file, restore_target)
            sweep_plugins_variants(
                restore_target.parent, restore_target.name, _log, keep=restore_target,
            )
            if self._has_plugins_variants(
                restore_target.parent, restore_target.name, exclude=restore_target,
            ):
                _log(
                    "  WARN: could not remove all stray Plugins.txt case variants; "
                    "retaining backup state for retry."
                )
                return
            self._clear_plugins_txt_backup_state()
            _log(f"  Restored original {restore_target.name}: {restore_target}")
            return

        if state is not None and state.get("managed"):
            if state.get("had_original"):
                _log(
                    "  WARN: original Plugins.txt backup is missing; "
                    f"leaving {target} untouched to avoid data loss."
                )
                self._clear_plugins_txt_backup_state()
                return
            remove_plugins_copy(target.parent, target.name, _log)
            if self._has_plugins_variants(target.parent, target.name):
                _log(
                    f"  WARN: {target.name} still present after cleanup; "
                    "retaining managed state for retry."
                )
                return
            self._clear_plugins_txt_backup_state()
            return

        self._remove_legacy_plugins_txt_artifacts(
            target.parent,
            target.name,
            _log,
            legacy_ctx=getattr(self, "_restoring_legacy_ctx", None),
        )

    def _vfs_populate_ue5_layer_files(
        self, destination: Path, profile: str, log_fn,
    ) -> None:
        """Generate Plugins.txt inside the private UE project layer."""
        source = self.get_profile_root() / "profiles" / profile / "plugins.txt"
        if not source.is_file():
            log_fn(f"  WARN: plugins.txt not found at {source} - skipping deploy.")
            return
        from Utils.plugins import deploy_plugins_copy
        target = Path(destination) / _PLUGINS_TXT_GAME_REL
        content = source.read_text(encoding="utf-8")
        deploy_plugins_copy(target.parent, target.name, content, log_fn)

    def deploy(self, log_fn=None, mode: LinkMode = LinkMode.HARDLINK,
               profile: str = "default", progress_fn=None) -> None:
        super().deploy(log_fn=log_fn, mode=mode, profile=profile, progress_fn=progress_fn)
        if self.vfs_launch_enabled:
            return
        _log = log_fn or (lambda _: None)
        _log("Symlinking Plugins.txt ...")
        self._symlink_plugins_txt(profile, _log)
        if not getattr(self, "_defer_runtime_snapshot", False):
            game_path = self.get_game_path()
            if game_path is not None:
                from Utils.deployment import _write_deploy_snapshot
                _write_deploy_snapshot(
                    game_path, self._ue5_runtime_snapshot_path(), log_fn=_log,
                )

    def restore(self, log_fn=None, progress_fn=None) -> None:
        from Utils.vfs import has_deployment_state
        _log = log_fn or (lambda _: None)
        had_physical = self._ue5_deployed_manifest_path().is_file()
        legacy_ctx = self._capture_legacy_restore_context() if had_physical else None
        was_vfs = (
            has_deployment_state(self)
            or self._vfs_external_manifest_path().exists()
            or self._vfs_prefix_context_path().exists()
        )
        self._restore_launcher(_log)
        super().restore(log_fn=log_fn, progress_fn=progress_fn)
        if had_physical or not was_vfs:
            self._restoring_legacy_ctx = legacy_ctx
            try:
                self._remove_plugins_txt_symlink(_log)
            finally:
                self._restoring_legacy_ctx = None
        from Utils.deployment import restore_root_folder_for_game
        restore_root_folder_for_game(self, log_fn=_log)
