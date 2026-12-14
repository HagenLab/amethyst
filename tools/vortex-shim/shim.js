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
 * third-party Vortex extensions (GPL-3, Nexus-Mods/vortex-games) *against a
 * stub*; resulting manifests carry the upstream attribution.
 */
const Module = require('module');
const path = require('path');
const fs = require('fs');

const FAKE_GAME = '/__GAME__';
const PROBE_TIMEOUT_MS = 1500;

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

function makeFsStub(rec) {
  const base = {
    readdirAsync: async () => { rec.calls.push('fs.readdirAsync'); return []; },
    readdir: (_p, cb) => { if (cb) cb(null, []); return Promise.resolve([]); },
    readdirSync: () => [],
    readFileSync: () => '',
    existsSync: () => false,
    statSync: () => ({ isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false }),
    lstatSync: () => ({ isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false }),
    readFileAsync: async () => { rec.calls.push('fs.readFileAsync'); return ''; },
    statAsync: async () => ({ isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false }),
    lstatAsync: async () => ({ isDirectory: () => true, isFile: () => false, isSymbolicLink: () => false }),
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
    getVortexPath: (kind) => `/__VORTEX__/${kind || ''}`,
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
function makeModuleStubs(rec) {
  const vortexApi = makeVortexApi(rec);
  class IniParser {
    read() { return Promise.resolve({ data: {} }); }
    write() { return Promise.resolve(undefined); }
  }
  class WinapiFormat {}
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
        getPath: (n) => `/__ELECTRON__/${n || ''}`,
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
    'react': makePermissive('react'),
    'react-dom': makePermissive('react-dom'),
    'react-bootstrap': makePermissive('react-bootstrap'),
    'react-redux': makePermissive('react-redux'),
    'react-i18next': makePermissive('react-i18next'),
    'redux': makePermissive('redux'),
    'redux-act': makePermissive('redux-act'),
    'redux-thunk': makePermissive('redux-thunk'),
    'lodash': makePermissive('lodash'),
    'shortid': { generate: () => 'shim-id' },
    'relaxed-json': { parse: (s) => JSON.parse(s) },
    'uuid': { v4: () => '00000000-0000-0000-0000-000000000000', v1: () => '00000000-0000-0000-0000-000000000000' },
    'big.js': makePermissive('big.js'),
    'fs-extra': makeFsStub(rec),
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
        return (...a) => {
          rec.registrations[prop] = (rec.registrations[prop] || 0) + 1;
          return makePermissive(`context.${prop}`);
        };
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
async function runExtension(extDir) {
  const rec = {
    gameId: null,
    games: [], gameStubs: [], modTypes: [], installers: [], loadOrder: [],
    loadOrderPages: [], tools: [], otherRegistrations: [],
    registrations: {}, requiredExtensions: [], onceCount: 0,
    calls: [], storeLookups: [], externalModules: [],
  };
  const stubs = makeModuleStubs(rec);
  const vortexApi = stubs['vortex-api'];
  const api = makeApi(rec, vortexApi);
  const context = makeContext(rec, api);

  const origLoad = Module._load;
  Module._load = function patched(request, parent, isMain) {
    if (Object.prototype.hasOwnProperty.call(stubs, request)) {
      if (!rec.externalModules.includes(request)) rec.externalModules.push(request);
      return stubs[request];
    }
    if (request === 'vortex-api') return vortexApi;
    return origLoad.apply(this, arguments);
  };

  const entry = path.join(extDir, 'index.js');
  // A few extensions gate registerGame itself on win32 (e.g. MSFS). Vortex
  // registers those games only on Windows; to record them at build time we
  // run that one load with platform faked to win32 and flag it bespoke.
  let forcedPlatform = null;
  try {
    const src = fs.readFileSync(entry, 'utf8');
    if (/process\.platform\s*===\s*'win32'\)\s*\{[\s\S]{0,600}registerGame\(/.test(src)) {
      Object.defineProperty(process, 'platform', { value: 'win32' });
      forcedPlatform = 'win32';
    }
  } catch { /* keep host platform */ }
  let loadError = null;
  let mainError = null;
  try {
    // Clear any cached copy of this extension (fresh child per game anyway).
    delete require.cache[require.resolve(entry)];
    const mod = require(entry);
    const main = isFn(mod) ? mod : mod && (mod.default || mod.main);
    if (!isFn(main)) {
      loadError = 'extension exports no main(context) function';
    } else {
      try {
        await Promise.race([
          Promise.resolve().then(() => main(context)),
          new Promise((_r, rej) => setTimeout(() => rej(new Error('main() timeout')), 8000)),
        ]);
      } catch (e) { mainError = String((e && e.message) || e).slice(0, 500); }
    }
  } catch (e) {
    loadError = String((e && e.stack || e && e.message || e)).split('\n').slice(0, 4).join(' | ').slice(0, 600);
  } finally {
    Module._load = origLoad;
  }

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

    // executable
    let executable = { value: null, status: 'bespoke' };
    if (typeof f.executable === 'string') {
      executable = { value: relativize(f.executable) || f.executable, status: 'recorded' };
    } else if (isFn(f.executable)) {
      // Vortex has used both executable() and executable(discoveryPath).
      let r = await probe(f.executable, rawGame, [FAKE_GAME]);
      if (!r.ok || typeof r.value !== 'string' || !r.value) r = await probe(f.executable, rawGame, [discovery]);
      if (r.ok && typeof r.value === 'string' && r.value) {
        executable = { value: relativize(r.value) || r.value.replace(/\\/g, '/'), status: 'recorded' };
      } else {
        bespoke.push({ kind: 'executable', detail: r.ok ? 'executable() probe did not return a string' : r.error });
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
      } else if (r.ok && typeof r.value === 'string') {
        bespoke.push({ kind: 'query_mod_path', detail: `queryModPath() returned ${r.value} (outside the game folder, e.g. a Documents path); not a deploy-relative path` });
      } else {
        bespoke.push({ kind: 'query_mod_path', detail: r.ok ? 'queryModPath() probe did not return a string' : r.error });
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
      const r = await probe(getPath, null, [api]);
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

module.exports = { runExtension, FAKE_GAME };
