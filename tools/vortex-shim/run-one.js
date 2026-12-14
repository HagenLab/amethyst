'use strict';
/**
 * Child entry point: `node run-one.js <extension-dir>` prints ONE JSON line
 * (the recording) on stdout. All extension console noise goes to stderr and
 * is discarded by the parent. A hard timeout in the parent kills runaways.
 *
 * SPDX-License-Identifier: GPL-3.0-only
 */
const { runExtension } = require('./shim');

(async () => {
  const dir = process.argv[2];
  if (!dir) { process.stderr.write('usage: run-one.js <extension-dir>\n'); process.exit(2); }
  try {
    const recording = await runExtension(dir);
    process.stdout.write(`${JSON.stringify(recording)}\n`);
  } catch (e) {
    process.stdout.write(`${JSON.stringify({
      status: 'failed', errors: [String((e && e.stack) || e).slice(0, 800)],
      game: null, mod_types: [], installers: [], tools: [], registrations: {},
      other_registrations: [], required_extensions: [], once_callbacks: 0,
      has_load_order: false, has_load_order_page: false, store_lookups: [],
      external_modules: [], shim_fs_calls: [], bespoke: [],
    })}\n`);
  }
  // Extensions may leave timers/handles behind; exit explicitly.
  process.exit(0);
})();
