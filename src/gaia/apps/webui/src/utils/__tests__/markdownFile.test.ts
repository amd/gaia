// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { headingSlug, isTangled, onSameDrive, resolveLocalPath, splitFrontMatter, splitLongMarkdown } from '../markdownFile';

describe('splitFrontMatter', () => {
    it('takes YAML and TOML fields off the top', () => {
        expect(splitFrontMatter('---\ntitle: Tides\ntags:\n  - sea\n- x\n# note\n---\n# Hi\n')).toEqual({ fields: 'title: Tides\ntags:\n  - sea\n- x\n# note', body: '# Hi\n' });
        expect(splitFrontMatter('+++\r\ntitle = "Tides"\r\n+++\r\nHi').body).toBe('Hi');
        expect(splitFrontMatter('---\nالعنوان: المد\n---\nنص').fields).toBe('العنوان: المد');
    });

    it('leaves a document that only starts with a rule alone', () => {
        for (const text of ['---\n\nA paragraph of prose.\n\n---\nMore', '---\ntitle: x\nnever closed', 'Hi\n---\na: b\n---\n']) {
            expect(splitFrontMatter(text)).toEqual({ fields: '', body: text });
        }
    });

    it('hides fields that are still being written', () => {
        expect(splitFrontMatter('---\ntitle: Tides\nta', true)).toEqual({ fields: 'title: Tides\nta', body: '' });
    });
});

describe('resolveLocalPath', () => {
    const win = 'C:\\docs\\guide\\README.md';
    it('finds files beside and above the document', () => {
        expect(resolveLocalPath(win, 'img/a%20b.png?raw=true#x')).toBe('C:\\docs\\guide\\img\\a b.png');
        expect(resolveLocalPath(win, './../LICENSE')).toBe('C:\\docs\\LICENSE');
        expect(resolveLocalPath(win, 'file:///D:/x/y.md')).toBe('D:\\x\\y.md');
        expect(resolveLocalPath('/home/me/README.md', '../a/صورة.png')).toBe('/home/a/صورة.png');
        expect(resolveLocalPath('/home/me/README.md', '/etc/x')).toBe('/etc/x');
        expect(resolveLocalPath(win, '100%.md')).toBe('C:\\docs\\guide\\100%.md');
    });

    it.each([
        '\\\\server\\share\\a.png', '//server/share/a.png', '%5C%5Cserver%5Cshare%5Ca.png', 'file://server/share/a.png', 'file:////server/share/a',
        '\\\\?\\C:\\x', '/root-relative.png', 'javascript:alert(1)', 'data:text/html,x', 'vbscript:x', 'a.txt:stream', 'a%00.png', '#only', '',
    ])('names no file for %s', (target) => {
        expect(resolveLocalPath(win, target)).toBeNull();
    });

    it('climbing past the root stays on the drive', () => {
        expect(resolveLocalPath(win, '../../../../../Windows/win.ini')).toBe('C:\\Windows\\win.ini');
    });

    it('asks nothing of a network share the document itself is on', () => {
        expect(resolveLocalPath('\\\\server\\share\\README.md', 'a.png')).toBeNull();
    });
});

it('names headings the way GitHub does', () => {
    expect(headingSlug('Set up & run: `gaia init`')).toBe('set-up--run-gaia-init');
    expect(headingSlug('جدول المد')).toBe('جدول-المد');
});

describe('splitLongMarkdown', () => {
    const section = (n: number) => `## Day ${n}\n\n${'word '.repeat(300)}\n\n\`\`\`py\n# not a heading\n\n${'x = 1\n'.repeat(40)}\`\`\`\n`;
    const long = Array.from({ length: 60 }, (_, i) => section(i)).join('\n');

    it('leaves an ordinary file whole', () => {
        expect(splitLongMarkdown('# Hi\n\nText')).toEqual(['# Hi\n\nText']);
    });

    it('cuts a long one at headings, losing nothing and never inside code', () => {
        const pieces = splitLongMarkdown(long);
        expect(pieces.length).toBeGreaterThan(3);
        expect(pieces.join('\n')).toBe(long);
        for (const piece of pieces) {
            expect(piece).toMatch(/^## Day/);
            expect((piece.match(/```/g) ?? []).length % 2).toBe(0);
        }
    });

    it('carries a link address only to the pieces that use it', () => {
        const pieces = splitLongMarkdown(`See [Tides].\n\n${long}\n[tides]: https://example.com\n[unused]: https://example.org\n`);
        expect(pieces[0]).toContain('[tides]: https://example.com');
        expect(pieces[0]).not.toContain('[unused]');
        expect(pieces[1]).not.toContain('[tides]');
    });

    it('still cuts after a formula with words behind it, or code opened in a list', () => {
        const count = splitLongMarkdown(long).length;
        expect(splitLongMarkdown(`$$x^2$$ is a square.\n\n${long}`).length).toBeGreaterThanOrEqual(count);
        expect(splitLongMarkdown(`- \`\`\`js\n  let a;\n  \`\`\`\n\n${long}`).length).toBeGreaterThanOrEqual(count);
    });

    it('gives every piece of a long table its header', () => {
        const pieces = splitLongMarkdown(`| Row | Value |\n| --- | --- |\n${'| a row | a value |\n'.repeat(6_000)}`);
        expect(pieces.length).toBeGreaterThan(2);
        for (const piece of pieces) expect(piece).toMatch(/^\| Row \| Value \|\n\| --- \| --- \|/);
    });

    it('cuts text with no headings too', () => {
        expect(splitLongMarkdown('a line of a log\n'.repeat(20_000)).length).toBeGreaterThan(3);
    });
});

describe('a hostile file', () => {
    const quick = (run: () => unknown) => {
        const start = performance.now();
        run();
        expect(performance.now() - start).toBeLessThan(1_500);
    };

    it('does not hold the window over one long line of front matter', () => {
        quick(() => splitFrontMatter(`---\na${' '.repeat(500_000)}x\n---`));
    });

    it('is shown as written when parsing it would', () => {
        quick(() => {
            expect(isTangled('*a_'.repeat(20_000))).toBe(true);
            expect(isTangled(`|${'a|'.repeat(1_000)}\n|${'-|'.repeat(1_000)}\n${'|a|\n'.repeat(100)}`)).toBe(true);
            expect(isTangled(`$$${'{'.repeat(3_000)}$$`)).toBe(true);
            expect(isTangled('$$\\def\\a{xx}\\def\\b{\\a\\a}\\b$$')).toBe(true);
        });
    });

    it('leaves ordinary writing alone', () => {
        expect(isTangled(`${'- **Item** with `code` and [a link](x)\n'.repeat(2_000)}`)).toBe(false);
        expect(isTangled(`| A | B |\n| --- | --- |\n${'| **x** | `y` |\n'.repeat(3_000)}`)).toBe(false);
        expect(isTangled('```tex\n\\newcommand{\\a}{b}\n```')).toBe(false);
    });

    it('loads a picture by itself only from its own drive', () => {
        expect(onSameDrive('C:\\docs\\a.md', 'c:\\docs\\a.png')).toBe(true);
        expect(onSameDrive('C:\\docs\\a.md', 'Z:\\a.png')).toBe(false);
        expect(onSameDrive('/docs/a.md', '/docs/a.png')).toBe(true);
    });

    it('is not front matter without a key', () => {
        expect(splitFrontMatter('---\n\n# My Doc\n\n- item\n\n---\nText').fields).toBe('');
    });
});
