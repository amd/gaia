// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Lists the npm packages whose code is in the production bundles, from the source maps of
//   APP_ENV=production npx expo export --platform ios --platform android --dump-sourcemap --output-dir <dir>
//   node scripts/notices-bundle.mjs <dir> <out.json>
// and writes their roots (relative to node_modules, nested ones included) for notices.mjs.
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const [dir, out] = process.argv.slice(2);
if (!dir || !out) {
    console.error('usage: node scripts/notices-bundle.mjs <expo export dir> <out.json>');
    process.exit(2);
}

function maps(d) {
    return readdirSync(d).flatMap((f) => {
        const p = join(d, f);
        if (statSync(p).isDirectory()) return maps(p);
        return f.endsWith('.map') ? [p] : [];
    });
}

const roots = new Set();
const files = maps(dir);
if (!files.length) {
    console.error(`notices-bundle: no .map files under ${dir}; did the export run with --dump-sourcemap?`);
    process.exit(1);
}
for (const file of files) {
    for (const source of JSON.parse(readFileSync(file, 'utf8')).sources ?? []) {
        // Every node_modules segment starts a package; the last one is the package that owns the file.
        const i = source.lastIndexOf('node_modules/');
        if (i < 0) continue;
        const tail = source.slice(i + 'node_modules/'.length).split('/');
        const name = tail[0].startsWith('@') ? `${tail[0]}/${tail[1]}` : tail[0];
        const chain = [];
        let rest = source;
        for (let at = rest.indexOf('node_modules/'); at >= 0; at = rest.indexOf('node_modules/')) {
            rest = rest.slice(at + 'node_modules/'.length);
            const parts = rest.split('/');
            const n = parts[0].startsWith('@') ? `${parts[0]}/${parts[1]}` : parts[0];
            chain.push(n);
            rest = rest.slice(n.length);
        }
        if (chain.at(-1) !== name) throw new Error(`notices-bundle: could not read the package of ${source}`);
        roots.add(chain.join('/node_modules/'));
    }
}
writeFileSync(out, `${JSON.stringify([...roots].sort(), null, 1)}\n`);
console.log(`notices-bundle: ${roots.size} package roots from ${files.length} source maps`);
