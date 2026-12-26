// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Writes src/features/about/notices.gen.json: one {name, version, license, licenseText} per npm package whose code is
// in the production bundles (the roots listed in scripts/notices-bundle.json, which notices-bundle.mjs makes from the
// source maps of `expo export --dump-sourcemap`), for Settings > About > Open source licenses.
//   node scripts/notices.mjs           write the file
//   node scripts/notices.mjs --check   exit 1 if the committed file is stale
// A package with no license file gets its SPDX license's canonical text (scripts/notices-data/) with a copyright line from
// its package.json author, else its repository's owner, and `derived: true`; the run prints those names.
import { existsSync, readdirSync, readFileSync, realpathSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');
const out = resolve(root, 'src/features/about/notices.gen.json');

const LICENSE_FILE = /^(licen[sc]e|licen[sc]es|copying|unlicen[sc]e)([-._ ].*)?(\.(md|txt|markdown))?$/i;

function readJson(file) {
    return JSON.parse(readFileSync(file, 'utf8'));
}

function licenseId(pkg) {
    const { license, licenses } = pkg;
    if (typeof license === 'string') return license;
    if (license && typeof license === 'object' && typeof license.type === 'string') return license.type;
    if (Array.isArray(licenses)) {
        const ids = licenses.map((l) => (typeof l === 'string' ? l : l?.type)).filter(Boolean);
        if (ids.length) return ids.length === 1 ? ids[0] : `(${ids.join(' OR ')})`;
    }
    return 'UNKNOWN';
}

function repositoryUrl(pkg) {
    const raw = typeof pkg.repository === 'string' ? pkg.repository : pkg.repository?.url;
    if (!raw) return typeof pkg.homepage === 'string' ? pkg.homepage : null;
    if (/^[\w.-]+\/[\w.-]+$/.test(raw)) return `https://github.com/${raw}`;
    return raw.replace(/^git\+/, '').replace(/^git:\/\//, 'https://').replace(/^ssh:\/\/git@/, 'https://').replace(/\.git$/, '');
}

function licenseFiles(dir) {
    return readdirSync(dir)
        .filter((f) => LICENSE_FILE.test(f) && statSync(join(dir, f)).isFile())
        .sort();
}

function readText(file) {
    return readFileSync(file, 'utf8').replace(/\r\n?/g, '\n').trim();
}

const TEMPLATES = ['MIT', 'ISC', 'BSD-2-Clause', 'BSD-3-Clause', 'Apache-2.0'];
// Monorepos whose own LICENSE names the holder; the package carries no file of its own.
const KNOWN_HOLDERS = [[/^(@react-native\/|metro)/, 'Meta Platforms, Inc. and affiliates']];

function authorName(pkg) {
    const author = Array.isArray(pkg.author) ? pkg.author[0] : pkg.author;
    const raw = typeof author === 'string' ? author : author?.name;
    return raw ? raw.replace(/\s*[<(].*$/, '').trim() || null : null;
}

// Holders a package's own fields get wrong or leave out, by package name.
const HOLDER_OVERRIDES = { '@mathjax/mathjax-tex-font': 'The MathJax Consortium' };

function holder(pkg) {
    if (HOLDER_OVERRIDES[pkg.name]) return HOLDER_OVERRIDES[pkg.name];
    const repo = repositoryUrl(pkg) ?? '';
    for (const [pattern, name] of KNOWN_HOLDERS) if (pattern.test(pkg.name)) return name;
    return authorName(pkg) ?? repo.match(/github\.com\/([^/]+)\//)?.[1] ?? null;
}

function derivedText(pkg, license) {
    const name = holder(pkg);
    if (!name || !TEMPLATES.includes(license)) {
        throw new Error(`notices: ${pkg.name}@${pkg.version} has no license file and no canonical text or holder to build one from (license ${license}, holder ${name}). Add it to scripts/notices-data or KNOWN_HOLDERS.`);
    }
    return readText(join(here, 'notices-data', `${license}.txt`)).replace('{copyright}', `Copyright (c) ${name}`);
}

function entry(dir, pkg) {
    const license = licenseId(pkg);
    const files = licenseFiles(dir);
    if (files.length) {
        const texts = files.map((f) => readText(join(dir, f))).filter(Boolean);
        // Dual-license packages ship one file each; both texts belong to the notice.
        if (texts.length) return { entry: { name: pkg.name, version: pkg.version, license, licenseText: [...new Set(texts)].join('\n\n---\n\n') } };
    }
    return { entry: { name: pkg.name, version: pkg.version, license, licenseText: derivedText(pkg, license), derived: true }, derived: `${pkg.name}@${pkg.version}` };
}

/** The bundled packages' directories: each root names its nested node_modules chain from the app's. */
function bundledDirs() {
    const roots = readJson(join(here, 'notices-bundle.json'));
    return roots.map((r) => {
        const dir = join(root, 'node_modules', r);
        if (!existsSync(join(dir, 'package.json'))) throw new Error(`notices: ${r} is in scripts/notices-bundle.json but not installed at ${dir}. Run npm install in src/gaia/apps/mobile, or refresh the list (see notices-bundle.mjs).`);
        return realpathSync(dir);
    });
}

export function collect() {
    const seen = new Map();
    const derived = [];
    for (const dir of bundledDirs()) {
        const pkg = readJson(join(dir, 'package.json'));
        const key = `${pkg.name}@${pkg.version}`;
        if (seen.has(key)) continue;
        const made = entry(dir, pkg);
        seen.set(key, made.entry);
        if (made.derived) derived.push(made.derived);
    }
    const packages = [...seen.values()].sort(
        (a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase(), 'en') || a.version.localeCompare(b.version, 'en', { numeric: true }),
    );
    return { packages, derived: derived.sort() };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
    const { packages, derived } = collect();
    const text = `${JSON.stringify(packages, null, 1)}\n`;
    if (process.argv.includes('--check')) {
        if (!existsSync(out) || readFileSync(out, 'utf8') !== text) {
            console.error('notices: src/features/about/notices.gen.json is stale. Run `npm run notices` and commit it.');
            process.exit(1);
        }
        console.log(`notices: up to date (${packages.length} packages)`);
    } else {
        writeFileSync(out, text);
        console.log(`notices: wrote ${packages.length} packages to ${out}`);
    }
    if (derived.length) console.log(`notices: ${derived.length} packages have no license file; text derived from the SPDX template (derived: true):\n  ${derived.join('\n  ')}`);
}
