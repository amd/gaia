// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The model's own stages: a checklist above the steps, each stage holding the steps taken for it. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, stageItemStatuses, stagesOf } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import { agentEventToStep } from '../../utils/streamSteps';
import type { AgentStep, StageStatus, StreamEvent } from '../../types';

vi.mock('../../services/api');

afterEach(() => useChatStore.setState({ locale: 'en' }));

const STAGES = ['Get the price', 'Check market signals', 'Reason about a bottom'];

function stages(id: number, marks: StageStatus[]): AgentStep {
    return {
        id, type: 'plan', label: 'Created plan', planSteps: STAGES, planNarrations: STAGES,
        stageStatuses: marks, active: false, success: true, timestamp: id,
    };
}

function search(id: number, query: string, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'search_web', narration: `Searching web: ${query}`,
        active: false, success: true, result: 'ok', timestamp: id * 1000, ...opts,
    };
}

function read(id: number, page: string, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'fetch_page', narration: `Reading web page: ${page}`,
        active: false, success: true, result: 'ok', timestamp: id * 1000, ...opts,
    };
}

/** Two stages done, the third under way, as the Bitcoin question ran. */
function midTurn(): AgentStep[] {
    return [
        stages(1, ['in_progress', 'pending', 'pending']),
        search(2, 'Bitcoin price today'),
        read(3, 'coingecko.com'),
        stages(4, ['completed', 'in_progress', 'pending']),
        search(5, 'bitcoin MVRV'),
        read(6, 'coindesk.com', { active: true, success: undefined, result: undefined }),
    ];
}

const stageLines = () => [...document.querySelectorAll('.flow-stage')].map((li) => [
    li.className.replace('flow-stage ', ''),
    li.querySelector('.flow-stage-text')!.textContent,
]);

describe('the stage list', () => {
    it('puts each step under the stage that was in progress when it ran', () => {
        const view = stagesOf(midTurn(), true, false)!;
        expect(view.texts).toEqual(STAGES);
        expect(view.segments.map((s) => s.map((step) => step.id))).toEqual([[2, 3], [5, 6], []]);
        expect(view.current).toBe(1);
        expect(view.statuses).toEqual(['done', 'running', 'pending']);
    });

    it('is absent when the model listed no stages', () => {
        expect(stagesOf([search(1, 'x')], true, false)).toBeNull();
    });

    it('shows the stages while the turn runs, with one live line under them', () => {
        render(<AgentActivity steps={midTurn()} isActive running />);

        expect(stageLines()).toEqual([['done', 'Get the price'], ['running', 'Check market signals'], ['pending', 'Reason about a bottom']]);
        // The live line sits under the list, never inside a stage, and there is only one.
        expect(document.querySelector('.flow-stages .flow-live-row')).toBeNull();
        const lines = document.querySelectorAll('.flow-live-row');
        expect(lines).toHaveLength(1);
        expect(lines[0].textContent).toContain('coindesk.com');
        expect(document.querySelector('.flow-stages')!.compareDocumentPosition(lines[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        // A finished stage keeps its steps shut until clicked; the one under way and the one to come have none.
        expect(document.querySelector('.flow-stage-steps')).toBeNull();
        expect(screen.getByRole('button', { name: /Get the price/ }).getAttribute('aria-expanded')).toBe('false');
        expect(screen.queryByRole('button', { name: /Check market signals|Reason about a bottom/ })).toBeNull();
        // The plan updates themselves are never steps.
        expect(document.body.textContent).not.toMatch(/Updating the plan|Made a plan/);
    });

    it('opens a finished stage to the steps it took, all in view at once', () => {
        render(<AgentActivity steps={midTurn()} isActive running />);

        fireEvent.click(screen.getByRole('button', { name: /Get the price/ }));
        const opened = document.querySelector('.flow-stage .flow-stage-steps')!;
        expect(opened.textContent).toContain('Bitcoin price today');
        expect(opened.textContent).toContain('coingecko.com');
        expect(opened.querySelector('.flow-steps-summary')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: /Get the price/ }));
        expect(document.querySelector('.flow-stage-steps')).toBeNull();
    });

    it('keeps the same eyes on the live line as a stage is ticked off', () => {
        const { rerender } = render(<AgentActivity steps={midTurn()} isActive running />);
        const eyes = document.querySelector('.flow-live-row .step-glyph');
        expect(eyes?.classList.contains('is-live')).toBe(true);

        const next = [...midTurn().slice(0, 5), read(6, 'coindesk.com'), stages(7, ['completed', 'completed', 'in_progress']), search(8, 'bitcoin bottom signals', { active: true, success: undefined, result: undefined })];
        rerender(<AgentActivity steps={next} isActive running />);
        expect(stageLines().map(([status]) => status)).toEqual(['done', 'done', 'running']);
        expect(document.querySelector('.flow-live-row')!.textContent).toContain('bitcoin bottom signals');
        expect(document.querySelector('.flow-live-row .step-glyph')).toBe(eyes);
    });

    it("counts the live line's time from the start of the turn, once", () => {
        vi.useFakeTimers({ now: 125_000 });
        try {
            const steps: AgentStep[] = [
                stages(1, ['in_progress', 'pending', 'pending']),
                { id: 2, type: 'thinking', label: 'Thinking', detail: 'Where to look', active: true, timestamp: 120_000 },
            ];
            render(<AgentActivity steps={steps} isActive running />);
            const line = document.querySelector('.flow-live-row')!;
            expect(line.querySelector('.flow-live-title')!.textContent).toBe('Thinking');
            expect(line.textContent!.match(/\d+m? ?\d*s/g)).toEqual(['2m 04s']);
        } finally {
            vi.useRealTimers();
        }
    });

    it('folds a finished turn to one line that opens to the stages, all done', () => {
        // The model ticked the first stage off and answered without ticking the rest.
        const steps = [...midTurn().slice(0, 5), read(6, 'coindesk.com')];
        render(<AgentActivity steps={steps} isActive={false} running={false} workedMs={102_000} />);

        expect(document.querySelector('.flow-stages')).toBeNull();
        const line = screen.getByRole('button', { expanded: false });
        expect(line.textContent).toMatch(/Searched the web 2 times, read 2 web pages.*1m 42s/);

        fireEvent.click(line);
        expect(stageLines().map(([status]) => status)).toEqual(['done', 'done', 'done']);
    });

    it('keeps a stopped turn open on the stage it was on', () => {
        const steps = [...midTurn().slice(0, 5), read(6, 'coindesk.com', { active: false, success: undefined, result: undefined })];
        render(<AgentActivity steps={steps} isActive={false} running={false} keepOpen />);

        expect(stageLines().map(([status]) => status)).toEqual(['done', 'stopped', 'pending']);
        expect([...document.querySelectorAll('.flow-stage-icon')].map((el) => el.getAttribute('aria-label'))).toEqual(['Done', 'Stopped', 'Not started']);
        // The stage it stopped on shows how far it got.
        const [, stopped] = document.querySelectorAll('.flow-stage');
        expect(stopped.querySelector('.flow-stage-steps')?.textContent).toContain('bitcoin MVRV');
        expect(screen.getByRole('button', { name: /Get the price/ }).getAttribute('aria-expanded')).toBe('false');
    });

    it('lands steps on the last stage once every stage is ticked', () => {
        const steps = [
            stages(1, ['in_progress', 'pending', 'pending']),
            search(2, 'a'),
            stages(3, ['completed', 'completed', 'completed']),
            { id: 4, type: 'thinking', label: 'Thinking', detail: 'Writing it up', active: false, timestamp: 4000 } as AgentStep,
        ];
        expect(stagesOf(steps, false, false)!.segments.map((s) => s.map((step) => step.id))).toEqual([[2], [], [4]]);
    });

    it('names the stages in the model\'s words in Arabic, with Arabic status names', () => {
        useChatStore.setState({ locale: 'ar' });
        render(<AgentActivity steps={midTurn()} isActive running />);

        expect(stageLines().map(([, text]) => text)).toEqual(STAGES);
        const marks = [...document.querySelectorAll('.flow-stage-icon')].map((el) => el.getAttribute('aria-label') ?? '');
        expect(marks.every((m) => !/^(Done|Running|Not started)$/.test(m))).toBe(true);
    });

    it('marks a failed stage as failed and leaves later stages unstarted', () => {
        const steps: AgentStep[] = [
            stages(1, ['in_progress', 'pending', 'pending']),
            search(2, 'Bitcoin price today'),
            stages(3, ['completed', 'in_progress', 'pending']),
            { id: 4, type: 'error', label: 'Error', detail: 'Network timeout', active: false, success: false, timestamp: 4000 },
        ];
        render(<AgentActivity steps={steps} isActive={false} running={false} keepOpen />);

        expect(stageLines().map(([status]) => status)).toEqual(['done', 'failed', 'pending']);
        expect([...document.querySelectorAll('.flow-stage-icon')].map((el) => el.getAttribute('aria-label'))).toEqual(['Done', 'Failed', 'Not started']);
        const [, failedStage] = document.querySelectorAll('.flow-stage');
        expect(failedStage.querySelector('.flow-stage-steps')?.textContent).toContain('Network timeout');
    });

    it('keeps a non-brain final icon on a stopped staged turn with multiple rows', () => {
        const steps: AgentStep[] = [
            stages(1, ['in_progress', 'pending', 'pending']),
            search(2, 'Bitcoin price today'),
            { id: 3, type: 'thinking', label: 'Thinking', detail: 'Should I also check fees?', active: false, timestamp: 3000 },
        ];
        render(<AgentActivity steps={steps} isActive={false} running={false} keepOpen finalGlyph="question" />);

        expect(document.querySelector('.flow-stage-steps .final-glyph[data-glyph="question"]')).not.toBeNull();
    });
});

describe('stage states', () => {
    it('ticks every stage off a finished turn, even ones the model left open', () => {
        expect(stageItemStatuses(['completed', 'in_progress', 'pending'], false, false)).toEqual(['done', 'done', 'done']);
    });

    it('marks the stage a stopped turn was on, and leaves the rest unstarted', () => {
        expect(stageItemStatuses(['completed', 'in_progress', 'pending'], false, true)).toEqual(['done', 'stopped', 'pending']);
    });

    it('marks the first stage stopped when every stage was left pending', () => {
        expect(stageItemStatuses(['pending', 'pending'], false, true)).toEqual(['stopped', 'pending']);
    });

    it('marks a failed stage failed even if the model ticked it off, and leaves later stages pending', () => {
        expect(stageItemStatuses(['completed', 'completed', 'pending'], false, false, [false, true, false])).toEqual(['done', 'failed', 'pending']);
    });
});

it('reads each stage\'s state off a plan event', () => {
    const event = {
        type: 'plan', steps: STAGES, step_narrations: STAGES,
        stage_statuses: ['completed', 'in_progress', 'pending'],
    } as StreamEvent;
    expect(agentEventToStep(event, { current: 6 })).toMatchObject({ type: 'plan', planSteps: STAGES, stageStatuses: ['completed', 'in_progress', 'pending'] });
});
