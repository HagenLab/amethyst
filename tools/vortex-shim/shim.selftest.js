'use strict';
/**
 * Node selftest for the recording shim + generator CLI. Run in CI after
 * fetching the pinned vortex-games tree:
 *
 *   node tools/vortex-shim/shim.selftest.js <vortex-games-dir>
 *
 * Covers the two host/shape hazards CodeRabbit flagged, plus (3) the
 * queryModPath known-user-folder rules (classifyKnownFolder + recordings):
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
  // platform-dependent: Linux ~/.factorio vs Windows AppData
  ['game-factorio', { value: null, status: 'bespoke' }, 'home:.factorio/mods | appdata:Factorio/mods'],
  // fs-dependent: GC3Crusade only when it exists
  ['game-galciv3', { value: null, status: 'bespoke' }, 'documents:My Games/GalCiv3 | documents:My Games/GC3Crusade'],
];
for (const [dir, want, detail] of qmpCases) {
  const recording = runOne(path.join(sourceDir, dir));
  const got = recording && recording.game && recording.game.query_mod_path;
  check(`${dir}: query_mod_path`, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
  const qmpBespoke = ((recording && recording.bespoke) || []).filter((b) => b.kind === 'query_mod_path');
  check(`${dir}: query_mod_path bespoke entry`,
    detail ? qmpBespoke.some((b) => b.detail.includes(detail)) : qmpBespoke.length === 0,
    JSON.stringify(qmpBespoke));
}

// Module-scope platform capture: the folder is chosen once at load, so only
// a fresh load per platform scenario reveals that it is platform-dependent.
const captureDir = path.join(preloadDir, 'game-capture');
fs.mkdirSync(captureDir);
fs.writeFileSync(path.join(captureDir, 'index.js'), `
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
