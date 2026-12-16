"""Game handler for Factorio (native Linux and Proton builds).

Native Linux deploys into the host user's ``~/.factorio/mods`` (outside any
shareable custom-definition prefix boundary).  When configured with a Proton
prefix (Windows build ``bin/x64/Factorio.exe``), mods deploy into the #21
Proton path ``appdata:Factorio/mods`` inside that prefix.
"""

from __future__ import annotations

from pathlib import Path

from Games.base_game import BaseGame
from Utils.config_paths import get_profiles_dir
from Utils.deployment import (
    LinkMode,
    deploy_managed_data_dir,
    restore_managed_data_dir,
)
from Utils.wine.prefix import prefix_user_folder

_PROFILES_DIR = get_profiles_dir()
_NATIVE_EXE = "bin/x64/factorio"
_WINDOWS_EXE = "bin/x64/Factorio.exe"


class Factorio(BaseGame):
    """Factorio native Linux handler (Proton Factorio keeps the #21 path)."""

    def __init__(self) -> None:
        self._game_path: Path | None = None
        self._prefix_path: Path | None = None
        self._deploy_mode: LinkMode = LinkMode.SYMLINK
        self._staging_path: Path | None = None
        self.load_paths()

    @property
    def name(self) -> str:
        return "Factorio (Native Linux)"

    @property
    def game_id(self) -> str:
        return "factorio_native"

    @property
    def exe_name(self) -> str:
        return _NATIVE_EXE

    @property
    def exe_name_alts(self) -> list[str]:
        return []

    @property
    def configure_exe_names(self) -> list[str]:
        return [_NATIVE_EXE]

    @property
    def preferred_launch_exe(self) -> str:
        if self._game_path is None:
            return ""
        if self._prefix_path is not None and (self._game_path / _WINDOWS_EXE).is_file():
            return _WINDOWS_EXE
        if (self._game_path / _NATIVE_EXE).is_file():
            return _NATIVE_EXE
        return ""

    @property
    def steam_id(self) -> str:
        return "427520"

    @property
    def nexus_game_domain(self) -> str:
        return "factorio"

    @property
    def default_deploy_mode(self) -> str:
        return "symlink"

    @property
    def loot_sort_enabled(self) -> bool:
        return False

    @property
    def mod_folder_strip_prefixes(self) -> set[str]:
        return {"mods"}

    @property
    def mod_install_as_is_if_no_match(self) -> bool:
        return True

    @property
    def mod_staging_requires_subdir(self) -> bool:
        return True

    @property
    def mod_staging_wrap_signals(self) -> tuple[set[str], set[str]]:
        return ({"info.json"}, set())

    @property
    def mod_staging_already_structured_markers(self) -> set[str]:
        return {"info.json"}

    def _is_native_only_install(self) -> bool:
        return (
            self._game_path is not None
            and (self._game_path / _NATIVE_EXE).is_file()
            and not (self._game_path / _WINDOWS_EXE).is_file()
        )

    def _is_windows_only_install(self) -> bool:
        return (
            self._game_path is not None
            and (self._game_path / _WINDOWS_EXE).is_file()
            and not (self._game_path / _NATIVE_EXE).is_file()
        )

    def _find_prefix_for_load(self) -> Path | None:
        if self._is_native_only_install():
            return None
        return super()._find_prefix_for_load()

    def get_game_path(self) -> Path | None:
        return self._game_path

    def get_mod_data_path(self) -> Path | None:
        if self._prefix_path is not None:
            return prefix_user_folder(self._prefix_path, "appdata") / "Factorio" / "mods"
        if self._is_windows_only_install():
            return None
        return Path.home() / ".factorio" / "mods"

    def get_mod_staging_path(self) -> Path:
        if self._staging_path is not None:
            return self._staging_path / "mods"
        return _PROFILES_DIR / self.name / "mods"

    def get_hardlink_deploy_targets(self) -> list[tuple[str, Path | None]]:
        if self._prefix_path is not None:
            return [("Proton prefix", self._prefix_path)]
        return [("Factorio mods directory", self.get_mod_data_path())]

    def set_staging_path(self, path: Path | str | None) -> None:
        self._staging_path = Path(path) if path else None
        self.save_paths()

    def get_deploy_mode(self) -> LinkMode:
        return self._deploy_mode

    def set_deploy_mode(self, mode: LinkMode) -> None:
        self._deploy_mode = mode
        self.save_paths()

    def validate_install(self) -> list[str]:
        errors: list[str] = []
        if not self.is_configured():
            errors.append(f"Game path not set or does not exist for '{self.name}'.")
        if self._prefix_path is None and self._is_windows_only_install():
            errors.append(
                "Windows/Proton Factorio requires a configured Proton prefix "
                "(AppData/Roaming/Factorio/mods)."
            )
        return errors

    def _require_mods_dir(self, action: str) -> Path:
        mods_dir = self.get_mod_data_path()
        if mods_dir is None:
            raise RuntimeError(
                f"Cannot {action} {self.name}: Windows/Proton build detected "
                f"({self._game_path / _WINDOWS_EXE if self._game_path else _WINDOWS_EXE}), "
                "but no Proton prefix is configured for appdata:Factorio/mods."
            )
        return mods_dir

    def deploy(
        self,
        log_fn=None,
        mode: LinkMode = LinkMode.SYMLINK,
        profile: str = "default",
        progress_fn=None,
    ) -> None:
        mods_dir = self._require_mods_dir("deploy")
        deploy_managed_data_dir(
            self,
            mods_dir,
            log_fn=log_fn,
            mode=mode,
            profile=profile,
            progress_fn=progress_fn,
        )

    def restore(self, log_fn=None, progress_fn=None) -> None:
        del progress_fn
        mods_dir = self._require_mods_dir("restore")
        restore_managed_data_dir(self, mods_dir, log_fn=log_fn)
