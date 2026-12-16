'use strict';
/**
 * Recording Vortex-API shim.
 *
 * Runs one Vortex game extension's `main(context)` in Node against a fake
 * `context` / `vortex-api` that records every registration instead of acting
 * on it, then probes the *declarative* callbacks the Amethyst adapter needs
 * (`executable`, `queryModPath`, mod-type `isSupported`/`getPath`) with a
 * fake game path. Opaque callbacks (`setup`, `getGameVersion`, installer
 * `install()`, mod-type `test()`, load-order (de)serializers, ...) are never
 * trusted: they are recorded as `bespoke` in the manifest.
 *
 * SPDX-License-Identifier: GPL-3.0-only
 * This shim is original support code for HagenLab/amethyst. It executes
 * third-party Vortex extensions (GPL-3: Nexus-Mods/vortex-games and the
 * Nexus community extensions in community-extensions.pin.json) *against a
 * stub*; resulting manifests carry the upstream attribution.
 */
const Module = require('module');
const path = require('path');
const fs = require('fs');

const FAKE_GAME = '/__GAME__';
const PROBE_TIMEOUT_MS = 1500;

// Known Windows user folders. Extensions build Documents/AppData mod paths
// from electron app.getPath(...) / util.getVortexPath(...); both stubs hand
// out paths inside one fake Windows user profile laid out exactly like
// C:\Users\<user> (Documents, AppData\Roaming, AppData\Local), so path
// arithmetic the extension does on them stays provable: Prison Architect's
// path.resolve(getPath('appData'), '..', 'Local', ...) lands in
// AppData/Local just as it does on Windows. classifyKnownFolder() maps a
// probed result back to (folder kind, relative remainder); anything that
// leaves the fake profile, or names a folder not listed here, stays
// bespoke. Kinds are matched longest-subpath first.
const WIN_PROFILE = '/__WINPROFILE__';
const KNOWN_FOLDERS = [
  // [recorded kind, subpath under the user profile, getPath/getVortexPath names]
  ['localappdata', 'AppData/Local', ['localAppData']],
  ['appdata', 'AppData/Roaming', ['appData']],
  ['documents', 'Documents', ['documents']],
  ['home', '', ['home']],
];
const KNOWN_FOLDER_BY_NAME = new Map();
for (const [, sub, names] of KNOWN_FOLDERS) {
  for (const n of names) KNOWN_FOLDER_BY_NAME.set(n, sub ? `${WIN_PROFILE}/${sub}` : WIN_PROFILE);
}

function knownFolderPath(name, fallbackRoot) {
  return KNOWN_FOLDER_BY_NAME.get(name) || `${fallbackRoot}/${name || ''}`;
}

function classifyKnownFolder(p) {
  if (typeof p !== 'string') return null;
  // Collapse '', '.' and in-profile '..' segments first, so
  // getPath('home') + '/./Documents/X' classifies exactly like
  // getPath('documents') + '/X'. A '..' that climbs out of the profile
  // leaves the WIN_PROFILE prefix and is rejected below.
  const s = path.posix.normalize(p.replace(/\\/g, '/')).replace(/\/+$/, '');
  if (s !== WIN_PROFILE && !s.startsWith(`${WIN_PROFILE}/`)) return null;
  const rest = s.slice(WIN_PROFILE.length).replace(/^\/+/, '');
  for (const [kind, sub] of KNOWN_FOLDERS) {
    if (sub === '' || rest === sub || rest.startsWith(`${sub}/`)) {
      const rel = sub === '' ? rest : rest.slice(sub.length).replace(/^\/+/, '');
      const parts = rel.split('/').filter((x) => x !== '' && x !== '.');
      if (parts.includes('..')) return null;
      return { base: kind, value: parts.join('/') };
    }
  }
  return null;
}
// Recorded platforms are FIXED, never the generator host's platform:
// comparing manifests across hosts (Linux CI vs a Windows dev box) must
// not change primaries. Pass 1 always loads as linux; executable probes
// additionally flip to win32, and load-time platform consts get a second
// win32 load. A win32 host therefore records exactly what Linux CI does.
const BASE_PLATFORM = 'linux';
const OTHER_PLATFORM = 'win32';

function isFn(v) { return typeof v === 'function'; }

// ---------------------------------------------------------------------------
// Permissive stub: any property access / call / construction yields itself.
// Awaiting it resolves to itself ('then' is hidden so it is not a thenable).
// ---------------------------------------------------------------------------
function makePermissive(label) {
  const fn = function permissiveStub() {};
  const proxy = new Proxy(fn, {
    get(_t, prop) {
      if (prop === 'then') return undefined;
      if (prop === Symbol.toPrimitive) return () => '';
      if (prop === Symbol.iterator) return function* iterator() {};
      if (prop === Symbol.toStringTag) return label || 'PermissiveStub';
      if (prop === '__esModule') return false;
      return proxy;
    },
    apply() { return proxy; },
    construct() { return proxy; },
    has() { return true; },
  });
  return proxy;
}

// A permissive stub standing in for a whole npm module. It claims to be an
// ES module, so TypeScript's __importStar (`import * as React from
// 'react'`) hands it back as-is and React.Component is a stub, instead of
// copying its (non-enumerable) keys into an empty namespace object where
// `class X extends React.Component` then fails the load. Default and named
// imports resolve to stubs either way.
function permissiveModule(label) {
  const inner = makePermissive(label);
  return new Proxy(inner, {
    get(t, prop) { return prop === '__esModule' ? true : t[prop]; },
  });
}

// ---------------------------------------------------------------------------
// Bluebird stand-in on top of native Promise.
// ---------------------------------------------------------------------------
class BBPromise extends Promise {
  static get [Symbol.species]() { return Promise; }
  cancel() { return this; }
  tap(fn) { return this.then((v) => Promise.resolve(fn(v)).then(() => v)); }
  delay() { return this; }
  return(v) { return this.then(() => v); }
  spread(fn) { return this.then((arr) => fn(...arr)); }
  map(fn) { return this.then((arr) => Promise.all((arr || []).map(fn))); }
  each(fn) { return this.then(async (arr) => { for (const x of arr || []) await fn(x); return arr; }); }
  props() { return this.then((o) => Promise.resolve(o)); }
  static map(arr, fn) { return Promise.all((arr || []).map(fn)); }
  static each(arr, fn) {
    return (async () => { for (const x of arr || []) await fn(x); return arr; })();
  }
  static props(obj) { return Promise.resolve(obj); }
  static delay(ms) { return new Promise((r) => setTimeout(r, Math.min(ms || 0, 50))); }
  static promisify(fn) {
    return (...args) => new Promise((resolve) => {
      try { resolve(fn(...args, () => resolve(undefined))); } catch { resolve(undefined); }
    });
  }
  static promisifyAll(obj) { return obj; }
  static method(fn) { return (...a) => Promise.resolve().then(() => fn(...a)); }
  static try(fn) { return Promise.resolve().then(fn); }
  static fromCallback(fn) { return new Promise((resolve) => { try { fn(() => resolve(undefined)); } catch { resolve(undefined); } }); }
  static coroutine(genFn) { return (...a) => { try { return genFn(...a); } catch { return undefined; } }; }
  static resolve(v) { return Promise.resolve(v); }
  static reject(e) { return Promise.reject(e); }
}

// ---------------------------------------------------------------------------
// vortex-api stub
// ---------------------------------------------------------------------------
function getSafe(obj, p, def) {
  try {
    let cur = obj;
    for (const k of p) { if (cur == null) return def; cur = cur[k]; }
    return cur === undefined ? def : cur;
  } catch { return def; }
}

function enoent() {
  const e = new Error('ENOENT: no such file or directory (shim fake game)');
  e.code = 'ENOENT';
  return e;
}

function makeFsStub(rec) {
  // rec.fsExistsAll drives executable-variant probing: several extensions
  // pick the exe by statSync()-ing candidates (Steam vs GOG vs Epic), so
  // the fake game must be able to say "nothing exists" (the default,
  // empty-game semantics) as well as "everything exists".
  const statResult = () => ({ isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false });
  const base = {
    readdirAsync: async () => { rec.calls.push('fs.readdirAsync'); return []; },
    readdir: (_p, cb) => { if (cb) cb(null, []); return Promise.resolve([]); },
    readdirSync: () => [],
    readFileSync: () => '',
    existsSync: () => !!rec.fsExistsAll,
    statSync: () => { if (!rec.fsExistsAll) throw enoent(); return statResult(); },
    lstatSync: () => { if (!rec.fsExistsAll) throw enoent(); return statResult(); },
    readFileAsync: async () => { rec.calls.push('fs.readFileAsync'); return ''; },
    statAsync: async () => { if (!rec.fsExistsAll) throw enoent(); return statResult(); },
    lstatAsync: async () => { if (!rec.fsExistsAll) throw enoent(); return statResult(); },
    ensureDirWritableAsync: async () => undefined,
    ensureDirAsync: async () => undefined,
    ensureFileAsync: async () => undefined,
  };
  return new Proxy(base, {
    get(t, prop) {
      if (prop in t) return t[prop];
      if (typeof prop === 'string') {
        rec.calls.push(`fs.${prop}`);
        if (prop.endsWith('Sync')) return () => [];
        // Async-flavoured helpers resolve; sync helpers return undefined-ish.
        return async () => undefined;
      }
      return undefined;
    },
  });
}

// Fake roots the stubs hand out (game, Windows profile, Vortex/electron
// dirs) plus any Windows drive path: Node's own fs must never answer for
// them from the generator host. The extension's own directory is always
// real, also on a Windows generator host where it is itself a drive path.
const NODE_BUILTIN_STUBS = new Set(['fs', 'node:fs', 'fs/promises', 'node:fs/promises']);
const VIRTUAL_ROOTS = ['/__GAME__', '/__WINPROFILE__', '/__VORTEX__', '/__ELECTRON__'];

function normalizeFsArg(p) {
  let s = p;
  if (Buffer.isBuffer(s)) s = s.toString();
  else if (s instanceof URL) s = s.protocol === 'file:' ? s.pathname : '';
  return typeof s === 'string' ? s.replace(/\\/g, '/') : null;
}

function isVirtualPath(p, realDir) {
  const s = normalizeFsArg(p);
  if (s === null) return false;
  if (realDir) {
    const lower = s.toLowerCase();
    if (lower === realDir || lower.startsWith(`${realDir}/`)) return false;
  }
  return /^[A-Za-z]:\//.test(s) || VIRTUAL_ROOTS.some((r) => s === r || s.startsWith(`${r}/`));
}

// Node's builtin fs as seen by an extension. Most community extensions
// (ChemBoy1's template) probe the game folder with require('fs').statSync
// - e.g. getExecutable() returns gamelaunchhelper.exe / the EGS or GOG exe
// when that file exists - so it must follow the same fake-game semantics as
// the vortex-api fs stub (nothing exists, or everything does: rec.fsExistsAll)
// instead of the generator host's filesystem. Writes to fake paths are
// dropped. Paths outside the fake roots (the extension's own files under
// __dirname, e.g. info.json) go to the real fs.
function makeNodeFsStub(rec, extDir) {
  const realDir = extDir ? normalizeFsArg(path.resolve(extDir)).replace(/\/+$/, '').toLowerCase() : null;
  const real = fs;
  const statResult = () => ({
    isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false,
    size: 0, mtime: new Date(0), mtimeMs: 0,
  });
  const exists = () => {
    if (!rec.fsExistsAll) throw enoent();
  };
  const syncImpl = {
    existsSync: () => !!rec.fsExistsAll,
    statSync: () => { exists(); return statResult(); },
    lstatSync: () => { exists(); return statResult(); },
    accessSync: () => { exists(); },
    readdirSync: () => [],
    readFileSync: () => { exists(); return ''; },
    realpathSync: (p) => p,
  };
  const virtualSync = (name, p) => {
    rec.calls.push(`node-fs.${name}`);
    const f = syncImpl[name];
    return f ? f(p) : undefined; // writes, watchers, streams: no-op
  };
  const touchesVirtual = (args) => args.slice(0, 2).some((a) => isVirtualPath(a, realDir));
  const promises = new Proxy(real.promises, {
    get(t, prop) {
      const v = t[prop];
      if (typeof v !== 'function' || typeof prop !== 'string') return v;
      return (...a) => (touchesVirtual(a)
        ? Promise.resolve().then(() => virtualSync(`${prop}Sync`, a[0]))
        : v.apply(t, a));
    },
  });
  return new Proxy(real, {
    get(t, prop) {
      if (prop === 'promises') return promises;
      const v = t[prop];
      // Classes (Stats, ReadStream, ...) and constants pass through.
      if (typeof v !== 'function' || typeof prop !== 'string' || /^[A-Z]/.test(prop)) return v;
      return function nodeFsShim(...a) {
        if (!touchesVirtual(a)) return v.apply(t, a);
        if (prop.endsWith('Sync')) return virtualSync(prop, a[0]);
        const cb = typeof a[a.length - 1] === 'function' ? a[a.length - 1] : null;
        if (prop === 'exists') {
          if (cb) setImmediate(() => cb(!!rec.fsExistsAll));
          return undefined;
        }
        let res;
        let err = null;
        try { res = virtualSync(`${prop}Sync`, a[0]); } catch (e) { err = e; }
        if (cb) setImmediate(() => cb(err, res));
        return undefined;
      };
    },
  });
}

function makeUtilStub(rec) {
  class DataInvalid extends Error {}
  class UserCanceled extends Error {}
  class ProcessCanceled extends Error {}
  const recordLookup = (kind, args) => {
    rec.storeLookups.push({ kind, args: args.map((a) => serialize(a)) });
  };
  const base = {
    getSafe,
    DataInvalid, UserCanceled, ProcessCanceled,
    GameStoreHelper: {
      findByAppId: (ids) => { recordLookup('GameStoreHelper.findByAppId', [ids]); return Promise.resolve({ gamePath: FAKE_GAME, appId: Array.isArray(ids) ? ids[0] : ids }); },
      findByName: (n) => { recordLookup('GameStoreHelper.findByName', [n]); return Promise.resolve({ gamePath: FAKE_GAME, name: n }); },
      findByAppName: (n) => { recordLookup('GameStoreHelper.findByAppName', [n]); return Promise.resolve({ gamePath: FAKE_GAME, name: n }); },
    },
    steam: {
      findByAppId: (id) => { recordLookup('steam.findByAppId', [id]); return Promise.resolve({ launcher: 'steam' }); },
      findByName: (n) => { recordLookup('steam.findByName', [n]); return Promise.resolve({ gamePath: FAKE_GAME, name: n }); },
    },
    getGame: (id) => ({
      id, name: id,
      getModPath: () => FAKE_GAME,
      getModPaths: () => ({}),
    }),
    getExecutable: (gamePath, exe) => path.join(FAKE_GAME, String(exe || '')),
    // String-returning helpers: extensions call these at module scope and
    // feed the result straight into path.join(), so a permissive function
    // would crash the load (path.* type-checks its arguments).
    getVortexPath: (kind) => knownFolderPath(kind, '/__VORTEX__'),
    getDownloadPath: () => '/__VORTEX__/downloads',
    getModsPath: () => '/__VORTEX__/mods',
    getAppPath: () => '/__VORTEX__',
    getUserDataPath: () => '/__VORTEX__/userData',
    makeDosAware: async () => undefined,
    copyFileRecursive: async () => undefined,
  };
  return new Proxy(base, {
    get(t, prop) {
      if (prop in t) return t[prop];
      if (typeof prop === 'string') return makePermissive(`util.${prop}`);
      return undefined;
    },
  });
}

function makeSelectorsStub(rec) {
  const base = {
    discoveryByGame: (_state, gameId) => ({ path: FAKE_GAME, gameId }),
    activeProfileId: () => 'default',
    profileById: (_s, id) => ({ id: id || 'default', gameId: rec.gameId || undefined }),
    activeProfile: () => ({ id: 'default', gameId: rec.gameId || undefined }),
    gameIdForProfile: (_s, pid) => rec.gameId || undefined,
  };
  return new Proxy(base, {
    get(t, prop) {
      if (prop in t) return t[prop];
      if (typeof prop === 'string') return () => undefined;
      return undefined;
    },
  });
}

function makeVortexApi(rec) {
  const fsStub = makeFsStub(rec);
  const utilStub = makeUtilStub(rec);
  const selectorsStub = makeSelectorsStub(rec);
  class IniParser {
    read() { return Promise.resolve({ data: {} }); }
    write() { return Promise.resolve(undefined); }
  }
  const base = {
    fs: fsStub,
    util: utilStub,
    selectors: selectorsStub,
    log: () => undefined,
    actions: makePermissive('actions'),
    types: makePermissive('types'),
    constants: makePermissive('constants'),
    ext: makePermissive('ext'),
  };
  return new Proxy(base, {
    get(t, prop) {
      if (prop in t) return t[prop];
      if (prop === 'default') return t;
      if (typeof prop === 'string') return makePermissive(`vortex-api.${prop}`);
      return undefined;
    },
  });
}

function makeApi(rec, vortexApi) {
  const state = () => {
    const discovered = {};
    if (rec.gameId) discovered[rec.gameId] = { path: FAKE_GAME, gameId: rec.gameId };
    return {
      settings: { gameMode: { discovered, managed: {} } },
      persistent: { mods: {}, profiles: { default: { gameId: rec.gameId } } },
      session: {},
    };
  };
  const base = {
    getState: state,
    store: { getState: state, dispatch: () => ({}) },
    onAsync: () => () => {},
    onStateChange: () => () => {},
    onEvent: () => () => {},
    emit: () => undefined,
    showErrorNotification: () => undefined,
    showInfoNotification: () => undefined,
    suppressNotification: () => undefined,
    sendNotification: () => undefined,
    translate: (s) => s,
    getVersion: () => '0.0.0',
    selectors: vortexApi.selectors,
    util: vortexApi.util,
    fs: vortexApi.fs,
  };
  return new Proxy(base, {
    get(t, prop) {
      if (prop in t) return t[prop];
      if (typeof prop === 'string') return makePermissive(`api.${prop}`);
      return undefined;
    },
  });
}

// ---------------------------------------------------------------------------
// Module stubs
// ---------------------------------------------------------------------------
function makeModuleStubs(rec, extDir = null) {
  const vortexApi = makeVortexApi(rec);
  class IniParser {
    read() { return Promise.resolve({ data: {} }); }
    write() { return Promise.resolve(undefined); }
  }
  class WinapiFormat {}
  const nodeFs = makeNodeFsStub(rec, extDir);
  const semverStub = new Proxy({}, {
    get(_t, prop) {
      if (prop === 'coerce') {
        return (v) => ({
          version: String(v || '0.0.0'), format: () => '0.0.0',
          compare: () => 0, major: 0, minor: 0, patch: 0,
        });
      }
      if (prop === 'valid' || prop === 'validRange' || prop === 'clean') return () => '0.0.0';
      if (prop === 'parse') return (v) => ({ version: String(v || '0.0.0'), format: () => '0.0.0' });
      if (['compare', 'gt', 'lt', 'gte', 'lte', 'eq', 'neq', 'satisfies'].includes(prop)) return () => false;
      if (['major', 'minor', 'patch'].includes(prop)) return () => 0;
      if (typeof prop === 'string') return makePermissive(`semver.${prop}`);
      return undefined;
    },
  });
  const xml2jsStub = {
    Parser: class ParserStub {
      parseString(_s, cb) { if (cb) cb(null, {}); }
      parseStringPromise() { return Promise.resolve({}); }
    },
    parseString: (_s, cb) => { if (cb) cb(null, {}); },
    parseStringPromise: async () => ({}),
  };
  const stubs = {
    'vortex-api': vortexApi,
    'bluebird': BBPromise,
    'winapi-bindings': new Proxy({
      RegGetValue: () => { throw new Error('winapi-bindings unavailable in shim'); },
    }, {
      get(t, p) { if (p in t) return t[p]; if (typeof p === 'string') return makePermissive(`winapi-bindings.${p}`); return undefined; },
    }),
    'vortex-parse-ini': { default: IniParser, IniParser, WinapiFormat, NoFormat: WinapiFormat },
    'semver': semverStub,
    'exe-version': new Proxy({
      getFileVersion: async () => '0.0.0.0',
      getFileVersionLocalized: async () => '0.0.0.0',
    }, { get(t, p) { if (p in t) return t[p]; if (typeof p === 'string') return makePermissive(`exe-version.${p}`); return undefined; } }),
    'xml2js': xml2jsStub,
    'turbowalk': async () => undefined,
    // Extensions call app.getPath(...) at module scope and feed the result
    // into path.resolve(), so electron.app must return real strings.
    'electron': (() => {
      const app = {
        getPath: (n) => knownFolderPath(n, '/__ELECTRON__'),
        getVersion: () => '0.0.0',
        getName: () => 'VortexShim',
        on: () => undefined,
        once: () => undefined,
        whenReady: () => Promise.resolve(undefined),
        quit: () => undefined,
      };
      const base = { app, remote: { app }, ipcRenderer: { on: () => undefined, send: () => undefined }, ipcMain: { on: () => undefined }, dialog: {}, BrowserWindow: makePermissive('BrowserWindow') };
      return new Proxy(base, {
        get(t, p) { if (p in t) return t[p]; if (typeof p === 'string') return makePermissive(`electron.${p}`); return undefined; },
      });
    })(),
    'react': permissiveModule('react'),
    'react-dom': permissiveModule('react-dom'),
    'react-bootstrap': permissiveModule('react-bootstrap'),
    'react-redux': permissiveModule('react-redux'),
    'react-i18next': permissiveModule('react-i18next'),
    'redux': permissiveModule('redux'),
    'redux-act': permissiveModule('redux-act'),
    'redux-thunk': permissiveModule('redux-thunk'),
    'lodash': permissiveModule('lodash'),
    'shortid': { generate: () => 'shim-id' },
    // Community extensions (ChemBoy1's template) resolve mod-type paths as
    // template('{gamePath}/System', {gamePath, ...}); same semantics as the
    // npm package: {key} -> value, missing/null -> ''.
    'string-template': (str, ...rest) => {
      const vals = rest.length === 1 && rest[0] && typeof rest[0] === 'object' ? rest[0] : rest;
      return String(str).replace(/\{([0-9a-zA-Z_]+)\}/g, (_m, k) => (vals[k] === undefined || vals[k] === null ? '' : String(vals[k])));
    },
    'relaxed-json': { parse: (s) => JSON.parse(s) },
    // ChemBoy1's Nioh 3 / Space Marine 2 extensions read and write YAML
    // config files with js-yaml; the shim's fs never yields file content,
    // so parsing yields nothing and dumping yields an empty document.
    'js-yaml': (() => {
      const load = () => undefined;
      const dump = () => '';
      return { load, loadAll: () => [], safeLoad: load, dump, safeDump: dump };
    })(),
    // Nexus-Mods/game-palworld imports axios for its UE4SS GitHub release
    // download. Recording never touches the network: every request rejects.
    'axios': (() => {
      const offline = () => Promise.reject(new Error('axios unavailable in shim (no network while recording)'));
      const axios = Object.assign(offline, {
        get: offline, post: offline, head: offline, request: offline,
        create: () => axios, isAxiosError: () => false,
      });
      return { __esModule: true, default: axios, ...axios };
    })(),
    'uuid': { v4: () => '00000000-0000-0000-0000-000000000000', v1: () => '00000000-0000-0000-0000-000000000000' },
    'big.js': permissiveModule('big.js'),
    'fs-extra': makeFsStub(rec),
    'fs': nodeFs,
    'node:fs': nodeFs,
    'fs/promises': nodeFs.promises,
    'node:fs/promises': nodeFs.promises,
    'original-fs': nodeFs,
    'graceful-fs': nodeFs,
    'child_process': {
      exec: (_c, cb) => { if (cb) cb(null, '', ''); return { on: () => ({}) }; },
      execFile: (_c, _a, cb) => { if (cb) cb(null, '', ''); return { on: () => ({}) }; },
      spawn: () => ({ on: () => ({}), stdout: { on: () => {} }, stderr: { on: () => {} } }),
    },
  };
  return stubs;
}

// ---------------------------------------------------------------------------
// Recording context
// ---------------------------------------------------------------------------
function makeContext(rec, api) {
  const handlers = {
    api,
    registerGame: (g) => { rec.games.push(g); },
    registerGameStub: (g, meta) => { rec.gameStubs.push({ game: g, meta: meta || null }); },
    registerModType: (...a) => { rec.modTypes.push(a); },
    registerInstaller: (...a) => { rec.installers.push(a); },
    registerLoadOrder: (...a) => { rec.loadOrder.push(a); },
    registerLoadOrderPage: (...a) => { rec.loadOrderPages.push(a); },
    registerTool: (...a) => { rec.tools.push(a); },
    registerMigration: (...a) => { rec.registrations.registerMigration = (rec.registrations.registerMigration || 0) + 1; },
    once: () => { rec.onceCount += 1; return () => {}; },
    requireExtension: (name) => { rec.requiredExtensions.push(String(name)); return makePermissive('extension'); },
    // context.optional.* is a sub-object in real Vortex (Witcher 3,
    // Morrowind, Kingdom Come call optional.registerCollectionFeature).
    // It must be an object whose register* calls are recorded, not a
    // function - a function fallback makes main() throw mid-recording
    // and silently drops every later registration (e.g. load order).
    optional: new Proxy({}, {
      get(_t, prop) {
        if (typeof prop === 'string') {
          return (...a) => {
            const method = `optional.${prop}`;
            rec.registrations[method] = (rec.registrations[method] || 0) + 1;
            rec.otherRegistrations.push({ method, args: a.map((x) => fnSummary(x)) });
          };
        }
        return undefined;
      },
    }),
  };
  return new Proxy({}, {
    get(_t, prop) {
      if (prop in handlers) return handlers[prop];
      if (typeof prop === 'string' && prop.startsWith('register')) {
        return (...a) => {
          rec.registrations[prop] = (rec.registrations[prop] || 0) + 1;
          rec.otherRegistrations.push({ method: prop, args: a.map((x) => fnSummary(x)) });
        };
      }
      if (typeof prop === 'string') {
        // Unknown context members must stay object-like (callable AND
        // property-accessible), or extensions doing context.foo.bar()
        // crash the recording the same way optional.* did.
        rec.registrations[prop] = (rec.registrations[prop] || 0) + 1;
        return makePermissive(`context.${prop}`);
      }
      return undefined;
    },
    set(t, prop, v) { t[prop] = v; return true; },
  });
}

function fnSummary(v) {
  if (isFn(v)) return { __fn: v.name || 'anonymous', arity: v.length };
  return serialize(v);
}

function serialize(v, depth = 0) {
  if (v === null || v === undefined) return v === undefined ? null : null;
  if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') return v;
  if (isFn(v)) return { __fn: v.name || 'anonymous', arity: v.length };
  if (depth > 3) return '[truncated]';
  if (Array.isArray(v)) return v.slice(0, 50).map((x) => serialize(x, depth + 1));
  if (typeof v === 'object') {
    const out = {};
    for (const k of Object.keys(v).slice(0, 50)) {
      try { out[k] = serialize(v[k], depth + 1); } catch { out[k] = '[unserializable]'; }
    }
    return out;
  }
  return String(v);
}

// Read fields from a game object (plain object or class instance).
function snapshotGame(game) {
  const fields = {};
  const seen = new Set();
  let cur = game;
  let guard = 0;
  while (cur && cur !== Object.prototype && guard < 6) {
    for (const key of Object.getOwnPropertyNames(cur)) {
      if (seen.has(key) || key === 'constructor') continue;
      seen.add(key);
      try { fields[key] = game[key]; } catch (e) { fields[key] = { __error: String(e && e.message || e) }; }
    }
    cur = Object.getPrototypeOf(cur);
    guard += 1;
  }
  return fields;
}

async function probe(fn, thisArg, args) {
  try {
    const result = await Promise.race([
      Promise.resolve().then(() => fn.apply(thisArg, args)),
      new Promise((_res, rej) => setTimeout(() => rej(new Error('probe timeout')), PROBE_TIMEOUT_MS)),
    ]);
    return { ok: true, value: result };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e).slice(0, 300) };
  }
}

function relativize(p) {
  if (typeof p !== 'string') return null;
  let s = p.replace(/\\/g, '/');
  if (s === FAKE_GAME) return '';
  if (s.startsWith(`${FAKE_GAME}/`)) return s.slice(FAKE_GAME.length + 1);
  return s;
}

function isUnderFakeGame(p) {
  return typeof p === 'string' && p.replace(/\\/g, '/').startsWith(FAKE_GAME);
}

function isAbsoluteAny(p) {
  const s = String(p).replace(/\\/g, '/');
  return s.startsWith('/') || /^[A-Za-z]:\//.test(s);
}

// ---------------------------------------------------------------------------
// Main entry: run one extension, return a manifest-shaped recording.
// ---------------------------------------------------------------------------
function makeRecording() {
  return {
    gameId: null, fsExistsAll: false,
    games: [], gameStubs: [], modTypes: [], installers: [], loadOrder: [],
    loadOrderPages: [], tools: [], otherRegistrations: [],
    registrations: {}, requiredExtensions: [], onceCount: 0,
    calls: [], storeLookups: [], externalModules: [], stubbedModules: [],
  };
}

function setPlatform(p) {
  try { Object.defineProperty(process, 'platform', { value: p }); } catch { /* host platform is not writable here */ }
}

async function runExtension(extDir) {
  const rec = makeRecording();
  const entry = path.join(extDir, 'index.js');

  // One load+main pass against a fresh recording context. Used for the
  // host-platform pass and, for extensions that capture process.platform
  // in a module-scope const, a second win32 pass to harvest the other
  // platform's executable variant.
  async function loadPass(recPass) {
    const stubs = makeModuleStubs(recPass, extDir);
    const vortexApi = stubs['vortex-api'];
    const apiPass = makeApi(recPass, vortexApi);
    const contextPass = makeContext(recPass, apiPass);
    const origLoad = Module._load;
    Module._load = function patched(request, parent, isMain) {
      if (Object.prototype.hasOwnProperty.call(stubs, request)) {
        // Node builtins (virtualized fs) are not Vortex runtime modules.
        if (!NODE_BUILTIN_STUBS.has(request) && !recPass.externalModules.includes(request)) {
          recPass.externalModules.push(request);
        }
        return stubs[request];
      }
      if (request === 'vortex-api') return vortexApi;
      try {
        return origLoad.apply(this, arguments);
      } catch (e) {
        // A bare npm dependency the extension's webpack bundle would have
        // inlined (ini, react-dnd, reselect, ...) but that the shim does not
        // stub: hand out a permissive stub so registration still records,
        // and flag it. Missing relative files still fail the load.
        const bare = typeof request === 'string' && !/^(\.|\/|[A-Za-z]:)/.test(request);
        if (!bare || !e || e.code !== 'MODULE_NOT_FOUND' || !String(e.message).includes(`'${request}'`)) throw e;
        if (!recPass.stubbedModules.includes(request)) recPass.stubbedModules.push(request);
        return permissiveModule(request);
      }
    };
    let loadErrorPass = null;
    let mainErrorPass = null;
    try {
      for (const k of Object.keys(require.cache)) {
        if (k.startsWith(extDir)) delete require.cache[k];
      }
      const mod = require(entry);
      const main = isFn(mod) ? mod : mod && (mod.default || mod.main);
      if (!isFn(main)) {
        loadErrorPass = 'extension exports no main(context) function';
      } else {
        try {
          await Promise.race([
            Promise.resolve().then(() => main(contextPass)),
            new Promise((_r, rej) => setTimeout(() => rej(new Error('main() timeout')), 8000)),
          ]);
        } catch (e) { mainErrorPass = String((e && e.message) || e).slice(0, 500); }
      }
    } catch (e) {
      loadErrorPass = String((e && e.stack || e && e.message || e)).split('\n').slice(0, 4).join(' | ').slice(0, 600);
    } finally {
      Module._load = origLoad;
    }
    return { api: apiPass, loadError: loadErrorPass, mainError: mainErrorPass };
  }

  // A few extensions gate registerGame itself on win32 (e.g. MSFS). Vortex
  // registers those games only on Windows; to record them at build time we
  // run that one load with platform faked to win32 and flag it bespoke.
  // Otherwise pass 1 always loads under BASE_PLATFORM (linux) explicitly,
  // so the recording never depends on the generator host's platform.
  let forcedPlatform = null;
  let srcText = '';
  setPlatform(BASE_PLATFORM);
  try {
    srcText = fs.readFileSync(entry, 'utf8');
    if (/process\.platform\s*===\s*'win32'\)\s*\{[\s\S]{0,600}registerGame\(/.test(srcText)) {
      setPlatform(OTHER_PLATFORM);
      forcedPlatform = 'win32';
    }
  } catch { /* keep base platform */ }
  const pass1 = await loadPass(rec);
  const api = pass1.api;
  const loadError = pass1.loadError;
  const mainError = pass1.mainError;
  setPlatform(BASE_PLATFORM);

  const bespoke = [];
  const errors = [];
  if (loadError) errors.push(`load: ${loadError}`);
  if (mainError) errors.push(`main: ${mainError}`);

  // --- game ---------------------------------------------------------------
  let gameManifest = null;
  let recordedTools = [];
  const isStub = rec.games.length === 0 && rec.gameStubs.length > 0;
  const rawGame = rec.games[0] || (rec.gameStubs[0] && rec.gameStubs[0].game) || null;
  if (rawGame) {
    const f = snapshotGame(rawGame);
    rec.gameId = typeof f.id === 'string' ? f.id : null;
    const discovery = { path: FAKE_GAME, gameId: rec.gameId };

    // executable — probe under several fake-discovery scenarios because
    // extensions pick the exe by statSync()-ing candidates (fallout3ng vs
    // fallout3, Kenshi GOG vs Steam, Kingdom Come Epic vs Steam) or by
    // process.platform (StardewValley vs "Stardew Valley.exe"). Scenario
    // order matters: the first scenario (fixed linux base platform,
    // nothing exists) is the extension's own default branch and becomes
    // the primary exe; every other distinct result is recorded as an
    // alternate. Platforms are the fixed linux/win32 pair regardless of
    // the generator host. Vortex has used both executable() and
    // executable(discoveryPath) signatures.
    async function probeExecutableVariants(fn, thisArg, disc, recPass) {
      const scenarios = [
        { platform: BASE_PLATFORM, existsAll: false },
        { platform: BASE_PLATFORM, existsAll: true },
        { platform: OTHER_PLATFORM, existsAll: false },
        { platform: OTHER_PLATFORM, existsAll: true },
      ];
      const results = [];
      // Call-time platform -> distinct variants, used only when
      // queryModPath() is platform-keyed (see platform_known_folder).
      const byPlatform = { [BASE_PLATFORM]: [], [OTHER_PLATFORM]: [] };
      let lastError = null;
      for (const s of scenarios) {
        setPlatform(s.platform);
        recPass.fsExistsAll = s.existsAll;
        let r = await probe(fn, thisArg, [FAKE_GAME]);
        if (!r.ok || typeof r.value !== 'string' || !r.value) r = await probe(fn, thisArg, [disc]);
        setPlatform(BASE_PLATFORM);
        recPass.fsExistsAll = false;
        if (r.ok && typeof r.value === 'string' && r.value) {
          const v = relativize(r.value) || r.value.replace(/\\/g, '/');
          if (!results.includes(v)) results.push(v);
          if (!byPlatform[s.platform].includes(v)) byPlatform[s.platform].push(v);
        } else if (!r.ok) {
          lastError = r.error;
        }
      }
      return { variants: results, byPlatform, error: lastError };
    }

    let executable = { value: null, status: 'bespoke', alternates: [] };
    // Executables per call-time platform. A module-scope platform capture
    // (second win32 load below) makes this unreliable, so it is then null.
    let exeByPlatform = null;
    if (typeof f.executable === 'string') {
      executable = { value: relativize(f.executable) || f.executable, status: 'recorded', alternates: [] };
      const v = executable.value.replace(/\\/g, '/');
      exeByPlatform = { [BASE_PLATFORM]: [v], [OTHER_PLATFORM]: [v] };
    } else if (isFn(f.executable)) {
      const { variants, byPlatform, error } = await probeExecutableVariants(f.executable, rawGame, discovery, rec);
      exeByPlatform = byPlatform;
      if (variants.length) {
        executable = { value: variants[0], status: 'recorded', alternates: variants.slice(1) };
      } else {
        bespoke.push({ kind: 'executable', detail: error || 'executable() probe did not return a string in any scenario' });
      }
      // Extensions that capture process.platform in a module-scope const
      // (e.g. KSP's `const extension = platform == 'linux' ? '.x86_64' :
      // '_x64.exe'`) cannot reveal the other platform's exe by probe-time
      // platform flips alone; reload once under win32 to harvest it.
      if (/const\s+\w+\s*=\s*process\.platform/.test(srcText) && executable.status === 'recorded') {
        exeByPlatform = null;
        const rec2 = makeRecording();
        setPlatform(OTHER_PLATFORM);
        await loadPass(rec2);
        setPlatform(BASE_PLATFORM);
        const raw2 = rec2.games[0];
        if (raw2) {
          const f2 = snapshotGame(raw2);
          if (isFn(f2.executable)) {
            const v2 = await probeExecutableVariants(f2.executable, raw2, discovery, rec2);
            for (const v of v2.variants) {
              if (v !== executable.value && !executable.alternates.includes(v)) executable.alternates.push(v);
            }
          }
        }
        for (const lookup of rec2.storeLookups) rec.storeLookups.push(lookup);
      }
    } else if (f.executable === null || f.executable === undefined) {
      bespoke.push({ kind: 'executable', detail: isStub ? 'registerGameStub: executable is null (placeholder extension)' : 'no executable registered' });
    }

    // queryModPath
    let queryModPath = { value: null, status: 'bespoke' };
    if (typeof f.queryModPath === 'string') {
      queryModPath = { value: f.queryModPath, status: 'recorded' };
    } else if (isFn(f.queryModPath)) {
      let r = await probe(f.queryModPath, rawGame, [discovery]);
      if (!r.ok || typeof r.value !== 'string') r = await probe(f.queryModPath, rawGame, [FAKE_GAME]);
      if (r.ok && typeof r.value === 'string' && (isUnderFakeGame(r.value) || !isAbsoluteAny(r.value))) {
        queryModPath = { value: relativize(r.value), status: 'recorded' };
      } else if (r.ok && typeof r.value === 'string' && classifyKnownFolder(r.value)) {
        // One known user folder plus a relative remainder - but only if
        // that holds in every probe scenario. An extension that picks the
        // folder only by platform (Factorio: ~/.factorio on Linux, AppData
        // on Windows) is recorded per platform (platform_known_folder); one
        // that picks it by which folders exist (GalCiv3 Crusade vs base)
        // has no declarative answer and stays bespoke. Each scenario
        // probes the loaded callback (call-time platform/fs checks) and the
        // callback from a fresh extension load under that scenario
        // (module-scope `const x = process.platform` / statSync captures).
        const seen = new Map();
        const seenByPlatform = { [BASE_PLATFORM]: new Map(), [OTHER_PLATFORM]: new Map() };
        let curPlatform = BASE_PLATFORM;
        const record = (rs) => {
          const shown = rs.ok ? String(rs.value).replace(/\\/g, '/') : `error: ${rs.error}`;
          const known = rs.ok ? classifyKnownFolder(rs.value) : null;
          const key = known ? `${known.base}:${known.value}` : shown;
          seen.set(key, known);
          seenByPlatform[curPlatform].set(key, known);
        };
        const probeQmp = async (fn, self) => {
          let rs = await probe(fn, self, [discovery]);
          if (!rs.ok || typeof rs.value !== 'string') rs = await probe(fn, self, [FAKE_GAME]);
          return rs;
        };
        for (const s of [
          { platform: BASE_PLATFORM, existsAll: false },
          { platform: BASE_PLATFORM, existsAll: true },
          { platform: OTHER_PLATFORM, existsAll: false },
          { platform: OTHER_PLATFORM, existsAll: true },
        ]) {
          setPlatform(s.platform);
          curPlatform = s.platform;
          rec.fsExistsAll = s.existsAll;
          record(await probeQmp(f.queryModPath, rawGame));
          rec.fsExistsAll = false;
          // A platform-gated extension (forcedPlatform) only registers on
          // that platform; its other-platform loads say nothing new.
          if (!forcedPlatform || s.platform === forcedPlatform) {
            const recS = makeRecording();
            recS.gameId = rec.gameId;
            recS.fsExistsAll = s.existsAll;
            await loadPass(recS);
            const rawS = [...recS.games, ...recS.gameStubs.map((x) => x.game)]
              .find((g) => g && snapshotGame(g).id === rec.gameId);
            const fnS = rawS ? snapshotGame(rawS).queryModPath : undefined;
            if (isFn(fnS)) record(await probeQmp(fnS, rawS));
            else if (typeof fnS === 'string') record({ ok: true, value: fnS });
            else record({ ok: false, error: `no queryModPath after a ${s.platform} load` });
          }
          setPlatform(BASE_PLATFORM);
        }
        const [only] = seen.values();
        // Platform-keyed (Factorio): every scenario of one platform agrees
        // on one known folder, only the platforms differ. Recorded per
        // platform with that platform's executables, so a consumer can pick
        // the Windows answer (inside a Proton prefix) and match only the
        // Windows build. Folders that also depend on fs state stay bespoke.
        const perPlatform = {};
        for (const [p, m] of Object.entries(seenByPlatform)) {
          const [one] = m.values();
          if (m.size === 1 && one) perPlatform[p] = { base: one.base, value: one.value };
        }
        if (seen.size === 1 && only) {
          queryModPath = { value: only.value, status: 'known_folder', base: only.base };
        } else if (seen.size === 2 && perPlatform[BASE_PLATFORM] && perPlatform[OTHER_PLATFORM]) {
          queryModPath = { value: null, status: 'platform_known_folder', platforms: perPlatform };
          if (exeByPlatform && executable.status === 'recorded') executable.platforms = exeByPlatform;
          const show = (p) => `${p}: ${perPlatform[p].base}:${perPlatform[p].value}`;
          bespoke.push({
            kind: 'query_mod_path_platform',
            detail: `queryModPath() depends on process.platform (${show(BASE_PLATFORM)} | ${show(OTHER_PLATFORM)}); `
              + 'recorded per platform: the win32 folder maps into a Proton/Wine prefix, the native '
              + `${BASE_PLATFORM} folder (host user folder, outside any prefix) is not translated`,
          });
        } else {
          bespoke.push({ kind: 'query_mod_path', detail: `queryModPath() result depends on platform or on which folders exist (${[...seen.keys()].join(' | ')}); not one known folder` });
        }
      } else if (r.ok && typeof r.value === 'string') {
        bespoke.push({ kind: 'query_mod_path', detail: `queryModPath() returned ${r.value} (outside the game folder and not under a known user folder: documents, appdata, localappdata, home)` });
      } else {
        bespoke.push({ kind: 'query_mod_path', detail: r.ok ? 'queryModPath() probe did not return a string' : `queryModPath() threw under the shim (it needs runtime-only input such as env vars or config files): ${r.error}` });
      }
    }

    // queryPath probe: only to harvest store lookups (GameStoreHelper /
    // steam.findByAppId calls are recorded by the util stub). The result is
    // discovery logic and stays bespoke.
    if (isFn(f.queryPath)) {
      bespoke.push({ kind: 'query_path', detail: 'game discovery callback (store lookups harvested, logic not translated)' });
      await probe(f.queryPath, rawGame, []);
    }
    if (isFn(f.requiresLauncher)) {
      bespoke.push({ kind: 'requires_launcher', detail: 'launcher-detection callback not translated; steam_id carries the identity' });
      await probe(f.requiresLauncher, rawGame, [FAKE_GAME]);
    }
    for (const k of ['setup', 'getGameVersion', 'getModPaths', 'getModPath', 'prepareForModding']) {
      if (f[k] !== undefined) bespoke.push({ kind: k.replace(/([A-Z])/g, '_$1').toLowerCase(), detail: 'opaque callback not translated' });
    }

    const details = (f.details && typeof f.details === 'object') ? serialize(f.details) : {};
    const environment = (f.environment && typeof f.environment === 'object') ? serialize(f.environment) : {};
    const steamIds = new Set();
    const gogIds = new Set();
    const addSteam = (v) => { if (v !== undefined && v !== null && v !== '') steamIds.add(String(v)); };
    const addGog = (v) => { if (v !== undefined && v !== null && v !== '') gogIds.add(String(v)); };
    if (details) { addSteam(details.steamAppId); addSteam(details.steam_app_id); addGog(details.gogAppId); addGog(details.gog_app_id); }
    if (environment) {
      addSteam(environment.SteamAPPId); addSteam(environment.SteamAppId); addSteam(environment.steamAppId);
      addGog(environment.GogAPPId); addGog(environment.GogAppId); addGog(environment.gogAppId);
    }

    // supportedTools entries (registered on the game object, not via API)
    const toolDefs = Array.isArray(f.supportedTools) ? f.supportedTools : [];
    const tools = [];
    for (const t of toolDefs) {
      const tf = snapshotGame(t);
      let texe = null;
      if (typeof tf.executable === 'string') texe = tf.executable.replace(/\\/g, '/');
      else if (isFn(tf.executable)) {
        const r = await probe(tf.executable, t, [discovery]);
        if (r.ok && typeof r.value === 'string') texe = relativize(r.value) || r.value.replace(/\\/g, '/');
      }
      tools.push({
        id: typeof tf.id === 'string' ? tf.id : null,
        name: typeof tf.name === 'string' ? tf.name : null,
        executable: texe,
        required_files: Array.isArray(tf.requiredFiles) ? tf.requiredFiles.map((x) => String(x).replace(/\\/g, '/')) : [],
      });
    }
    recordedTools = tools;
    if (toolDefs.length) bespoke.push({ kind: 'supported_tools', detail: `${toolDefs.length} supportedTools entr${toolDefs.length === 1 ? 'y' : 'ies'} recorded; tool launching is not mapped to custom-game definitions` });

    gameManifest = {
      id: typeof f.id === 'string' ? f.id : null,
      name: typeof f.name === 'string' ? f.name.replace(/\t/g, ' ').trim() : null,
      short_name: typeof f.shortName === 'string' ? f.shortName : null,
      merge_mods: typeof f.mergeMods === 'boolean' ? f.mergeMods : null,
      stub_only: isStub,
      stub_meta: rec.gameStubs[0] ? serialize(rec.gameStubs[0].meta) : null,
      executable,
      required_files: Array.isArray(f.requiredFiles) ? f.requiredFiles.map((x) => String(x).replace(/\\/g, '/')) : [],
      query_mod_path: queryModPath,
      steam_app_ids: [...steamIds],
      gog_app_ids: [...gogIds],
      environment: environment || {},
      details: details || {},
      has_query_path: isFn(f.queryPath),
      has_requires_launcher: isFn(f.requiresLauncher),
      has_setup: f.setup !== undefined,
      has_get_game_version: f.getGameVersion !== undefined,
    };
  } else {
    bespoke.push({ kind: 'register_game', detail: 'no registerGame/registerGameStub call recorded' });
  }

  // --- mod types ----------------------------------------------------------
  const modTypes = [];
  for (const args of rec.modTypes) {
    const [id, priority, isSupported, getPath, test, opts] = args;
    const entry = {
      id: typeof id === 'string' ? id : null,
      priority: typeof priority === 'number' ? priority : null,
      name: opts && typeof opts === 'object' && typeof opts.name === 'string' ? opts.name : null,
      supported_for_game: null,
      path: { value: null, status: 'bespoke' },
      test: { status: 'bespoke', fn: isFn(test) ? (test.name || 'anonymous') : null },
      options: opts ? serialize(opts) : null,
    };
    if (isFn(isSupported)) {
      const r = await probe(isSupported, null, [rec.gameId]);
      if (r.ok && typeof r.value === 'boolean') entry.supported_for_game = r.value;
    }
    if (isFn(getPath)) {
      // Current Vortex passes the registered game object to getPath
      // (War Thunder/Witcher 3 read game.id from it); older closures
      // expect the api. Probe with the game object first, then api.
      const gameArg = rawGame && (rawGame.id || rec.gameId) ? rawGame : { id: rec.gameId };
      let r = await probe(getPath, null, [gameArg]);
      if (!r.ok || typeof r.value !== 'string') {
        const rApi = await probe(getPath, null, [api]);
        if (rApi.ok && typeof rApi.value === 'string') r = rApi;
      }
      if (r.ok && typeof r.value === 'string' && r.value) {
        const rel = relativize(r.value);
        if (rel !== null && (isUnderFakeGame(r.value) || !isAbsoluteAny(r.value) || rel === '')) {
          entry.path = { value: rel, status: 'recorded' };
        } else {
          bespoke.push({ kind: 'mod_type_path', detail: `mod type ${entry.id}: getPath() returned non-game-relative path` });
        }
      } else if (r.ok && (r.value === undefined || r.value === null)) {
        // getPath returning undefined = "no fixed destination" in Vortex.
        entry.path = { value: null, status: 'bespoke', detail: 'getPath() returned undefined under shim' };
        bespoke.push({ kind: 'mod_type_path', detail: `mod type ${entry.id}: no declarative destination` });
      } else {
        bespoke.push({ kind: 'mod_type_path', detail: `mod type ${entry.id}: ${r.error || 'getPath() probe failed'}` });
      }
    }
    bespoke.push({ kind: 'mod_type_test', detail: `mod type ${entry.id}: test() predicate is JS, not translated to a declarative matcher` });
    modTypes.push(entry);
  }

  // --- installers ---------------------------------------------------------
  const installers = rec.installers.map((args, i) => {
    const [idOrTest, priorityOrTest, testOrInstall, installMaybe] = args;
    const hasId = typeof idOrTest === 'string';
    const testFn = hasId ? testOrInstall : priorityOrTest;
    const installFn = hasId ? installMaybe : testOrInstall;
    return {
      index: i,
      id: hasId ? idOrTest : null,
      priority: hasId && typeof priorityOrTest === 'number' ? priorityOrTest : null,
      test_status: 'bespoke',
      install_status: 'bespoke',
      test_fn: isFn(testFn) ? (testFn.name || 'anonymous') : null,
      install_fn: isFn(installFn) ? (installFn.name || 'anonymous') : null,
    };
  });
  if (installers.length) {
    bespoke.push({ kind: 'installer', detail: `${installers.length} registerInstaller entr${installers.length === 1 ? 'y' : 'ies'}: JS install() logic not translated (FOMOD/BAIN handled by Amethyst separately)` });
  }

  if (rec.loadOrder.length || rec.loadOrderPages.length) {
    bespoke.push({ kind: 'load_order', detail: 'registerLoadOrder/registerLoadOrderPage present; plugin ordering is bespoke per game' });
  }
  if (rec.requiredExtensions.length) {
    bespoke.push({ kind: 'required_extensions', detail: `requireExtension(${rec.requiredExtensions.join(', ')}) not resolved by shim` });
  }
  if (rec.stubbedModules.length) {
    const mods = [...rec.stubbedModules].sort();
    bespoke.push({ kind: 'stubbed_module', detail: `bundled npm dependenc${mods.length === 1 ? 'y' : 'ies'} ${mods.join(', ')} not available to the shim; replaced by a permissive stub while recording` });
  }
  if (forcedPlatform) {
    bespoke.push({ kind: 'platform_gate', detail: `extension gates registerGame on process.platform === '${forcedPlatform}'; shim faked that platform to record it` });
  }

  const status = loadError || !gameManifest ? 'failed' : (bespoke.length || isStub ? 'partial' : 'ok');

  return {
    status,
    errors,
    game: gameManifest,
    mod_types: modTypes,
    installers,
    tools: recordedTools,
    registrations: rec.registrations,
    other_registrations: rec.otherRegistrations.slice(0, 20),
    required_extensions: rec.requiredExtensions,
    once_callbacks: rec.onceCount,
    has_load_order: rec.loadOrder.length > 0,
    has_load_order_page: rec.loadOrderPages.length > 0,
    store_lookups: rec.storeLookups,
    external_modules: [...new Set(rec.externalModules)].sort(),
    shim_fs_calls: [...new Set(rec.calls)].slice(0, 30),
    bespoke,
  };
}

module.exports = { runExtension, FAKE_GAME, classifyKnownFolder, knownFolderPath, isVirtualPath };
