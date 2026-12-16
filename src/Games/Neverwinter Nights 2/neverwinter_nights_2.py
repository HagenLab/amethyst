"""Game handler for Neverwinter Nights 2.

Deploys ``override/``, ``hak/``, and ``modules/`` under
``Documents/Neverwinter Nights 2`` inside the Proton prefix individually.
Never deploys the whole user-data folder and never touches ``saves/``,
``localvault/``, or ``.ini`` settings.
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
_NWN2_REL = Path(WINE_USER_FOLDERS["documents"]) / "Neverwinter Nights 2"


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


class NeverwinterNights2(BaseGame):
    """Neverwinter Nights 2 handler."""

    def __init__(self) -> None:
        self._game_path: Path | None = None
        self._prefix_path: Path | None = None
        self._deploy_mode: LinkMode = LinkMode.SYMLINK
        self._staging_path: Path | None = None
        self.load_paths()

    @property
    def name(self) -> str:
        return "Neverwinter Nights 2"

    @property
    def game_id(self) -> str:
        return "neverwinter_nights_2"

    @property
    def exe_name(self) -> str:
        return "nwn2.exe"

    @property
    def exe_name_alts(self) -> list[str]:
        return ["NWN2.exe", "NWN2Launcher.exe", "nwn2main.exe"]

    @property
    def steam_id(self) -> str:
        return ""

    @property
    def nexus_game_domain(self) -> str:
        return "neverwinter2"

    @property
    def default_deploy_mode(self) -> str:
        return "symlink"

    @property
    def loot_sort_enabled(self) -> bool:
        return False

    @property
    def mod_required_top_level_folders(self) -> set[str]:
        return {"override", "hak", "modules"}

    @property
    def mod_auto_strip_until_required(self) -> bool:
        return True

    @property
    def mod_install_as_is_if_no_match(self) -> bool:
        return True

    @property
    def mod_folder_strip_prefixes(self) -> set[str]:
        return {"override"}

    @property
    def conflict_ignore_foldernames(self) -> set[str]:
        return {"saves", "localvault"}

    @property
    def filemap_exclude_dirs(self) -> frozenset[str]:
        return frozenset({"fomod", "saves", "localvault"})

    def _nwn2_data_root(self) -> Path | None:
        if self._prefix_path is None:
            return None
        docs = prefix_user_folder(self._prefix_path, "documents")
        return _find_child_dir(docs, "Neverwinter Nights 2") or (docs / "Neverwinter Nights 2")

    def _nwn2_rel(self) -> Path:
        if self._prefix_path is None:
            return _NWN2_REL
        docs = prefix_user_folder(self._prefix_path, "documents")
        found = _find_child_dir(docs, "Neverwinter Nights 2")
        name = found.name if found is not None else "Neverwinter Nights 2"
        return Path(WINE_USER_FOLDERS["documents"]) / name

    def resolve_override_dir(self) -> Path | None:
        root = self._nwn2_data_root()
        if root is None:
            return None
        return _find_child_dir(root, "override") or (root / "override")

    def resolve_hak_dir(self) -> Path | None:
        root = self._nwn2_data_root()
        if root is None:
            return None
        return _find_child_dir(root, "hak") or (root / "hak")

    def resolve_modules_dir(self) -> Path | None:
        root = self._nwn2_data_root()
        if root is None:
            return None
        return _find_child_dir(root, "modules") or (root / "modules")

    @property
    def custom_routing_rules(self) -> list[CustomRule]:
        base = self._nwn2_rel()
        base_str = base.as_posix()
        hak_dest = (base / "hak").as_posix()
        modules_dest = (base / "modules").as_posix()
        return [
            CustomRule(
                rule_id="neverwinter_nights_2:hak_folder",
                dest=base_str,
                folders=["hak"],
                flatten=True,
                to_prefix=True,
            ),
            CustomRule(
                rule_id="neverwinter_nights_2:hak_ext",
                dest=hak_dest,
                extensions=[".hak"],
                flatten=True,
                to_prefix=True,
            ),
            CustomRule(
                rule_id="neverwinter_nights_2:modules_folder",
                dest=base_str,
                folders=["modules"],
                flatten=True,
                to_prefix=True,
            ),
            CustomRule(
                rule_id="neverwinter_nights_2:modules_ext",
                dest=modules_dest,
                extensions=[".mod"],
                flatten=True,
                to_prefix=True,
            ),
        ]

    def get_instance_write_targets(self) -> list[tuple[str, Path | None]]:
        return [
            ("mod data", self.resolve_override_dir()),
            ("hak", self.resolve_hak_dir()),
            ("modules", self.resolve_modules_dir()),
            ("root deployment", self.get_root_deploy_path()),
            ("manual saves", self.get_save_path_override()),
            *self.get_hardlink_deploy_targets(),
        ]

    def get_game_path(self) -> Path | None:
        return self._game_path

    def get_mod_data_path(self) -> Path | None:
        # Never return the whole Documents/Neverwinter Nights 2 root; override/
        # is Core-managed while hak/ and modules/ route individually.
        return self.resolve_override_dir()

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
                "(Documents/Neverwinter Nights 2 lives inside the prefix)."
            )
        return errors

    def _require_prefix_and_override(self, action: str) -> tuple[Path, Path]:
        if self._prefix_path is None:
            raise RuntimeError(
                f"Cannot {action} {self.name}: no Proton prefix is configured "
                "(Documents/Neverwinter Nights 2 lives inside the prefix)."
            )
        prefix_root = normalize_prefix_path(self._prefix_path)
        override_dir = self.resolve_override_dir()
        assert override_dir is not None
        return prefix_root, override_dir

    def deploy(
        self,
        log_fn=None,
        mode: LinkMode = LinkMode.SYMLINK,
        profile: str = "default",
        progress_fn=None,
    ) -> None:
        prefix_root, override_dir = self._require_prefix_and_override("deploy")
        deploy_managed_data_dir(
            self,
            override_dir,
            log_fn=log_fn,
            mode=mode,
            profile=profile,
            progress_fn=progress_fn,
            prefix_root=prefix_root,
        )

    def restore(self, log_fn=None, progress_fn=None) -> None:
        del progress_fn
        prefix_root, override_dir = self._require_prefix_and_override("restore")
        restore_managed_data_dir(
            self,
            override_dir,
            log_fn=log_fn,
            prefix_root=prefix_root,
        )
