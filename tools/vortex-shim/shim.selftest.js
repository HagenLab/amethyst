'use strict';
/**
 * Node selftest for the recording shim + generator CLI. Run in CI after
 * fetching the pinned vortex-games tree:
 *
 *   node tools/vortex-shim/shim.selftest.js <vortex-games-dir>
 *
 * Covers the two host/shape hazards CodeRabbit flagged:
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

console.log(failures ? `shim.selftest: ${failures} failure(s)` : 'shim.selftest: all checks passed');
process.exit(failures ? 1 : 0);
