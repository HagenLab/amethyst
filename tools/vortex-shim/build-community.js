'use strict';
/**
 * Build step for pinned community extensions that ship TypeScript sources
 * instead of a bundled index.js (e.g. Nexus-Mods/game-palworld). Runs after
 * the pinned files are fetched and before generate.js records them.
 *
 * Usage:
 *   node tools/vortex-shim/build-community.js <community-dir> <typescript-dir>
 *
 * For every entry in community-extensions.pin.json with a `build` block it
 * transpiles each fetched `.ts`/`.tsx` file under `build.root` with the
 * extension's own tsconfig.json compiler options (TypeScript's
 * transpileModule: per file, no type check, no bundling) and writes CommonJS
 * `.js` files to `<community-dir>/<dir>/`, so `<dir>/index.js` exists and its
 * `require('vortex-api')` etc. go through the shim's module stubs exactly as
 * a webpack bundle's externals would. It also writes info.json from
 * package.json the way the extension's createinfojson.js does (minus the
 * build timestamp, so recordings stay reproducible).
 *
 * `<typescript-dir>` is a `typescript` package directory (CI installs it
 * with `npm install --prefix /tmp/tsc typescript@<build.typescript>`); its
 * version must equal the pinned `build.typescript`. Requires Node >= 18.
 *
 * SPDX-License-Identifier: GPL-3.0-only
 */
const fs = require('fs');
const path = require('path');

const pinPath = path.join(__dirname, 'community-extensions.pin.json');

function fail(msg) {
  process.stderr.write(`build-community.js: ${msg}\n`);
  process.exit(2);
}

function main() {
  const [communityDir, tsDir] = process.argv.slice(2);
  if (!communityDir || !tsDir) fail('usage: build-community.js <community-dir> <typescript-dir>');
  const pin = JSON.parse(fs.readFileSync(pinPath, 'utf8'));
  const builds = (pin.extensions || []).filter((e) => e.build);
  if (!builds.length) return;
  // eslint-disable-next-line import/no-dynamic-require, global-require
  const ts = require(path.resolve(tsDir));
  for (const ext of builds) {
    const { build } = ext;
    if (ts.version !== build.typescript) {
      fail(`${ext.dir} pins typescript ${build.typescript}, ${tsDir} is ${ts.version}`);
    }
    const extDir = path.join(communityDir, ext.dir);
    const tsconfig = JSON.parse(fs.readFileSync(path.join(extDir, build.tsconfig), 'utf8'));
    const converted = ts.convertCompilerOptionsFromJson(tsconfig.compilerOptions || {}, extDir);
    if (converted.errors.length) {
      fail(`${ext.dir}/${build.tsconfig}: ${converted.errors.map((d) => ts.flattenDiagnosticMessageText(d.messageText, ' ')).join('; ')}`);
    }
    // Per-file transpile: output paths are computed here, so rootDir/outDir
    // (which transpileModule would check against the bare file name) go.
    const compilerOptions = { ...converted.options, sourceMap: false, inlineSourceMap: false, declaration: false };
    delete compilerOptions.rootDir;
    delete compilerOptions.outDir;
    const root = build.root.replace(/\/+$/, '');
    let count = 0;
    for (const rel of ext.files) {
      if (!/\.tsx?$/.test(rel) || /\.d\.ts$/.test(rel)) continue;
      if (!rel.startsWith(`${root}/`)) fail(`${ext.dir}: ${rel} is outside build.root ${root}`);
      const src = fs.readFileSync(path.join(extDir, rel), 'utf8');
      const out = ts.transpileModule(src, { compilerOptions, fileName: rel, reportDiagnostics: true });
      const diags = (out.diagnostics || []).filter((d) => d.category === ts.DiagnosticCategory.Error);
      if (diags.length) {
        fail(`${ext.dir}/${rel}: ${diags.map((d) => ts.flattenDiagnosticMessageText(d.messageText, ' ')).join('; ')}`);
      }
      const dest = path.join(extDir, rel.slice(root.length + 1).replace(/\.tsx?$/, '.js'));
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, out.outputText);
      count += 1;
    }
    if (!fs.existsSync(path.join(extDir, 'index.js'))) fail(`${ext.dir}: no index.js after transpiling ${root}/`);
    // The fetched package.json may say "type": "module" (game-palworld
    // does); Vortex loads the webpack bundle as CommonJS regardless, so the
    // build dir gets a CommonJS package.json and the original is kept as
    // package.source.json (re-runs read that copy).
    const srcPkgPath = path.join(extDir, 'package.source.json');
    if (!fs.existsSync(srcPkgPath)) fs.renameSync(path.join(extDir, 'package.json'), srcPkgPath);
    fs.writeFileSync(path.join(extDir, 'package.json'), '{ "type": "commonjs" }\n');
    const pkg = JSON.parse(fs.readFileSync(srcPkgPath, 'utf8'));
    const info = {
      name: (pkg.config && pkg.config.extensionName) || pkg.name,
      author: pkg.author,
      version: pkg.version,
      description: pkg.description,
    };
    fs.writeFileSync(path.join(extDir, 'info.json'), `${JSON.stringify(info, null, 2)}\n`);
    process.stderr.write(`build-community.js: ${ext.dir}: transpiled ${count} file(s) with typescript ${ts.version}\n`);
  }
}

main();
