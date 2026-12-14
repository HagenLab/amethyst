# Vortex recording shim (build-time only)

Runs each Vortex game extension's `main(context)` once, in Node, against a
**recording** fake of the Vortex API, and emits one declarative JSON manifest
per game. The manifests are committed under
`src/Utils/games/vortex_manifests/` and turned into Amethyst custom-game
definitions at runtime by `src/Utils/games/vortex_adapter.py`. **No extension
JavaScript is evaluated on the Deck** (or anywhere at runtime); all execution
happens here, at build/CI time, against stubs.

Upstream extensions are GPL-3 (`Nexus-Mods/vortex-games`, Black Tree Gaming
Ltd. / Nexus Mods contributors). Every generated manifest carries that
attribution; the shim itself is original GPL-3 support code.

## Files

| File | What |
| --- | --- |
| `shim.js` | Recording context + `vortex-api`/module stubs; probes `executable()`, `queryModPath()`, mod-type `isSupported`/`getPath`; everything opaque is flagged `bespoke` |
| `run-one.js` | Child entry: one extension dir → one JSON recording on stdout |
| `generate.js` | Iterate every `game-*` dir (one child per game, 30 s timeout), write manifests + `index.json`; `--check` diffs against committed files |
| `schema.json` | JSON Schema (draft 2020-12) for a manifest |
| `validate_schema.py` | Validate all committed manifests against the schema |
| `vortex-games.pin.json` | Exact upstream commit the committed manifests were generated from |

## Regenerate

```sh
PIN=$(python3 -c "import json;print(json.load(open('tools/vortex-shim/vortex-games.pin.json'))['commit'])")
curl -sL "https://github.com/Nexus-Mods/vortex-games/archive/$PIN.tar.gz" | tar xz -C /tmp
node tools/vortex-shim/generate.js --source /tmp/vortex-games-$PIN
```

Bump the pin deliberately: update `vortex-games.pin.json`, regenerate, review
the manifest diff, commit together.

## CI

`.github/workflows/vortex-manifests.yml` runs on any change to the shim,
manifests or adapter: download the pinned tarball, `generate.js --check`
(committed manifests must match a fresh recording byte-for-byte), schema
validation, and the Python adapter selftest
(`PYTHONPATH=src python3 -m Utils.games._vortex_adapter_selftest`).

## What the shim deliberately does not translate

Recorded as `bespoke` kinds in each manifest: installer `install()` logic,
mod-type `test()` predicates, load-order (de)serializers, `setup`,
`getGameVersion`, `requiresLauncher`, `queryPath` discovery logic (store-id
lookups are harvested as evidence), `supportedTools` launching,
`requireExtension` dependencies, and `registerGameStub` placeholder games
(9 upstream at the current pin: they register no executable yet). Games whose
`queryModPath()` points at a Documents folder (BG3, TESO, the Sims, …) are
also bespoke: a generic standard/root custom-game deploy cannot express a
mod path outside the game folder.
