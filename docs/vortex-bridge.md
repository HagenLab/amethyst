# Vortex extension adapter: recording shim, manifests, runtime adapter

Implements issue #2 / survey §4+§6 (`docs/vortex-bridge-survey.md`): run each
Vortex game extension's `main(context)` **once, at build time**, against a
recording Vortex-API shim in Node; commit the resulting declarative
manifests; ship a small Python runtime adapter that turns a manifest into a
generic Amethyst custom-game definition (`games.custom.save.plan/start`).
**No extension JavaScript runs on the Deck.** Upstream extensions are GPL-3
(Nexus-Mods/vortex-games); every manifest carries that attribution.

## Pieces

| Piece | Location |
| --- | --- |
| Recording shim + generator (Node ≥18, no deps; git ≥2.27 to fetch community extensions; `typescript` only for TypeScript community extensions) | `tools/vortex-shim/` (`shim.js`, `generate.js` — also its own `--run-one` child entry point — `fetch-community.js`, `build-community.js`, `schema.json`, `vortex-games.pin.json`, `community-extensions.pin.json`) |
| Committed manifests (390 games + `index.json`) | `src/Utils/games/vortex_manifests/` |
| Runtime adapter | `src/Utils/games/vortex_adapter.py` |
| Adapter selftest | `src/Utils/games/_vortex_adapter_selftest.py` |
| CI | `.github/workflows/vortex-manifests.yml` |

The shim records `registerGame`/`registerGameStub`, `registerModType`,
`registerInstaller`, `registerLoadOrder[Page]`, tools and other registrations,
then *probes* only the declarative callbacks: `executable()`,
`queryModPath(discovery)`, mod-type `isSupported(gameId)` and `getPath(api)`,
against a fake game path (`/__GAME__`). Electron `app.getPath()` and
Vortex `util.getVortexPath()` return folders inside one fake Windows user
profile laid out like `C:\Users\<user>` (`Documents`, `AppData/Roaming`,
`AppData/Local`), so a `queryModPath()` built from one of them is recorded
as a known folder plus a relative path (see below). Probing `queryPath()`/
`requiresLauncher()` is used only to harvest store-id lookups
(`GameStoreHelper.findByAppId`, `steam.findByAppId`) as evidence. Everything
opaque is recorded in the manifest's `bespoke` list, never translated.

## Coverage at the pinned upstream commit

<<<<<<< HEAD
`vortex-games.pin.json` pins `18bbee9b…` (2026-01-21): **85** `game-*`
extensions. `community-extensions.pin.json` adds the Nexus community
extensions Vortex supports outside that (now archived) repo, all GPL-3 and
each recorded with its repo, commit, `info.json` author/version and Nexus
extension page:

- **every** `game-*` extension of ChemBoy1's
  `ChemGuy1611/ChemBoy1-Vortex-Games@86463153…` (2026-12-15): **302**
  extensions, Deus Ex among them (Nexus site mod 1462). Their entries are
  derived by `fetch-community.js discover` (top-level `*.js`/`*.json` per
  extension; `info.json`'s `modId` gives `nexus_extension`);
- the standalone Nexus Mods TypeScript extensions vortex-games never
  shipped or shipped only as a stub: `game-palworld` (site mod 770),
  `game-oblivionremastered`, `game-hogwartslegacy`,
  `game-masseffectlegendaryedition`, `game-marvelsspidermanremastered`,
  `game-pillarsofeternity2` and `game-valheim` (archived upstream), each at
  its own pinned commit and transpiled by `build-community.js` with
  `typescript@4.9.5`.

`replaces_vortex_games_stub` lets a community extension replace a
vortex-games `registerGameStub` placeholder (Palworld's of the same dir;
ChemBoy1's `game-devilmaycry5` / `game-residentevil22019` /
`game-residentevil32020` replace `game-dmc5` / `game-re2remake` /
`game-re3remake`). Two extensions registering one game id fail the
generator; the pin's `skipped` map (dir → reason) is where such a conflict
would be resolved. That is **390** manifests, none `failed`. The adapter
produces a validated generic custom definition for **380** of them
(Factorio via its Windows build, see
[Platform-keyed mod folders](#platform-keyed-mod-folders-factorio)). Of the
other 10, 8 are `covered-by-native-handler` (**388/390** covered; reasons
per game in [Games that stay bespoke](#games-that-stay-bespoke-and-why))
and only the 2 `executable_placeholder` extensions remain uncovered:

- **2 games — `executable_placeholder`**: ChemBoy1's Armored Core VI and
  XCOM extensions were published with the template's `XXX` placeholders
  still in place (`XXX.exe`, `Binaries/Win32/XXX.exe`), so there is no real
  executable to match.
- **2 games — `query_mod_path_bespoke`**: `queryModPath()` is outside the
  game dir and not one known folder: Galactic Civilizations III
  (`My Games/GC3Crusade` or `My Games/GalCiv3`, picked by `statSync`),
  Microsoft Flight Simulator (reads `process.env.LOCALAPPDATA` and parses
  `UserCfg.opt` at runtime; the probe fails under the shim). Both are
  covered by native handlers (`galactic_civilizations_3`,
  `microsoft_flight_simulator`).
- **1 game — `query_mod_path_whole_user_folder`**: Neverwinter Nights 2's
  `queryModPath()` is `Documents/Neverwinter Nights 2`, its whole user-data
  folder (saves, settings), so the adapter refuses it (see below). Covered
  by the native `neverwinter_nights_2` handler.
- **5 games — `stub_only_no_executable`**: upstream ships only a
  `registerGameStub` placeholder and no pinned community extension replaces
  it (Cyberpunk 2077, Starfield, Mount & Blade II, Subnautica ×2); all five
  have native Amethyst handlers.

Community-extension patterns the shim handles generically: Node's own `fs`
is virtualized for the fake game / user-profile paths (ChemBoy1's template
`statSync`s the game folder to pick the Xbox / Epic / GOG / demo exe, which
now becomes an executable alternate; the extension's own files still read
from disk), `js-yaml` is stubbed, bundled npm dependencies the shim does not
stub (`ini`, `react-dnd`, …) become permissive stubs flagged
`stubbed_module`, and module stubs are ES-module shaped so TypeScript
`import * as React` keeps `React.Component`. The adapter never offers the
Xbox `gamelaunchhelper.exe` (shared by every Game Pass title) as an
alternate executable, and skips `XXX` template placeholder mod-type folders.

Bespoke kinds across all manifests (entries / games): `setup` 366/366,
`query_path` 365/365, `installer` 341/341, `requires_launcher` 326/326,
`mod_type_test` 2822/325, `supported_tools` 319/319, `get_game_version`
258/258, `mod_type_path` 269/143, `load_order` 126/126, `required_extensions`
10/10, `executable` 5/5 (the stubs), `query_mod_path` 2/2,
`stubbed_module` 2/2, `query_mod_path_platform` 1/1 (Factorio's native Linux
folder, not translated), `platform_gate` 1/1 (MSFS registers only on win32;
the shim fakes the platform for that one load and flags it).

Adapter warnings worth knowing: `nexus_domain_assumed_from_game_id` (only
when the extension recorded no `details.nexusPageId` domain string — 7
games record one, e.g. `fallout4vr` → `fallout4`, `skyrimse` →
`skyrimspecialedition`, and those win silently; otherwise the Vortex id is
assumed to equal the Nexus slug and should be verified before browse works),
`gog_app_id_unmapped` (custom definitions have no GOG field), and one
`bespoke:<kind>` warning per manifest bespoke entry. Executable variants
recorded under alternate probe scenarios (Steam/GOG/Epic exe, other
platform's exe) become `exe_name_alts`.

**Oblivion Remastered is not in vortex-games**: `game-oblivion` is the
classic (Steam 22330). Amethyst already ships a native Oblivion Remastered
handler, so Remastered needs no manifest; the GPD steps below use the native
handler for it and the classic-`oblivion` manifest only as an adapter sanity
check.

## Mod folders outside the game dir (Documents / AppData)

When the probed `queryModPath()` lands in the fake user profile, the shim
records `"query_mod_path": {"status": "known_folder", "base": <kind>,
"value": <relative path>}` instead of `bespoke`. Kinds: `documents`,
`appdata` (`AppData/Roaming`), `localappdata` (`AppData/Local`), `home`
(the profile root). Path arithmetic stays provable: Prison Architect's
`path.resolve(getPath('appData'), '..', 'Local', …)` records as
`localappdata`. It is recorded only when all four probe scenarios
(linux/win32 × nothing/everything exists) agree; when only the platform
changes the answer it is recorded per platform (next section); otherwise, or
when the path leaves the profile or uses another folder (`userData`, `temp`,
env vars), it stays `bespoke` with the observed results in the detail.

The adapter maps the kind 1:1 onto the custom-definition field
`mod_data_base` (with `deploy_type standard`, `mod_data_path` = the relative
path). The Custom handler resolves it inside the game's Proton/Wine prefix
(`<pfx>/drive_c/users/steamuser/Documents|AppData/Roaming|AppData/Local`,
the same `Utils.wine.prefix.WINE_USER_FOLDERS` table The Sims handlers
use) and deploys/restores there with the usual `<folder>_Core` backup. A
game with no prefix configured fails with a readable error instead of
touching the host's home; these games do not use the profile VFS.

A known-folder path with a single component (`documents/<Game>`), or
`documents/My Games/<Game>` (the Windows convention for a game's user-data
root), is the game's whole user-data folder, not a dedicated mods folder:
deploy would move it to `<Game>_Core` and restore would sweep saves written
while deployed out to the overwrite folder. The adapter refuses it as
`query_mod_path_whole_user_folder` (Neverwinter Nights 2). This is an
adapter rule only; `validate_definition` still accepts a hand-written
single-folder `mod_data_path`, because a user can know that folder is a
dedicated mods folder where the adapter cannot.

Fixed this way (definition validates): Divinity: Original Sin 2,
Dragon Age 2, TESO, Torchlight II, BattleTech, Prison Architect, Surviving
Mars, Legend of Grimrock (and Baldur's Gate 3, Dragon Age: Origins, The
Sims 3/4, which also have native handlers).
Native-Linux builds (Torchlight II, Grimrock, Prison Architect) keep their
mods outside any prefix; the definition follows the extension's Windows
path, so run those games through Proton or the deploy reports the missing
prefix.

### Platform-keyed mod folders (Factorio)

Factorio's `queryModPath()` is `~/.factorio/mods` on Linux and
`%APPDATA%/Factorio/mods` on Windows, chosen by `process.platform` alone (and
`executable()` is `bin/x64/factorio` vs `bin/x64/Factorio.exe` the same way).
When every probe scenario of one platform agrees on one known folder and only
the platforms differ, the shim records

```json
"query_mod_path": {"value": null, "status": "platform_known_folder",
  "platforms": {"linux": {"base": "home", "value": ".factorio/mods"},
                "win32": {"base": "appdata", "value": "Factorio/mods"}}},
"executable": {..., "platforms": {"linux": ["bin/x64/factorio"],
                                  "win32": ["bin/x64/Factorio.exe"]}}
```

plus a `query_mod_path_platform` bespoke note. A folder that also depends on
which folders exist within one platform stays `bespoke`; so does a
module-scope `const x = process.platform` capture, which the per-scenario
fresh loads see as fs/platform-inconsistent.

The adapter builds the **Windows (Proton) build's** definition: `exe_name`
is the single recorded win32 `.exe`, `mod_data_base`/`mod_data_path` the
win32 folder (same known-folder and whole-user-folder checks as above), and
the native executable is *not* an `exe_name_alt`. Factorio:
`exe_name bin/x64/Factorio.exe`, `mod_data_base appdata`,
`mod_data_path Factorio/mods`, Steam 427520, warning `proton_only:...`.

Native Linux deploy into the host's `~/.factorio/mods` is deliberately **out
of scope for custom definitions**. `mod_data_base home` means the prefix's
`C:\users\steamuser`, never the host home, and that is a security boundary:
custom definitions are user-shareable (`AMMGAME1:` strings, Vortex manifest
setup offers), so a host-home base would let a shared definition move any
host dotfolder aside (`<folder>_Core`) and write into it (`.ssh`,
`.config/autostart`, ...). An allowlisted Factorio-only exception would be a
native handler in disguise. Because the native exe is not matched, Steam's
default native Factorio install is not auto-detected as this game (Steam
discovery checks the exe exists) rather than deployed into a prefix it never
reads; force Proton in Steam
(Properties → Compatibility) to use the custom definition. Native Linux
Factorio is handled by the native `factorio_native` handler (`Factorio (Native Linux)`,
`src/Games/Factorio/factorio.py`), which deploys to the host's
`~/.factorio/mods` for native Linux (`bin/x64/factorio`) while keeping the
#21 `factorio` custom definition (`appdata:Factorio/mods`, `bin/x64/Factorio.exe`)
conflict-free for Proton installs.

### Games that stay bespoke, and why

The adapter keeps these games out of shareable custom definitions; each is now
covered by its own native handler under `src/Games/`:

- **Microsoft Flight Simulator** (Steam 1250410, `query_mod_path_bespoke`,
  native handler `src/Games/Microsoft Flight Simulator/microsoft_flight_simulator.py`).
  `findModPath()` is `<InstalledPackagesPath>/Community`. It locates
  `LocalCache` from `process.env.LOCALAPPDATA` (MS Store package folders) or
  `%APPDATA%/Microsoft Flight Simulator` (Steam), statSync-probing each, then
  parses `UserCfg.opt` there for `InstalledPackagesPath`: the content folder
  the user picks on first launch (often another drive, since it holds the
  100+ GB package download). No static (known folder, relative path) is
  right: the Steam default `appdata:Microsoft Flight Simulator/Packages/Community`
  silently misses every custom location, and a Windows drive path like
  `D:\MSFS` is not expressible relative to a prefix user folder. Its
  load-order-prefixed deployed names (`mergeMods` is a function), the
  `layout.json` merge of `msfs-replacer`, and `registerGame` being gated on
  win32 are also bespoke. The native handler reads `UserCfg.opt` inside the
  prefix at deploy/restore time, translates `InstalledPackagesPath` via the
  prefix's `dosdevices/` mapping, deploys to `<that>/Community`, and fails
  clearly when `UserCfg.opt` or `InstalledPackagesPath` is missing or
  unreadable. The shim never fakes env vars (that would also change Code Vein,
  Blade & Sorcery and Stardew Valley recordings, and its stubbed `readFileSync`
  returns `''`, which would make the config-dependent path look static).
- **Galactic Civilizations III** (Steam 976210, `query_mod_path_bespoke`,
  native handler `src/Games/Galactic Civilizations III/galactic_civilizations_3.py`).
  `queryModPath()` is `Documents/My Games/GC3Crusade` if it exists, else
  `Documents/My Games/GalCiv3`: decided by the filesystem, so not
  declarative. Both candidates are the game's whole user-data folder (saves,
  prefs, `Mods/`, `Factions/`), so even a handler that picked one would be
  refused as `query_mod_path_whole_user_folder` (the `My Games/<Game>`
  rule above). A subfolder-only definition does not work either: the
  `galciv3installer` sends everything to `Mods/<file>` except `.faction`
  files, which go to the sibling `Factions/`, and a custom definition has
  one `mod_data_path` with no `..` routing out of it. Which of the two
  folders the current Steam build uses also cannot be proven from the
  extension. The native handler picks `My Games/GC3Crusade` or `My Games/GalCiv3`
  and deploys `Mods/` and `Factions/` (`.faction` files) separately, leaving
  the user-data root (`Save/`, `Prefs.ini`) untouched.
- **Neverwinter Nights 2** (`query_mod_path_whole_user_folder`,
  native handler `src/Games/Neverwinter Nights 2/neverwinter_nights_2.py`). Refusing is
  right: mods for NWN2 ship `override/`, `hak/` and `modules/` (the
  extension's `moduleinstaller` routes `.mod` files to `modules/`, its
  `nwn2-override-mod` type targets `override/`, and its `setup` creates both)
  relative to `Documents/Neverwinter Nights 2`, which also holds `saves/`,
  `localvault/` and the `.ini` settings. There is no dedicated mods
  subfolder: `override/` alone would break `hak/`/`modules/` content.
  Deploying over the whole folder would move saves to `_Core`. The extension
  also records no Steam app id and discovers the game only via a Windows
<<<<<<< HEAD
  registry key. Needs a native handler that deploys `override/`, `hak/` and
  `modules/` individually.
- **Armored Core VI** and **XCOM: Enemy Unknown** (ChemBoy1,
  `executable_placeholder`). Both extensions still carry the template's
  `XXX` values (`EXEC_NAME = "XXX.exe"`, and for XCOM also its `XXX/CookedPC`
  / `XXX/Movies` mod folders), so any definition would match no real
  install. They adapt once upstream fills the values in and the pin is bumped.
- **Cyberpunk 2077, Starfield, Mount & Blade II, Subnautica, Subnautica:
  Below Zero** (`stub_only_no_executable`). vortex-games ships only a
  `registerGameStub` pointing at the real extension on Nexus (site mods 196,
  634, 875, 202, 203). Those extensions are not pinned here yet (large
  TypeScript/webpack projects with many bundled dependencies); all five
  have native Amethyst handlers.
=======
  registry key. The native handler deploys `override/`, `hak/` and
  `modules/` individually and excludes/never touches `saves/` or `localvault/`.
>>>>>>> 69100de9 (Games: add native handlers for Factorio, MSFS, GalCiv3, and NWN2 (#22))

## Bloodlines worked example (proven by the selftest)

`definition_for_game("vampirebloodlines")` validates and yields the survey's
worked example: `game_id vampirebloodlines`, `exe_name Vampire.exe`,
`deploy_type standard`, `mod_data_path Vampire`, `steam_id 2600`,
`nexus_game_domain vampirebloodlines`,
`vortex_mod_types {"vtmb-up-modtype": {"dest": "Unofficial_Patch"}}`.

**Q1 resolved (issue #5):** the adapter now also emits Bloodlines routing
rules for the three real Caine layouts and game-rooted archives. The
Vortex `vtmb-up-modtype` `test()` ("`Unofficial_Patch` folder non-empty",
GPL-3, reused with attribution) becomes the conditional
`exists_path`/`dest_if_exists` routing predicate, also satisfied by a
staged-but-not-yet-deployed UP mod:

- `loader/<name>.vtm` (+ `*-licenses/`) -> `Unofficial_Patch/bin/loader/`
  when UP is present, else `Bin/loader/`
- `bin/loader/...` (+ `bin/SDL3.dll`) -> `Unofficial_Patch/bin/...` when UP
  is present, else `Bin/...`
- Source-engine dirs (`shaders`, `materials`, `models`, `maps`, `sound`,
  `scripts`, `python`, `particles`, `resource`, `cfg`, `dlg`) ->
  `Unofficial_Patch/<dir>/` when UP is present, else `Vampire/<dir>/`
- Archives already rooted at the game root (`Unofficial_Patch/`,
  `Patch_Extras/`, `Docs/`, `Vampire.exe`, `Vampire.exe.12`,
  `Vampire-loader.txt`, `Version.inf`, and `Bin/` via the `bin` rule)
  deploy relative to the game root. A shipped top-level `Vampire/` folder
  is stripped at install (`mod_folder_strip_prefixes`) and Source-engine
  dirs use an `exists_only` rule, so Vampire-bound files always go
  through the standard deploy/Core/Restore lifecycle, never custom
  routing into `Vampire/`.

Inno Setup `.exe` installers (e.g. Unofficial Patch 12.0.15) are inspected
and installed via `innoextract` (`Utils/archives/inno.py`): the `app/`
prefix is stripped, colliding component variants (basic vs plus) are
exposed as `inno_selected` choices with a deterministic default, and a
missing `innoextract` is a clear error. GPD test steps for both pieces are
in the issue #5 PR description.

## Deus Ex worked example (community extension + bespoke installer port)

Deus Ex (Steam 6910, GOG 1207658995) is not in vortex-games; Vortex supports
it through ChemBoy1's community extension. The shim records it like any
other (a `string-template` stub was added for this extension family), and
`definition_for_game("deusex")` yields `game_id deusex`,
`exe_name System/DeusEx.exe`, `deploy_type root`, `steam_id 6910`,
`nexus_game_domain deusex` (nexusmods.com/deusex, `nexusGameId` 246 in the
extension's `info.json`).

The extension's four `registerInstaller()` entries are opaque JS, so the
adapter's Deus Ex handler ports them (GPL-3, attributed) onto Amethyst
install-time structure rules, in Vortex priority order:

| Vortex installer (priority) | Vortex behaviour | Amethyst definition |
| --- | --- | --- |
| `deusex-mod` (25) | `Community Update` folder anywhere: drop parents, game root | `mod_required_top_level_folders` + `mod_auto_strip_until_required` |
| `deusex-root` (27) | `System`/`Maps`/`Textures`/`Sounds`/`Music`/`Save`/`GOTY_1` anywhere: drop parents, game root | same; install rule `deusex-game-folders` claims them in place with canonical casing |
| `deusex-launcher` (29) | `deusex.exe` (Kentie's Deus Exe: `deusex.exe` + `DeusExe.u`): its folder's files → `System/` | `mod_required_file_types` auto-strip + install rule `deusex-binaries` (loose-only, `include_siblings`) → `System/` |
| `deusex-binaries` (49) | `*.exe/.dll/.asi/.addon64`, `engine.dll`, `d3d9.dll`, `deusexechelonrenderer.dll`, `rtx.conf`: its folder's files → `System/` | same rule |
| fallback | Vortex default installer, as-is to the game root | `mod_install_as_is_if_no_match` (no prefix prompt) |

Not ported, deliberately: `setup()`'s automatic download of Deus Exe from
kentie.net (not a Nexus file; on Proton it is optional — install the zip as
a normal mod and it routes to `System/`), the ModDB browser page, and the
Windows Documents config/save shortcuts. One known divergence: a loose
binary next to game folders (`System/…` + `d3d9.dll`) lands in `System/`
here, where Vortex's root installer would leave it at the game root; Deus
Ex loads binaries only from `System/`, so this is the working placement.

**Palworld** (Steam 1623730) follows the same pattern from Nexus Mods' own
extension (`Nexus-Mods/game-palworld`, GPL-3, pinned in
`community-extensions.pin.json`; the vortex-games entry is only a stub).
`definition_for_game("palworld")` yields `exe_name Palworld.exe` (alt
`gamelaunchhelper.exe`, Xbox), `deploy_type ue5` with `mod_data_path Pal`,
`nexus_game_domain palworld`. The Palworld handler rebases the recorded
mod-type folders under `Pal/`: `Content/Paks/~mods` for pak mods,
`Content/Paks/LogicMods` for blueprint mods, and `Binaries/Win64/ue4ss` for
UE4SS Lua/C++ mods under `Mods/<name>`. It ports the `palworld-ue4ss`,
`palworld-lua-installer`/`palworld-cppmod-installer` and `palworld-root-mod`
installers as routing rules plus a `Pal` strip prefix. Not ported:
`setup()`'s UE4SS / UnrealPakTool auto-download (install UE4SS as a mod),
pak-inspection blueprint detection (the UE5 deploy's own LogicMods grouping
applies), PalSchema submodule renaming, and root mods shipping the
install-level `Engine/` or `Resources/` folders.

## Regenerate / CI

```sh
PIN=$(python3 -c "import json;print(json.load(open('tools/vortex-shim/vortex-games.pin.json'))['commit'])")
curl -sL "https://github.com/Nexus-Mods/vortex-games/archive/$PIN.tar.gz" | tar xz -C /tmp
# Community extensions: only the pinned files, at each entry's pinned commit
# (entry repo/commit, else the pin file's defaults; files under <dir>/ unless
# repo_subdir is set), via a depth-1 blobless sparse git fetch per pinned
# repo (no assets, no history). Same commands as the CI workflow.
node tools/vortex-shim/fetch-community.js fetch /tmp/vortex-community
# TypeScript entries (game-palworld et al.): transpile with the pinned typescript.
npm install --no-save --no-audit --no-fund --ignore-scripts --prefix /tmp/tsc typescript@4.9.5
node tools/vortex-shim/build-community.js /tmp/vortex-community /tmp/tsc/node_modules/typescript
node tools/vortex-shim/generate.js --source /tmp/vortex-games-$PIN --community-source /tmp/vortex-community          # rewrite manifests
node tools/vortex-shim/generate.js --source /tmp/vortex-games-$PIN --community-source /tmp/vortex-community --check  # CI mode
PYTHONPATH=src python3 -m Utils.games._vortex_adapter_selftest  # includes schema.json validation
```

A full (unfiltered) run requires `--community-source`, so the index and the
stale-manifest check always cover every pinned game. CI
(`.github/workflows/vortex-manifests.yml`) runs the check + schema +
selftest on any shim/manifest/adapter change. Bump pins deliberately:
edit `vortex-games.pin.json` or `community-extensions.pin.json` (for
ChemBoy1's repo: `node tools/vortex-shim/fetch-community.js discover
--commit <sha>`, which re-derives every `game-*` entry and keeps other-repo
entries, extra fields and `skipped`), regenerate, review the diff, commit
together.

## GPD test steps (exact)

Prereqs: this fork's prebuilt headless build installed on the GPD (see §0
below); Bloodlines (Steam 2600) installed; Nexus account signed in (Premium for
direct download, otherwise use the manual/`nxm` path). **Do not restart
plugin_loader/Decky while a shelf download is streaming.** Recommended deploy
mode on the handheld: `symlink` (hardlinks need staging and game on one
filesystem).

### 0. Install / update the prebuilt headless artifact on the GPD (Bazzite `x86_64`)

Every merge to `main` publishes a rolling pre-release
[`headless-latest`](https://github.com/HagenLab/amethyst/releases/tag/headless-latest)
(`.github/workflows/headless-release.yml`) with:

- `AmethystModManager-x86_64.AppImage` — self-contained Linux `x86_64` AppImage
  (bundles Python 3.14, `amethyst_filegraph.abi3.so`, `libloot`,
  `vortex_manifests`, `innoextract`, `7zzs`, `bsdtar`, and `amethyst-bwrap`; its
  `mod-manager` entrypoint routes `headless --stdio` to `cli.py`).
- `amethyst_filegraph.abi3.so` — standalone `abi3-py312` extension (works on
  Bazzite Python 3.14 without Rust or PySide6) for source-tree venv installs.
- `SHA256SUMS.txt` — SHA-256 digests.

**`find_launcher` precedence note:** `nexus-bridge`'s `find_launcher` checks
`shutil.which("amethyst-mod-manager-cli")` first, then Flatpak
`io.github.Amethyst.ModManager`, and only then `~/Applications/*Amethyst*.AppImage`.
Remove any manual `/usr/local/bin/amethyst-mod-manager-cli` wrapper (or repoint
it at the AppImage) so Decky's plugin process launches the prebuilt AppImage
instead of an older `~/.local/share/amethyst` venv checkout:

```sh
# Option A (recommended): self-contained AppImage in ~/Applications
mkdir -p ~/Applications
gh release download headless-latest --repo HagenLab/amethyst \
  --pattern 'AmethystModManager-x86_64.AppImage' \
  --output ~/Applications/AmethystModManager-x86_64.AppImage.new --clobber
# (or with curl:
#  curl -fsSL https://github.com/HagenLab/amethyst/releases/download/headless-latest/AmethystModManager-x86_64.AppImage \
#    -o ~/Applications/AmethystModManager-x86_64.AppImage.new)
chmod +x ~/Applications/AmethystModManager-x86_64.AppImage.new
mv -f ~/Applications/AmethystModManager-x86_64.AppImage.new ~/Applications/AmethystModManager-x86_64.AppImage

# Clear the manual PATH wrapper so nexus-bridge find_launcher picks ~/Applications/*Amethyst*.AppImage
# (or rewrite /usr/local/bin/amethyst-mod-manager-cli to `exec "$HOME/Applications/AmethystModManager-x86_64.AppImage" "$@"`):
sudo rm -f /usr/local/bin/amethyst-mod-manager-cli

# Optional cleanup once verified (Rust toolchain is no longer needed on the GPD):
brew uninstall rust

# Option B (alternative): keep ~/.local/share/amethyst source + venv without Rust
# gh release download headless-latest --repo HagenLab/amethyst \
#   --pattern 'amethyst_filegraph.abi3.so' \
#   --output ~/.local/share/amethyst/src/amethyst_filegraph.abi3.so --clobber
```

Smoke-test `system.handshake` (`protocol_version: 1`) and `games.list` directly:

```sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"system.handshake","params":{"protocol_version":1,"client":{"name":"gpd-smoke","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"games.list","params":{"configured_only":false}}' \
  | ~/Applications/AmethystModManager-x86_64.AppImage headless --stdio
```

Pass criteria: line 1 returns `"protocol":{"name":"amethyst.headless","version":1,...}`;
line 2 returns `"load_failures":[]` and `"games":[...]` including
`oblivion_remastered`.

### 1. Bloodlines first — define the game from the manifest

With the AppImage alone (Option A), no source checkout is needed: the
`games.custom.vortex.definition` RPC derives the definition from the bundled
Vortex manifest inside the AppImage. (From a source checkout the equivalent
is `PYTHONPATH=src .venv/bin/python -c "from Utils.games.vortex_adapter import
definition_for_game; ..."` — the RPC is the same adapter output.) To check
whether an already-saved definition is stale, `games.custom.get` now reports
`vortex_manifest: {available, stale}` (#10); `games.custom.vortex.definition`
also reports `stale` when a saved definition exists.

```json
{"jsonrpc":"2.0","id":1,"method":"system.handshake","params":{"protocol_version":1,"client":{"name":"gpd-smoke","version":"0"}}}
{"jsonrpc":"2.0","id":2,"method":"games.custom.vortex.definition","params":{"game":"vampirebloodlines"}}
```

Use the `definition` from the id 2 result for the validate/plan/start calls
below (add `"game":"vampirebloodlines"` to plan/start when editing the
existing saved game; omit it when defining the game for the first time).

Then drive headless Amethyst over stdio via the AppImage installed in §0
(`~/Applications/AmethystModManager-x86_64.AppImage headless --stdio`, one
JSON-RPC object per line; poll `.start` jobs with `jobs.get`) — do not use
bare `amethyst-mod-manager-cli` here: §0 removes that PATH wrapper when it is
the only one present:

```json
{"jsonrpc":"2.0","id":3,"method":"games.custom.validate","params":{"definition":<definition from id 2>}}
{"jsonrpc":"2.0","id":4,"method":"games.custom.save.plan","params":{"definition":<same definition>,"game":"vampirebloodlines"}}
{"jsonrpc":"2.0","id":5,"method":"games.custom.save.start","params":{"definition":<same definition>,"game":"vampirebloodlines","revision":"<revision returned by the plan in id 4>","confirm":true}}
```

Pass criteria: validate returns the definition with
`vortex_mod_types.vtmb-up-modtype.dest == "Unofficial_Patch"`; the save job
succeeds; `games.list {"configured_only":false}` now includes
`vampirebloodlines`. Note Q1: before installing the Unofficial Patch, check
its real archive layout (loose files vs `.exe` installer, target folder) and
record whether a routing/install rule is needed to land content in
`Unofficial_Patch/` — do not assume the mod-type destination alone routes it.

### 2. Bloodlines — configure, browse, install, deploy (Mods-tab path)

```json
{"jsonrpc":"2.0","id":5,"method":"games.configure.start","params":{"game":"vampirebloodlines","game_path":"<Steam library>/steamapps/common/Vampire The Masquerade - Bloodlines","deploy_mode":"symlink"}}
{"jsonrpc":"2.0","id":6,"method":"nexus.mods.search.start","params":{"game":"vampirebloodlines","mode":"browse","sort":"downloads","limit":10}}
{"jsonrpc":"2.0","id":7,"method":"nexus.download.start","params":{"game":"vampirebloodlines","mod_id":<id from search>,"file_id":<main file id from nexus.mods.files.start>}}
{"jsonrpc":"2.0","id":8,"method":"downloads.install.start","params":{"game":"vampirebloodlines","profile":"default","archive_id":"<id from downloads.list>","installer_policy":"defaults"}}
{"jsonrpc":"2.0","id":9,"method":"mods.list","params":{"game":"vampirebloodlines","profile":"default"}}
{"jsonrpc":"2.0","id":10,"method":"deploy.start","params":{"game":"vampirebloodlines","profile":"default"}}
```

Pass criteria: search returns Bloodlines mods (proves
`nexus_game_domain`); download+install complete (FOMOD archives: `defaults`
policy, or `installer_choices_required` → answer via
`installers.sessions.*`); `mods.list` shows the mod; deploy job succeeds and
files appear under `<game>/Vampire/` (and `Unofficial_Patch/` only once Q1
routing is confirmed). Enable/reorder/deploy are separate steps — enable
with `mods.set_enabled.start`, deploy again after changes.

### 3. Oblivion Remastered — native handler sanity

(There is now also an `oblivionremastered` manifest from
`Nexus-Mods/game-oblivionremastered`; it is only an alternative custom
definition. This step tests the native handler and must not save it.)

```json
{"jsonrpc":"2.0","id":11,"method":"games.list","params":{"configured_only":false}}
{"jsonrpc":"2.0","id":12,"method":"games.configure.start","params":{"game":"<game id exactly as games.list reports it>","game_path":"<Steam library>/steamapps/common/Oblivion Remastered","deploy_mode":"symlink"}}
{"jsonrpc":"2.0","id":13,"method":"nexus.mods.search.start","params":{"game":"<same id>","mode":"browse","sort":"downloads","limit":10}}
```

Pass criteria: the native Remastered handler is listed (it is **not** a
custom definition and must not be overwritten by the classic-`oblivion`
manifest), configures against the Steam install, and Nexus browse returns
Remastered mods. As an adapter sanity check only, also run
`definition_for_game("oblivion")` locally and confirm it yields the classic
game (`oblivion.exe`, `Data`, Steam `22330`) — do not save it over the
Remastered handler.

### 4. Deus Ex — define from the community manifest, install, deploy

Prereqs: Deus Ex GOTY (Steam 6910) installed and launched once under
Proton; §0 AppImage updated after this merge; the Option B checkout updated
(`git -C ~/.local/share/amethyst pull`).

```sh
cd ~/.local/share/amethyst
PYTHONPATH=src .venv/bin/python -c "
import json; from Utils.games.vortex_adapter import definition_for_game
d = definition_for_game('deusex')
print(json.dumps({'definition': d['definition'], 'warnings': d['warnings']}))" > /tmp/deusex-definition.json
```

Then over `~/Applications/AmethystModManager-x86_64.AppImage headless --stdio`
(same handshake as §1; poll `.start` jobs with `jobs.get`):

```json
{"jsonrpc":"2.0","id":2,"method":"games.custom.validate","params":{"definition":<definition from /tmp/deusex-definition.json>}}
{"jsonrpc":"2.0","id":3,"method":"games.custom.save.plan","params":{"definition":<same definition>}}
{"jsonrpc":"2.0","id":4,"method":"games.custom.save.start","params":{"definition":<same definition>,"revision":"<revision from id 3>","confirm":true}}
{"jsonrpc":"2.0","id":5,"method":"games.configure.start","params":{"game":"deusex","game_path":"<Steam library>/steamapps/common/Deus Ex","deploy_mode":"symlink"}}
{"jsonrpc":"2.0","id":6,"method":"nexus.mods.search.start","params":{"game":"deusex","mode":"browse","sort":"downloads","limit":10}}
{"jsonrpc":"2.0","id":7,"method":"nexus.download.start","params":{"game":"deusex","mod_id":<id from search>,"file_id":<main file id from nexus.mods.files.start>}}
{"jsonrpc":"2.0","id":8,"method":"downloads.install.start","params":{"game":"deusex","profile":"default","archive_id":"<id from downloads.list>","installer_policy":"defaults"}}
{"jsonrpc":"2.0","id":9,"method":"mods.files.get.start","params":{"game":"deusex","profile":"default","mod":"<mod name from mods.list>"}}
{"jsonrpc":"2.0","id":10,"method":"deploy.start","params":{"game":"deusex","profile":"default"}}
{"jsonrpc":"2.0","id":11,"method":"restore.start","params":{"game":"deusex","profile":"default"}}
```

Pass criteria: validate returns `exe_name System/DeusEx.exe`,
`deploy_type root`, `nexus_game_domain deusex` and the two
`custom_install_rules` (`deusex-game-folders`, `deusex-binaries`); the save
job succeeds and `games.list {"configured_only":false}` lists `deusex`;
configure accepts the Steam folder (it finds `System/DeusEx.exe`); browse
returns Deus Ex mods. Pick one mod whose archive has a `System/` (or
`Maps/`/`Textures/`) folder, ideally under a wrapper folder, and one
renderer/DLL mod (loose `*.dll`, e.g. a D3D10/D3D11 or DXVK-style
renderer). For each, `mods.files.get` shows staged paths starting at
`System/`, `Maps/`, … (wrapper stripped, canonical casing) and the DLL mod
entirely under `System/`; nothing is nested as `System/System/`; no prefix
prompt appeared. After `deploy.start`, the files exist under
`<game>/System/…` (symlinks) and Deus Ex still launches from Steam Game
Mode. `restore.start` removes them and leaves the vanilla `System/` intact.
