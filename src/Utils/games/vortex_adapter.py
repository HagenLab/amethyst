"""Runtime adapter: Vortex recording-shim manifest -> Amethyst custom game.

Manifests under ``vortex_manifests/`` are generated at build time by
``tools/vortex-shim/generate.js`` (Node, CI) from the pinned
Nexus-Mods/vortex-games extensions (GPL-3; attribution is carried in every
manifest). No extension JavaScript is ever evaluated at runtime or on the
Steam Deck: this module only reads the committed declarative JSON and maps
it onto the generic custom-game definition accepted by
``games.custom.save.plan/start`` (see ``Utils.games.custom_definitions``).

Mapping (docs/vortex-bridge-survey.md section 4):
  registerGame.id/name          -> game_id / name
  executable()                  -> exe_name (+ .exe-style requiredFiles as alts)
  queryModPath() (relative)     -> mod_data_path (deploy_type standard),
                                   or deploy_type root when it is '.'/''
  details.steamAppId /
  environment.SteamAPPId        -> steam_id
  registerModType getPath()     -> vortex_mod_types {id: {dest}}
Everything whose logic lives in an opaque callback (installers, mod-type
test() predicates, load-order pages, version readers, Documents-folder mod
paths, placeholder ``registerGameStub`` extensions, ...) is flagged bespoke
in the manifest and surfaced here as a warning; games that cannot be
expressed as a generic custom definition raise :class:`VortexAdapterError`
with a machine-readable ``reason`` instead of guessing.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from Utils.games.custom_definitions import validate_definition

MANIFEST_SCHEMA_VERSION = 1


class VortexAdapterError(ValueError):
    """Manifest cannot be turned into a generic custom-game definition."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _manifest_dirs() -> list[Path]:
    dirs = []
    env = os.environ.get("AMETHYST_VORTEX_MANIFESTS")
    if env:
        dirs.append(Path(env))
    dirs.append(Path(__file__).resolve().parent / "vortex_manifests")
    dirs.append(Path(sys.prefix) / "share" / "amethyst" / "vortex_manifests")
    dirs.append(Path("/usr/share/amethyst/vortex_manifests"))
    return dirs


def load_manifests_dir() -> Path:
    for candidate in _manifest_dirs():
        if (candidate / "index.json").is_file():
            return candidate
    raise VortexAdapterError(
        "manifests_not_found",
        f"no vortex_manifests/index.json under {[str(d) for d in _manifest_dirs()]}",
    )


def load_manifest(game_id: str) -> dict:
    path = load_manifests_dir() / f"{game_id}.json"
    if not path.is_file():
        raise VortexAdapterError("manifest_not_found", f"no manifest for game_id {game_id!r}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise VortexAdapterError(
            "manifest_schema_unsupported",
            f"{game_id}: schema_version {manifest.get('schema_version')!r}",
        )
    return manifest


def load_index() -> dict:
    return json.loads((load_manifests_dir() / "index.json").read_text(encoding="utf-8"))


def _relative_dest(value):
    """Return a definition-safe relative dest, or None if not expressible."""
    if value is None:
        return None
    value = str(value).replace("\\", "/")
    if value in ("", "."):
        return ""
    parts = [p for p in value.split("/") if p not in ("", ".")]
    if not parts or ".." in parts or value.startswith("/") or ":" in parts[0]:
        return None
    return "/".join(parts)


def manifest_to_definition(manifest: dict) -> dict:
    """Map one manifest to a validated custom-game definition.

    Returns ``{"definition": ..., "warnings": [...], "bespoke": [...]}``.
    Raises :class:`VortexAdapterError` (with ``.reason``) when the game
    cannot be expressed generically; callers should surface the bespoke
    list from the manifest for those games instead of inventing a mapping.
    """
    game = manifest.get("game") or {}
    game_id = game.get("id")
    bespoke = manifest.get("bespoke", [])
    warnings: list[str] = []

    if manifest.get("status") == "failed" or not game_id:
        raise VortexAdapterError("manifest_failed", "shim recording has no registered game")

    if game.get("stub_only"):
        raise VortexAdapterError(
            "stub_only_no_executable",
            "upstream extension is a registerGameStub placeholder (no executable)",
        )

    exe = (game.get("executable") or {}).get("value")
    if not exe or (game.get("executable") or {}).get("status") != "recorded":
        raise VortexAdapterError("executable_bespoke", "executable() was not declaratively recorded")

    qmp = game.get("query_mod_path") or {}
    if qmp.get("status") != "recorded" or qmp.get("value") is None:
        raise VortexAdapterError(
            "query_mod_path_bespoke",
            "queryModPath() is outside the game folder or opaque; "
            "generic standard/root deploy cannot express it",
        )
    mod_path = _relative_dest(qmp["value"])
    if mod_path is None:
        raise VortexAdapterError("query_mod_path_bespoke", f"unsafe mod path {qmp['value']!r}")

    definition: dict = {
        "name": (game.get("name") or game_id).strip(),
        "game_id": game_id,
        "exe_name": exe.replace("\\", "/"),
        "nexus_game_domain": game_id,
    }
    warnings.append(
        "nexus_domain_assumed_from_game_id: manifests record no Nexus domain; "
        "verify against the Nexus slug (e.g. skyrimse -> skyrimspecialedition)"
    )

    steam_ids = game.get("steam_app_ids") or []
    if steam_ids:
        definition["steam_id"] = str(steam_ids[0])
        if len(steam_ids) > 1:
            warnings.append(f"multiple_steam_app_ids_recorded:{','.join(map(str, steam_ids[1:]))}")
    gog_ids = game.get("gog_app_ids") or []
    if gog_ids:
        warnings.append(
            f"gog_app_id_unmapped:{','.join(map(str, gog_ids))} "
            "(custom definitions have no GOG id field)"
        )

    if mod_path in ("",):
        definition["deploy_type"] = "root"
    else:
        definition["deploy_type"] = "standard"
        definition["mod_data_path"] = mod_path

    # Alternative executables: other required files that are executables.
    alts = []
    for req in game.get("required_files") or []:
        req = str(req).replace("\\", "/")
        if req != definition["exe_name"] and req.lower().endswith((".exe", ".x86_64", ".bin.x86_64")):
            if _relative_dest(req) is not None:
                alts.append(req)
    if alts:
        definition["exe_name_alts"] = alts

    # Mod types with a recorded declarative destination only. Opaque
    # test() predicates are never translated (survey section 4); the dest
    # alone is what vortex_mod_types carries in a custom definition.
    vortex_mod_types = {}
    for mod_type in manifest.get("mod_types") or []:
        type_id = mod_type.get("id")
        if not type_id or mod_type.get("supported_for_game") is False:
            continue
        mpath = mod_type.get("path") or {}
        dest = _relative_dest(mpath.get("value")) if mpath.get("status") == "recorded" else None
        if dest is None:
            warnings.append(f"mod_type_skipped:{type_id} (no declarative destination)")
            continue
        vortex_mod_types[type_id] = {"dest": dest}
    if vortex_mod_types:
        definition["vortex_mod_types"] = vortex_mod_types

    for item in bespoke:
        warnings.append(f"bespoke:{item.get('kind')}")

    try:
        validated = validate_definition(definition)
    except (ValueError, TypeError) as exc:
        raise VortexAdapterError("invalid_definition", str(exc)) from exc
    return {"definition": validated, "warnings": warnings, "bespoke": bespoke}


def definition_for_game(game_id: str) -> dict:
    """Load the committed manifest for *game_id* and adapt it."""
    return manifest_to_definition(load_manifest(game_id))


def adaptable_game_ids() -> tuple[list[str], dict[str, str]]:
    """Return (adaptable ids, {skipped id: reason}) over all manifests."""
    ok: list[str] = []
    skipped: dict[str, str] = {}
    for entry in load_index().get("games", []):
        game_id = entry["game_id"]
        try:
            manifest_to_definition(load_manifest(game_id))
            ok.append(game_id)
        except VortexAdapterError as exc:
            skipped[game_id] = exc.reason
    return ok, skipped
