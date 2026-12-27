// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useChatStore } from '../../stores/chatStore';
import { LONGEST_MOOD_MS } from '../../utils/gaiaEyes';
import { describe, expect, it, vi } from 'vitest';
import {
    AgentActivity,
    compactNarration,
    consolidateSteps,
    formatArgsDisplay,
    formatElapsed,
    readableListValue,
    thoughtDurations,
    thoughtLabel,
    timelineShowsFinalGlyph,
} from '../AgentActivity';
import type { AgentStep } from '../../types';
import activityCss from '../AgentActivity.css?raw';
import tokensCss from '../../styles/index.css?raw';

vi.mock('../../services/api');

const PLAN = ['read_file — path=\'a.txt\'', 'read_file — path=\'b.txt\'', 'write_file — path=\'out.md\''];
const NARRATIONS = ['Reading file: a.txt', 'Reading file: b.txt', 'Writing file: out.md'];

function plan(id: number, currentStep: number): AgentStep {
    return {
        id, type: 'plan', label: 'Created plan', planSteps: PLAN, planNarrations: NARRATIONS,
        currentStep, active: false, success: true, timestamp: id,
    };
}

/** A running turn's steps sit behind one line; open it to see them. */
const openLive = () => fireEvent.click(document.querySelector('.flow-live-row')!);

function call(id: number, narration: string, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'read_file', narration,
        detail: `path: ${narration}`, active: false, success: true, result: 'done', timestamp: id, ...opts,
    };
}

/** The plan re-sent before each step, as the agent streams it. */
function midPlanTurn(): AgentStep[] {
    return [
        plan(1, 0),
        { id: 2, type: 'thinking', label: 'Thinking', detail: 'Executing step 1 of the plan', active: false, timestamp: 2 },
        call(3, 'Reading file: a.txt'),
        plan(4, 1),
        { id: 5, type: 'thinking', label: 'Thinking', detail: 'Executing step 2 of the plan', active: false, timestamp: 5 },
        call(6, 'Reading file: b.txt', { active: true, success: undefined, result: undefined }),
    ];
}

const checklistItems = () => screen.getAllByRole('listitem').map((li) => li.getAttribute('aria-label'));

describe('plan checklist', () => {
    it('marks each step done, running or not started while the turn runs', () => {
        render(<AgentActivity steps={midPlanTurn()} isActive={true} />);

        expect(checklistItems()).toEqual([
            'Done: Reading file: a.txt',
            'Running: Reading file: b.txt',
            'Not started: Writing file: out.md',
        ]);
        expect(screen.getByText('1 of 3 done')).toBeInTheDocument();
    });

    it('moves on when the plan is re-sent for the next step', () => {
        const steps = [...midPlanTurn()];
        steps[5] = call(6, 'Reading file: b.txt');
        steps.push(plan(7, 2), { ...call(8, 'Writing file: out.md', { tool: 'write_file', active: true, success: undefined, result: undefined }) });
        render(<AgentActivity steps={steps} isActive={true} />);

        expect(checklistItems()).toEqual([
            'Done: Reading file: a.txt',
            'Done: Reading file: b.txt',
            'Running: Writing file: out.md',
        ]);
    });

    it('shows the plan once, not once per step, with no bookkeeping lines', () => {
        const rows = consolidateSteps(midPlanTurn(), true);

        expect(rows.filter((r) => r.type === 'plan')).toHaveLength(1);
        expect(rows.some((r) => r.type === 'thinking')).toBe(false);
    });

    it('marks the step a failed call belonged to as failed once the turn ends', () => {
        const steps = midPlanTurn();
        steps[5] = call(6, 'Reading file: b.txt', { success: false, result: 'error: not found' });
        const [planRow] = consolidateSteps(steps, false).filter((r) => r.type === 'plan');

        expect(planRow.planStatuses).toEqual(['done', 'failed', 'pending']);
    });

    it('marks a step whose call was cut short as stopped, not "not started"', () => {
        const steps = midPlanTurn();
        steps[5] = call(6, 'Reading file: b.txt', { active: false, success: undefined, result: undefined });
        const [planRow] = consolidateSteps(steps, false).filter((r) => r.type === 'plan');

        expect(planRow.planStatuses).toEqual(['done', 'stopped', 'pending']);
    });

    it('gives a replan its own checklist and scores each plan by its own calls', () => {
        const other: AgentStep = {
            id: 10, type: 'plan', label: 'Created plan', planSteps: ['web_search — query=\'x\''],
            planNarrations: ['Searching the web: x'], currentStep: 0, active: false, success: true, timestamp: 10,
        };
        const steps = [
            plan(1, 0), call(2, 'Reading file: a.txt', { success: false, result: 'error: gone' }),
            other, call(11, 'Searching the web: x', { tool: 'web_search', active: true, success: undefined, result: undefined }),
        ];
        const plans = consolidateSteps(steps, true).filter((r) => r.type === 'plan');

        expect(plans.map((p) => p.planStatuses)).toEqual([['failed', 'pending', 'pending'], ['running']]);
        const { container } = render(<AgentActivity steps={steps} isActive={true} />);
        const live = container.querySelector('.agent-activity > .flow-plan') as HTMLElement;
        expect(within(live).getAllByRole('listitem').map((li) => li.getAttribute('aria-label')))
            .toEqual(['Running: Searching the web: x']);
    });

    it('keeps a plan with no known current step as a plain list', () => {
        const legacy: AgentStep = { ...plan(1, 0), currentStep: undefined, planNarrations: undefined };
        const [planRow] = consolidateSteps([legacy], false);

        expect(planRow.planStatuses).toBeUndefined();
    });
});

describe('identical calls', () => {
    const failedRead = (id: number) => call(id, 'Reading web page: go.nps.gov/RainierWeather', {
        tool: 'fetch_page', success: false, result: 'error: timed out',
    });
    const retryThought = (id: number): AgentStep => ({
        id, type: 'thinking', label: 'Thinking', detail: 'Let me try again. ', active: false, timestamp: id,
    });

    it('merges three identical failed reads into one row marked 3 times', () => {
        const steps = [failedRead(1), retryThought(2), failedRead(3), retryThought(4), failedRead(5)];
        render(<AgentActivity steps={steps} isActive={false} />);
        // All three failed, so the heading must not read as if a page was read.
        fireEvent.click(screen.getByRole('button', { name: /^Tried reading web page 3 times$/ }));

        expect(screen.getAllByText('Reading web page: go.nps.gov/RainierWeather')).toHaveLength(1);
        expect(screen.getByLabelText('3 identical calls')).toHaveTextContent('3 times');
    });

    it('marks a group whose every call failed as failed, not done', () => {
        const steps = [failedRead(1), retryThought(2), failedRead(3)];
        render(<AgentActivity steps={steps} isActive={false} />);
        const summary = screen.getByRole('button', { name: /^Tried reading web page 2 times$/ });

        // No check claims it went fine.
        expect(summary.querySelector('.status-ring.is-ready')).toBeNull();
        expect(summary.querySelector('.status-ring.is-failed')).not.toBeNull();
    });

    it('keeps the done check on a group where a call worked', () => {
        const steps = [failedRead(1), retryThought(2), call(3, 'Reading file: a.txt')];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        const summary = container.querySelector('.flow-steps-summary')!;

        expect(summary.querySelector('.status-ring.is-failed')).toBeNull();
    });

    it('keeps calls with different arguments apart', () => {
        const rows = consolidateSteps([call(1, 'Reading file: a.txt'), call(2, 'Reading file: b.txt')], false);

        expect(rows).toHaveLength(2);
    });

    it('keeps a success apart from the failures before it', () => {
        const rows = consolidateSteps([failedRead(1), { ...failedRead(2), success: true, result: 'ok' }], false);

        expect(rows).toHaveLength(2);
    });
});

describe('plain step lines', () => {
    it('shows the narration, not the raw tool name, by default', () => {
        render(<AgentActivity steps={[call(1, 'Reading file: notes.txt', { tool: 'read_file' })]} isActive={false} />);

        expect(screen.getByText('Read file: notes.txt')).toBeInTheDocument();
        expect(screen.queryByText('read_file')).toBeNull();
    });

    it('puts what the step was asked one click deeper, and the raw tool name behind Details', () => {
        render(<AgentActivity steps={[call(1, 'Reading file: notes.txt', { tool: 'read_file' })]} isActive={false} />);
        const row = screen.getByRole('button', { name: /Read file: notes.txt/ });
        expect(row).toHaveAttribute('aria-expanded', 'false');

        fireEvent.click(row);

        expect(row).toHaveAttribute('aria-expanded', 'true');
        expect(document.querySelector('pre.flow-io-in')).toHaveTextContent('Reading file: notes.txt');
        expect(screen.queryByText('read_file')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(screen.getByText('read_file')).toBeInTheDocument();
    });

    it('shows a running call in view with its timer, and no live line beside it', () => {
        const running = call(1, 'Reading file: notes.txt', { active: true, success: undefined, result: undefined, timestamp: Date.now() - 12_000 });
        render(<AgentActivity steps={[running]} isActive={true} liveLine={<span>Thinking</span>} />);

        const row = screen.getByRole('button', { name: /Reading file: notes.txt/ });
        expect(within(row).getByText('12s')).toBeInTheDocument();
        expect(screen.queryByText('Thinking')).toBeNull();
    });

    it("keeps GAIA's eyes on the live line while a call runs, opened or not, and the call's own icon in the card", () => {
        const running = call(1, 'Reading file: notes.txt', { active: true, success: undefined, result: undefined });
        const { container, rerender } = render(<AgentActivity steps={[running]} isActive running />);
        const lineEyes = () => container.querySelector('.flow-live-row .step-glyph .gaia-eyes');
        expect(lineEyes()?.getAttribute('data-eyes')).toBe('read');
        openLive();
        expect(lineEyes()?.getAttribute('data-eyes')).toBe('read');

        const glyph = () => container.querySelector('.flow-card .flow-tool .step-glyph')!;
        expect(glyph().querySelector('.gaia-eyes')).toBeNull();
        expect(glyph().querySelector('svg.flow-tool-icon')).not.toBeNull();
        expect(container.querySelectorAll('.step-glyph.is-live')).toHaveLength(1);

        rerender(<AgentActivity steps={[{ ...running, active: false, success: true }]} isActive running />);
        expect(lineEyes()).not.toBeNull();
        expect(glyph().querySelector('svg.flow-tool-icon')).not.toBeNull();
    });

    it('shows a live thought in the opened card as the brain, the eyes staying on the line', () => {
        const thought = { id: 1, type: 'thinking', label: 'Thinking', detail: 'Weigh it up.', active: true, timestamp: Date.now() } as const;
        const { container, rerender } = render(<AgentActivity steps={[thought]} isActive running />);
        openLive();

        const rowEyes = () => container.querySelector('.flow-reasoning .step-glyph .gaia-eyes')!;
        expect(rowEyes().getAttribute('data-eyes')).toBe('brain');
        expect(container.querySelector('.flow-live-row .gaia-eyes')!.getAttribute('data-eyes')).toBe('think');

        rerender(<AgentActivity steps={[{ ...thought, active: false }]} isActive running />);
        expect(rowEyes().getAttribute('data-eyes')).toBe('brain');
        expect(container.querySelectorAll('.step-glyph.is-live')).toHaveLength(1);
    });

    it('shows a finished thought from history as the brain, without playing it', () => {
        const thought = { id: 1, type: 'thinking', label: 'Thinking', detail: 'Weigh it up.', active: false, timestamp: Date.now() } as const;
        const { container } = render(<AgentActivity steps={[thought]} isActive={false} />);

        const glyph = container.querySelector('.flow-reasoning .step-glyph')!;
        expect(glyph.querySelector('.gaia-eyes')?.getAttribute('data-eyes')).toBe('brain');
        expect(glyph.classList.contains('is-settling')).toBe(false);
    });

    it("puts GAIA's final icon on the thought that led to the answer, still and named, after a reload", () => {
        const thought = { id: 1, type: 'thinking', label: 'Thinking', detail: 'They were kind.', active: false, timestamp: Date.now() } as const;
        const { container } = render(<AgentActivity steps={[thought]} isActive={false} finalGlyph="heart" />);

        const icon = container.querySelector('.flow-reasoning .final-glyph')!;
        expect(icon.getAttribute('data-glyph')).toBe('heart');
        expect(icon.getAttribute('aria-label')).toBe('GAIA is touched');
        expect(icon.querySelector('.gaia-eyes')!.getAttribute('data-eyes')).toBe('heart');
        expect(container.querySelector('.step-glyph.is-settling')).toBeNull();
        expect(timelineShowsFinalGlyph([thought])).toBe(true);
    });

    it('puts the final icon on the thought that led to the answer once it ends', () => {
        const thought = { id: 1, type: 'thinking', label: 'Thinking', detail: 'They were kind.', active: true, timestamp: Date.now() } as const;
        const { container, rerender } = render(<AgentActivity steps={[thought]} isActive running finalGlyph="heart" />);
        openLive();
        expect(container.querySelector('.flow-reasoning .step-glyph .gaia-eyes')!.getAttribute('data-eyes')).toBe('brain');

        rerender(<AgentActivity steps={[{ ...thought, active: false }]} isActive running finalGlyph="heart" />);
        const glyph = container.querySelector('.flow-reasoning .step-glyph')!;
        expect(glyph.querySelector('.final-glyph')!.getAttribute('data-glyph')).toBe('heart');
    });

    it("waits for GAIA's mood to finish before the eyes become the icon, so they are never in two places", () => {
        vi.useFakeTimers();
        try {
            const thought = { id: 1, type: 'thinking', label: 'Thinking', detail: 'They were kind.', active: true, timestamp: Date.now() } as const;
            const { container, rerender } = render(<AgentActivity steps={[thought]} isActive running />);
            openLive();
            act(() => { useChatStore.getState().setGaiaMood('love'); });
            // The mood plays on the live line; this row keeps the brain meanwhile.
            rerender(<AgentActivity steps={[{ ...thought, active: false }]} isActive={false} running finalGlyph="heart" />);
            expect(container.querySelector('.flow-reasoning .gaia-eyes')!.getAttribute('data-eyes')).toBe('brain');
            act(() => { vi.advanceTimersByTime(LONGEST_MOOD_MS + 100); });
            expect(container.querySelector('.flow-reasoning .final-glyph')!.getAttribute('data-glyph')).toBe('heart');
        } finally {
            act(() => { useChatStore.getState().resetStreaming(); });
            vi.useRealTimers();
        }
    });

    it('shows the final icon on a folded group that ends in the thought, in place of its check', () => {
        const steps: AgentStep[] = [
            call(1, 'Reading file: notes.txt'),
            { id: 2, type: 'thinking', label: 'Thinking', detail: 'Three dates.', active: false, timestamp: Date.now() },
        ];
        const { container } = render(<AgentActivity steps={steps} isActive={false} finalGlyph="question" />);

        const summary = container.querySelector('.flow-steps-summary')!;
        expect(summary.querySelector('.final-glyph')!.getAttribute('data-glyph')).toBe('question');
        expect(summary.querySelector('.status-ring.is-ready')).toBeNull();
        expect(timelineShowsFinalGlyph(steps)).toBe(true);
    });

    it('shows only the done check on the folded line when the reply settles on the brain', () => {
        const steps: AgentStep[] = [
            call(1, 'Reading file: notes.txt'),
            { id: 2, type: 'thinking', label: 'Thinking', detail: 'Three dates.', active: false, timestamp: Date.now() },
        ];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        expect(container.querySelector('.flow-steps-summary .step-glyph')).toBeNull();
        expect(container.querySelector('.flow-steps-summary .status-ring.is-ready')).not.toBeNull();
        expect(container.querySelector('.flow-steps-summary .final-glyph')).toBeNull();
    });

    it('leaves the final icon to a line of its own when the turn ended on a tool call', () => {
        expect(timelineShowsFinalGlyph([call(1, 'Reading file: notes.txt')])).toBe(false);
        expect(timelineShowsFinalGlyph([])).toBe(false);
    });

    it('shows the live line between steps, where the next one will appear', () => {
        vi.useFakeTimers();
        const { container } = render(
            <AgentActivity steps={[call(1, 'Reading file: notes.txt')]} isActive={false} running modelWorking liveLine={<span>Thinking</span>} />,
        );

        // A blink between two steps changes nothing: the eyes stay on the line, and its words stay put.
        expect(container.querySelector('.flow-live-row')).toHaveTextContent('Reading file: notes.txt');
        expect(container.querySelectorAll('.flow-live-row .step-glyph.is-live')).toHaveLength(1);
        act(() => { vi.advanceTimersByTime(600); });
        vi.useRealTimers();

        // A pause that lasts: one live line, the run's own, says what the model is doing.
        expect(container.querySelector('.flow-live-row')).toHaveTextContent('Thinking');
        expect(container.querySelector('.flow-live-line')).toBeNull();
    });

    it('keeps one set of eyes on the line from the turn\'s start through every step, so nothing blinks', () => {
        const live = (steps: AgentStep[]) => <AgentActivity steps={steps} isActive running modelWorking liveLine={<span>Thinking...</span>} />;
        const { container, rerender } = render(live([]));
        const eyes = container.querySelector('.flow-live-row .gaia-eyes');
        expect(eyes).not.toBeNull();

        const first = call(1, 'Reading file: a.txt', { active: true, success: undefined, result: undefined });
        rerender(live([first]));
        expect(container.querySelector('.flow-live-row .gaia-eyes')).toBe(eyes);
        rerender(live([{ ...first, active: false, success: true, result: 'done' }]));
        expect(container.querySelector('.flow-live-row .gaia-eyes')).toBe(eyes);
        rerender(live([{ ...first, active: false, success: true, result: 'done' }, call(2, 'Reading file: b.txt', { active: true, success: undefined, result: undefined })]));
        expect(container.querySelector('.flow-live-row .gaia-eyes')).toBe(eyes);
        expect(container.querySelectorAll('.gaia-eyes')).toHaveLength(1);
    });

    it('marks a failed call on its row, and gives the reason inside it', () => {
        const failed = call(1, 'Reading file: a.txt', { success: false, result: 'error: not found' });
        render(<AgentActivity steps={[failed]} isActive={false} />);
        const row = screen.getByRole('button', { name: /Reading file: a.txt/ });

        expect(within(row).getByText('failed')).toHaveClass('flow-tool-failure');
        expect(within(row).queryByText('error: not found')).toBeNull();
        fireEvent.click(row);
        expect(screen.getByText('error: not found')).toBeVisible();
    });
});

describe('compactNarration', () => {
    it.each([
        ['Reading web page: https://www.go.nps.gov/RainierWeather/', 'Reading web page: go.nps.gov/RainierWeather'],
        ['Reading web page: https://example.com/docs/guides/setup/install/windows-11-pro', 'Reading web page: example.com/…/windows-11-pro'],
        ['Reading file: C:\\Users\\me\\Documents\\Projects\\minutes\\2025-08-28.html', 'Reading file: …\\minutes\\2025-08-28.html'],
        ['Running command: git log --oneline -5', 'Running command: git log --oneline -5'],
        ['Checking your installed skills', 'Checking your installed skills'],
    ])('%s -> %s', (text, expected) => {
        expect(compactNarration(text)).toBe(expected);
    });
});

describe('list arguments', () => {
    it('keeps a list argument on one readable row', () => {
        render(<>{formatArgsDisplay("fields: ['owner', 'task', 'due', 'status'], file: minutes.html")}</>);

        expect(screen.getByText('owner, task, due, status')).toBeInTheDocument();
        expect(screen.getByText('minutes.html')).toBeInTheDocument();
    });

    it.each([
        ["['owner', 'task']", 'owner, task'],
        ['["a"]', 'a'],
        ['plain text', 'plain text'],
    ])('%s reads as %s', (value, expected) => {
        expect(readableListValue(value)).toBe(expected);
    });
});

it('formats elapsed time', () => {
    expect(formatElapsed(8.7)).toBe('8s');
    expect(formatElapsed(125)).toBe('2m 05s');
});

it('keeps every font size in the activity view at 12px or more', () => {
    const sizes = [...activityCss.matchAll(/font-size:\s*([\d.]+)px/g)].map((m) => Number(m[1]));

    expect(sizes.length).toBeGreaterThan(0);
    expect(sizes.filter((px) => px < 12)).toEqual([]);
});

describe('reasoning', () => {
    const thought = (active: boolean): AgentStep => ({
        id: 1, type: 'thinking', label: 'Thinking', active, timestamp: Date.now(),
        detail: 'Consult the rules, then search the web for the forecast.',
    });

    it('is folded away once the turn is over', () => {
        const { container } = render(<AgentActivity steps={[thought(false)]} isActive={false} />);
        const toggle = screen.getByRole('button', { name: /Thought/ });

        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        expect(container.querySelector('.flow-thought-hacker')).toBeNull();

        fireEvent.click(toggle);
        expect(container.querySelector('.flow-thought-hacker')).toHaveTextContent('Consult the rules');
    });

    it('stays one line while the model is thinking, with no streaming preview', () => {
        const { container } = render(<AgentActivity steps={[thought(true)]} isActive={true} />);

        expect(screen.getByRole('button', { name: /Thinking/ })).toHaveAttribute('aria-expanded', 'false');
        expect(container.querySelector('.flow-thought-hacker')).toBeNull();
    });

    it('lets opened reasoning grow with the chat instead of scrolling inside it', () => {
        expect(activityCss).not.toMatch(/\.flow-thought-hacker \{[^}]*(max-height|overflow-y)/);
    });

    it('folds a finished thought into the call it led to', () => {
        const steps = [
            { ...thought(false), id: 1 }, call(2, 'Reading file: a.txt'),
            { ...thought(false), id: 3 }, call(4, 'Reading file: b.txt', { detail: 'path: b' }),
        ];
        const { container } = render(<AgentActivity steps={steps} isActive={false} running />);
        openLive();

        expect(screen.queryByRole('button', { name: /Thought/ })).toBeNull();
        // No mark on the row; the reasoning opens with the call.
        expect(container.querySelectorAll('.flow-tool')).toHaveLength(2);

        fireEvent.click(screen.getByRole('button', { name: /Read file: a\.txt/ }));
        // The reasoning waits behind its own toggle, so the step leads with what ran.
        expect(container.querySelector('.flow-thought-hacker')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: /Thought/ }));
        expect(container.querySelector('.flow-tool-thought')).toHaveTextContent('Consult the rules');
    });

    it('keeps the thought still running as its own row', () => {
        const live: AgentStep = { ...thought(true), id: 3, timestamp: Date.now() };
        render(<AgentActivity steps={[call(1, 'Reading file: a.txt'), { ...thought(false), id: 2 }, call(4, 'Reading file: b.txt', { detail: 'b' }), live]} isActive running />);

        expect(screen.getByRole('button', { name: /Thinking/ })).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: /Thought|Thinking/ })).toHaveLength(1);
    });

    it('meets WCAG AA contrast in the light and dark themes', () => {
        const [light, dark] = tokensCss.split('[data-theme="dark"] {');
        const token = (block: string, name: string) => {
            const m = new RegExp(`${name}:\\s*#([0-9a-fA-F]{6})`).exec(block);
            if (!m) throw new Error(`${name} not found`);
            return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
        };
        const lum = (rgb: number[]) => {
            const [r, g, b] = rgb.map((v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const ratio = (a: number[], b: number[]) => {
            const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
            return (hi + 0.05) / (lo + 0.05);
        };
        // The reasoning body and toggle are drawn in these tokens (asserted below).
        expect(activityCss).toMatch(/\.flow-thought-hacker \{[^}]*color: var\(--text-secondary\)[^}]*background: var\(--bg-recessed\)/);
        for (const block of [light, dark]) {
            expect(ratio(token(block, '--text-secondary'), token(block, '--bg-recessed'))).toBeGreaterThanOrEqual(4.5);
            // The thought mark on a call row is muted text on the chat canvas.
            expect(ratio(token(block, '--text-muted'), token(block, '--bg-primary'))).toBeGreaterThanOrEqual(4.5);
        }
    });
});

describe('expanded view order', () => {
    it('drops progress notes from a finished turn', () => {
        const status: AgentStep = { id: 1, type: 'status', label: 'Sending to model...', active: false, timestamp: 1 };
        render(<AgentActivity steps={[status, call(2, 'Reading file: a.txt')]} isActive={false} />);

        expect(screen.queryByText('Sending to model...')).toBeNull();
    });

    it('leads with the steps and puts the filter after them, only for busy turns', () => {
        const few = [1, 2, 3].map((i) => call(i, `Reading file: ${i}.txt`));
        const { unmount } = render(<AgentActivity steps={few} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Read 3 files$/ }));
        expect(screen.queryByLabelText('Filter by tool name')).toBeNull();
        unmount();

        const many = [1, 2, 3, 4, 5, 6].map((i) => call(i, `Reading file: ${i}.txt`));
        const view = render(<AgentActivity steps={many} isActive={false} />);
        expect(screen.queryByLabelText('Filter by tool name')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: /^Read 6 files$/ }));
        const activity = view.container.querySelector('.agent-activity')!;
        expect([...activity.children].map((el) => el.className)).toEqual(['flow-group', 'activity-filter-bar']);
        expect([...activity.querySelector('.flow-group')!.children].map((el) => el.className)).toEqual(['flow-steps-summary', 'flow-card']);
    });
});

describe('background memory calls', () => {
    const recall = (id: number, success: boolean): AgentStep =>
        call(id, 'Recalling memory: owner', { tool: 'recall', success });
    const remember = (id: number, success: boolean): AgentStep =>
        call(id, 'Saving to memory: owner', { tool: 'remember', success });

    it('keep successful recall out of the rows and do not split identical calls', () => {
        const rows = consolidateSteps([
            call(1, 'Reading file: a.txt'), recall(2, true), call(3, 'Reading file: a.txt'),
        ], false);

        expect(rows.map((r) => [r.tool, r.count ?? 1])).toEqual([['read_file', 2]]);
    });

    it('show recall when it fails, and keep the calls around it apart', () => {
        const rows = consolidateSteps([
            call(1, 'Reading file: a.txt'), recall(2, false), call(3, 'Reading file: a.txt'),
        ], false);

        expect(rows.map((r) => r.tool)).toEqual(['read_file', 'recall', 'read_file']);
    });

    it('keep successful memory writes visible in the rows', () => {
        const rows = consolidateSteps([
            call(1, 'Reading file: a.txt'), remember(2, true), call(3, 'Reading file: a.txt'),
        ], false);

        expect(rows.map((r) => r.tool)).toEqual(['read_file', 'remember', 'read_file']);
    });
});

describe('timeline', () => {
    const note = (id: number, text: string): AgentStep => ({
        id, type: 'commentary', label: 'Commentary', detail: text, active: false, timestamp: id,
    });
    const skill = (id: number, name: string): AgentStep =>
        call(id, `Loading skill: ${name}`, { tool: 'load_skill' });

    it('opens a finished turn to the agent\'s notes in full, in order, with the steps between them', () => {
        const steps = [
            note(1, 'Checking the forecast first.'),
            call(2, 'Reading web page: nps.gov', { tool: 'fetch_page' }),
            call(3, 'Reading file: a.txt'),
            note(4, 'Now the minutes.'),
            call(5, 'Reading file: minutes.html'),
        ];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        // Done, the whole turn folds to one line, so a long task stays short.
        const activity = container.querySelector('.agent-activity')!;
        expect([...activity.children].map((el) => el.textContent)).toEqual(['Read 1 web page, read 2 files']);
        expect(screen.queryByText('Checking the forecast first.')).toBeNull();

        // Opened, the notes read in full between the runs; a run of two folds, a lone step shows as itself.
        fireEvent.click(screen.getByRole('button', { name: /^Read 1 web page, read 2 files$/ }));
        const items = [...container.querySelector('.flow-earlier')!.children].map((el) => el.textContent);
        expect(items).toEqual([
            'Checking the forecast first.',
            'Read 1 web page, read 1 file',
            'Now the minutes.',
            'Read file: minutes.html',
        ]);
        fireEvent.click(screen.getByRole('button', { name: /^Read 1 web page, read 1 file$/ }));
        const opened = [...container.querySelector('.flow-card')!.children].map((el) => el.textContent);
        expect(opened).toEqual(['Read web page: nps.gov', 'Read file: a.txt']);
    });

    it('shows a lone finished step as a quiet line, with no box around it', () => {
        const steps = [note(1, 'First a look.'), call(2, 'Reading file: a.txt'), note(3, 'Then the rest.'), call(4, 'Reading file: b.txt'), call(5, 'Reading file: c.txt')];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        expect(container.querySelectorAll('.flow-card.lone')).toHaveLength(1);
        expect(container.querySelector('.flow-card.lone')).toHaveTextContent('Read file: a.txt');
        expect(activityCss).toMatch(/\n\.flow-card \{(?![^}]*border)[^}]*\}/);
    });

    it('says git\'s looks once, in plain words', () => {
        const steps = [
            call(1, 'Git log', { tool: 'git_log' }),
            call(2, 'Git status', { tool: 'git_status' }),
            call(3, 'Git diff', { tool: 'git_diff' }),
        ];
        render(<AgentActivity steps={steps} isActive={false} />);
        expect(screen.getByRole('button', { name: /^Checked git$/ })).toBeInTheDocument();
    });

    it('draws no empty box for a run with nothing to show, while the turn goes on', () => {
        const quiet: AgentStep = { id: 2, type: 'status', label: 'Reading your request', active: false, timestamp: 2 };
        const { container } = render(<AgentActivity steps={[note(1, 'Starting.'), quiet, note(3, 'Now looking.')]} isActive={false} running />);
        expect(container.querySelector('.flow-group')).toBeNull();
        expect(container.querySelector('.flow-card')).toBeNull();
    });

    it('lists every step so far once the running line is opened, a note between them included', () => {
        const first = [note(1, 'Looking around.'), call(2, 'Reading file: a.txt'), call(3, 'Reading file: b.txt')];
        const { rerender } = render(<AgentActivity steps={first} isActive={false} running />);
        openLive();
        expect(screen.getByText('Read file: a.txt')).toBeInTheDocument();

        // The model speaks again: its earlier words and steps fold behind one line, and only the newest words stay out.
        rerender(<AgentActivity steps={[...first, note(4, 'Found it.')]} isActive={false} running />);
        expect(screen.getByText('Found it.')).toBeInTheDocument();
        expect(screen.queryByText('Looking around.')).toBeNull();
        const line = document.querySelector('.flow-steps-summary')!;
        expect(line).toHaveTextContent('Read 2 files');

        // Opened, the earlier run is still open as it was.
        fireEvent.click(line);
        expect(screen.getByText('Looking around.')).toBeInTheDocument();
        expect(screen.getByText('Read file: a.txt')).toBeInTheDocument();
    });

    it('leaves out a note the answer repeats', () => {
        const steps = [note(1, 'Dropped the scratch table.'), call(2, 'Dropping table', { tool: 'drop_table' })];
        const { container } = render(
            <AgentActivity steps={steps} isActive={false} answer={'Dropped the scratch table.\n\nAll clean.'} />,
        );

        expect(container.querySelector('.flow-note')).toBeNull();
    });

    it('names the skill the agent picked up', () => {
        render(<AgentActivity steps={[skill(1, 'meeting-notes'), call(2, 'Reading file: a.txt')]} isActive={false} />);

        fireEvent.click(screen.getByRole('button', { name: /^Read 1 file$/ }));
        expect(screen.getByText(/meeting-notes/)).toBeInTheDocument();
    });

    it('marks a skill pickup apart from ordinary calls', () => {
        const { container } = render(<AgentActivity steps={[skill(1, 'meeting-notes')]} isActive={false} />);

        expect(container.querySelector('.flow-tool')).toHaveClass('skill');
        expect(activityCss).toMatch(/\.flow-tool\.skill [^{]*\{[^}]*color: var\(--accent\)/);
    });

    it.each([
        [true, undefined, 'Thinking'],
        [false, 8_400, 'Thought for 8s'],
        [false, 400, 'Thought'],
        [false, undefined, 'Thought'],
    ])('labels reasoning (live %s, %s ms) as "%s"', (live, ms, label) => {
        expect(thoughtLabel(live, ms)).toBe(label);
    });
});

describe('timeline review fixes', () => {
    const piece = (id: number, timestamp: number, opts: Partial<AgentStep> = {}): AgentStep => ({
        id, type: 'thinking', label: 'Thinking', detail: `part ${id} `, active: false, timestamp, ...opts,
    });
    const note = (id: number, text: string): AgentStep => ({
        id, type: 'commentary', label: 'Commentary', detail: text, active: false, timestamp: id,
    });

    it('times a saved stretch of reasoning from its first piece to the next step', () => {
        const steps = [piece(1, 1_000), piece(2, 3_000), piece(3, 4_000), call(4, 'Reading file: a.txt', { timestamp: 9_000 })];

        expect(thoughtDurations(steps).get(3)).toBe(8_000);
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /Read file: a\.txt/ }));
        expect(container.querySelector('.flow-tool-thought')).toHaveTextContent(/^Thought for 8s/);
    });

    it('gives a saved stretch with no timestamps no duration, not a span from zero', () => {
        const steps = [piece(1, 0), piece(2, 0), call(3, 'Reading file: a.txt', { timestamp: 9_000 })];

        expect(thoughtDurations(steps).get(2)).toBeUndefined();
    });

    it('times the reasoning before the answer from the time saved on its last piece', () => {
        const steps = [piece(1, 1_000), piece(2, 2_000, { latencyMs: 6_000 })];

        render(<AgentActivity steps={steps} isActive={false} />);
        expect(screen.getByRole('button', { name: /Thought for 6s/ })).toBeInTheDocument();
    });

    it('filters a lone call between notes like any other', () => {
        const many = [1, 2, 3, 4, 5, 6].map((i) => call(i, `Reading file: ${i}.txt`, i === 1 ? { success: false } : {}));
        render(<AgentActivity steps={[...many, note(7, 'One more.'), call(8, 'Reading file: last.txt')]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Read 7 files, 1 didn't work$/ }));
        expect(screen.getByText('Read file: last.txt')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /^Read 6 files, 1 didn't work$/ }));

        fireEvent.change(screen.getByLabelText('Filter by status'), { target: { value: 'error' } });
        expect(screen.queryByText('Read file: last.txt')).toBeNull();
        expect(screen.getByText('Reading file: 1.txt')).toBeInTheDocument();
    });

    it('shows a warning raised while the turn runs', () => {
        const warning: AgentStep = {
            id: 2, type: 'status', label: 'Detected a repeating call. Execution paused.', active: false, success: false, timestamp: 2,
        };
        render(<AgentActivity steps={[call(1, 'Reading file: a.txt'), warning]} isActive={false} running />);

        expect(screen.getByRole('status')).toHaveTextContent('Execution paused.');
    });

    it('keeps a warning readable under the folded steps once the turn is done', () => {
        const warning: AgentStep = {
            id: 1, type: 'status', label: 'MCP servers that could not start: weatherbox.', active: false, success: false, timestamp: 1,
        };
        render(<AgentActivity steps={[warning, call(2, 'Reading file: a.txt'), call(3, 'Reading file: b.txt')]} isActive={false} />);

        const fold = screen.getByRole('button', { name: /^Read 2 files$/ });
        expect(fold).toHaveAttribute('aria-expanded', 'false');
        expect(screen.getByRole('status')).toHaveTextContent('weatherbox');

        // Opening the steps shows it once, in its place among them.
        fireEvent.click(fold);
        expect(screen.getAllByRole('status')).toHaveLength(1);
    });

    it('shows a finished turn whose only row is a warning', () => {
        const warning: AgentStep = {
            id: 1, type: 'status', label: 'MCP servers that could not start: weatherbox.', active: false, success: false, timestamp: 1,
        };
        render(<AgentActivity steps={[warning]} isActive={false} />);

        expect(screen.getByRole('status')).toHaveTextContent('weatherbox');
    });

    it('still drops a plain progress line from a finished turn', () => {
        const progress: AgentStep = { id: 1, type: 'status', label: 'Reading your request', active: false, timestamp: 1 };
        render(<AgentActivity steps={[progress, call(2, 'Reading file: a.txt')]} isActive={false} />);

        expect(screen.queryByText('Reading your request')).toBeNull();
    });

    it('keeps a short note the answer only mentions later on', () => {
        const { container } = render(
            <AgentActivity steps={[note(1, 'Done.'), call(2, 'Reading file: a.txt')]} isActive={false} answer="Here it is. Done." />,
        );
        fireEvent.click(container.querySelector('.flow-steps-summary')!);

        expect(container.querySelector('.flow-note')).toHaveTextContent('Done.');
    });
});

it('plays entry motion only on steps arriving live, never when a folded run is opened', () => {
    const rules = [...activityCss.matchAll(/([^{}]+)\{[^}]*animation:\s*(toolSlideIn|toolStatusPop|errorSlideIn|thoughtSlideIn)\b/g)];

    expect(rules.length).toBeGreaterThan(0);
    for (const [, selector] of rules) {
        expect(selector.trim()).toMatch(/\.flow-steps\.live|\.agent-activity\.active/);
    }
});

describe('step icons', () => {
    it('show what a finished step did, not a checkmark', () => {
        const steps = [
            call(1, 'Searching web: weather', { tool: 'web_search' }),
            call(2, 'Reading web page: nps.gov', { tool: 'fetch_page' }),
        ];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Searched the web, read 1 web page$/ }));

        const icons = [...container.querySelectorAll('.flow-tool-left .step-glyph > svg')].map((svg) => svg.getAttribute('class'));
        expect(icons[0]).toContain('lucide-globe');
        expect(icons[1]).toContain('lucide-link');
        expect(container.querySelector('.flow-tool .lucide-circle-check')).toBeNull();
    });

    it('keep the step\'s own icon for a failed step, and say failed after its title', () => {
        const { container } = render(
            <AgentActivity steps={[call(1, 'Reading web page: nps.gov', { tool: 'fetch_page', success: false })]} isActive={false} />,
        );

        expect(container.querySelector('.flow-tool-left .step-glyph > svg')?.getAttribute('class')).toContain('lucide-link');
        expect(container.querySelector('.flow-tool-failure')).toHaveTextContent('failed');
    });
});

describe('consecutive thoughts', () => {
    it('keeps a finished thought apart from the next one', () => {
        const steps: AgentStep[] = [
            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Let me write it well.', active: false, latencyMs: 40, timestamp: 1 },
            { id: 2, type: 'thinking', label: 'Thinking', detail: 'General knowledge question.', active: false, timestamp: 2 },
        ];
        const [row] = consolidateSteps(steps, false);
        expect(row.detail).toBe('Let me write it well.\n\nGeneral knowledge question.');
    });

    it('keeps joining saved token pieces of one thought', () => {
        const steps: AgentStep[] = [
            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Let me wri', active: false, timestamp: 1 },
            { id: 2, type: 'thinking', label: 'Thinking', detail: 'te it well', active: false, timestamp: 2 },
            { id: 3, type: 'thinking', label: 'Thinking', detail: '.', active: false, latencyMs: 40, timestamp: 3 },
        ];
        const [row] = consolidateSteps(steps, false);
        expect(row.detail).toBe('Let me write it well.');
    });

    it('keeps joining a thought that is still streaming', () => {
        const steps: AgentStep[] = [
            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Let me wri', active: true, timestamp: 1 },
            { id: 2, type: 'thinking', label: 'Thinking', detail: 'te it well.', active: true, timestamp: 2 },
        ];
        const [row] = consolidateSteps(steps, true);
        expect(row.detail).toBe('Let me write it well.');
    });
});
