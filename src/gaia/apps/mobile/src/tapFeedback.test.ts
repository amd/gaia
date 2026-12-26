// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Owner's rule: a tap never ends in nothing. This fails on a press handler whose failure or missing input leaves
// no trace on screen. See scanTapFeedback for what it catches; it cannot see a handler it can't resolve inside
// the same file, a disabled control, or a mutation whose error nothing renders.

import { readdirSync, readFileSync, statSync } from 'fs';
import { join, relative, resolve } from 'path';

import { scanTapFeedback } from './test-support/tapFeedbackScan';

const ROOT = resolve(__dirname);

function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return name === 'node_modules' || name === 'dev' ? [] : sourceFiles(path);
        return /\.tsx$/.test(name) && !/\.test\.tsx$/.test(name) ? [path] : [];
    });
}

describe('scanTapFeedback', () => {
    const scan = (body: string) => scanTapFeedback(`const a = () => <B onPress={${body}} />;`, 'x.tsx');

    it('flags an empty catch and a console-only catch inside an inline onPress', () => {
        expect(scan('async () => { try { await go(); } catch {} }')).toHaveLength(1);
        expect(scan("async () => { try { await go(); } catch (e) { console.error('no', e); } }")).toHaveLength(1);
    });

    it('flags a promise .catch that discards the error', () => {
        expect(scan('() => { go().catch(() => {}); }')).toHaveLength(1);
        expect(scan('() => { go().catch(() => undefined); }')).toHaveLength(1);
    });

    it('flags a bare return after an if at the top of an inline handler', () => {
        expect(scan('() => { if (!ready) return; go(); }')).toHaveLength(1);
        expect(scan('() => { if (!ready) { return; } go(); }')).toHaveLength(1);
    });

    it('follows a handler named in the same file', () => {
        const code = 'async function save() { try { await go(); } catch { /* nothing */ } }\nconst a = () => <B onPress={() => void save()} />;\nconst b = () => <B onPress={save} />;';
        expect(scanTapFeedback(code, 'x.tsx').map((f) => f.rule)).toEqual(['silent-catch']);
    });

    it('lets through a catch that shows something, a return with a value and an excused line', () => {
        expect(scan('async () => { try { await go(); } catch (e) { setError(e); } }')).toEqual([]);
        expect(scan('() => { if (!ready) return setNote(true); go(); }')).toEqual([]);
        expect(scan('() => {\n // tap-feedback: the spinner on the row\n if (!ready) return;\n go(); }')).toEqual([]);
    });

    it('ignores handlers that are not press handlers', () => {
        expect(scanTapFeedback('const a = () => <B onChange={() => { if (!x) return; }} />;', 'x.tsx')).toEqual([]);
    });
});

describe('every press handler in the app', () => {
    it('ends in something the person can see', () => {
        const offenders = ['features', 'app'].flatMap((dir) => sourceFiles(join(ROOT, dir)).flatMap((path) => scanTapFeedback(readFileSync(path, 'utf8'), relative(ROOT, path))));
        const lines = offenders.map((o) => `${o.file}:${o.line} ${o.rule}`);
        expect(lines).toEqual([]);
    });
});
