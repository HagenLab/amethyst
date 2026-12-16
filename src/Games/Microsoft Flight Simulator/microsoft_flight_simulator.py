"""Game handler for Microsoft Flight Simulator (Steam 1250410).

Reads ``InstalledPackagesPath`` from ``UserCfg.opt`` inside the Proton prefix
at deploy/restore time and targets ``<InstalledPackagesPath>/Community``.
"""

from __future__ import annotations

import re
from pathlib import Path

from Games.base_game import BaseGame
from Utils.config_paths import get_profiles_dir
from Utils.deployment import (
    LinkMode,
    deploy_managed_data_dir,
    restore_managed_data_dir,
)
from Utils.wine.health import wine_path_to_posix
from Utils.wine.prefix import normalize_prefix_path, prefix_user_folder

_PROFILES_DIR = get_profiles_dir()
_INSTALLED_PACKAGES_RE = re.compile(
    r"^\s*InstalledPackagesPath(?:\s*=\s*|\s+)(.+?)\s*$",
    re.IGNORECASE,
)


def _walk_case_insensitive(base: Path, parts: list[str]) -> Path:
    """Resolve existing path segments case-insensitively under *base*."""
    current = base
    for index, part in enumerate(parts):
        exact = current / part
        if exact.exists():
            current = exact
            continue
        try:
            match = next(
                p for p in current.iterdir()
                if p.name.casefold() == part.casefold()
            )
            current = match
        except (OSError, StopIteration):
            for rest in parts[index:]:
                current = current / rest
            break
    return current


def parse_installed_packages_path(text: str, *, config_path: Path | None = None) -> str:
    """Extract ``InstalledPackagesPath`` from ``UserCfg.opt`` contents."""
    for line in text.splitlines():
        match = _INSTALLED_PACKAGES_RE.match(line)
        if not match:
            continue
        raw = match.group(1).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1].strip()
        if raw:
            return raw
    where = f" ({config_path})" if config_path is not None else ""
    raise RuntimeError(
        f"Microsoft Flight Simulator UserCfg.opt{where} does not contain a "
        "non-empty InstalledPackagesPath entry."
    )


def find_user_cfg(prefix_path: Path) -> Path:
    """Locate ``UserCfg.opt`` inside a Proton/Wine prefix or fail clearly."""
    pfx = normalize_prefix_path(Path(prefix_path))
    appdata = prefix_user_folder(pfx, "appdata")
    localappdata = prefix_user_folder(pfx, "localappdata")

    candidates: list[Path] = [
        _walk_case_insensitive(appdata, ["Microsoft Flight Simulator", "UserCfg.opt"]),
        _walk_case_insensitive(
            localappdata,
            ["Packages", "Microsoft.FlightSimulator_8wekyb3d8bbwe", "LocalCache", "UserCfg.opt"],
        ),
    ]
    packages_dir = _walk_case_insensitive(localappdata, ["Packages"])
    if packages_dir.is_dir():
        try:
            for pkg in sorted(packages_dir.iterdir()):
                if pkg.is_dir() and pkg.name.casefold().startswith("microsoft.flightsimulator"):
                    cand = _walk_case_insensitive(pkg, ["LocalCache", "UserCfg.opt"])
                    if cand not in candidates:
                        candidates.append(cand)
        except OSError:
            pass

    for candidate in candidates:
        if candidate.is_file():
            return candidate
        if candidate.exists():
            raise RuntimeError(
                f"Microsoft Flight Simulator UserCfg.opt is not a readable file: {candidate}"
            )

    searched = ", ".join(str(c) for c in candidates)
    raise RuntimeError(
        "Microsoft Flight Simulator UserCfg.opt was not found inside the Proton "
        f"prefix (searched: {searched}). Launch the game once to generate "
        "UserCfg.opt and choose an InstalledPackagesPath."
    )


def resolve_installed_packages_path(prefix_path: Path, raw_path: str) -> Path:
    """Translate ``InstalledPackagesPath`` from ``UserCfg.opt`` to a host Path."""
    pfx = normalize_prefix_path(Path(prefix_path))
    cleaned = raw_path.strip()
    if len(cleaned) >= 2 and cleaned[1] == ":":
        drive = cleaned[0].lower()
        rest_parts = [p for p in cleaned[2:].replace("\\", "/").split("/") if p not in ("", ".")]
        if ".." in rest_parts:
            raise RuntimeError(
                f"InstalledPackagesPath {raw_path!r} in UserCfg.opt contains '..'."
            )
        mapped = wine_path_to_posix(pfx, cleaned)
        if mapped is not None:
            drive_link = pfx / "dosdevices" / f"{drive}:"
            try:
                drive_root = drive_link.resolve()
                return _walk_case_insensitive(drive_root, rest_parts)
            except OSError:
                return mapped
        c_link = pfx / "dosdevices" / "c:"
        if drive == "c" and not c_link.exists() and not c_link.is_symlink() and (pfx / "drive_c").is_dir():
            return _walk_case_insensitive(pfx / "drive_c", rest_parts)
        raise RuntimeError(
            f"Cannot resolve Microsoft Flight Simulator InstalledPackagesPath {raw_path!r}: "
            f"drive {drive.upper()}: is not mapped in {pfx / 'dosdevices'}."
        )
    if cleaned.startswith("/"):
        return Path(cleaned)
    raise RuntimeError(
        f"Microsoft Flight Simulator InstalledPackagesPath {raw_path!r} in "
        "UserCfg.opt is not an absolute path."
    )


def resolve_community_dir_from_prefix(prefix_path: Path) -> Path:
    """Read ``UserCfg.opt`` in *prefix_path* and return ``<InstalledPackagesPath>/Community``."""
    cfg_path = find_user_cfg(prefix_path)
    try:
        text = cfg_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"Could not read Microsoft Flight Simulator UserCfg.opt ({cfg_path}): {exc}"
        ) from exc
    raw_packages = parse_installed_packages_path(text, config_path=cfg_path)
    packages_dir = resolve_installed_packages_path(prefix_path, raw_packages)
    return _walk_case_insensitive(packages_dir, ["Community"])


class MicrosoftFlightSimulator(BaseGame):
    """Microsoft Flight Simulator handler reading UserCfg.opt at deploy time."""

    def __init__(self) -> None:
        self._game_path: Path | None = None
        self._prefix_path: Path | None = None
        self._deploy_mode: LinkMode = LinkMode.SYMLINK
        self._staging_path: Path | None = None
        self.load_paths()

    @property
    def name(self) -> str:
        return "Microsoft Flight Simulator"

    @property
    def game_id(self) -> str:
        return "microsoft_flight_simulator"

    @property
    def exe_name(self) -> str:
        return "FlightSimulator.exe"

    @property
    def steam_id(self) -> str:
        return "1250410"

    @property
    def nexus_game_domain(self) -> str:
        return "microsoftflightsimulator"

    @property
    def default_deploy_mode(self) -> str:
        return "symlink"

    @property
    def loot_sort_enabled(self) -> bool:
        return False

    @property
    def mod_folder_strip_prefixes(self) -> set[str]:
        return {"community"}

    @property
    def mod_install_as_is_if_no_match(self) -> bool:
        return True

    @property
    def mod_staging_requires_subdir(self) -> bool:
        return True

    @property
    def mod_staging_wrap_signals(self) -> tuple[set[str], set[str]]:
        return ({"manifest.json"}, set())

    @property
    def mod_staging_already_structured_markers(self) -> set[str]:
        return {"manifest.json"}

    def get_game_path(self) -> Path | None:
        return self._game_path

    def resolve_community_dir(self) -> Path:
        """Resolve ``<InstalledPackagesPath>/Community`` from ``UserCfg.opt``."""
        if self._prefix_path is None:
            raise RuntimeError(
                f"Cannot resolve {self.name} Community folder: no Proton prefix "
                "is configured (UserCfg.opt lives inside the prefix)."
            )
        return resolve_community_dir_from_prefix(self._prefix_path)

    def get_mod_data_path(self) -> Path | None:
        if self._prefix_path is None:
            return None
        try:
            return self.resolve_community_dir()
        except RuntimeError:
            return None

    def get_mod_staging_path(self) -> Path:
        if self._staging_path is not None:
            return self._staging_path / "mods"
        return _PROFILES_DIR / self.name / "mods"

    def get_hardlink_deploy_targets(self) -> list[tuple[str, Path | None]]:
        return [("Community folder", self.get_mod_data_path())]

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
        try:
            self.resolve_community_dir()
        except RuntimeError as exc:
            errors.append(str(exc))
        return errors

    def deploy(
        self,
        log_fn=None,
        mode: LinkMode = LinkMode.SYMLINK,
        profile: str = "default",
        progress_fn=None,
    ) -> None:
        community_dir = self.resolve_community_dir()
        deploy_managed_data_dir(
            self,
            community_dir,
            log_fn=log_fn,
            mode=mode,
            profile=profile,
            progress_fn=progress_fn,
        )

    def restore(self, log_fn=None, progress_fn=None) -> None:
        del progress_fn
        community_dir = self.resolve_community_dir()
        restore_managed_data_dir(self, community_dir, log_fn=log_fn)
