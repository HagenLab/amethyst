from __future__ import annotations

from pathlib import Path

from .jobs import JobError


def _visible(step, flags, context):
    from Utils.fomod.installer import evaluate_dependency

    installed, active, loose = context
    return (step.visible_condition is None or evaluate_dependency(
        step.visible_condition, flags, installed, active,
        version_pass=True, loose_files=loose))


def _norm_dest(value: str) -> str:
    # Drop empty and "." components so "./vampire/hud.xml", "vampire//hud.xml"
    # and "vampire/./hud.xml" all match the staging-relative "vampire/hud.xml"
    # (mirrors the copier's _normalise_relative_install_path component handling).
    parts = [p for p in str(value).replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts).lower()


def _effective_dest_path(raw_dest, source, is_folder) -> str:
    """Mod-root-relative path a FOMOD file/folder instruction actually installs
    to: a file destination that is empty or ends in a separator installs as
    <destination>/<source basename> (copier behaviour); a folder destination
    is used as-is (empty means the mod root)."""
    raw = str(raw_dest or "")
    path = _norm_dest(raw)
    if is_folder:
        return path
    if not path or raw.replace("\\", "/").endswith("/"):
        base = _norm_dest(str(source or "")).rsplit("/", 1)[-1]
        if base:
            return f"{path}/{base}" if path else base
    return path


def destination_conflicts(destinations, owners) -> dict:
    """Overlap between one FOMOD option's destinations and installed mods' files (#28).

    *destinations*: ``[{"path": str, "folder": bool}]`` (mod-root-relative);
    *owners*: ``{normalized rel path: {mod folder names}}`` for enabled mods in
    the profile staging tree. A file destination conflicts on an exact path
    match; a folder destination conflicts on any owner file at or under it.
    Returns ``{"mods": [...], "file_count": int, "files": [...≤20]}``."""
    mods: set[str] = set()
    files: list[str] = []
    count = 0
    for dest in destinations or []:
        path = _effective_dest_path(
            dest.get("path"), dest.get("source"), bool(dest.get("folder")))
        if dest.get("folder"):
            # An empty folder destination copies into the mod root, so it
            # overlaps the whole owner tree.
            hits = sorted(owners) if not path else sorted(
                p for p in owners if p == path or p.startswith(path + "/"))
        else:
            if not path:
                continue
            hits = [path] if path in owners else []
        for hit in hits:
            count += 1
            if len(files) < 20:
                files.append(hit)
            mods.update(owners.get(hit) or ())
    return {"mods": sorted(mods), "file_count": count, "files": sorted(files)}


def staging_file_owners(game, profile_dir, exclude_mod=None) -> dict:
    """Map normalized mod-root-relative file paths to owning enabled mods (#28).

    Walks the profile staging tree once. Enabled mods come from the profile
    modlist (`+`/`*` entries); without a readable modlist every staging folder
    counts as installed. *exclude_mod* (the mod being installed/reinstalled)
    is skipped so a mod never conflicts with its own previous files. Any
    failure degrades to ``{}``: conflict reporting must never break inspect."""
    try:
        from Utils.mods.copy import resolve_target_staging
        from Utils.mods.modlist import read_modlist

        staging_root = Path(resolve_target_staging(game, profile_dir))
        if not staging_root.is_dir():
            return {}
        # read_modlist returns [] (no raise) when modlist.txt is absent, which
        # would read as "no mods enabled"; only a present file defines the
        # enabled set (a readable empty file legitimately enables none).
        enabled = None
        modlist_path = Path(profile_dir) / "modlist.txt"
        if modlist_path.is_file():
            try:
                enabled = {e.name.casefold() for e in read_modlist(modlist_path)
                           if e.enabled and not e.is_separator}
            except Exception:
                enabled = None
        exclude = str(exclude_mod or "").casefold()
        owners: dict[str, set[str]] = {}
        for folder in staging_root.iterdir():
            if not folder.is_dir() or folder.name.casefold() == exclude:
                continue
            if enabled is not None and folder.name.casefold() not in enabled:
                continue
            for path in folder.rglob("*"):
                if path.is_file():
                    rel = _norm_dest(path.relative_to(folder).as_posix())
                    if rel:
                        owners.setdefault(rel, set()).add(folder.name)
        return owners
    except Exception:
        return {}


def _default_conflicts_from_resolve(config, defaults, context, owners) -> bool:
    """True when the file list installed under the default selections overlaps
    an enabled mod. Uses resolve_files so required files, conditional installs
    and alwaysInstall/installIfUsable files count too, not just files of
    selected plugins; resolve_files itself skips steps hidden under the
    defaults' flag replay, preserving the hidden-step exclusion. Any failure
    degrades to False (the caller keeps its selection-based result)."""
    if not owners:
        return False
    try:
        from Utils.fomod.installer import resolve_files

        files = resolve_files(config, defaults, *context)
    except Exception:
        return False
    for src, dst, is_folder in files:
        dest = {"path": dst, "folder": bool(is_folder), "source": src}
        if destination_conflicts([dest], owners)["file_count"]:
            return True
    return False


def describe_choices(prepared):
    from Utils.fomod.installer import (
        describe_dependency, get_default_install_selections,
        get_default_selections, resolve_plugin_type, update_flags,
    )

    config = prepared.fomod_config
    context = prepared.fomod_context
    installed, active, loose = context
    defaults = get_default_install_selections(config, *context)
    # Deterministic conflict surface (#28): per-option destinations plus the
    # files/mods they would land on in this profile's staging tree, so a client
    # can prompt instead of silently installing conflicting defaults.
    owners = {}
    try:
        owners = staging_file_owners(
            prepared.game, prepared.profile_dir,
            exclude_mod=getattr(prepared, "mod_name", None))
    except Exception:
        owners = {}
    flags = {}
    steps = []
    default_conflicts = False
    for index, step in enumerate(config.steps):
        visible = _visible(step, flags, context)
        selected = get_default_selections(
            step, flags, installed, active, loose)
        groups = []
        for group in step.groups:
            options = []
            for plugin in group.plugins:
                destinations = [{
                    "path": _effective_dest_path(
                        fi.destination_path, fi.source_path, fi.is_folder),
                    "folder": bool(fi.is_folder),
                    "source": _norm_dest(fi.source_path),
                } for fi in plugin.files]
                conflicts = destination_conflicts(destinations, owners)
                # Only visible steps can be prompted about; a hidden step's
                # defaults never install, so they must not trip the prompt.
                if visible and conflicts["file_count"] and plugin.name in selected.get(group.name, []):
                    default_conflicts = True
                options.append({
                    "name": plugin.name,
                    "description": plugin.description,
                    "type_by_default": resolve_plugin_type(
                        plugin, flags, installed, active, loose),
                    "destinations": destinations,
                    "conflicts": conflicts,
                })
            groups.append({
                "name": group.name,
                "label": group.display_name or group.name,
                "type": group.group_type,
                "default_selected": selected.get(group.name, []),
                "options": options,
            })
        steps.append({
            "index": str(index),
            "name": step.name,
            "visible_by_default": visible,
            "visibility_condition": (describe_dependency(step.visible_condition)
                                     if step.visible_condition else None),
            "groups": groups,
        })
        if visible:
            flags = update_flags(step, defaults[str(index)], flags)
    if not default_conflicts:
        default_conflicts = _default_conflicts_from_resolve(
            config, defaults, context, owners)
    result = {"defaults": defaults, "steps": steps,
              "default_conflicts": default_conflicts}
    saved = getattr(prepared, "saved_fomod_selections", None)
    if saved:
        result["saved_selections"] = saved
    return result


def validate_choices(prepared, selections):
    from Utils.fomod.installer import (
        resolve_plugin_type, update_flags, validate_selections,
    )

    config = prepared.fomod_config
    installed, active, loose = prepared.fomod_context
    valid_steps = {str(index) for index in range(len(config.steps))}
    unknown_steps = sorted(set(selections) - valid_steps)
    if unknown_steps:
        raise JobError("installer_selection_invalid",
                       "The FOMOD selection contains unknown steps.",
                       {"steps": unknown_steps})
    flags = {}
    for index, step in enumerate(config.steps):
        key = str(index)
        visible = _visible(step, flags, prepared.fomod_context)
        selected = selections.get(key)
        if not visible:
            if selected is not None:
                raise JobError("installer_selection_invalid",
                               "The FOMOD selection includes a hidden step.",
                               {"step": key, "name": step.name})
            continue
        if selected is None:
            raise JobError("installer_selection_invalid",
                           "The FOMOD selection omits a visible step.",
                           {"step": key, "name": step.name})
        groups = {group.name: group for group in step.groups}
        if set(selected) != set(groups):
            raise JobError("installer_selection_invalid",
                           "The FOMOD selection must include every visible group.",
                           {"step": key, "missing": sorted(set(groups) - set(selected)),
                            "unknown": sorted(set(selected) - set(groups))})
        for group in step.groups:
            names = selected[group.name]
            if len(names) != len(set(names)):
                raise JobError("installer_selection_invalid",
                               "The FOMOD selection repeats an option.",
                               {"step": key, "group": group.name})
            available = {plugin.name: plugin for plugin in group.plugins}
            unknown = [name for name in names if name not in available]
            if unknown:
                raise JobError("installer_selection_invalid",
                               "The FOMOD selection contains unknown options.",
                               {"step": key, "group": group.name,
                                "unknown": unknown})
            if group.group_type == "SelectAll":
                if set(names) != set(available):
                    raise JobError("installer_selection_invalid",
                                   "Every SelectAll option must be included.",
                                   {"step": key, "group": group.name})
                continue
            types = {name: resolve_plugin_type(plugin, flags, installed, active, loose)
                     for name, plugin in available.items()}
            unusable = [name for name in names if types[name] == "NotUsable"]
            if unusable:
                raise JobError("installer_selection_invalid",
                               "The selected FOMOD options are unavailable.",
                               {"step": key, "group": group.name,
                                "options": unusable})
            required = [name for name, kind in types.items() if kind == "Required"]
            if any(name not in names for name in required):
                raise JobError("installer_selection_invalid",
                               "Required FOMOD options must be selected.",
                               {"step": key, "group": group.name,
                                "required": required})
        errors = validate_selections(step, selected, flags, installed, active, loose)
        if errors:
            raise JobError("installer_selection_invalid",
                           "The FOMOD selection violates a group constraint.",
                           {"step": key, "errors": errors})
        flags = update_flags(step, selected, flags)
