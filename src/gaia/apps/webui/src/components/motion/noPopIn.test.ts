// @vitest-environment node
// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Nothing appears or disappears instantly. A notice, banner or error line rendered
// conditionally (`cond && <X`, `cond ? <X /> : null`) pops in and out unless it sits inside <Presence>.
// This counts those per file in src/**/*.tsx against noPopIn.baseline.json, which may only go down.
// Wrap the element in <Presence> (see this folder) to remove an offender, then lower the baseline:
// run with UPDATE_NO_POP_IN_BASELINE=1 to rewrite it.

import { readdirSync, readFileSync, statSync, writeFileSync } from 'fs';
import { join, relative, resolve, sep } from 'path';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(__dirname, '../..'); // src/
const BASELINE = resolve(__dirname, 'noPopIn.baseline.json');
const COMPONENTS = ['ConnectionBanner', 'ConnectorRetryBanner', 'ExportErrorBar', 'ErrorNotice'];
const CLASSES = ['app-notice', 'error-banner'];
// An element is watched by name, or by a className holding a watched class (any tag, string or template).
const WATCHED = String.raw`(?:(${COMPONENTS.join('|')})\b|[a-z][\w-]*\b[^<>]*?\bclassName=(?:"[^"]*|\{\`[^\`]*|\{'[^']*)\b(${CLASSES.join('|')})\b)`;
const AND = new RegExp(String.raw`&&\s*\(?\s*<${WATCHED}`, 'g');
const TERNARY = new RegExp(String.raw`\?\s*\(?\s*<${WATCHED}`, 'g');
const ELSE_NULL = /:\s*(null|undefined|false)\s*\)?\s*\}/;

export interface Offender {
    file: string;
    line: number;
    element: string;
}

function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return name === 'node_modules' || name === '__tests__' ? [] : sourceFiles(path);
        return name.endsWith('.tsx') && !/\.test\.tsx$/.test(name) ? [path] : [];
    });
}

/** True when index `at` sits between an unclosed <Presence ...> and its </Presence> (or inside <AnimatedRows). */
function insidePresence(code: string, at: number): boolean {
    const before = code.slice(0, at);
    const opens = (before.match(/<Presence\b/g) ?? []).length;
    const closes = (before.match(/<\/Presence>/g) ?? []).length;
    return opens > closes;
}

/** Every conditionally rendered watched element outside a <Presence>. */
export function scanSource(code: string, file: string): Offender[] {
    const found: (Offender & { index: number })[] = [];
    const add = (index: number, element: string) => {
        if (insidePresence(code, index)) return;
        found.push({ file, line: code.slice(0, index).split('\n').length, element, index });
    };
    for (const m of code.matchAll(AND)) add(m.index, m[1] ?? m[2]);
    for (const m of code.matchAll(TERNARY)) {
        // A ternary between two elements swaps one for another; only one that ends in null removes it.
        if (ELSE_NULL.test(code.slice(m.index, m.index + 1500))) add(m.index, m[1] ?? m[2]);
    }
    return found.sort((a, b) => a.index - b.index).map(({ file, line, element }) => ({ file, line, element }));
}

function scanAll(): Offender[] {
    return sourceFiles(ROOT).flatMap((path) => scanSource(readFileSync(path, 'utf8'), relative(ROOT, path).split(sep).join('/')));
}

function perFile(offenders: Offender[]): Record<string, number> {
    const counts: Record<string, number> = {};
    for (const o of offenders) counts[o.file] = (counts[o.file] ?? 0) + 1;
    return Object.fromEntries(Object.entries(counts).sort(([a], [b]) => a.localeCompare(b)));
}

describe('scanSource', () => {
    it('flags a conditional banner, error bar, error notice and app-notice or error-banner element', () => {
        const code = `<>{a && <ConnectionBanner />}{b ? <ExportErrorBar /> : null}{c && (\n<ErrorNotice message="x" />)}`
            + `{d && <div className="app-notice is-warning">x</div>}{e && (<p className="error-banner">y</p>)}</>`;
        expect(scanSource(code, 'x.tsx').map((o) => o.element)).toEqual([
            'ConnectionBanner', 'ExportErrorBar', 'ErrorNotice', 'app-notice', 'error-banner',
        ]);
    });

    it('reports the line', () => {
        expect(scanSource('<>\n\n{a && <ConnectorRetryBanner />}</>', 'x.tsx')[0].line).toBe(3);
    });

    it('lets one inside a Presence, an unconditional one, and a swap between two elements through', () => {
        const code = `<Presence show={a}>{a && <ConnectionBanner />}</Presence><ErrorNotice /><>{b ? <ErrorNotice message="a" /> : <ErrorNotice message="b" />}</>`;
        expect(scanSource(code, 'x.tsx')).toEqual([]);
    });

    it('flags one after a closed Presence', () => {
        expect(scanSource('<Presence show><ErrorNotice /></Presence>{a && <ErrorNotice />}', 'x.tsx')).toHaveLength(1);
    });
});

describe('no pop-in', () => {
    const offenders = scanAll();
    const counts = perFile(offenders);

    it('has no more conditional notices outside a Presence than the baseline, and records any fewer', () => {
        if (process.env.UPDATE_NO_POP_IN_BASELINE) {
            const total = offenders.length;
            writeFileSync(BASELINE, `${JSON.stringify({ total, files: counts }, null, 4)}\n`);
            return;
        }
        const baseline = JSON.parse(readFileSync(BASELINE, 'utf8')) as { total: number; files: Record<string, number> };
        const more = Object.entries(counts).filter(([file, n]) => n > (baseline.files[file] ?? 0));
        const fewer = Object.entries(baseline.files).filter(([file, n]) => (counts[file] ?? 0) < n);
        const where = (file: string) => offenders.filter((o) => o.file === file).map((o) => `${o.file}:${o.line} <${o.element}>`).join('\n  ');
        expect(
            more.map(([file]) => `${file} gained one; wrap it in <Presence> (components/motion):\n  ${where(file)}`),
        ).toEqual([]);
        expect(
            fewer.map(([file]) => `${file} lost one; lower the baseline with UPDATE_NO_POP_IN_BASELINE=1`),
        ).toEqual([]);
    });
});
