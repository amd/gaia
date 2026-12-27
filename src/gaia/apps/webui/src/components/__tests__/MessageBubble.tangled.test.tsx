// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** Badly formed Markdown must neither hold the window nor take the chat down. */

import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { RenderedContent } from '../MessageBubble';
import { QuestionText } from '../render/QuestionText';

afterEach(cleanup);
const many = (text: string, n: number) => text.repeat(n);

/** Each takes from ten seconds to minutes when it is parsed as it stands. */
const SLOW: ReadonlyArray<readonly [name: string, text: string]> = [
    ['emphasis that never pairs', many('*a_', 20_000)],
    ['emphasis that only closes', many('a** ', 30_000)],
    ['marks that are escaped', many('a\\*\\* ', 30_000)],
    ['one endless word', many('a.', 100_000)],
    ['an address and a run of marks', `http://a.b/${many('.,', 20_000)}x`],
    ['comments that never end', `x ${many('<!--', 10_000)}`],
    ['tags that never end', `x ${many('<?', 20_000)}`],
    ['link titles that never end', many('[a](b (', 8_000)],
    ['code that never ends', many('\\``', 10_000)],
    ['a run of backticks', `a$${many('`', 12_500)}${many('a', 12_500)}`],
    ['brackets that only close', many('a](', 25_000)],
    ['emphasis inside emphasis', `${many('*a ', 3_500)}${many('b* ', 3_500)}`],
    ['a row that stands for thousands of cells', `|${many('a|', 1_500)}\n|${many('-|', 1_500)}\n${many('|a|\n', 200)}`],
];
/** Nested deeper than the parser's stack. */
const DEEP: ReadonlyArray<readonly [name: string, text: string]> = [
    ['lists', `${many('- ', 1_500)}end`],
    ['quotes', `${many('>', 5_000)}end`],
    ['a formula', `$$\n${many('{', 5_000)}end${many('}', 5_000)}\n$$`],
];

describe('an answer that is badly formed', () => {
    // Wide of the few hundred milliseconds it takes: a busy CI machine is many times slower.
    it.each(SLOW)('is drawn in good time: %s', (_name, text) => {
        const started = performance.now();
        const { container } = render(<RenderedContent content={`# Title\n\n${text}\n\nThe **end**.`} />);
        expect(performance.now() - started).toBeLessThan(8_000);
        expect(container.querySelector('h2')?.textContent).toBe('Title');
        expect(container.querySelector('strong')?.textContent).toBe('end');
        expect(container.textContent).not.toMatch(/[\ufdd0-\ufdef]/);
    }, 300_000);

    it.each(DEEP)('is still shown: %s', (_name, text) => {
        expect(render(<RenderedContent content={`Before\n\n${text}`} />).container.textContent).toContain('end');
    }, 300_000);

    it('shows a formula that cannot be read as it is written', () => {
        expect(render(<RenderedContent content={'Say $$_$$ and **go**.'} />).container.textContent).toBe('Say _ and go.');
    });

    it('keeps a formula next to the tangle as it is', () => {
        const long = `$$\nx = ${many('a+b-c+', 400)}d\n$$\n\n$$\ny\n\n${many('*a_', 5_000)}\n$$\n\nThe **end**.`;
        const { container } = render(<RenderedContent content={long} />);
        expect(container.textContent).not.toMatch(/[\ufdd0-\ufdef]/);
        expect(container.querySelector('strong')?.textContent).toBe('end');
    }, 60_000);

    it('stays quick while it is arriving', () => {
        const text = many('*a_', 20_000);
        const started = performance.now();
        const { rerender, container } = render(<RenderedContent content="" isStreaming showCursor />);
        for (let at = 6_000; at <= text.length; at += 6_000) rerender(<RenderedContent content={text.slice(0, at)} isStreaming showCursor />);
        expect(performance.now() - started).toBeLessThan(15_000);
        expect(container.textContent).toContain('*a_*a_');
    }, 600_000);

    it('is as quick in a question the model asks', () => {
        const started = performance.now();
        render(<QuestionText text={many('*a_', 20_000)} />);
        expect(performance.now() - started).toBeLessThan(8_000);
    }, 300_000);
});
