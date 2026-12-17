// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import type { PhrasingContent } from 'mdast';
import { Alert, Linking } from 'react-native';

import { buildCitationIndex } from '@webui/utils/citations';
import { CODE_COLLAPSE_LINES } from '@webui/utils/longContent';
import { translator } from '@/i18n/useT';
import { ThemeProvider } from '@/ui';

import { renderInline } from './inline';
import { Markdown } from './Markdown';

jest.mock('expo-clipboard', () => ({ setStringAsync: jest.fn(() => Promise.resolve(true)) }));

const code = Array.from({ length: CODE_COLLAPSE_LINES + 5 }, (_, i) => `line ${i}`).join('\n');
const answer = [
    '# Plan',
    '```ts\n' + code + '\n```',
    '| Name | Count |\n| --- | --- |\n| apples | 3 |',
    'Click [bad](javascript:alert(1)) or [good](https://example.com).',
    'Logs: C:\\Users\\me\\.gaia\\app.log',
].join('\n\n');

type Rendered = string | { children: Rendered[] | null } | Rendered[] | null;

function shownText(node: Rendered): string {
    if (node === null) return '';
    if (typeof node === 'string') return node.replace(/[\u2066-\u2069]/g, '');
    return Array.isArray(node) ? node.map(shownText).join('') : shownText(node.children ?? null);
}

async function show(text: string, variant?: 'formatting'): Promise<string> {
    await render(
        <ThemeProvider>
            <Markdown text={text} variant={variant} />
        </ThemeProvider>,
    );
    return shownText(screen.toJSON() as Rendered);
}

describe('Markdown', () => {
    it.each([
        ['a file name with underscores', 'Open src/gaia/__init__.py now', 'Open src/gaia/__init__.py now'],
        ['a generic type and a tag', 'Use List<String> and <br> tags', 'Use List<String> and <br> tags'],
        ['an HTML block', 'Before\n\n<div>hello</div>\n\nAfter', 'Before<div>hello</div>After'],
        ['a footnote', 'It works[^1].\n\n[^1]: Only on Windows.', 'It works[1].[1]Only on Windows.'],
        ['formulas', 'Area \\(x_1^2\\), \\[ \\frac{a}{b} \\] and $$a*b*c$$', 'Area \\(x_1^2\\), \\[ \\frac{a}{b} \\] and $$a*b*c$$'],
        ['a formula over several lines', '\\[\na_{1} = b\n\\]', '\\[\na_{1} = b\n\\]'],
        ['a formula in inline code', 'Write `\\(x_1\\)` here', 'Write \\(x_1\\) here'],
        ['an unclosed formula', 'A \\[ b\n\nand **c** \\]', 'A [ band c ]'],
    ])('keeps the text of %s', async (_what, text, shown) => {
        expect(await show(text)).toBe(shown);
    });

    it('opens a reference link at its address and never shows the address line', async () => {
        const open = jest.spyOn(Linking, 'openURL').mockResolvedValue(undefined);
        expect(await show('See [the guide][1] and ![a chart][2].\n\n[1]: https://example.com/guide\n[2]: https://example.com/c.png')).toBe(
            'See the guide and a chart.',
        );
        screen.getByText('the guide').props.onPress();
        expect(open).toHaveBeenCalledWith('https://example.com/guide');
        open.mockRestore();
    });

    it('shows a node type it does not know as its text', async () => {
        const out = renderInline([{ type: 'mark', children: [{ type: 'text', value: 'kept' }] } as unknown as PhrasingContent], {
            index: buildCitationIndex([]),
            targets: new Map(),
            t: translator('en'),
        });
        expect(out).toEqual(['kept']);
    });

    it('formatting variant keeps a footnote as text', async () => {
        expect(await show('Sure[^a]?\n\n[^a]: It cannot be undone.', 'formatting')).toBe('Sure[a]?[a]It cannot be undone.');
    });

    it('renders headings, a collapsed code block, a table, safe links and Windows paths as text', async () => {
        const t = translator('en');
        const open = jest.spyOn(Linking, 'openURL').mockResolvedValue(undefined);
        await render(
            <ThemeProvider>
                <Markdown text={answer} />
            </ThemeProvider>,
        );

        expect(screen.getByText('Plan')).toBeTruthy();
        expect(screen.getByText(t('code.expand', { size: `${CODE_COLLAPSE_LINES + 5} lines` }))).toBeTruthy();
        expect(screen.queryByText(/line 24/)).toBeNull();
        expect(screen.getByText('apples')).toBeTruthy();

        // javascript: opens nothing and tells the person why; https: opens.
        const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
        jest.spyOn(console, 'error').mockImplementation(() => undefined);
        screen.getAllByText(/bad/).forEach((el) => el.props.onPress?.());
        expect(alert).toHaveBeenCalledWith(t('mobileApp.link.blockedTitle'), expect.stringContaining('javascript'));
        expect(open).not.toHaveBeenCalled();
        screen.getByText('good').props.onPress();
        expect(open).toHaveBeenCalledWith('https://example.com');
        expect(open).toHaveBeenCalledTimes(1);

        const paths = screen.getAllByText(/C:\\Users\\me\\\.gaia\\app\.log/);
        expect(paths.length).toBeGreaterThan(0);
        expect(paths.every((el) => el.props.onPress === undefined)).toBe(true);
    });

    it('formatting variant renders a link, an image, a heading and HTML as plain text', async () => {
        const text = '# Urgent\n\nOpen [the form](https://example.com/login) ![pic](https://example.com/p.png) <b>raw</b>';
        await render(
            <ThemeProvider>
                <Markdown text={text} variant="formatting" />
            </ThemeProvider>,
        );
        const form = screen.getByText(/the form/);
        expect(form.props.onPress).toBeUndefined();
        expect(screen.queryByRole('link')).toBeNull();
        expect(screen.queryByText(/pic|p\.png/)).toBeNull();
        expect(screen.getByText('Urgent').props.accessibilityRole).not.toBe('header');
        expect(screen.getByText(/<b>raw<\/b>/)).toBeTruthy();
    });
});
