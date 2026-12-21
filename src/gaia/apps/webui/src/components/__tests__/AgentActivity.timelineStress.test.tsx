// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

function call(id: number, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'read_file', narration: `Reading file: f${id}.txt`,
        detail: `path: f${id}.txt`, active: false, success: true, result: 'done', timestamp: id, ...opts,
    };
}

function note(id: number, text: string): AgentStep {
    return { id, type: 'commentary', label: 'Commentary', detail: text, active: false, timestamp: id };
}

function thought(id: number, text: string, active = false): AgentStep {
    return { id, type: 'thinking', label: 'Thinking', detail: text, active, timestamp: id };
}

afterEach(() => vi.useRealTimers());

describe('a long turn', () => {
    it('renders and ticks hundreds of live steps without stalling', () => {
        vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'Date'] });
        let shown = 0;
        // One live turn of n steps: mount, two clock ticks, one more step arriving.
        const turn = (n: number) => {
            const steps = Array.from({ length: n }, (_, i) => call(i + 1));
            steps[n - 1] = call(n, { active: true, success: undefined, result: undefined });
            const t0 = performance.now();
            const { container, rerender, unmount } = render(<AgentActivity steps={steps} isActive={true} running={true} />);
            for (let tick = 0; tick < 2; tick++) act(() => { vi.advanceTimersByTime(1000); });
            rerender(<AgentActivity steps={[...steps, call(n + 1, { active: true, success: undefined })]} isActive={true} running={true} />);
            const elapsed = performance.now() - t0;
            shown = container.querySelectorAll('.flow-live-row').length;
            unmount();
            return elapsed;
        };

        // Six times the steps cost six to ten times as much on any runner; a
        // scan of every step for each step costs thirty-six. The short turn is
        // timed after a warm-up and keeps its fastest run, so a busy moment on
        // a shared runner can only make the bound looser.
        turn(100);
        const small = Math.min(turn(100), turn(100), turn(100), turn(100));
        const large = turn(600);

        expect(shown).toBeGreaterThan(0);
        expect(large, `600 steps took ${large.toFixed(0)} ms, 100 took ${small.toFixed(0)} ms`).toBeLessThan(small * 20);
    });

    it('folds a finished run of hundreds of steps into one line', () => {
        const steps = [...Array.from({ length: 400 }, (_, i) => call(i + 1)), note(401, 'Done reading.')];
        const { container } = render(<AgentActivity steps={steps} isActive={false} running={false} answer="All files read." />);

        expect(container.querySelector('.agent-activity')).toHaveClass('folded');
        expect(container.querySelector('.agent-timeline')).toBeNull();
        expect(screen.getByRole('button', { name: /^Read 400 files$/ })).toHaveAttribute('aria-expanded', 'false');
    });
});

describe('streamed text cannot inject markup', () => {
    const payload = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=1</script><iframe src="javascript:alert(1)"></iframe>';

    it('renders a note with raw HTML as inert text', () => {
        const { container } = render(
            <AgentActivity steps={[note(1, `Checking ${payload}`), call(2)]} isActive={false} running={false} />,
        );
        // The note sits behind the turn's folded line; open it.
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        expect(container.textContent).toContain('Checking');
        expect(container.querySelector('img, script, iframe')).toBeNull();
        expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
    });

    it('renders reasoning with raw HTML as inert text when opened', () => {
        const { container } = render(
            <AgentActivity steps={[thought(1, `Plan ${payload}`), call(2), call(3)]} isActive={false} running={false} />,
        );
        for (const btn of screen.getAllByRole('button')) fireEvent.click(btn);
        // The thought folds into the call it led to, and opens with that call.
        for (const btn of screen.getAllByRole('button', { name: /read(ing)? file/i })) fireEvent.click(btn);
        for (const btn of screen.getAllByRole('button', { name: /thought/i })) fireEvent.click(btn);
        expect(container.textContent).toContain('<script>');
        expect(container.querySelector('img, script, iframe')).toBeNull();
    });

    it('drops a javascript: link in a note', () => {
        const { container } = render(
            <AgentActivity steps={[note(1, '[open](javascript:alert(1))'), call(2)]} isActive={false} running={false} />,
        );
        // The note sits behind the turn's folded line; open it.
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        expect(container.querySelector('.flow-note')).toHaveTextContent('open');
        for (const a of container.querySelectorAll('a')) {
            expect(a.getAttribute('href') ?? '').not.toMatch(/^javascript:/i);
        }
    });
});
