// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AgentActivity, toTimeline, type ActivityRow } from '../AgentActivity';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

function commentary(id: number, text: string): AgentStep {
    return {
        id,
        type: 'commentary',
        label: 'Commentary',
        detail: text,
        active: false,
        timestamp: id,
    };
}

function toolCall(id: number, tool: string, narration: string): AgentStep {
    return {
        id,
        type: 'tool',
        label: 'Using tool',
        tool,
        narration,
        detail: `target: ${tool}`,
        active: false,
        success: true,
        result: 'done',
        timestamp: id,
    };
}

describe('browser pre-tool commentary', () => {
    it.each([
        ['browser_open', 'Opening page: example.com', /^Opened 1 page$/, 'Opened page: example.com'],
        ['browser_browse', 'Browsing pages: example.com', /^Browsed pages$/, 'Browsed pages: example.com'],
        ['browser_wait_for_login', 'Waiting for sign-in in browser', /^Paused for sign-in$/, 'Paused for sign-in'],
        ['browser-pane/browser_screenshot', 'Taking screenshot', /^Took a picture of the page$/, 'Taking screenshot'],
    ])('folds commentary before %s out of top-level notes and hides it when collapsed', (tool, narration, summaryPattern, rowText) => {
        const text = "I'll help you navigate to that page now.";
        const rows: ActivityRow[] = [
            commentary(1, text),
            toolCall(2, tool, narration),
        ];

        const timeline = toTimeline(rows);
        expect(timeline).toHaveLength(1);
        expect(timeline[0]).toMatchObject({ kind: 'steps', id: 1 });
        if (timeline[0].kind === 'steps') {
            expect(timeline[0].rows.map((r) => r.type)).toEqual(['commentary', 'tool']);
        }

        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        expect(container.querySelector('.flow-note')).toBeNull();
        expect(screen.queryByText(text)).toBeNull();

        const summary = screen.getByRole('button', { name: summaryPattern });
        expect(summary).toHaveAttribute('aria-expanded', 'false');

        fireEvent.click(summary);
        expect(summary).toHaveAttribute('aria-expanded', 'true');
        expect(container.querySelector('.flow-note')).toBeNull();
        const drawer = document.getElementById(summary.getAttribute('aria-controls') ?? '') as HTMLElement;
        expect(drawer).not.toBeNull();
        expect(within(drawer).getByText(text)).toBeInTheDocument();
        expect(within(drawer).getByText(rowText)).toBeInTheDocument();
    });

    it('folds commentary separated from a browser tool by status or thinking rows', () => {
        const rows: ActivityRow[] = [
            commentary(1, 'Now let me browse the dashboard.'),
            { id: 2, type: 'status', label: 'Preparing browser', active: false, timestamp: 2 },
            { id: 3, type: 'thinking', label: 'Thinking', detail: 'Need the login page.', active: false, timestamp: 3 },
            commentary(4, 'Checking current tab first.'),
            toolCall(5, 'browser_browse', 'Browsing pages: app.example.com'),
        ];

        const timeline = toTimeline(rows);
        expect(timeline).toHaveLength(1);
        expect(timeline[0].kind).toBe('steps');

        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        expect(container.querySelector('.flow-note')).toBeNull();
        expect(screen.queryByText('Now let me browse the dashboard.')).toBeNull();
        expect(screen.queryByText('Checking current tab first.')).toBeNull();
    });

    it.each([
        ['التقرير.pdf is ready.', 'ltr'],
        ['**الجدول.xls** is ready.', 'ltr'],
        ['الجدول.xls جاهز.', 'rtl'],
        ['الجدول.xls', 'rtl'],
    ])('reads the caption in a note starting with a filename: %s', (text, dir) => {
        const rows = [commentary(1, text), toolCall(2, 'file_read', 'Reading file: config.yaml')];
        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        expect(container.querySelector('.flow-note')?.matches(':dir(' + dir + ')')).toBe(true);
    });

    it.each(['file_read', 'read_file'])('keeps non-browser commentary before web_search and %s as top-level notes', (readTool) => {
        const webNote = 'Searching the web for release notes.';
        const fileNote = 'Checking the local config file next.';
        const rows: ActivityRow[] = [
            commentary(1, webNote),
            toolCall(2, 'web_search', 'Searching web: release notes'),
            commentary(3, fileNote),
            toolCall(4, readTool, 'Reading file: config.yaml'),
        ];

        const timeline = toTimeline(rows);
        expect(timeline.map((item) => item.kind)).toEqual(['note', 'steps', 'note', 'steps']);

        // A finished turn folds behind one line; opened, the notes read as notes between the steps.
        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        expect(container.querySelector('.flow-note')).toBeNull();
        fireEvent.click(container.querySelector('.flow-steps-summary') as HTMLElement);
        const notes = [...container.querySelectorAll('.flow-note')].map((el) => el.textContent);
        expect(notes).toEqual([webNote, fileNote]);
    });

    it('keeps only non-browser notes at the top level in a mixed turn', () => {
        const fileNote = 'Reading the prompt file first.';
        const browserNote = "Now I'll open the browser and check the site.";
        const rows: ActivityRow[] = [
            commentary(1, fileNote),
            toolCall(2, 'read_file', 'Reading file: prompt.txt'),
            commentary(3, browserNote),
            toolCall(4, 'browser_open', 'Opening page: example.com'),
            toolCall(5, 'browser_browse', 'Browsing pages: example.com'),
        ];

        const timeline = toTimeline(rows);
        expect(timeline.map((item) => item.kind)).toEqual(['note', 'steps']);
        if (timeline[1].kind === 'steps') {
            expect(timeline[1].rows.map((r) => r.type)).toEqual(['tool', 'commentary', 'tool', 'tool']);
        }

        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        expect(container.querySelector('.flow-note')).toBeNull();
        expect(screen.queryByText(browserNote)).toBeNull();

        // Opened, the turn shows the file note on its own; the browser note stays in the steps' card.
        fireEvent.click(container.querySelector('.flow-steps-summary') as HTMLElement);
        expect([...container.querySelectorAll('.flow-note')].map((el) => el.textContent)).toEqual([fileNote]);
        expect(screen.queryByText(browserNote)).toBeNull();

        const summaries = container.querySelectorAll('.flow-steps-summary');
        expect(summaries).toHaveLength(2);
        fireEvent.click(summaries[1]);
        expect(screen.getByText(browserNote)).toBeInTheDocument();
        expect([...container.querySelectorAll('.flow-note')].map((el) => el.textContent)).toEqual([fileNote]);
    });

    it('drops browser commentary when the final answer starts with it', () => {
        const repeated = 'I opened the dashboard for you.';
        const rows: ActivityRow[] = [
            commentary(1, repeated),
            toolCall(2, 'browser_open', 'Opening page: example.com'),
        ];

        expect(toTimeline(rows, `${repeated}\n\nHere are the details.`).map((item) => item.kind)).toEqual(['steps']);
        const { container } = render(
            <AgentActivity steps={rows} isActive={false} answer={`${repeated}\n\nHere are the details.`} />,
        );
        expect(container.querySelector('.flow-note')).toBeNull();
        expect(screen.queryByText(repeated)).toBeNull();
    });

    it('renders browser commentary inside the expanded drawer without injecting HTML', () => {
        const rows: ActivityRow[] = [
            commentary(1, 'Opening <script>window.__xss=1</script> [site](javascript:alert(1))'),
            toolCall(2, 'browser_open', 'Opening page: example.com'),
        ];

        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Opened 1 page$/ }));
        expect(container.querySelector('script')).toBeNull();
        for (const anchor of container.querySelectorAll('a')) {
            expect(anchor.getAttribute('href') ?? '').not.toMatch(/^javascript:/i);
        }
    });
});

describe('a voice turn note that carries the spoken block', () => {
    it('shows its words without the tags', () => {
        const rows = [commentary(1, '<spoken>Four invoices.</spoken>\n\nTable below.'), toolCall(2, 'file_read', 'Reading file: a.txt')];
        const { container } = render(<AgentActivity steps={rows} isActive={false} />);
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        const note = container.querySelector('.flow-note')!;
        expect(note.textContent).not.toContain('spoken>');
        expect(note).toHaveTextContent('Four invoices.');
        expect(note).toHaveTextContent('Table below.');
    });
});
