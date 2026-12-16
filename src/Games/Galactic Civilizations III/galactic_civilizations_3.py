"""Game handler for Galactic Civilizations III (Steam 976210 / 226860).

Picks ``Documents/My Games/GC3Crusade`` when it exists inside the Proton
prefix, otherwise ``Documents/My Games/GalCiv3``.  Deploys ``Mods/`` and
``Factions/`` (``.faction`` files) separately so the user-data root (saves,
prefs) is never moved or overwritten.
"""

from __future__ import annotations

from pathlib import Path

from Games.base_game import BaseGame
from Utils.config_paths import get_profiles_dir
from Utils.deployment import (
    CustomRule,
    LinkMode,
    deploy_managed_data_dir,
    restore_managed_data_dir,
)
from Utils.wine.prefix import (
    WINE_USER_FOLDERS,
    normalize_prefix_path,
    prefix_user_folder,
)

_PROFILES_DIR = get_profiles_dir()


def _find_child_dir(parent: Path, name: str) -> Path | None:
    exact = parent / name
    if exact.is_dir():
        return exact
    try:
        return next(
            p for p in parent.iterdir()
            if p.is_dir() and p.name.casefold() == name.casefold()
        )
    except (OSError, StopIteration):
        return None


class GalacticCivilizations3(BaseGame):
    """Galactic Civilizations III handler."""

    def __init__(self) -> None:
        self._game_path: Path | None = None
        self._prefix_path: Path | None = None
        self._deploy_mode: LinkMode = LinkMode.SYMLINK
        self._staging_path: Path | None = None
        self.load_paths()

    @property
    def name(self) -> str:
        return "Galactic Civilizations III"

    @property
    def game_id(self) -> str:
        return "galactic_civilizations_3"

    @property
    def exe_name(self) -> str:
        return "GalCiv3.exe"

    @property
    def steam_id(self) -> str:
        return "976210"

    @property
    def alt_steam_ids(self) -> list[str]:
        return ["226860"]

    @property
    def nexus_game_domain(self) -> str:
        return "galacticcivilizations3"

    @property
    def default_deploy_mode(self) -> str:
        return "symlink"

    @property
    def loot_sort_enabled(self) -> bool:
        return False

    @property
    def mod_required_top_level_folders(self) -> set[str]:
        return {"mods", "factions"}

    @property
    def mod_auto_strip_until_required(self) -> bool:
        return True

    @property
    def mod_install_as_is_if_no_match(self) -> bool:
        return True

    @property
    def mod_folder_strip_prefixes(self) -> set[str]:
        return {"mods"}

    def _user_data_rel(self) -> Path:
        docs_rel = Path(WINE_USER_FOLDERS["documents"])
        if self._prefix_path is None:
            return docs_rel / "My Games" / "GalCiv3"
        docs = prefix_user_folder(self._prefix_path, "documents")
        my_games = _find_child_dir(docs, "My Games")
        if my_games is None:
            return docs_rel / "My Games" / "GalCiv3"
        crusade = _find_child_dir(my_games, "GC3Crusade")
        if crusade is not None:
            return docs_rel / my_games.name / crusade.name
        galciv3 = _find_child_dir(my_games, "GalCiv3")
        if galciv3 is not None:
            return docs_rel / my_games.name / galciv3.name
        return docs_rel / my_games.name / "GalCiv3"

    def resolve_user_data_dir(self) -> Path | None:
        """Return ``My Games/GC3Crusade`` if it exists, else ``My Games/GalCiv3``."""
        if self._prefix_path is None:
            return None
        return normalize_prefix_path(self._prefix_path) / self._user_data_rel()

    def resolve_mods_dir(self) -> Path | None:
        user_dir = self.resolve_user_data_dir()
        if user_dir is None:
            return None
        return _find_child_dir(user_dir, "Mods") or (user_dir / "Mods")

    def resolve_factions_dir(self) -> Path | None:
        user_dir = self.resolve_user_data_dir()
        if user_dir is None:
            return None
        return _find_child_dir(user_dir, "Factions") or (user_dir / "Factions")

    @property
    def custom_routing_rules(self) -> list[CustomRule]:
        user_rel = self._user_data_rel().as_posix()
        factions_dest = f"{user_rel}/Factions"
        return [
            CustomRule(
                rule_id="galactic_civilizations_3:factions_folder",
                dest=user_rel,
                folders=["Factions"],
                flatten=True,
                to_prefix=True,
            ),
            CustomRule(
                rule_id="galactic_civilizations_3:factions_ext",
                dest=factions_dest,
                extensions=[".faction"],
                flatten=True,
                to_prefix=True,
            ),
        ]

    def get_instance_write_targets(self) -> list[tuple[str, Path | None]]:
        return [
            ("mod data", self.resolve_mods_dir()),
            ("factions", self.resolve_factions_dir()),
            ("root deployment", self.get_root_deploy_path()),
            ("manual saves", self.get_save_path_override()),
            *self.get_hardlink_deploy_targets(),
        ]

    def get_game_path(self) -> Path | None:
        return self._game_path

    def get_mod_data_path(self) -> Path | None:
        # Never return the whole user-data root; only Mods/ is Core-managed
        # while Factions/ is routed separately via custom_routing_rules.
        return self.resolve_mods_dir()

    def get_mod_staging_path(self) -> Path:
        if self._staging_path is not None:
            return self._staging_path / "mods"
        return _PROFILES_DIR / self.name / "mods"

    def get_hardlink_deploy_targets(self) -> list[tuple[str, Path | None]]:
        return [("Proton prefix", self._prefix_path)]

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
        if self._prefix_path is None:
            errors.append(
                f"{self.name} requires a configured Proton prefix "
                "(Documents/My Games/GC3Crusade or GalCiv3)."
            )
        return errors

    def _require_prefix_and_mods(self, action: str) -> tuple[Path, Path]:
        if self._prefix_path is None:
            raise RuntimeError(
                f"Cannot {action} {self.name}: no Proton prefix is configured "
                "(Documents/My Games/GC3Crusade or GalCiv3 lives inside the prefix)."
            )
        prefix_root = normalize_prefix_path(self._prefix_path)
        mods_dir = self.resolve_mods_dir()
        assert mods_dir is not None
        return prefix_root, mods_dir

    def deploy(
        self,
        log_fn=None,
        mode: LinkMode = LinkMode.SYMLINK,
        profile: str = "default",
        progress_fn=None,
    ) -> None:
        prefix_root, mods_dir = self._require_prefix_and_mods("deploy")
        deploy_managed_data_dir(
            self,
            mods_dir,
            log_fn=log_fn,
            mode=mode,
            profile=profile,
            progress_fn=progress_fn,
            prefix_root=prefix_root,
        )

    def restore(self, log_fn=None, progress_fn=None) -> None:
        del progress_fn
        prefix_root, mods_dir = self._require_prefix_and_mods("restore")
        restore_managed_data_dir(
            self,
            mods_dir,
            log_fn=log_fn,
            prefix_root=prefix_root,
        )
