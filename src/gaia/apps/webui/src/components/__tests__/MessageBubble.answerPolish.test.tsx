// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Answer polish: tables align only number columns to the end (#7377),
 * headings step up from body text (#7361), and the footer says when in a
 * few words with the full date on hover (#7387).
 */

import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MessageBubble, formatShortTimestamp } from '../MessageBubble';
import { tEn } from '../../i18n/useT';
import type { Message } from '../../types';
import bubbleCss from '../MessageBubble.css?raw';
import indexCss from '../../styles/index.css?raw';

vi.mock('../../services/api');

const flat = bubbleCss.replace(/\s+/g, ' ');

function renderAnswer(content: string, created_at = '') {
    const message: Message = { id: 1, session_id: 's', role: 'assistant', content, created_at, rag_sources: null };
    return render(<MessageBubble message={message} />);
}

const columnClasses = (c: HTMLElement, col: number) =>
    Array.from(c.querySelectorAll(`tr > :nth-child(${col})`)).map((cell) => cell.className);

it('keeps the failed desktop marker on the finished row without a second animated line', () => {
    const message: Message = {
        id: 1, session_id: 's', role: 'assistant', content: "I couldn't verify Chats in Claude. I stopped there.",
        created_at: '', rag_sources: null,
        agentSteps: [{ id: 1, timestamp: 1, type: 'tool', tool: 'pc_app', label: 'Desktop',
            detail: '{"operation":"navigate","query":"Claude Chats > Slack Files"}', active: false, success: false }],
    };
    const { container } = render(<MessageBubble message={message} agentSteps={message.agentSteps} latest />);
    expect(container.querySelector('.flow-tool-header .flow-tool-icon.is-error')).not.toBeNull();
    expect(container.querySelector('.thinking-indicator')).toBeNull();
    expect(container.textContent).toContain("I couldn't verify Chats");
});

it('packs long desktop label lists without changing reading order or splitting rich items', () => {
    const labels = Array.from({ length: 12 }, (_, i) => 'Label ' + i);
    const plain = labels.map(label => '- ' + label).join('\n');
    const message: Message = {
        id: 1, session_id: 's', role: 'assistant', content: plain, created_at: '', rag_sources: null,
        agentSteps: [{ id: 1, timestamp: 1, type: 'tool', tool: 'pc_app', label: 'Paint', active: false }],
    };
    const { container, rerender } = render(<MessageBubble message={message} />);
    const selector = '[data-desktop-answer] .md-labels';
    expect(Array.from(container.querySelectorAll(selector + ' li'), el => el.textContent)).toEqual(labels);
    rerender(<MessageBubble message={{ ...message, agentSteps: undefined }} />);
    expect(container.querySelector(selector)).toBeNull();
    rerender(<MessageBubble message={{ ...message, content: plain + '\n- **Important**' }} />);
    expect(container.querySelector(selector)).toBeNull();
});

describe('table columns', () => {
    it('aligns a column of numbers to the end and leaves prose at the start', () => {
        const { container } = renderAnswer([
            '| Month | Total | Note |',
            '|---|---|---|',
            '| October 2026 | 47.70 | rent and two lunches |',
            '| November 2026 | $1,236.75 | — |',
            '| **Grand total** | **84.45** | spans both months |',
        ].join('\n'));
        expect(columnClasses(container, 1)).toEqual(['', '', '', '']);
        expect(columnClasses(container, 2)).toEqual(['is-numeric', 'is-numeric', 'is-numeric', 'is-numeric']);
        expect(columnClasses(container, 3)).toEqual(['', '', '', '']);
        expect(flat).not.toMatch(/td:last-child/);
    });

    it('keeps the alignment the markdown asks for', () => {
        const { container } = renderAnswer('| Item | Count |\n|:---:|---:|\n| pens | 3 |');
        const cells = container.querySelectorAll('td');
        expect((cells[0] as HTMLElement).style.textAlign).toBe('center');
        expect((cells[1] as HTMLElement).style.textAlign).toBe('right');
        expect(cells[1].className).toBe('');
    });
});

describe('headings', () => {
    it('step up from the 16 px body text', () => {
        const body = Number(/--fs-prose: ([\d.]+)px/.exec(indexCss)?.[1]);
        const size = (cls: string) => body * Number(new RegExp(`\\.${cls} \\{[^}]*font-size: ([\\d.]+)em`).exec(flat)?.[1]);
        expect(body).toBe(16);
        expect(size('md-h2')).toBeGreaterThanOrEqual(22);
        expect(size('md-h3')).toBeGreaterThanOrEqual(19);
        expect(size('md-h4')).toBeGreaterThanOrEqual(17);
    });

    it('are drawn at every level, the deepest never smaller than the text', () => {
        const { container } = renderAnswer('# a\n\n## b\n\n### c\n\n#### d\n\n##### e\n\n###### f');
        expect([...container.querySelectorAll('h2, h3, h4, h5, h6')].map((h) => h.className))
            .toEqual(['md-h2', 'md-h3', 'md-h4', 'md-h5', 'md-h5', 'md-h5']);
    });
});

describe('the answer footer', () => {
    const now = new Date(2026, 10, 12, 9, 30);

    it.each([
        [new Date(2026, 10, 12, 8, 5), '8:05 AM'],
        [new Date(2026, 10, 11, 16, 10), 'Yesterday, 4:10 PM'],
        [new Date(2026, 10, 2, 16, 10), 'Nov 2, 4:10 PM'],
        [new Date(2025, 10, 2, 16, 10), 'Nov 2, 2025, 4:10 PM'],
    ])('names %s as "%s"', (when, text) => {
        expect(formatShortTimestamp(when.toISOString(), tEn, now)).toBe(text);
    });

    it('keeps the full date and seconds for the hover', () => {
        const { container } = renderAnswer('Canberra.', '2026-03-14T10:00:05Z');
        const stamp = container.querySelector('.msg-stats-ts')!;
        expect(stamp.getAttribute('title')).toMatch(/2026/);
        expect(stamp.getAttribute('title')).toMatch(/:05/);
        expect(stamp.textContent).not.toMatch(/:05/);
    });
});
