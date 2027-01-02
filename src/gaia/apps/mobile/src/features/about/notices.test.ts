// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import fs from 'fs';
import path from 'path';

import npmNotices from './notices.gen.json';

// The packages in the production bundles' source maps, from `expo export --dump-sourcemap` (scripts/notices-bundle.mjs).
const bundleRoots = JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', '..', 'scripts', 'notices-bundle.json'), 'utf8')) as string[];
const packageName = (root: string) => root.split('/node_modules/').at(-1) as string;

describe('notices.gen.json', () => {
    it('has an entry for every package in the production bundle (run `npm run notices` after the list or a version changes)', () => {
        expect(bundleRoots.length).toBeGreaterThan(100);
        const names = new Set(npmNotices.map((n) => n.name));
        expect(bundleRoots.map(packageName).filter((name) => !names.has(name))).toEqual([]);
    });

    it('gives every package a license id and some license text, once per name and version, sorted by name', () => {
        const ids = npmNotices.map((n) => `${n.name}@${n.version}`);
        expect(new Set(ids).size).toBe(ids.length);
        for (const n of npmNotices) {
            expect(n.license.trim()).not.toBe('');
            expect(n.licenseText.trim()).not.toBe('');
        }
        const names = npmNotices.map((n) => n.name.toLowerCase());
        expect(names).toEqual([...names].sort((a, b) => a.localeCompare(b, 'en')));
    });

    it('never ships a bare "Licensed under" line: a package without a license file gets the canonical text and a copyright line', () => {
        const derived = npmNotices.filter((n) => (n as { derived?: boolean }).derived);
        expect(derived.length).toBeGreaterThan(0);
        for (const n of derived) {
            expect(n.licenseText).toMatch(/^Copyright \(c\) \S/m);
            expect(n.licenseText.length).toBeGreaterThan(500);
        }
        expect(npmNotices.filter((n) => /^Licensed under \S+\.\s*$/.test(n.licenseText.split('\n\n')[0]) && n.licenseText.length < 300)).toEqual([]);
    });
});
