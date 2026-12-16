'use strict';
/**
 * Node selftest for the recording shim + generator CLI. Run in CI after
 * fetching the pinned vortex-games tree:
 *
 *   node tools/vortex-shim/shim.selftest.js <vortex-games-dir>
 *
 * Covers the two host/shape hazards CodeRabbit flagged, plus (3) the
 * queryModPath known-user-folder rules (classifyKnownFolder + recordings,
 * including per-platform platform_known_folder recordings):
 *  1. Recordings must not depend on the generator host's platform: the
 *     shim loads extensions under fixed linux/win32 platforms, so a run
 *     preloaded to look like a win32 host must produce the same
 *     executable variants (both harvested) as a linux run.
 *  2. generate.js argument validation: empty values are rejected, and
 *     `--flag=value` is the unambiguous form for `--`-prefixed values.
 *
 * SPDX-License-Identifier: GPL-3.0-only
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const gen = path.join(__dirname, 'generate.js');
const sourceDir = process.argv[2];
let failures = 0;
function check(name, cond, detail) {
  if (cond) { process.stderr.write(`ok   ${name}\n`); }
  else { failures += 1; process.stderr.write(`FAIL ${name}${detail ? `: ${detail}` : ''}\n`); }
}
function run(args, extra = {}) {
  return spawnSync(process.execPath, args, { encoding: 'utf8', timeout: 60000, ...extra });
}
function runOne(extDir, nodeArgs = []) {
  const res = run([...nodeArgs, gen, '--run-one', extDir]);
  const line = (res.stdout || '').trim().split('\n').filter(Boolean).pop();
  return line ? JSON.parse(line) : null;
}

if (!sourceDir) {
  process.stderr.write('usage: shim.selftest.js <vortex-games-dir>\n');
  process.exit(2);
}

// --- 1. host-platform independence -----------------------------------------
// Preload that makes this process look like a win32 host BEFORE the shim
// loads. Pre-fix, HOST_PLATFORM captured win32 here and the linux exe
// variant was lost; the recorded platforms are now fixed.
const preloadDir = fs.mkdtempSync(path.join(os.tmpdir(), 'shim-selftest-'));
const preload = path.join(preloadDir, 'win32-host.js');
fs.writeFileSync(preload, "Object.defineProperty(process, 'platform', { value: 'win32' });\n");

const cases = [
  // [extension dir, expected primary, expected alternate]
  ['game-kerbalspaceprogram', 'KSP.x86_64', 'KSP_x64.exe'],
  ['game-grimrock', 'Grimrock.bin.x86', 'grimrock.exe'],
];
for (const [dir, primary, alternate] of cases) {
  const extDir = path.join(sourceDir, dir);
  const linuxRun = runOne(extDir);
  const win32Run = runOne(extDir, ['-r', preload]);
  const le = linuxRun && linuxRun.game && linuxRun.game.executable;
  const we = win32Run && win32Run.game && win32Run.game.executable;
  check(`${dir}: linux recording has primary+alternate`,
    !!le && le.value === primary && (le.alternates || []).includes(alternate),
    JSON.stringify(le));
  check(`${dir}: win32-host recording is identical (both variants harvested)`,
    !!we && we.value === primary && (we.alternates || []).includes(alternate)
      && JSON.stringify(we) === JSON.stringify(le),
    JSON.stringify(we));
}

// --- 2. generate.js argument validation ------------------------------------
const argCases = [
  // [args, expected exit code, name]
  [['--source', sourceDir, '--only', ''], 2, 'empty --only rejected'],
  [['--source', sourceDir, '--only='], 2, 'empty --only= rejected'],
  [['--source', sourceDir, '--pin', ''], 2, 'empty --pin rejected'],
  [['--source', sourceDir, '--pin', 'abc'], 2, 'non-sha --pin rejected'],
  [['--source', sourceDir, '--only'], 2, 'trailing --only rejected'],
  [['--only'], 2, 'trailing --only (no source) rejected'],
];
for (const [args, want, name] of argCases) {
  const res = run([gen, ...args]);
  check(name, res.status === want, `exit=${res.status} stderr=${(res.stderr || '').split('\n')[0]}`);
}

// `--only=--foo` is the legitimate dash-prefixed form: accepted, matches
// nothing, and (filtered run) writes no index.json.
const outDir = path.join(preloadDir, 'out');
const eqForm = run([gen, '--source', sourceDir, '--only=--nomatch', '--out', outDir]);
check('--only=--nomatch accepted as literal filter', eqForm.status === 0,
  `exit=${eqForm.status} ${(eqForm.stderr || '').split('\n').pop()}`);
check('filtered run writes no index.json', !fs.existsSync(path.join(outDir, 'index.json')));
check('filtered run writes no manifests for empty match', fs.readdirSync(outDir).length === 0);

// --- 3. queryModPath known Windows user folders -----------------------------
// getPath/getVortexPath return paths inside one fake Windows user profile;
// classifyKnownFolder maps a result back to (kind, relative remainder) and
// refuses anything that leaves the profile or is not a known folder.
const { classifyKnownFolder, knownFolderPath } = require('./shim');
const kf = (name) => knownFolderPath(name, '/__ELECTRON__');
const classifyCases = [
  [path.join(kf('documents'), 'BioWare', 'Dragon Age 2'), { base: 'documents', value: 'BioWare/Dragon Age 2' }],
  [path.join(kf('appData'), 'Surviving Mars', 'mods'), { base: 'appdata', value: 'Surviving Mars/mods' }],
  [path.join(kf('localAppData'), 'Larian Studios'), { base: 'localappdata', value: 'Larian Studios' }],
  // Prison Architect: path.resolve(appData, '..', 'Local', ...)
  [path.resolve(kf('appData'), '..', 'Local', 'Introversion'), { base: 'localappdata', value: 'Introversion' }],
  [path.join(kf('home'), '.factorio', 'mods'), { base: 'home', value: '.factorio/mods' }],
  [path.join(kf('home'), 'Documents', 'x'), { base: 'documents', value: 'x' }],
  [kf('documents'), { base: 'documents', value: '' }],
  [path.join(kf('home'), '..', 'Public', 'x'), null],
  // un-normalized segments classify like their canonical form
  [`${kf('home')}/./Documents/Neverwinter Nights 2`, { base: 'documents', value: 'Neverwinter Nights 2' }],
  [`${kf('documents')}/../AppData/Local//x/`, { base: 'localappdata', value: 'x' }],
  [`${kf('home')}/../../x`, null],
  [path.join(kf('userData'), 'mods'), null],
  [path.join(kf('temp'), 'mods'), null],
  ['/__GAME__/Data', null],
  ['C:/Users/x/Documents', null],
];
for (const [input, want] of classifyCases) {
  const got = classifyKnownFolder(input);
  check(`classifyKnownFolder(${input})`, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
}

const qmpCases = [
  // [extension dir, expected query_mod_path, expected bespoke detail fragment]
  ['game-dragonage2', { value: 'BioWare/Dragon Age 2/packages/core/override', status: 'known_folder', base: 'documents' }, null],
  ['game-prisonarchitect', { value: 'Introversion/Prison Architect/mods', status: 'known_folder', base: 'localappdata' }, null],
  // fs-dependent: GC3Crusade only when it exists
  ['game-galciv3', { value: null, status: 'bespoke' }, 'documents:My Games/GalCiv3 | documents:My Games/GC3Crusade'],
  // NWN2: one known folder (the adapter refuses it as a whole user folder)
  ['game-neverwinter-nights2', { value: 'Neverwinter Nights 2', status: 'known_folder', base: 'documents' }, null],
];
for (const [dir, want, detail] of qmpCases) {
  const recording = runOne(path.join(sourceDir, dir));
  const got = recording && recording.game && recording.game.query_mod_path;
  check(`${dir}: query_mod_path`, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
  const qmpBespoke = ((recording && recording.bespoke) || []).filter((b) => b.kind.startsWith('query_mod_path'));
  check(`${dir}: query_mod_path bespoke entry`,
    detail ? qmpBespoke.some((b) => b.kind === 'query_mod_path' && b.detail.includes(detail)) : qmpBespoke.length === 0,
    JSON.stringify(qmpBespoke));
  check(`${dir}: no executable.platforms unless platform-keyed`,
    !(recording && recording.game && recording.game.executable && recording.game.executable.platforms),
    JSON.stringify(recording && recording.game && recording.game.executable));
}

// Platform-only dependence (Factorio: process.platform picks Linux
// ~/.factorio/mods vs Windows AppData/Factorio/mods) is recorded per
// platform, with each platform's executables, plus a bespoke note that
// the native Linux host folder is not translated.
{
  const recording = runOne(path.join(sourceDir, 'game-factorio'));
  const g = recording && recording.game;
  const wantQmp = { value: null, status: 'platform_known_folder', platforms: {
    linux: { base: 'home', value: '.factorio/mods' },
    win32: { base: 'appdata', value: 'Factorio/mods' } } };
  check('game-factorio: platform_known_folder', !!g && JSON.stringify(g.query_mod_path) === JSON.stringify(wantQmp),
    JSON.stringify(g && g.query_mod_path));
  check('game-factorio: executable per platform',
    !!g && JSON.stringify(g.executable.platforms) === JSON.stringify({ linux: ['bin/x64/factorio'], win32: ['bin/x64/Factorio.exe'] }),
    JSON.stringify(g && g.executable));
  const notes = ((recording && recording.bespoke) || []).filter((b) => b.kind.startsWith('query_mod_path'));
  check('game-factorio: bespoke note names both platforms',
    notes.length === 1 && notes[0].kind === 'query_mod_path_platform'
      && notes[0].detail.includes('linux: home:.factorio/mods | win32: appdata:Factorio/mods'),
    JSON.stringify(notes));
}

// A folder that depends on the platform AND on fs state within one
// platform is not platform-keyed: it stays bespoke.
function writeExt(name, src) {
  const dir = path.join(preloadDir, name);
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, 'index.js'), src);
  return dir;
}
const mixed = runOne(writeExt('game-mixed', `
const path = require('path');
const { app } = require('electron');
const { fs } = require('vortex-api');
function modPath() {
  if (process.platform === 'win32') return path.join(app.getPath('appData'), 'Mixed', 'mods');
  try { fs.statSync('/x'); return path.join(app.getPath('home'), '.mixed', 'a'); }
  catch (e) { return path.join(app.getPath('home'), '.mixed', 'b'); }
}
module.exports = { default: (context) => {
  context.registerGame({ id: 'mixed', name: 'Mixed', executable: () => 'mixed.exe',
    queryModPath: modPath, requiredFiles: [] });
  return true;
} };
`));
check('platform + fs dependence stays bespoke',
  !!mixed && mixed.game.query_mod_path.status === 'bespoke' && !mixed.game.executable.platforms,
  JSON.stringify(mixed && mixed.game));

// Module-scope platform capture: the folder is chosen once at load, so only
// a fresh load per platform scenario reveals that it is platform-dependent.
const captureDir = writeExt('game-capture', `
const path = require('path');
const { app } = require('electron');
const IS_LINUX = process.platform === 'linux';
const MODS = IS_LINUX
  ? path.join(app.getPath('home'), '.capture', 'mods')
  : path.join(app.getPath('appData'), 'Capture', 'mods');
module.exports = { default: (context) => {
  context.registerGame({ id: 'capture', name: 'Capture', executable: () => 'capture.exe',
    queryModPath: () => MODS, requiredFiles: [] });
  return true;
} };
`);
const capture = runOne(captureDir);
const captureQmp = capture && capture.game && capture.game.query_mod_path;
check('module-scope platform capture stays bespoke', !!captureQmp && captureQmp.status === 'bespoke',
  JSON.stringify(captureQmp));
check('module-scope capture detail names both folders',
  ((capture && capture.bespoke) || []).some((b) => b.kind === 'query_mod_path'
    && b.detail.includes('home:.capture/mods') && b.detail.includes('appdata:Capture/mods')),
  JSON.stringify(capture && capture.bespoke));

console.log(failures ? `shim.selftest: ${failures} failure(s)` : 'shim.selftest: all checks passed');
process.exit(failures ? 1 : 0);
