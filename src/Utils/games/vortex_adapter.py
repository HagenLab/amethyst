"""Runtime adapter: Vortex recording-shim manifest -> Amethyst custom game.

Manifests under ``vortex_manifests/`` are generated at build time by
``tools/vortex-shim/generate.js`` (Node, CI) from the pinned
Nexus-Mods/vortex-games extensions plus the pinned Nexus community
extensions in ``community-extensions.pin.json`` (all GPL-3; attribution is
carried in every manifest). No extension JavaScript is ever evaluated at runtime or on the
Steam Deck: this module only reads the committed declarative JSON and maps
it onto the generic custom-game definition accepted by
``games.custom.save.plan/start`` (see ``Utils.games.custom_definitions``).

Mapping (docs/vortex-bridge-survey.md section 4):
  registerGame.id/name          -> game_id / name
  executable()                  -> exe_name (+ .exe-style requiredFiles as alts)
  queryModPath() (relative)     -> mod_data_path (deploy_type standard),
                                   or deploy_type root when it is '.'/''
  queryModPath() (known folder) -> mod_data_base documents/appdata/
                                   localappdata/home + mod_data_path,
                                   resolved inside the game's Wine prefix
  queryModPath() (per platform) -> the win32 known folder as above, with
                                   the win32 executable only (Proton build;
                                   the native build's host folder and exe
                                   are not translated)
  details.steamAppId /
  environment.SteamAPPId        -> steam_id
  registerModType getPath()     -> vortex_mod_types {id: {dest}}
Everything whose logic lives in an opaque callback (installers, mod-type
test() predicates, load-order pages, version readers, mod paths that depend
on platform or on which folders exist, placeholder ``registerGameStub``
extensions, ...) is flagged bespoke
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
#: query_mod_path ``known_folder`` kinds the shim records; each is also a
#: custom-definition ``mod_data_base`` (Utils.wine.prefix.WINE_USER_FOLDERS).
KNOWN_FOLDER_BASES = ("documents", "appdata", "localappdata", "home")


class VortexAdapterError(ValueError):
    """Manifest cannot be turned into a generic custom-game definition."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _manifest_dirs() -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("AMETHYST_VORTEX_MANIFESTS")
    if env:
        dirs.append(Path(env))
    here = Path(__file__).resolve()
    # Beside the module (source tree). Installed layouts differ widely:
    # a Nix build puts the Python env in one store path and
    # share/amethyst/vortex_manifests under the package $out, which is
    # neither sys.prefix nor beside the module - but it IS an ancestor of
    # __file__ ($out/lib/python.../site-packages/Utils/games/...), so walk
    # every parent looking for share/amethyst/vortex_manifests under it.
    # The same walk finds Flatpak (/app/share/...) and AppImage (usr/share).
    dirs.append(here.parent / "vortex_manifests")
    for parent in here.parents:
        dirs.append(parent / "share" / "amethyst" / "vortex_manifests")
    dirs.append(Path(sys.prefix) / "share" / "amethyst" / "vortex_manifests")
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        dirs.append(Path(xdg_data) / "amethyst" / "vortex_manifests")
    for entry in os.environ.get("XDG_DATA_DIRS", "").split(os.pathsep):
        if entry:
            dirs.append(Path(entry) / "amethyst" / "vortex_manifests")
    dirs.append(Path("/usr/share/amethyst/vortex_manifests"))
    seen: set[Path] = set()
    unique = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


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


#: Executables every Xbox PC (Game Pass / Microsoft Store) game ships as its
#: launcher. Community extensions return them when the Xbox build is found
#: (recorded as alternates), but the name identifies no particular game, so
#: as an alternate it would let any Game Pass install (or Lutris/Bottles
#: entry) match this definition. Never offered as an exe alternate.
GENERIC_LAUNCHER_EXES = frozenset({"gamelaunchhelper.exe"})


def _is_template_placeholder(value) -> bool:
    """True for an unfinished extension-template path such as ``XXX.exe``.

    ChemBoy1's extension template marks every value still to be filled in
    as ``XXX``; an extension published with it (e.g. ``Binaries/Win32/
    XXX.exe``) has no real executable or folder to translate.
    """
    if not isinstance(value, str):
        return False
    return any(part.split(".", 1)[0] == "XXX"
               for part in value.replace("\\", "/").split("/"))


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


def _known_folder_mod_path(base, raw) -> tuple[str, str]:
    """Validate a recorded (known folder kind, relative path) pair.

    Returns ``(mod_data_base, mod_data_path)`` or raises
    :class:`VortexAdapterError` for an unknown kind, an unsafe/bare path, or
    a path that is the game's whole user-data folder.
    """
    if base not in KNOWN_FOLDER_BASES:
        raise VortexAdapterError("query_mod_path_bespoke", f"unknown known-folder kind {base!r}")
    # Same outer-whitespace strip validate_definition applies, so the
    # component count below sees the path that will be stored.
    mod_path = _relative_dest(raw.strip() if isinstance(raw, str) else raw)
    if not mod_path:
        raise VortexAdapterError(
            "query_mod_path_bespoke",
            f"queryModPath() is the bare {base} folder or unsafe "
            f"({raw!r}); refusing to deploy over a whole user folder",
        )
    parts = mod_path.split("/")
    # One component under Documents/AppData is the game's whole user-data
    # folder (saves, settings, logs), e.g. Neverwinter Nights 2's
    # Documents/Neverwinter Nights 2; so is Documents/My Games/<Game>, the
    # Windows convention for a game's user-data root (Galactic
    # Civilizations III's My Games/GalCiv3 holds Save/, prefs, Mods/ and
    # Factions/). Deploy would move it to <folder>_Core and Restore would
    # sweep files the game wrote meanwhile (new saves) to the overwrite folder.
    my_games = base == "documents" and len(parts) == 2 and parts[0].casefold() == "my games"
    if len(parts) == 1 or my_games:
        where = f"{base}/My Games" if my_games else base
        raise VortexAdapterError(
            "query_mod_path_whole_user_folder",
            f"queryModPath() is {base}/{mod_path}, a single folder directly "
            f"under {where}: the game's whole user-data folder (saves, "
            "settings), not a dedicated mods folder; deploy would move it to "
            f"{parts[-1]}_Core and restore would move saves written while deployed "
            "to the overwrite folder",
        )
    return base, mod_path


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
    if _is_template_placeholder(exe):
        raise VortexAdapterError(
            "executable_placeholder",
            f"executable() returns the extension template placeholder {exe!r}; the "
            "upstream extension was published unfinished (no real executable to match)",
        )

    qmp = game.get("query_mod_path") or {}
    mod_data_base = "game"
    # Executables of a native build whose mods live outside any prefix;
    # never offered as alternates (see platform_known_folder below).
    native_exes: set[str] = set()
    proton_only = False
    if qmp.get("status") == "known_folder":
        # The shim proved the path is one Windows user folder plus a
        # relative remainder in every probe scenario; map the folder kind
        # 1:1 onto mod_data_base (resolved inside the game's prefix).
        mod_data_base, mod_path = _known_folder_mod_path(qmp.get("base"), qmp.get("value"))
    elif qmp.get("status") == "platform_known_folder":
        # The folder depends only on process.platform (Factorio: Linux
        # ~/.factorio/mods, Windows AppData/Factorio/mods). Only the win32
        # answer lives in a Windows user folder a Proton/Wine prefix has;
        # the native Linux one is the host's own home, which custom
        # definitions never deploy into (a shared definition could then
        # target any host dotfolder). So the definition is the Windows
        # build's: its win32 executable is the only exe, and the native
        # executable is dropped, so a native install is not detected as
        # this game rather than deployed into a prefix it never reads.
        platforms = qmp.get("platforms") or {}
        win = platforms.get("win32") or {}
        exe_platforms = (game.get("executable") or {}).get("platforms") or {}
        win_exes = [str(e).replace("\\", "/") for e in exe_platforms.get("win32") or []]
        if len(win_exes) != 1 or not win_exes[0].lower().endswith(".exe") or not _relative_dest(win_exes[0]):
            raise VortexAdapterError(
                "query_mod_path_bespoke",
                "queryModPath() depends on the platform, and no single recorded win32 "
                f"executable identifies the Windows build (win32 executables: {win_exes})",
            )
        mod_data_base, mod_path = _known_folder_mod_path(win.get("base"), win.get("value"))
        exe = win_exes[0]
        proton_only = True
        for plat, exes in exe_platforms.items():
            if plat != "win32":
                native_exes.update(str(e).replace("\\", "/") for e in exes or [])
        native_exes.discard(exe)
        others = ", ".join(
            f"{plat}: {spec.get('base')}:{spec.get('value')}"
            for plat, spec in sorted(platforms.items()) if plat != "win32" and isinstance(spec, dict))
        warnings.append(
            f"proton_only:{mod_data_base}/{mod_path} (queryModPath() depends on the platform; "
            f"the definition follows the Windows build {exe} run through Proton; the native "
            f"build's host folder ({others or 'none recorded'}) is not translated, and its "
            f"executable ({', '.join(sorted(native_exes)) or 'none recorded'}) is not matched)"
        )
    elif qmp.get("status") != "recorded" or qmp.get("value") is None:
        recorded = [b.get("detail") for b in bespoke
                    if b.get("kind") == "query_mod_path" and b.get("detail")]
        raise VortexAdapterError(
            "query_mod_path_bespoke",
            "queryModPath() is opaque or not one known folder"
            + (f": {recorded[0]}" if recorded else ""),
        )
    else:
        mod_path = _relative_dest(qmp["value"])
        if mod_path is None:
            raise VortexAdapterError("query_mod_path_bespoke", f"unsafe mod path {qmp['value']!r}")

    # Nexus domain: prefer the extension's own details.nexusPageId when it
    # is a domain string (fallout4vr -> fallout4, falloutnv -> newvegas,
    # skyrimse -> skyrimspecialedition); only fall back to assuming the
    # Vortex game id equals the Nexus slug when it is absent.
    nexus_page_id = (game.get("details") or {}).get("nexusPageId")
    if isinstance(nexus_page_id, str) and nexus_page_id.strip():
        nexus_domain = nexus_page_id.strip()
    else:
        nexus_domain = game_id
        warnings.append(
            "nexus_domain_assumed_from_game_id: manifest records no nexusPageId; "
            "verify against the Nexus slug (e.g. skyrimse -> skyrimspecialedition)"
        )

    definition: dict = {
        "name": (game.get("name") or game_id).strip(),
        "game_id": game_id,
        "exe_name": exe.replace("\\", "/"),
        "nexus_game_domain": nexus_domain,
    }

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
    if game.get("merge_mods") is False and definition.get("deploy_type") != "ue5":
        # Vortex mergeMods=false: each mod gets its own destination folder
        # named after the staged mod (Vortex's versionless mod id).
        definition["mod_folder_per_mod"] = True
    if mod_data_base != "game":
        definition["mod_data_base"] = mod_data_base
        warnings.append(
            f"mod_data_in_prefix:{mod_data_base}/{mod_path} "
            "(deploys inside the game's Proton/Wine prefix; a prefix must be configured)"
        )

    # Alternative executables: recorded probe variants first (Steam/GOG/
    # Epic exe picked by statSync, or the other platform's exe), then any
    # other required files that are themselves executables.
    alts: list[str] = []
    for alt in (game.get("executable") or {}).get("alternates") or []:
        alt = str(alt).replace("\\", "/")
        if alt.rsplit("/", 1)[-1].casefold() in GENERIC_LAUNCHER_EXES or _is_template_placeholder(alt):
            warnings.append(f"exe_alt_skipped:{alt} (shared launcher or template placeholder, not game-specific)")
            continue
        if (alt != definition["exe_name"] and alt not in native_exes
                and _relative_dest(alt) and alt not in alts):
            alts.append(alt)
    for req in game.get("required_files") or []:
        req = str(req).replace("\\", "/")
        if req != definition["exe_name"] and req.lower().endswith((".exe", ".x86_64", ".bin.x86_64")):
            if proton_only and not req.lower().endswith(".exe"):
                continue
            if _relative_dest(req) is not None and req not in alts and req not in native_exes:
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
        if dest is not None and _is_template_placeholder(dest):
            warnings.append(f"mod_type_skipped:{type_id} (template placeholder destination {dest})")
            continue
        if dest is None:
            warnings.append(f"mod_type_skipped:{type_id} (no declarative destination)")
            continue
        vortex_mod_types[type_id] = {"dest": dest}
    if vortex_mod_types:
        definition["vortex_mod_types"] = vortex_mod_types

    handler = _BESPOKE_HANDLERS.get(game_id)
    if handler is not None:
        handler(definition, warnings)

    for item in bespoke:
        warnings.append(f"bespoke:{item.get('kind')}")

    try:
        validated = validate_definition(definition)
    except (ValueError, TypeError) as exc:
        raise VortexAdapterError("invalid_definition", str(exc)) from exc
    return {"definition": validated, "warnings": warnings, "bespoke": bespoke}


# --- Bloodlines (vampirebloodlines) Caine / Unofficial Patch routing --------
# Derived from the GPL-3 Vortex extension ``game-vtmbloodlines`` (Nexus-Mods/
# vortex-games, Black Tree Gaming Ltd.): its ``vtmb-up-modtype`` test() is
# "the Unofficial_Patch folder in the game dir is non-empty" (``isUPModType``)
# and its getPath() is ``<game>/Unofficial_Patch``. That predicate is reused
# here as the ``exists_path`` condition (also honoured when the UP mod is
# only staged, not yet deployed). Attribution: GPL-3.0-only, see LICENSE and
# the manifest's ``attribution`` block.
_VTMB_SOURCE_DIRS = (
    "shaders", "materials", "models", "maps", "sound", "scripts", "python",
    "particles", "resource", "cfg", "dlg",
)


def _vtmb_routing_rules() -> list[dict]:
    up = "Unofficial_Patch"
    return [
        # Archives already rooted at the game root deploy relative to it,
        # not nested under Vampire/ (the standard mod_data_path). Vampire/
        # itself is deliberately absent: those files go through the
        # standard deploy (top segment stripped at install time via
        # mod_folder_strip_prefixes) so they stay out of the Vampire_Core
        # vanilla backup and Restore removes them cleanly.
        {"rule_id": "vtmb-root-folders", "dest": "",
         "folders": [up, "Patch_Extras", "Docs"]},
        # Caine layout (b): bin/loader/... (+ bin/SDL3.dll) at the archive
        # root. A root-level Bin/ archive lands here too (Bin/... relative
        # to the game root when UP is absent).
        {"rule_id": "vtmb-bin", "dest": "", "folders": ["bin"], "flatten": True,
         "dest_if_exists": up, "exists_path": up},
        # Caine layout (a): loader/<name>.vtm (+ companions in loader/).
        {"rule_id": "vtmb-loader", "dest": "Bin", "folders": ["loader"],
         "flatten": True,
         "dest_if_exists": f"{up}/bin", "exists_path": up},
        {"rule_id": "vtmb-licenses", "dest": "Bin", "folders": ["*-licenses"],
         "dest_if_exists": f"{up}/bin", "exists_path": up},
        # Caine layout (c): Source-engine content dirs go to the UP folder
        # when the Unofficial Patch is present (exists_only: the rule is
        # inactive otherwise, so files fall through to the standard
        # Vampire/ deploy and its Core/Restore lifecycle instead of being
        # custom-routed into Vampire/ before move_to_core).
        {"rule_id": "vtmb-source-dirs", "dest": "Vampire",
         "folders": list(_VTMB_SOURCE_DIRS), "exists_only": True,
         "dest_if_exists": up, "exists_path": up},
        # Loose game-root files shipped by root-level archives.
        {"rule_id": "vtmb-root-files", "dest": "", "flatten": True,
         "filenames": ["Vampire.exe", "Vampire.exe.12", "Vampire-loader.txt",
                       "Version.inf"]},
    ]


def _vtmb_handler(definition: dict, warnings: list[str]) -> None:
    if "vtmb-up-modtype" not in definition.get("vortex_mod_types", {}):
        return
    definition["custom_routing_rules"] = _vtmb_routing_rules()
    # Root-level archives ship a Vampire/ top folder; stripping it at
    # install time stages those files for the standard Vampire/ deploy
    # (correct Core backup / Restore lifecycle) instead of nesting
    # them under Vampire/Vampire or custom-routing into Vampire/.
    definition["mod_folder_strip_prefixes"] = ["Vampire"]
    warnings.append(
        "vtmb_up_routing: Caine/UP layouts routed via custom_routing_rules "
        "(conditional on a non-empty Unofficial_Patch in the game folder "
        "or active staging, reusing the GPL-3 Vortex vtmb-up-modtype "
        "test() logic)"
    )


# --- Deus Ex (deusex) installers --------------------------------------------
# Port of the four registerInstaller() entries of the GPL-3 Nexus community
# extension game-deusex (ChemBoy1; ChemGuy1611/ChemBoy1-Vortex-Games, pinned
# in tools/vortex-shim/community-extensions.pin.json; Nexus site mod 1462).
# Vortex tries them in priority order; the first whose test() matches wins:
#   25 deusex-mod       a "Community Update" folder anywhere: drop its
#                       parents, deploy to the game root
#   27 deusex-root      a System/Maps/Textures/Sounds/Music/Save/GOTY_1
#                       folder anywhere: drop its parents, game root
#   29 deusex-launcher  deusex.exe (Kentie's Deus Exe: deusex.exe +
#                       DeusExe.u): that folder's files -> System/
#   49 deusex-binaries  *.exe/.dll/.asi/.addon64 or engine.dll, d3d9.dll,
#                       deusexechelonrenderer.dll, rtx.conf: that folder's
#                       files -> System/
#   fallback            Vortex's default installer: as-is to the game root
# Here 25/27 become required top-level folders with auto-strip, 29/49 an
# auto-strip to a binary file type plus a loose-only install rule that drags
# the whole (stripped) mod root into System/, and the fallback is
# install-as-is. Attribution: GPL-3.0-only, see LICENSE and the manifest's
# ``attribution`` block. Deliberately not ported: setup()'s automatic
# download of Deus Exe from kentie.net (not a Nexus file; install it as a
# normal mod archive if wanted - it routes to System/ via deusex-binaries),
# the ModDB browser page, and the Windows-only Documents config/save paths.
_DEUSEX_GAME_FOLDERS = (
    "Community Update",
    "System", "Maps", "Textures", "Sounds", "Music", "Save", "GOTY_1",
)
_DEUSEX_BINARY_EXTS = (".exe", ".dll", ".asi", ".addon64")
_DEUSEX_BINARY_FILES = ("engine.dll", "deusexechelonrenderer.dll", "d3d9.dll", "rtx.conf")
# nexusmods.com/deusex (info.json contributes.games.deusex.nexusGameId 246).
_DEUSEX_NEXUS_DOMAIN = "deusex"


def _deusex_handler(definition: dict, warnings: list[str]) -> None:
    definition["nexus_game_domain"] = _DEUSEX_NEXUS_DOMAIN
    warnings[:] = [w for w in warnings if not w.startswith("nexus_domain_assumed_from_game_id")]
    definition["mod_required_top_level_folders"] = list(_DEUSEX_GAME_FOLDERS)
    definition["mod_auto_strip_until_required"] = True
    definition["mod_required_file_types"] = list(_DEUSEX_BINARY_EXTS)
    definition["mod_install_as_is_if_no_match"] = True
    definition["custom_install_rules"] = [
        # Claim game folders in place first (and pin their canonical
        # casing on a case-sensitive filesystem) so the binaries rule
        # below can never drag System/... into System/System/...
        {"rule_id": "deusex-game-folders", "dest": "",
         "folders": list(_DEUSEX_GAME_FOLDERS)},
        # deusex-launcher + deusex-binaries: a binary at the mod root
        # moves every remaining file of the mod into System/.
        {"rule_id": "deusex-binaries", "dest": "System",
         "extensions": list(_DEUSEX_BINARY_EXTS),
         "filenames": list(_DEUSEX_BINARY_FILES),
         "loose_only": True, "include_siblings": True},
    ]
    warnings.append(
        "deusex_installers: Vortex deusex-mod/root/launcher/binaries installers "
        "ported to required top-level folders + auto-strip and System/ install "
        "rules (GPL-3 community extension game-deusex by ChemBoy1)"
    )


# --- Palworld (palworld) UE5 project root + UE4SS routing --------------------
# Derived from the GPL-3 Vortex extension game-palworld (Black Tree Gaming
# Ltd. and Nexus Mods contributors; Nexus-Mods/game-palworld, pinned in
# tools/vortex-shim/community-extensions.pin.json; Nexus site mod 770). It
# deploys to the install root (queryModPath '.') and routes by mod type,
# whose recorded getPath() folders all sit under the UE project folder:
#   palworld-pak-modtype        Pal/Content/Paks/~mods     .pak/.utoc/.ucas
#   palworld-blueprint-modtype  Pal/Content/Paks/LogicMods paks under LogicMods/
#   palworld-lua-modtype-v2,
#   palworld-cpp-modtype        Pal/Binaries/Win64/ue4ss   UE4SS Mods/<name>/...
# Here that becomes Amethyst's ue5 deploy with mod_data_path = that project
# folder (the Oblivion Remastered / Hogwarts layout), so the recorded folders
# are rebased under it, and the extension's installers become routing rules:
#   palworld-ue4ss         loader dlls (dwmapi/xinput1_3) next to the game
#                          binary, everything else under ue4ss/
#   palworld-lua/cppmod    a Mods/ segment is kept from there; otherwise a
#                          <name>/Scripts|dlls/ folder lands in ue4ss/Mods/<name>
#   palworld-root-mod      archives rooted at Pal/ lose that segment on install
# Attribution: GPL-3.0-only, see LICENSE and the manifest's ``attribution``
# block. Deliberately not ported: setup()'s UE4SS / UnrealPakTool auto-
# download, the pak-inspection blueprint detection (Amethyst's UE5 deploy has
# its own LogicMods grouping), PalSchema's submodule renaming, and root mods
# that ship the install-level Engine/ or Resources/ folders.
_PALWORLD_MOD_TYPES = {
    "pak": "palworld-pak-modtype",
    "logicmods": "palworld-blueprint-modtype",
    "ue4ss": "palworld-lua-modtype-v2",
}
_PALWORLD_UE4SS_LOADERS = ("dwmapi.dll", "xinput1_3.dll")
_PALWORLD_PAK_EXTS = (".pak", ".utoc", ".ucas")
# nexusmods.com/palworld (the extension records no nexusPageId).
_PALWORLD_NEXUS_DOMAIN = "palworld"


def _palworld_handler(definition: dict, warnings: list[str]) -> None:
    mod_types = definition.get("vortex_mod_types", {})
    dests = {key: mod_types.get(type_id, {}).get("dest") for key, type_id in _PALWORLD_MOD_TYPES.items()}
    if not all(dests.values()):
        warnings.append("palworld_ue5_skipped: recorded pak/LogicMods/UE4SS mod-type folders missing")
        return
    project = dests["pak"].split("/", 1)[0]
    if not all(d.lower().startswith(project.lower() + "/") for d in dests.values()):
        warnings.append(f"palworld_ue5_skipped: recorded mod-type folders not all under {project}/")
        return

    def rel(dest: str) -> str:
        return dest[len(project) + 1:]

    pak, logicmods, ue4ss = rel(dests["pak"]), rel(dests["logicmods"]), rel(dests["ue4ss"])
    binaries = ue4ss.rsplit("/", 1)[0]
    ue4ss_mods = f"{ue4ss}/Mods"
    logicmods_parent, logicmods_name = logicmods.rsplit("/", 1)

    definition["nexus_game_domain"] = _PALWORLD_NEXUS_DOMAIN
    warnings[:] = [w for w in warnings if not w.startswith("nexus_domain_assumed_from_game_id")]
    definition["deploy_type"] = "ue5"
    definition["mod_data_path"] = project
    definition.pop("mod_install_prefix", None)
    # palworld-root-mod: archives rooted at the project folder.
    definition["mod_folder_strip_prefixes"] = [project]
    # Vortex-staged mods keep their mod type; rebase its dest to the
    # project root the ue5 deploy writes into.
    rebased = {}
    for type_id, spec in mod_types.items():
        dest = spec.get("dest", "")
        if dest.lower().startswith(project.lower() + "/"):
            rebased[type_id] = {"dest": rel(dest)}
        else:
            warnings.append(f"palworld_mod_type_outside_project:{type_id} ({dest or '.'})")
    definition["vortex_mod_types"] = rebased
    definition["custom_routing_rules"] = [
        # palworld-ue4ss: the proxy loader sits next to the game binary.
        {"rule_id": "palworld-ue4ss-loader", "dest": binaries,
         "filenames": list(_PALWORLD_UE4SS_LOADERS), "flatten": True},
        {"rule_id": "palworld-ue4ss", "dest": binaries,
         "folders": [ue4ss.rsplit("/", 1)[1]], "flatten": True},
        # palworld-blueprint-modtype before the pak rule.
        {"rule_id": "palworld-logicmods", "dest": logicmods_parent,
         "folders": [logicmods_name], "flatten": True},
        {"rule_id": "palworld-paks", "dest": pak,
         "extensions": list(_PALWORLD_PAK_EXTS), "flatten": True},
        # palworld-lua/cppmod-installer: keep the path from a Mods/ segment.
        {"rule_id": "palworld-ue4ss-mods", "dest": ue4ss,
         "folders": ["Mods"], "flatten": True,
         "exclude_extensions": list(_PALWORLD_PAK_EXTS)},
        # ... else <name>/Scripts|dlls/... -> ue4ss/Mods/<name>/...
        {"rule_id": "palworld-lua-scripts", "dest": ue4ss_mods,
         "folders": ["Scripts"], "include_siblings": True},
        {"rule_id": "palworld-cpp-dlls", "dest": ue4ss_mods,
         "folders": ["dlls"], "include_siblings": True},
        {"rule_id": "palworld-ue4ss-enabled", "dest": ue4ss_mods,
         "filenames": ["enabled.txt"], "include_siblings": True},
    ]
    warnings.append(
        f"palworld_ue5: ue5 deploy under {project}/ with the recorded pak/LogicMods/"
        "UE4SS folders and the Vortex palworld-ue4ss/lua/cppmod/root-mod installers "
        "ported to routing rules (GPL-3 extension Nexus-Mods/game-palworld)"
    )


_BESPOKE_HANDLERS = {
    "vampirebloodlines": _vtmb_handler,
    "deusex": _deusex_handler,
    "palworld": _palworld_handler,
}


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
