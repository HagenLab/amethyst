'use strict';
/**
 * Fetch (and discover) the pinned Nexus community Vortex game extensions
 * listed in community-extensions.pin.json.
 *
 * Usage:
 *   node tools/vortex-shim/fetch-community.js fetch <community-dir> [--cache <dir>]
 *   node tools/vortex-shim/fetch-community.js discover [--commit <sha>] [--cache <dir>]
 *
 * fetch: for every pinned (repo, commit) it makes a depth-1, blobless,
 *   sparse git fetch of exactly the files the pin lists (never the repo's
 *   assets, zips or history), checks the checkout is the pinned commit, and
 *   copies each entry's files to <community-dir>/<dir>/ (from <dir>/ in the
 *   repo, or from `repo_subdir`; "" = repo root). This is what CI runs before
 *   build-community.js and generate.js.
 *
 * discover: re-derives the entries of the pin file's default repo (the
 *   top-level `repo`, e.g. ChemGuy1611/ChemBoy1-Vortex-Games) from that repo
 *   at the pinned commit (or --commit, which also bumps the pin): every
 *   top-level `game-*` directory with an index.js becomes one entry listing
 *   its top-level *.js / *.json files (helper modules such as downloader.js
 *   and the info.json carrying author/version/Nexus ids), with
 *   `nexus_extension` from info.json's Nexus site mod id. Entries pinned to
 *   another repo (their own `repo`), extra fields of existing entries, and
 *   the `skipped` map (dir -> reason, e.g. a game id vortex-games already
 *   provides) are kept. Review the pin diff, regenerate, commit together.
 *
 * Requires Node >= 18 and git >= 2.27 (sparse-checkout --stdin, --filter).
 *
 * SPDX-License-Identifier: GPL-3.0-only
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawnSync } = require('child_process');

const pinPath = path.join(__dirname, 'community-extensions.pin.json');

function fail(msg) {
  process.stderr.write(`fetch-community.js: ${msg}\n`);
  process.exit(2);
}

function git(cwd, args, input) {
  const res = spawnSync('git', args, { cwd, encoding: 'utf8', input, maxBuffer: 64 * 1024 * 1024 });
  if (res.status !== 0) fail(`git ${args.join(' ')} (in ${cwd}) failed: ${(res.stderr || res.error || '').toString().trim()}`);
  return res.stdout;
}

function readPin() { return JSON.parse(fs.readFileSync(pinPath, 'utf8')); }

function entryMeta(pin, ext) {
  const repo = ext.repo || pin.repo;
  const commit = ext.commit || pin.commit;
  const sub = ext.repo_subdir !== undefined ? ext.repo_subdir : ext.dir;
  return { repo, commit, prefix: sub === '' ? '' : `${sub.replace(/\/+$/, '')}/` };
}

/**
 * Sparse, blobless, depth-1 checkout of `patterns` from repo@commit into
 * `dir` (reused when it already holds that commit). Returns `dir`.
 */
function sparseCheckout(dir, repo, commit, patterns) {
  if (!/^[0-9a-f]{40}$/.test(commit)) fail(`${repo}: commit must be a 40-char sha, got ${commit}`);
  if (!/^[\w.-]+\/[\w.-]+$/.test(repo)) fail(`bad repo ${repo}`);
  fs.mkdirSync(dir, { recursive: true });
  if (!fs.existsSync(path.join(dir, '.git'))) {
    git(dir, ['init', '-q']);
    git(dir, ['remote', 'add', 'origin', `https://github.com/${repo}.git`]);
  }
  git(dir, ['config', 'core.sparseCheckout', 'true']);
  git(dir, ['sparse-checkout', 'set', '--no-cone', '--stdin'], `${patterns.join('\n')}\n`);
  git(dir, ['fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', commit]);
  git(dir, ['checkout', '-q', '--detach', 'FETCH_HEAD']);
  const head = git(dir, ['rev-parse', 'HEAD']).trim();
  if (head !== commit) fail(`${repo}: checked out ${head}, pinned ${commit}`);
  return dir;
}

function cacheDirFor(cache, repo, commit) {
  return path.join(cache, `${repo.replace('/', '__')}@${commit}`);
}

// Sparse patterns match literally except for these glob characters.
function literalPattern(p) { return `/${p.replace(/([*?[\]\\!#])/g, '\\$1')}`; }

function cmdFetch(outDir, cache) {
  const pin = readPin();
  const groups = new Map();
  for (const ext of pin.extensions || []) {
    const m = entryMeta(pin, ext);
    const key = `${m.repo}@${m.commit}`;
    if (!groups.has(key)) groups.set(key, { repo: m.repo, commit: m.commit, items: [] });
    for (const f of ext.files) groups.get(key).items.push({ dir: ext.dir, src: `${m.prefix}${f}`, dest: f });
  }
  let count = 0;
  for (const g of groups.values()) {
    const checkout = sparseCheckout(cacheDirFor(cache, g.repo, g.commit), g.repo, g.commit,
      [...new Set(g.items.map((i) => literalPattern(i.src)))]);
    for (const it of g.items) {
      const from = path.join(checkout, it.src);
      if (!fs.existsSync(from)) fail(`${g.repo}@${g.commit}: pinned file ${it.src} (${it.dir}) does not exist`);
      const to = path.join(outDir, it.dir, it.dest);
      fs.mkdirSync(path.dirname(to), { recursive: true });
      fs.copyFileSync(from, to);
      count += 1;
    }
    process.stderr.write(`fetch-community.js: ${g.repo}@${g.commit}: ${new Set(g.items.map((i) => i.dir)).size} extension(s)\n`);
  }
  process.stderr.write(`fetch-community.js: copied ${count} file(s) to ${outDir}\n`);
}

function cmdDiscover(commitArg, cache) {
  const pin = readPin();
  const commit = commitArg || pin.commit;
  const checkout = sparseCheckout(cacheDirFor(cache, pin.repo, commit), pin.repo, commit,
    ['/game-*/*.js', '/game-*/*.json']);
  const skipped = pin.skipped || {};
  const existing = new Map((pin.extensions || []).filter((e) => !e.repo).map((e) => [e.dir, e]));
  const dirs = fs.readdirSync(checkout)
    .filter((d) => d.startsWith('game-') && fs.existsSync(path.join(checkout, d, 'index.js')))
    .sort();
  const discovered = [];
  for (const dir of dirs) {
    if (Object.prototype.hasOwnProperty.call(skipped, dir)) continue;
    const files = fs.readdirSync(path.join(checkout, dir))
      .filter((f) => /\.(js|json)$/.test(f) && fs.statSync(path.join(checkout, dir, f)).isFile())
      .sort((a, b) => (a === 'index.js' ? -1 : b === 'index.js' ? 1 : a.localeCompare(b)));
    let info = {};
    try { info = JSON.parse(fs.readFileSync(path.join(checkout, dir, 'info.json'), 'utf8')); } catch { info = {}; }
    const prev = existing.get(dir) || {};
    const entry = { dir };
    const modId = Number.isInteger(info.modId) ? info.modId : null;
    if (modId) entry.nexus_extension = `https://www.nexusmods.com/site/mods/${modId}`;
    else if (prev.nexus_extension) entry.nexus_extension = prev.nexus_extension;
    for (const [k, v] of Object.entries(prev)) {
      if (!['dir', 'files', 'nexus_extension'].includes(k)) entry[k] = v;
    }
    entry.files = files;
    discovered.push(entry);
  }
  const missing = Object.keys(skipped).filter((d) => !dirs.includes(d));
  if (missing.length) process.stderr.write(`fetch-community.js: skipped dirs not in ${pin.repo}@${commit}: ${missing.join(', ')}\n`);
  const others = (pin.extensions || []).filter((e) => e.repo);
  const out = { ...pin, commit };
  if (commit !== pin.commit) {
    out.commit_date = git(checkout, ['log', '-1', '--format=%cs', 'HEAD']).trim();
  }
  out.extensions = [...discovered, ...others].sort((a, b) => a.dir.localeCompare(b.dir));
  fs.writeFileSync(pinPath, `${JSON.stringify(out, null, 2)}\n`);
  process.stderr.write(`fetch-community.js: ${discovered.length} ${pin.repo}@${commit} extension(s) + ${others.length} from other repos pinned (${Object.keys(skipped).length} skipped)\n`);
}

function main() {
  const argv = process.argv.slice(2);
  const cmd = argv.shift();
  let cache = null;
  let commit = null;
  const pos = [];
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--cache') { cache = argv[i + 1]; i += 1; }
    else if (argv[i] === '--commit') { commit = argv[i + 1]; i += 1; }
    else pos.push(argv[i]);
  }
  cache = cache || path.join(os.tmpdir(), 'vortex-community-git');
  if (cmd === 'fetch' && pos.length === 1 && !commit) cmdFetch(path.resolve(pos[0]), cache);
  else if (cmd === 'discover' && pos.length === 0) cmdDiscover(commit, cache);
  else fail('usage: fetch-community.js fetch <community-dir> [--cache <dir>] | discover [--commit <sha>] [--cache <dir>]');
}

main();
