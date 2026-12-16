"""`mods.refresh.start`: re-read staged mod folders whose files changed outside Amethyst.

Amethyst catalogues a mod's files when one of its own operations writes them (install, create, version change,
archive packing), and deploy reads that catalogue, not the folder. A client that fills or edits a staged mod folder
itself, such as the Vortex Bridge's Vortex -> Amethyst migration hardlinking Vortex's staged files into mods it made
with `mods.create.start`, must say so; otherwise deploy keeps using the old file list and places nothing.

Each named mod is re-scanned from disk into the catalogue (only when its files differ). Every profile that uses it is
then reconciled, and its new plugins are added to their plugin lists, the same way a version change refreshes them.
"""
from __future__ import annotations

import copy

from .jobs import JobError

MAX_MODS = 256


def _selected(game, profile):
    selected = copy.copy(game)
    selected.set_active_profile_dir(profile)
    selected.load_paths(read_only=True)
    return selected


def refresh_runner(game, profile, mods):
    def run(log, progress):
        from Utils.deployment.locking import coordinated_game_mutation
        from Utils.filegraph.service import FileGraphService
        from .mod_properties import _context, _profiles
        from .mod_versions import _capture_plugins, _refresh

        with coordinated_game_mutation(game, "mods.refresh"):
            selected = _selected(game, profile)
            contexts = []
            with _profiles(selected, profile) as (records, errors):
                for mod in mods:
                    owner, owner_mod, folder, aliases, routing_errors = _context(
                        selected, profile, mod, records, errors)
                    if routing_errors:
                        raise JobError("mod_refresh_routing_unavailable", "Could not inspect every affected profile.",
                                       {"mod": mod, "profiles": routing_errors})
                    contexts.append({"requested_mod": mod, "target_profile": owner["path"], "target_mod": owner_mod,
                                     "folder": folder, "properties": {"affected_profiles": aliases}})
            refreshed, unchanged, synced, failures = [], [], [], []
            for index, context in enumerate(contexts):
                progress(index, len(contexts), f"Refreshing {context['requested_mod']}")
                owner = _selected(game, context["target_profile"])
                plugins = _capture_plugins(owner, context, log, progress)
                library = FileGraphService.open_library(owner, context["target_profile"], log_fn=log)
                if not library.update_mod_from_disk_if_changed(context["target_profile"], context["target_mod"]):
                    unchanged.append(context["requested_mod"])
                    continue
                refreshed.append(context["requested_mod"])
                done, failed = _refresh(game, context, log, progress, materialize=True, plugins=plugins)
                synced += [{**item, "mod": context["requested_mod"]} for item in done]
                failures += [{**item, "mod": context["requested_mod"]} for item in failed]
            result = {"profile": profile.name, "refreshed": refreshed, "unchanged": unchanged,
                      "synced_profiles": synced, "needs_deployment": bool(refreshed)}
            if failures:
                raise JobError("mod_refresh_sync_failed", "The mod files were re-read, but some profiles could not "
                               "refresh.", {"state_persisted": True, "result": result, "failures": failures})
            progress(len(contexts), len(contexts), "Mods refreshed")
            return result
    return run
