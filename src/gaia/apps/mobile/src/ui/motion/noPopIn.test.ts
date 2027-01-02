// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Owner's rule: nothing appears or disappears instantly. A Notice, banner, error line or Chip rendered
// conditionally pops in and out unless it sits inside <Presence>. This counts those per file in
// src/features/**/*.tsx against noPopIn.baseline.json, which may only go down. Wrap the element in
// <Presence> (see src/ui/motion) to remove an offender, then lower the baseline: run with
// UPDATE_NO_POP_IN_BASELINE=1 to rewrite it.

import { readdirSync, readFileSync, statSync, writeFileSync } from 'fs';
import { join, relative, resolve } from 'path';

const ROOT = resolve(__dirname, '../..');
const FEATURES = join(ROOT, 'features');
const BASELINE = resolve(__dirname, 'noPopIn.baseline.json');
const ELEMENTS = ['Notice', 'ScreenBanner', 'InlineError', 'Chip'];
const NAMES = ELEMENTS.join('|');
// `cond && <X` and `cond ? <X ... : null`, the opening parenthesis and line breaks allowed in between.
const AND = new RegExp(String.raw`&&\s*\(?\s*<(${NAMES})\b`, 'g');
const TERNARY = new RegExp(String.raw`\?\s*\(?\s*<(${NAMES})\b`, 'g');
const ELSE_NULL = /:\s*(null|undefined|false)\s*\)?\s*\}/;

export interface Offender {
    file: string;
    line: number;
    element: string;
}

function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return name === 'node_modules' ? [] : sourceFiles(path);
        return name.endsWith('.tsx') && !/\.test\.tsx$/.test(name) ? [path] : [];
    });
}

/** True when index `at` sits between an unclosed <Presence ...> and its </Presence>. */
function insidePresence(code: string, at: number): boolean {
    const before = code.slice(0, at);
    const opens = (before.match(/<Presence\b/g) ?? []).length;
    const closes = (before.match(/<\/Presence>/g) ?? []).length;
    return opens > closes;
}

/** Every conditionally rendered element of the watched kinds outside a <Presence>. */
export function scanSource(code: string, file: string): Offender[] {
    const found: (Offender & { index: number })[] = [];
    const add = (index: number, element: string) => {
        if (insidePresence(code, index)) return;
        found.push({ file, line: code.slice(0, index).split('\n').length, element, index });
    };
    for (const m of code.matchAll(AND)) add(m.index, m[1]);
    for (const m of code.matchAll(TERNARY)) {
        // A ternary between two elements swaps one for another; only one that ends in null removes it.
        if (ELSE_NULL.test(code.slice(m.index, m.index + 1500))) add(m.index, m[1]);
    }
    return found.sort((a, b) => a.index - b.index).map(({ file, line, element }) => ({ file, line, element }));
}

function scanAll(): Offender[] {
    return sourceFiles(FEATURES).flatMap((path) => scanSource(readFileSync(path, 'utf8'), relative(ROOT, path)));
}

describe('scanSource', () => {
    it('flags a conditional Notice, Chip, ScreenBanner and InlineError', () => {
        const code = `<>{a && <Notice tone="info" />}{b ? <Chip label="x" /> : null}{c && (\n<ScreenBanner />)}{d && <InlineError />}</>`;
        expect(scanSource(code, 'x.tsx').map((o) => o.element)).toEqual(['Notice', 'Chip', 'ScreenBanner', 'InlineError']);
    });

    it('reports the line', () => {
        expect(scanSource('<>\n\n{a && <Notice />}</>', 'x.tsx')[0].line).toBe(3);
    });

    it('lets one inside a Presence, an unconditional one, and a swap between two elements through', () => {
        const code = `<Presence show={a}>{a && <Notice />}</Presence><Notice /><>{b ? <Chip label="a" /> : <Chip label="b" />}</>`;
        expect(scanSource(code, 'x.tsx')).toEqual([]);
    });

    it('flags one after a closed Presence', () => {
        expect(scanSource('<Presence show><Chip label="a" /></Presence>{a && <Chip label="b" />}', 'x.tsx')).toHaveLength(1);
    });
});

describe('pop-in guard', () => {
    it('finds no more conditional Notices, banners, error lines or Chips outside <Presence> than the baseline', () => {
        const offenders = scanAll();
        const counts: Record<string, number> = {};
        for (const o of offenders) counts[o.file] = (counts[o.file] ?? 0) + 1;
        if (process.env.UPDATE_NO_POP_IN_BASELINE === '1') {
            writeFileSync(BASELINE, JSON.stringify({ total: offenders.length, files: counts }, null, 4) + '\n');
            return;
        }
        const baseline = JSON.parse(readFileSync(BASELINE, 'utf8')) as { total: number; files: Record<string, number> };
        const worse = Object.entries(counts).filter(([file, n]) => n > (baseline.files[file] ?? 0));
        const report = worse.flatMap(([file]) => offenders.filter((o) => o.file === file).map((o) => `${o.file}:${o.line} <${o.element}> appears and disappears with no motion`));
        expect(report).toEqual([]);
        expect(offenders.length).toBeLessThanOrEqual(baseline.total);
    });
});
