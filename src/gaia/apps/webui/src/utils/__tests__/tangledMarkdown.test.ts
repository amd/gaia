// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { remarkShowHidden, untangle } from '../tangledMarkdown';

const many = (text: string, n: number) => text.repeat(n);
const TANGLE = many('*a_', 20_000);

function markdownIn(folder: string): string[] {
    return readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
        const path = join(folder, entry.name);
        if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : markdownIn(path);
        return /\.mdx?$/.test(entry.name) ? [path] : [];
    });
}

/** What is left for the parser of a text, and what the reader sees of it. */
const seen = (text: string) => {
    const node = { type: 'text', value: untangle(text) };
    remarkShowHidden()(node);
    return node.value;
};

describe('untangle', () => {
    it('leaves every document in this repository exactly as it is', () => {
        const root = resolve(__dirname, '../../../../../../..');
        const files = [join(root, 'README.md'), ...markdownIn(join(root, 'docs')), ...markdownIn(join(root, 'hub'))];
        expect(files.length).toBeGreaterThan(100);
        const all: string[] = [];
        for (const file of files) {
            const text = readFileSync(file, 'utf8');
            expect(untangle(text) === text, file).toBe(true);
            all.push(text.slice(0, 20_000));
        }
        // One answer as long as all of them together.
        const long = all.join('\n\n');
        expect(untangle(long) === long).toBe(true);
    });

    it.each([
        ['a long table', `| A | B | C | D |\n|---|---|---|---|\n${many('| **a** | `b` | [c](d) | e_f |\n', 10_000)}`],
        ['a table with some cells left out', `| A | B | C |\n|---|---|---|\n${many('| a |\n', 5_000)}`],
        ['a long list', many('- **Item** with *some* `code` and [a link](x)\n', 10_000)],
        ['a long numbered list', Array.from({ length: 5_000 }, (_, i) => `${i + 1}. **Step** _one_\n`).join('')],
        ['label lines with no blank line', many('**Name:** some _value_\n', 2_000)],
        ['code full of marks', `\`\`\`c\n${many('*a_ ](', 20_000)}\n\`\`\``],
        ['code in a list', `1. Run\n\n   \`\`\`\n   ${many('*a_ ](', 20_000)}\n   \`\`\`\n2. Done`],
        ['a long rule', many('- ', 500)],
        ['a table padded far past the window', `| Name | ${many('x ', 1_100)}|\n|------|${many('-', 2_102)}|\n| a | b |`],
        ['a rule of any length', `a\n\n${many('-', 2_100)}\n\n${many('*', 600)}\n\nb`],
        ['links, one to a line', Array.from({ length: 3_000 }, (_, i) => `[Paper ${i}](https://e.com/p/${i})\n`).join('')],
        ['code, one to a line', Array.from({ length: 3_800 }, (_, i) => `\`src/file${i}.py\` handles the request\n`).join('')],
        ['labels, one to a line', Array.from({ length: 4_000 }, (_, i) => `**Item ${i}:** value here now\n`).join('')],
        ['notes, one to a line', many('The study found a small effect [12].\n', 5_000)],
        ['quoted prompts as code', `text\n\n    ${many('> ', 40)}x`],
        ['a formula with long lines', `$$\n${many('- ', 40)}x\n${many('a+b-c+', 400)}\n$$`],
        ['a page of formulas', many('$$a_{i} = b_{i}^{*}$$ and $$c_{1}$$ then ', 500)],
    ])('leaves %s alone', (_name, text) => {
        expect(untangle(text) === text).toBe(true);
    });

    it('takes the marks out of only the paragraph that is tangled', () => {
        const text = `# **Title**\n\n${TANGLE}\n\n- *one*\n- **two**\n`;
        const out = untangle(text);
        expect(out.startsWith('# **Title**\n\n')).toBe(true);
        expect(out.endsWith('\n\n- *one*\n- **two**\n')).toBe(true);
        expect(out.slice(13, -24)).not.toMatch(/[*_]/);
        expect(seen(text)).toBe(text);
    });

    it('shows an escaped mark without its backslash, as Markdown does', () => {
        expect(seen(`\\*b\\*${TANGLE}`)).toBe(`*b*${TANGLE}`);
    });

    it('keeps code and addresses in a tangle as they are written', () => {
        const text = `\`a\\*b\` **https://e.com/a_b** www.e.com ${TANGLE}`;
        expect(untangle(text)).not.toMatch(/:\/\/|www\.|`/);
        expect(seen(text)).toBe(text);
    });

    it('is not fooled by code that has ended, or never began', () => {
        for (const before of ['```\ncode\n```\n', '- ```\n', 'text\n\n    ```\n\n']) expect(untangle(before + TANGLE)).not.toContain('*');
    });

    it('spends one budget over many paragraphs, each just within the limit', () => {
        const paragraph = many('a** ', 2_500);
        expect(untangle(paragraph)).toBe(paragraph);
        const out = untangle(many(`${paragraph}\n\n`, 40));
        expect(out.startsWith(paragraph)).toBe(true);
        expect(out.endsWith(`${paragraph}\n\n`)).toBe(false);
    });

    it.each(['> a\n', '- a\n'])('ends a quote or an item that thousands of unmarked lines follow: %j', (opening) => {
        const short = opening + many('b\n', 1_000);
        expect(untangle(short)).toBe(short);
        expect(untangle(opening + many('b\n', 5_000)).replace('\n\n', '\n')).toBe(opening + many('b\n', 5_000));
        expect(untangle(many('b\n', 5_000))).toBe(many('b\n', 5_000));
    });

    it('keeps an endless word whole', () => {
        const word = many('a.b-c_', 5_000);
        expect(untangle(word)).not.toMatch(/[._-]/);
        expect(seen(word)).toBe(word);
    });

    it('takes a list, a quote or a table past its limit as text', () => {
        expect(untangle(`${many('- ', 200)}end`).startsWith('\\- ')).toBe(true);
        expect(untangle(`${many('>', 200)}end`).startsWith('\\>')).toBe(true);
        expect(untangle(`${many('1. ', 200)}end`).startsWith('1\\. ')).toBe(true);
        expect(untangle(`|${many('a|', 1_500)}\n|${many('-|', 1_500)}\n${many('|a|\n', 200)}`)).toContain('\n\\|-|');
    });

    it('is itself quick on a megabyte of anything', () => {
        for (const text of [many('*a_', 300_000), many('- ', 500_000), many(' ', 1_000_000), many('> ', 500_000), many('`', 1_000_000), many('|-', 500_000), many('*a ', 300_000), many('1', 1_000_000), many('- a\n', 250_000)]) {
            const started = performance.now();
            untangle(text);
            expect(performance.now() - started, text.slice(0, 8)).toBeLessThan(5_000);
        }
    }, 60_000);
});
