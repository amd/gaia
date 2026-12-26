// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

function call(id: number, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'run_shell_command', narration: `Ran command: echo ${id}`,
        detail: `command: echo ${id}`, active: false, success: true, result: 'ok', timestamp: id, ...opts,
    };
}

function calls(n: number, liveLast = true): AgentStep[] {
    const steps = Array.from({ length: n }, (_, i) => call(i + 1));
    if (liveLast) steps[n - 1] = call(n, { active: true, success: undefined, result: undefined });
    return steps;
}

const turnError: AgentStep = { id: 999, type: 'error', label: 'Error', detail: 'The model stopped responding.', active: false, success: false, timestamp: 999 };

// jsdom has no layout: give every element a tall scroll height so "the bottom" is a real place.
const SCROLL_HEIGHT = 2000;
beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(SCROLL_HEIGHT);
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(186);
});
afterEach(() => vi.restoreAllMocks());

const windowOf = (c: HTMLElement) => c.querySelector<HTMLElement>('.flow-steps-window');

describe('a running turn', () => {
    it('keeps a short run in the window, every row shown', () => {
        const { container } = render(<AgentActivity steps={calls(3)} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container);
        expect(win).not.toBeNull();
        expect(win!.querySelectorAll('.flow-tool')).toHaveLength(3);
    });

    it('scrolls a long run to its newest row and fades the top', () => {
        const { container } = render(<AgentActivity steps={calls(60)} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container)!;
        expect(win.scrollTop).toBe(SCROLL_HEIGHT);
        expect(win.classList.contains('scrolled')).toBe(true);
        expect(win.classList.contains('more')).toBe(false);
        // One window, not sixty rows pushed down the chat.
        expect(container.querySelectorAll('.flow-steps-window')).toHaveLength(1);
        expect(win.getAttribute('aria-label')).toBe('Steps so far');
        expect(win.tabIndex).toBe(0);
    });

    it('follows each new row while the user is at the bottom', () => {
        const { container, rerender } = render(<AgentActivity steps={calls(20)} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container)!;
        win.scrollTop = 0;
        // A programmatic move (no wheel or key) is not the user's, so following stays on.
        fireEvent.scroll(win);
        rerender(<AgentActivity steps={calls(21)} isActive running />);
        expect(win.scrollTop).toBe(SCROLL_HEIGHT);
    });

    it('stops following once the user scrolls up, and resumes at the bottom', () => {
        const { container, rerender } = render(<AgentActivity steps={calls(20)} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container)!;
        fireEvent.wheel(win, { deltaY: -100 });
        win.scrollTop = 500;
        fireEvent.scroll(win);
        rerender(<AgentActivity steps={calls(21)} isActive running />);
        expect(win.scrollTop).toBe(500);

        // Back at the bottom: following picks up again.
        fireEvent.wheel(win, { deltaY: 100 });
        win.scrollTop = SCROLL_HEIGHT - 186;
        fireEvent.scroll(win);
        rerender(<AgentActivity steps={calls(22)} isActive running />);
        expect(win.scrollTop).toBe(SCROLL_HEIGHT);
    });

    it('does not fade the top while the first row is in view', () => {
        const { container } = render(<AgentActivity steps={calls(20)} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container)!;
        fireEvent.wheel(win, { deltaY: -100 });
        win.scrollTop = 0;
        fireEvent.scroll(win);
        expect(win.classList.contains('scrolled')).toBe(false);
    });

    it('keeps a turn error below the window, never scrolled away', () => {
        const steps = [...calls(30, false), turnError];
        const { container } = render(<AgentActivity steps={steps} isActive running />);
        expect(windowOf(container)).toBeNull();
        fireEvent.click(container.querySelector('.flow-live-row')!);
        const win = windowOf(container)!;
        expect(win.querySelector('.flow-error')).toBeNull();
        const group = container.querySelector('.flow-card')!;
        expect(group.querySelector(':scope > .flow-error')).not.toBeNull();
    });
});

describe('a finished turn', () => {
    it('folds a long run into its summary', () => {
        const { container } = render(<AgentActivity steps={calls(60, false)} isActive={false} running={false} />);
        expect(container.querySelector('.agent-activity.folded')).not.toBeNull();
        expect(windowOf(container)).toBeNull();
    });

    it('opens a long run in the same capped window, from its first row', () => {
        const { container } = render(<AgentActivity steps={calls(60, false)} isActive={false} running={false} />);
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        const win = windowOf(container)!;
        expect(win).not.toBeNull();
        expect(win.querySelectorAll('.flow-tool')).toHaveLength(60);
        expect(win.scrollTop).toBe(0);
        expect(win.classList.contains('scrolled')).toBe(false);
        // Rows below the window: its bottom edge fades so the cut row reads as "more".
        expect(win.classList.contains('more')).toBe(true);
    });

    it('opens a short run as plain rows', () => {
        const { container } = render(<AgentActivity steps={calls(3, false)} isActive={false} running={false} />);
        fireEvent.click(container.querySelector('.flow-steps-summary')!);
        expect(windowOf(container)).toBeNull();
        expect(container.querySelectorAll('.flow-card .flow-tool')).toHaveLength(3);
    });

    it('shows a turn error without a click, outside the window', () => {
        const steps = [...calls(30, false), turnError];
        const { container } = render(<AgentActivity steps={steps} isActive={false} running={false} />);
        const group = container.querySelector('.flow-card')!;
        expect(group).not.toBeNull();
        expect(group.querySelector(':scope > .flow-error')).not.toBeNull();
        expect(windowOf(container)!.querySelector('.flow-error')).toBeNull();
    });
});

it('reveals a clipped live log once and leaves the reader alone on later updates', () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        if (this.matches('.messages-scroll')) return { top: 60, bottom: 500 } as DOMRect;
        if (this.matches('.flow-group')) return { top: 410 } as DOMRect;
        return { bottom: 640 } as DOMRect;
    });
    const chat = (n: number) => <div className="messages-scroll"><AgentActivity steps={calls(n)} isActive running /></div>;
    const { container, rerender } = render(chat(24));
    const list = container.querySelector<HTMLElement>('.messages-scroll')!;
    fireEvent.click(container.querySelector('.flow-live-row')!);
    expect(list.scrollTop).toBe(152);
    list.scrollTop = 15;
    rerender(chat(25));
    expect(list.scrollTop).toBe(15);
});
