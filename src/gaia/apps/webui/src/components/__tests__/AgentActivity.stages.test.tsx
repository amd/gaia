// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The model's own stages: a checklist above the steps, each stage holding the steps taken for it. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, stageItemStatuses, stagesOf, timelineShowsFinalGlyph } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import { agentEventToStep } from '../../utils/streamSteps';
import type { AgentStep, StageStatus, StreamEvent } from '../../types';

vi.mock('../../services/api');

afterEach(() => useChatStore.setState({ locale: 'en' }));

const STAGES = ['Get the price', 'Check market signals', 'Reason about a bottom'];

function stages(id: number, marks: StageStatus[], texts = STAGES): AgentStep {
    return {
        id, type: 'plan', label: 'Created plan', planSteps: texts, planNarrations: texts,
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

    it('folds a finished turn to one line that opens to the stages it worked on, ticked', () => {
        // The model ticked the first stage off and answered without ticking the rest; the third saw no work.
        const steps = [...midTurn().slice(0, 5), read(6, 'coindesk.com')];
        render(<AgentActivity steps={steps} isActive={false} running={false} workedMs={102_000} />);

        expect(document.querySelector('.flow-stages')).toBeNull();
        const line = screen.getByRole('button', { expanded: false });
        expect(line.textContent).toMatch(/Searched the web 2 times, read 2 web pages.*1m 42s/);

        fireEvent.click(line);
        expect(stageLines().map(([status]) => status)).toEqual(['done', 'done', 'pending']);
    });

    it('folds a stopped turn, and opens it on the stage it was on', () => {
        const steps = [...midTurn().slice(0, 5), read(6, 'coindesk.com', { active: false, success: undefined, result: undefined })];
        render(<AgentActivity steps={steps} isActive={false} running={false} keepOpen />);
        expect(stageLines()).toEqual([]);
        fireEvent.click(document.querySelector('.flow-steps-summary')!);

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
        // The error shows under the folded line, and the stages open to where it failed.
        expect(document.body.textContent).toContain('Network timeout');
        fireEvent.click(document.querySelector('.flow-steps-summary')!);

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

        // The icon sits on the folded line, as on a finished turn, and stays there once opened.
        expect(document.querySelector('.flow-steps-summary .final-glyph[data-glyph="question"]')).not.toBeNull();
        fireEvent.click(document.querySelector('.flow-steps-summary')!);
        expect(document.querySelectorAll('.final-glyph[data-glyph="question"]')).toHaveLength(1);
    });
});

describe('stage states', () => {
    it('ticks a finished turn\'s stages the model ticked off, worked under, or answered in, and no others', () => {
        expect(stageItemStatuses(['completed', 'in_progress', 'pending'], false, false)).toEqual(['done', 'done', 'pending']);
        expect(stageItemStatuses(['pending', 'pending', 'pending'], false, false, undefined, [true, false, false])).toEqual(['done', 'pending', 'pending']);
        expect(stageItemStatuses(['completed', 'pending', 'pending'], false, false, undefined, [false, false, true])).toEqual(['done', 'done', 'done']);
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

const thought = (id: number, detail: string): AgentStep => ({ id, type: 'thinking', label: 'Thinking', detail, active: false, timestamp: id * 1000 });
const running = (step: AgentStep): AgentStep => ({ ...step, active: true, success: undefined, result: undefined });

describe('a stage the model never did', () => {
    it('draws no checklist for a plan followed by a direct answer', () => {
        const steps = [stages(1, ['in_progress', 'pending', 'pending']), thought(2, 'I will just answer')];
        expect(stagesOf(steps, false, false)).toBeNull();
        render(<AgentActivity steps={steps} isActive={false} running={false} workedMs={4000} />);
        expect(document.querySelector('.flow-stages')).toBeNull();
        expect(document.querySelector('.flow-plan')).toBeNull();
        expect(document.body.textContent).not.toMatch(/Made a plan|Get the price/);
    });

    it('still shows the plan while the turn runs, before any work', () => {
        render(<AgentActivity steps={[stages(1, ['in_progress', 'pending', 'pending'])]} isActive running />);
        expect(stageLines()).toEqual([['running', 'Get the price'], ['pending', 'Check market signals'], ['pending', 'Reason about a bottom']]);
    });

    it('leaves a stage with no steps unticked on a finished turn whose list the model kept up', () => {
        const steps = [
            stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'),
            stages(3, ['completed', 'in_progress', 'pending']), search(4, 'b'), thought(5, 'That will do'),
        ];
        expect(stagesOf(steps, false, false)!.statuses).toEqual(['done', 'done', 'pending']);
    });

    it('closes every stage of a list posted once and never ticked, when the turn answered', () => {
        const steps = [stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'), search(3, 'b'), thought(4, 'Done')];
        expect(stagesOf(steps, false, false)!.statuses).toEqual(['done', 'done', 'done']);
        // Stopped, it still shows where it stopped.
        expect(stagesOf(steps, false, true)!.statuses).toEqual(['stopped', 'pending', 'pending']);
    });
});

describe('a folded turn with stages', () => {
    const body = (...rest: AgentStep[]) => [stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'), search(3, 'b'), ...rest];

    it('keeps a warning in view under its line', () => {
        const warn: AgentStep = { id: 4, type: 'status', label: 'Detected repetitive tool call pattern. Execution paused.', success: false, timestamp: 4000 };
        render(<AgentActivity steps={body(warn)} isActive={false} running={false} />);
        expect(document.querySelector('.flow-stages')).toBeNull();
        expect(document.querySelector('.flow-warning')?.textContent).toMatch(/Execution paused/);
    });

    it('keeps an error the turn recovered from in view under its line', () => {
        const err: AgentStep = { id: 4, type: 'error', label: 'Error', detail: 'The model server restarted', timestamp: 4000 };
        render(<AgentActivity steps={body(err, search(5, 'c'))} isActive={false} running={false} />);
        expect(document.querySelector('.flow-stages')).toBeNull();
        expect(document.querySelector('.flow-error')?.textContent).toContain('The model server restarted');
    });

    it('keeps the vision model offer in view under its line', () => {
        const img: AgentStep = { id: 4, type: 'tool', label: 'Using tool', tool: 'analyze_image', narration: 'Looking at the image', active: false, success: false, result: 'no vision model', needsModel: 'vision', timestamp: 4000 };
        render(<AgentActivity steps={body(img)} isActive={false} running={false} />);
        expect(screen.getByRole('button', { name: 'Get the vision model' })).toBeInTheDocument();
    });
});

describe("GAIA's icon on a turn with stages", () => {
    it('shows once, off the line, when the turn ended on a call', () => {
        const steps = [stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'), search(3, 'b')];
        render(<AgentActivity steps={steps} isActive={false} running={false} finalGlyph="question" />);
        expect(document.querySelector('.flow-steps-summary .step-glyph')).toBeNull();
        expect(timelineShowsFinalGlyph(steps, 'Want me to go on?')).toBe(false);
    });

    it('shows on the line, and only there, when the turn ended on a thought', () => {
        const steps = [stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'), thought(3, 'Ask if they want more')];
        render(<AgentActivity steps={steps} isActive={false} running={false} finalGlyph="question" />);
        expect(document.querySelector('.flow-steps-summary .final-glyph[data-glyph="question"]')).not.toBeNull();
        expect(timelineShowsFinalGlyph(steps, 'Want me to go on?')).toBe(true);
    });
});

describe('a replan', () => {
    it('files the work done before it under one earlier line, not under the new stages', () => {
        const steps = [
            stages(1, ['in_progress', 'pending', 'pending'], ['A', 'B', 'C']), search(2, 'under-A', { detail: 'query: under-A' }),
            stages(3, ['completed', 'in_progress', 'pending'], ['A', 'B', 'C']), search(4, 'under-B', { detail: 'query: under-B' }),
            stages(5, ['in_progress', 'pending'], ['Rethink X', 'Do Y']), search(6, 'under-X', { detail: 'query: under-X' }),
        ];
        const view = stagesOf(steps, false, false)!;
        expect(view.earlier.map((s) => s.id)).toEqual([2, 4]);
        expect(view.segments.map((s) => s.map((step) => step.id))).toEqual([[6], []]);

        render(<AgentActivity steps={steps} isActive={false} running={false} />);
        fireEvent.click(document.querySelector('.flow-steps-summary')!);
        expect(stageLines()).toEqual([['done earlier', 'Before the plan changed'], ['done', 'Rethink X'], ['pending', 'Do Y']]);
        fireEvent.click(screen.getByRole('button', { name: /Before the plan changed/ }));
        const earlier = document.querySelector('.flow-stage.earlier .flow-stage-steps')!;
        expect(earlier.textContent).toContain('under-A');
        expect(earlier.textContent).toContain('under-B');
        expect(earlier.textContent).not.toContain('under-X');
    });

    it('keeps work with a stage the new list kept by name', () => {
        const steps = [
            stages(1, ['completed', 'in_progress', 'pending'], ['A', 'B', 'C']), search(2, 'under-B'),
            stages(3, ['in_progress', 'pending'], ['B', 'D']), search(4, 'still-B'),
        ];
        const view = stagesOf(steps, false, false)!;
        expect(view.earlier).toEqual([]);
        expect(view.segments.map((s) => s.map((step) => step.id))).toEqual([[2, 4], []]);
    });
});

describe('the live card', () => {
    it('stays open as a stage is ticked off', () => {
        const a = [stages(1, ['in_progress', 'pending', 'pending']), search(2, 'a'), running(search(3, 'b'))];
        const { rerender } = render(<AgentActivity steps={a} isActive running />);
        fireEvent.click(document.querySelector('.flow-live-row')!);
        expect(document.querySelector('.flow-live-row')!.getAttribute('aria-expanded')).toBe('true');

        const b = [...a.slice(0, 2), search(3, 'b'), stages(4, ['completed', 'in_progress', 'pending']), running(search(5, 'c'))];
        rerender(<AgentActivity steps={b} isActive running />);
        expect(document.querySelector('.flow-live-row')!.getAttribute('aria-expanded')).toBe('true');
        expect(document.querySelector('.agent-activity:not(.staged) .flow-card')?.textContent).toContain('c');
    });
});

describe('how many stages show', () => {
    it('draws no checklist for a plan of one stage', () => {
        const steps = [stages(1, ['in_progress'], ['Look it up']), running(search(2, 'x'))];
        expect(stagesOf(steps, true, false)).toBeNull();
        render(<AgentActivity steps={steps} isActive running />);
        expect(document.querySelector('.flow-stages')).toBeNull();
        expect(document.querySelector('.flow-plan')).toBeNull();
        expect(document.querySelector('.flow-live-row')!.textContent).toContain('x');
    });

    it('shows five of a longer list, around the stage under way, and the rest on request', () => {
        const seven = ['S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7'];
        const marks: StageStatus[] = ['completed', 'completed', 'completed', 'completed', 'in_progress', 'pending', 'pending'];
        render(<AgentActivity steps={[stages(1, marks, seven), running(search(2, 'x'))]} isActive running />);
        expect(stageLines()).toEqual([
            ['more', '2 more in the plan'],
            ['done', 'S3'], ['done', 'S4'], ['running', 'S5'], ['pending', 'S6'], ['pending', 'S7'],
        ]);
        fireEvent.click(screen.getByRole('button', { name: '2 more in the plan' }));
        expect(stageLines().map(([, text]) => text)).toEqual(seven);
    });
});

describe('a stage waiting on the user', () => {
    it('shows the stage under way as waiting while GAIA waits for an approval', () => {
        render(<AgentActivity steps={midTurn()} isActive running awaitingUser />);
        expect(stageLines().map(([status]) => status)).toEqual(['done', 'waiting', 'pending']);
        expect(document.querySelectorAll('.flow-stage-icon')[1].getAttribute('aria-label')).toBe('Waiting for you');
    });
});
