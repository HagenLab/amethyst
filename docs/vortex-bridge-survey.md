# Vortex Bridge × Amethyst headless: survey and plan

Tracking issue: HagenLab/amethyst#1. Follow-up (not part of this PR): #2.

Goal: let the Vortex Bridge Decky plugin's **Mods** tab drive Amethyst on a
SteamOS/Bazzite handheld, so mod management needs no Wine. This document
surveys what `amethyst-mod-manager-cli headless --stdio` already offers, what
is missing, how Vortex game extensions could map onto Amethyst's generic
modules, and the status of FOMOD, LOOT, `nxm://` and SteamOS deployment.

Method: read of `docs/headless.md`, `src/amethyst_backend/methods.py` (method
registry, 270 entries), `src/Utils/deployment`, `src/Utils/vfs`,
`src/Nexus/nxm_handler.py`, `src/LOOT`, and the Vortex extension
`Nexus-Mods/vortex-games/game-vtmbloodlines` (GPL-3). **Nothing was run**
(no Amethyst process, no GPD/SteamOS test, no CI-equivalent checks on the VM):
every "supported" below is "the code/docs say so", not "verified on device".

## 1. Transport and conventions

- JSON-RPC 2.0, one JSON value per line on stdin/stdout (NDJSON); logs go to
  stderr. Started with `amethyst-mod-manager-cli headless --stdio` (alias
  `rpc`); also via AppImage/Flatpak (`--command=amethyst-mod-manager-cli`).
- First call: `system.handshake {protocol_version:1, client:{name,version}}` ->
  `protocol`, `application`, `capabilities` (batching, cancellable jobs,
  `event_delivery:"poll"`, installer sessions, ...). `system.schema.get`
  describes methods; `system.ping` is a liveness check.
- Methods ending in `.start` return `{job:{id,state,...}}` immediately, with
  one exception: `nexus.auth.login.start` returns `{login:{...}}` and no job
  (the OAuth flow is outside the job queue; read its state with
  `nexus.auth.get`, manual fallback `nexus.auth.login.submit_code`). Poll
  `jobs.get {job_id}` / `jobs.events {job_id, after, wait_ms<=30000}`; states
  `queued|running|waiting_for_input|succeeded|failed|cancelled` (+`interrupted`
  from history). Final `result`/`error` come from `jobs.get`.
- Plain (non-`.start`) methods answer directly (`mods.list`, `downloads.list`,
  `games.get`, `profiles.list`, ...).
- Errors: JSON-RPC `error.data.name` is the stable key (`game_not_found`,
  `operation_in_progress`, `nexus_premium_required`, `installer_choices_required`,
  ...); job failures are stored on the job.
- **Only one job may be queued/running per process.** Handlers that call
  `_require_idle_state()` (most mutating and Nexus/provider `.start` methods,
  including everything the Mods tab needs in §2 except the items below) return
  `operation_in_progress` while another job is active. Some job-producing
  `.start` handlers do not make that check and queue behind the active job
  instead: `installers.sessions.open.start`, `installers.sessions.resume.start`,
  `mods.conflicts.overview.start`, `mods.conflicts.inspect.batch.start`,
  `mods.files.get.start`/`.edit.start`, `mods.rollback.get.start`/`.start`,
  `mods.layout.plan.start`/`.apply.start`,
  `mods.properties.get.batch.start`/`.set.batch.start`,
  `profiles.storage.get.start`, `profiles.backups.*.start`, `saves.*.start`,
  `tools.reshade.*.start`, `tools.script_extender.*.start`,
  `wabbajack.preflight.start`, `wabbajack.install.start`. The plugin should
  still serialize them itself. `jobs.events` with `wait_ms` blocks the
  sequential request loop. On stdin EOF `run_stdio` calls `service.close()`,
  which first `disconnect()`s (cancelling client-bound jobs such as installer
  sessions/requests and manual-interactive downloads), then waits for the
  remaining non-client-bound jobs to finish.
- Closing the service leaves a launched game running; job history persists
  under the config dir (`headless/jobs`), live jobs do not survive a restart.
- Mutations are rejected with `operation_in_progress` while a managed launch of
  that game is active.

## 2. Methods the Mods tab needs

All parameters below are from the registry; `game` is the canonical Amethyst
game id from `games.list`, `profile` a profile name (`default` is created on
configure).

| Mods-tab need | Methods | Notes |
| --- | --- | --- |
| Setup / discovery | `games.list`, `games.get`, `games.installations.list.start`, `games.configure.start {game, game_path, [staging_path, deploy_mode, prefix_path, ...]}`, `profiles.list`, `profiles.create.start`, `profiles.select.start` | Scans Steam/Heroic/Lutris/Bottles; configure creates `profiles/default`. |
| **Browse** | `nexus.auth.login.start {open_browser}` (returns `{login}`, not a job; + `nexus.auth.login.submit_code`, `nexus.auth.get`), `nexus.mods.filters.start`, `nexus.mods.search.start {game, mode: browse\|name\|author\|uploader_id\|trending, query, sort, limit<=50, offset, categories, filters}`, `nexus.mods.get.start {game, mod_id}`, `nexus.mods.files.start`, `nexus.files.get.start`; `nexus.collections.search.start`, `nexus.collections.get.start`; `thunderstore.packages.*`, `modio.*`, `hexium.*` (per-game opt-in) | Jobs (except `nexus.auth.login.start`). Needs Nexus OAuth. No total count (stop on a short page). Search is by Nexus domain, taken from the game handler. |
| **Download** | `nexus.download.start {game, mod_id, file_id}` (Premium) or `{game, nxm_url}` (free), `nexus.download.manual.start` (browser handoff, returns `browser_url`), `jobs.pause/resume/cancel`, `downloads.interrupted.*`, `downloads.list` | Downloads never auto-install. Free accounts need an `nxm://` URL or the manual handoff. |
| **Install** | `downloads.inspect.start`, `downloads.install.start {game, profile, archive_id\|archive_path, [name, if_exists, installer_policy, fomod_selections, bain_selected, ...]}`, `installers.sessions.open.start`, `installers.sessions.get/update/image.get`, `installers.sessions.install.start`, `installers.sessions.close` (interactive FOMOD wizard), `installers.requests.get/submit` (questions during a running job) | Non-interactive default policy is `reject`: FOMOD/BAIN returns `installer_choices_required` with choices. |
| **Enable** | `mods.list {game, profile}`, `mods.set_enabled.start {game, profile, changes:[{name,enabled}]}` | Batch is validated first; updates `modlist.txt`, plugin files and filegraph; **does not deploy**. |
| **Reorder** | `mods.move.start {game, profile, mods, position:{before\|after: anchor}}`, `mods.groups.get/edit.start`, `separators.*`, `mods.layout.plan/apply.start`; plugin games: `plugins.list.start`, `plugins.move.start`, `plugins.set_enabled.start`, `plugins.sort.start` (LOOT) | Priority is expressed by anchor, not by index; `mods.list` returns `index` and `priority`. Does not deploy. |
| **Deploy** | `deploy.start {game, profile, options:{root_folder_enabled, backup}}` | Job; read `result` via `jobs.get`. Conflicts via `mods.conflicts.overview.start`. |
| **Restore** | `restore.start {game, profile}` | Restores the *last deployed* profile, then loads `profile`. |
| Launch (adjacent) | `launch.start`, `launch.get`, `launch.stop` | Only after `deploy.start` for the same profile; never deploys implicitly. |
| Other | `mods.remove.start`, `mods.rename.*`, `mods.properties.*`, `mods.check_updates.start`, `mods.version.change.start`, `profiles.backups.*`, `games.custom.*` (define a game from JSON) | |

Response shapes worth knowing:

- `mods.list` -> ordered `highest_priority_first`; rows have `name`, `index`,
  `priority` (null for separators), `enabled`, `locked`, `folder_exists`,
  Nexus/Thunderstore/mod.io identity, update state, `link`; plus a
  `group_revision`.
- `downloads.install.start` result -> archive, installed `mod`(s) name/path,
  enabled flag, installer type/policy, `replaced`.
- `mods.set_enabled.start` result -> `changed`, `unchanged`,
  `plugins_changed`, `filegraph_reconciled`, `filegraph_generation`.
- `mods.move.start` result -> `moved`, `crossed`, `position`.

## 3. Gaps against the Mods tab

Everything on the list is reachable through RPC; the gaps are integration
details, not missing verbs.

| # | Gap | Impact | Proposed handling |
| --- | --- | --- | --- |
| G1 | No daemon/socket; the plugin must own a long-lived child process on stdio | Process lifetime, restart and crash recovery fall to the plugin; live jobs are lost on restart (history is retained, state `interrupted`) | Plugin supervises one child, re-reads `mods.list`/`jobs.history` after restart. |
| G2 | One job at a time; `jobs.events` long-poll blocks the loop | A download blocks enable/reorder/deploy writes; UI must serialize | Queue in the plugin; poll `jobs.events` with short `wait_ms` (<= ~1s) and read the final state via `jobs.get {job_id}` (which takes no `wait_ms`) so reads/cancels stay responsive. |
| G3 | Polling only; no push events | Progress needs a timer | Poll with `after`. |
| G4 | **Nothing receives `nxm://` headlessly** (see §6) | Free-account one-click downloads cannot reach `nexus.download.start` | Plugin registers its own `x-scheme-handler/nxm` and forwards the URL; or use `nexus.download.manual.start`. |
| G5 | Free Nexus accounts cannot direct-download | Premium-only automatic download | Document; NXM or manual handoff otherwise. |
| G6 | OAuth login opens/returns a URL | On a handheld the browser may be elsewhere | `open_browser:false` + `nexus.auth.login.submit_code` fallback. |
| G7 | Non-interactive install rejects FOMOD/BAIN by default | Install of choice-bearing archives needs a second step | Use `installers.sessions.*` for FOMOD, `downloads.inspect.start` -> `bain_selected` for BAIN. |
| G8 | Reorder is anchor-based (`before`/`after`), not index-based | Drag-and-drop UI must translate to anchors | Plugin computes anchor from neighbour in `mods.list`. |
| G9 | Enable/reorder never deploy, no "needs redeploy" flag was found in the docs | Stale deployed state is invisible | Plugin tracks dirty state itself; confirm what `games.get` reports (open question Q3). |
| G10 | Restore acts on the last deployed profile, not the requested one | Surprise when profiles differ | Always `restore.start` before switching profiles. |
| G11 | `deploy.start` has no dry-run/preview | Cannot show what will change | Use `mods.conflicts.overview.start` as the preview. |
| G12 | Game list is built from handlers; Bloodlines has none (§5) | Cannot even configure it today | Define it via `games.custom.save.plan/start`. |
| G13 | Operation lock does not cover all desktop mutations | Don't run the Qt app against the same config | Plugin documents "Headless only". |
| G14 | Packaged/real-game validation is explicitly incomplete upstream (`docs/headless.md`, "Remaining desktop parity") | No upstream evidence for SteamOS | All SteamOS rows are unknown until tested on the GPD. |

## 4. Mapping Vortex extension registrations onto Amethyst modules

Reference: `Nexus-Mods/vortex-games/game-vtmbloodlines/index.js` (GPL-3,
Black Tree Gaming Ltd.; any reused code must keep its notice).

Amethyst already has the generic pieces: **JSON custom games**
(`src/Games/Custom/custom_game.py`, `src/Utils/games/custom_definitions.py`,
created through `games.custom.*`), a **deploy-to-folder** engine
(`Utils/deployment`: standard / root / ue5), **routing and install rules**
(`custom_routing_rules`, `custom_install_rules`, `mod_folder_strip_prefixes`,
`mod_required_top_level_folders`), a Vortex-instruction layer
(`Utils/deployment/vortex.py`: `copy` and `setmodtype` instructions plus
`vortex_mod_types:{name:{dest,to_prefix}}`), an **XML FOMOD/BAIN installer**
(`Utils/fomod`), and **LOOT** plugin ordering for plugin-based games.

| Vortex registration | Amethyst target | Status |
| --- | --- | --- |
| `registerGame.id`, `name` | `game_id`, `name` | generic |
| `executable()`, `requiredFiles` | `exe_name`, `exe_name_alts` | generic; `requiredFiles` has no list equivalent beyond the exe (partial) |
| `queryModPath()` | `mod_data_path` + `deploy_type: standard` (+ `mod_data_base` for Documents/AppData folders inside the prefix) | generic when game-relative or one known user folder |
| `mergeMods: true` | default staging-merge deploy | generic |
| `details.steamAppId`, `environment.SteamAPPId` | `steam_id` | generic |
| `queryPath` / `GameStoreHelper.findByAppId([steam, gog])` | `games.installations.list.start` (Steam, Heroic, Lutris, Bottles) | generic for Steam; **GOG app id has no definition field** (Heroic discovery uses its own app names, `Games/heroic_appnames.py`) - small gap |
| Windows registry fallback (`winapi.RegGetValue`) | none | not applicable on Linux; drop |
| `requiresLauncher` (Steam launch) | launcher identity (`games.launcher.set.start`) | generic |
| `getGameVersion` (reads `version.inf`) | `games.version.get.start` reads executable resources | **bespoke/gap**: `version.inf` is not read |
| `setup(discovery)` (`ensureDirWritable`) | deploy creates target dirs | probably generic; verify (Q4) |
| `registerModType(id, priority, isSupported, getPath, test)` | `vortex_mod_types:{id:{dest}}` + `custom_routing_rules` / `custom_install_rules` for the matcher | `dest` generic; **`test()` is a JS predicate** - only declarative matchers (folder, extension, file name) translate; stateful or archive-inspecting predicates are bespoke |
| `registerInstaller(testSupported, install)` | FOMOD/BAIN installer, `custom_install_rules` | XML FOMOD and rule-based layouts generic; scripted C# FOMOD and arbitrary JS `install()` bespoke |
| `registerLoadOrder` / `registerLoadOrderPage` | `plugins.*` (LOOT) for plugin-file games; handler-specific orderers (e.g. `rdr2_load_order.py`) | generic only for plugin lists; otherwise bespoke per game |
| `supportedTools` / `registerTool` | game tools in handlers, `launch.*` | bespoke |
| `registerAction`, `registerDialog`, `registerTableAttribute`, `registerSettings`, `registerTest`, `registerMigration` | none (UI/Vortex-internal) | ignore; the Bridge supplies its own UI |
| `util.steam`, `fs`, `winapi-bindings`, `vortex-parse-ini` calls inside callbacks | none | cannot be evaluated outside Vortex; classify as bespoke |

### Worked example: Vampire: The Masquerade - Bloodlines

The extension registers: id `vampirebloodlines`, executable `Vampire.exe`,
mod path `Vampire`, Steam app 2600, GOG id 1207659240, `mergeMods`, a setup
step that makes `Vampire` and `Unofficial_Patch` writable, a
`getGameVersion` from `version.inf`, and one mod type `vtmb-up-modtype`
(priority 25) with target `<game>/Unofficial_Patch`.

Proposed custom definition (to be confirmed on a real install):

```json
{
  "name": "Vampire: The Masquerade - Bloodlines",
  "game_id": "vampirebloodlines",
  "exe_name": "Vampire.exe",
  "deploy_type": "standard",
  "mod_data_path": "Vampire",
  "steam_id": "2600",
  "nexus_game_domain": "vampirebloodlines",
  "vortex_mod_types": {"vtmb-up-modtype": {"dest": "Unofficial_Patch"}}
}
```

Plus a routing/install rule that sends Unofficial Patch content to
`Unofficial_Patch/`. Two things do not translate literally:

1. The Vortex `test()` for `vtmb-up-modtype` is *not* archive-derived; it is
   true whenever the existing `Unofficial_Patch` folder is non-empty. Copying
   that behaviour would be wrong; the matcher must come from the real layout of
   the Unofficial Patch and Caine archives (open question Q1).
2. GOG id and `version.inf` have no field/reader (small, upstream-able
   additions).

Bloodlines has no plugin load order (no ESP/ESM), so there is no
load-order provider to map; LOOT does not apply.

### Adapter shape (for issue #2)

Do not evaluate extension JS on the Deck. Preferred direction (subject to Q2):
run each extension's `main(context)` once in CI against a *recording* Vortex
API shim (Node), emit a declarative manifest per game (id, paths, ids,
mod types, rules, flagged callbacks), commit/ship the manifests, and have the
runtime adapter turn a manifest into `games.custom.save.plan/start` calls.
Anything whose logic lives in an opaque callback is listed as **bespoke** in
the manifest and handled by a small hand-written module. Keep per-file GPL-3
attribution in generated manifests.

## 5. Feature status on SteamOS/Bazzite

| Feature | Status | Evidence / caveats |
| --- | --- | --- |
| **FOMOD** | **Partial** | XML FOMOD fully supported: non-interactive (`fomod_selections`, `installer_policy:"defaults"`) and interactive (`installers.sessions.*`, with images, conditional steps, saved drafts). **Scripted (C#) FOMOD and unparseable XML are not supported**; only an explicit verbatim fallback exists. Pure Python, so no platform dependency. |
| **LOOT** | **Partial** | libloot Python binding (`src/LOOT`, pinned to 0.29.8 in AppImage builds); `plugins.sort.start` and `plugins.userlist.get`. Plugin-file (Bethesda-family) games only; `features.plugin_sort` is true only for games whose handler enables LOOT sorting *and* when the native binding loads, so it is always false for Bloodlines. Masterlist is downloaded from GitHub at runtime (needs network). **Not applicable to Bloodlines.** Binding availability per SteamOS install method (AppImage vs Flatpak vs source) is unverified. |
| **nxm://** | **Partial** | `Nexus/nxm_handler.py` parses links and registers an XDG `.desktop` + `x-scheme-handler/nxm` handler, but registration is called only from the Qt app (`gui_qt/app.py`), and links are handed to the running GUI instance. Headless can *consume* a link (`nexus.download.start {nxm_url}`; expiry checked, key never logged) and manage forwarding (`nexus.forwarding.*`), but cannot register or *receive* links. The plugin must own the handler (G4). |
| **FUSE/overlay deploy** | **Unknown** | Default backend is a profile-local **shadow tree** bound with bubblewrap at *launch* (hardlinks/symlinks/copy; `Utils/vfs/overlay.py`); kernel-overlayfs and fuse-overlayfs are legacy. Custom (JSON) games opt in via `ProfileVFSGameMixin`. Requires working unprivileged user namespaces (`bubblewrap_status`) and, for the legacy path, `fuse-overlayfs`, `fusermount3`, `/dev/fuse`. Nothing in the repo targets SteamOS/Bazzite specifically (only a `/bin/sh` note and Bazzite's `/mnt` symlink). Not tested on the GPD. |
| Physical deploy (hardlink/symlink/copy) | **Supported in code, unverified on device** | Hardlinks need staging and game dir on the same filesystem (default staging `~/Games/Amethyst`; an SD-card game library breaks that, fall back to symlink/copy). Decky Loader's user context (root vs `deck`) determines which `~/.config` Amethyst uses; verify. |

Recommendation for the first target: use **hardlink or symlink deploy**, not
VFS (VFS only takes effect at launch through Amethyst's launcher router and
adds namespace requirements). Revisit VFS after on-device probing.

## 6. Plan

1. **This PR**: survey (docs only).
2. **Probe on the GPD** (through the Remote Control host; deploys there are
   pre-approved): install the AppImage, run
   `printf '{"jsonrpc":"2.0","id":1,"method":"system.handshake","params":{"protocol_version":1}}\n' | ./AmethystModManager-x86_64.AppImage headless --stdio`,
   then `games.list`, `bwrap` namespace probe, `fuse-overlayfs` availability,
   `libloot` availability (probe the binding directly: `from LOOT.loot_sorter import is_available, unavailable_reason` in the app's Python environment, or call `plugins.sort.start` for a LOOT-supported game and look for `loot_unavailable`; `features.plugin_sort` for Bloodlines is false regardless), and hardlink feasibility
   between staging and the Bloodlines install. Record results by updating §5.
3. **Bridge client** (plugin repo): supervised stdio child, handshake, job
   queue + poller, typed wrappers for §2 methods.
4. **Bloodlines definition** via `games.custom.save.*` once Q1 is answered;
   send GOG id and `version.inf` support upstream to ChrisDKN/Amethyst-Mod-Manager.
5. **nxm handler** in the plugin (G4), calling `nexus.download.start`.
6. **Vortex adapter** (issue #2): recording-shim manifest generator, then
   Oblivion Remastered and Deus Ex.

Each step gets its own PR with exact GPD test steps.

## 7. Open questions (not guessed)

- **Q1** What is the archive layout of the Unofficial Patch and Caine mods
  (loose files vs installer `.exe`, which folder they target)? Needed for the
  matcher and for knowing whether Amethyst can install them at all.
- **Q2** Adapter evaluation strategy: recording shim in CI producing static
  manifests (recommended) vs a runtime Node/JS evaluator on the device. Issue
  #2 says "static adapter"; confirm that a build-time Node step is acceptable.
- **Q3** Does any RPC report "deployed state is stale"? Not found in the docs;
  confirm in `games.get` output on a live instance.
- **Q4** Does Amethyst's deploy create a missing `Unofficial_Patch` target
  directory (Vortex's `setup`)?
- **Q5** How will Amethyst be delivered on SteamOS (AppImage, Flatpak,
  source) and as which user does the Decky backend run? This decides the
  config dir, `bwrap` availability and the libloot binding.
- **Q6** The Vortex Bridge plugin repo (`michaelphagen/nexus-bridge`) was not
  accessible to this survey, so the Mods tab's needs are taken from the task
  brief (browse, download, install, enable, reorder, deploy, restore), not
  from its source.
