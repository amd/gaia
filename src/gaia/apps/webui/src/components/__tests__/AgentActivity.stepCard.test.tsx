// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A turn's steps sit behind one quiet line: while it runs, what it is doing now;
// once it ends, what it did. The line opens to a card with one row per step.

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, consolidateSteps, finalGlyphSpot, stepsSummary, toTimeline, type ActivityRow } from '../AgentActivity';
import { isMessageKey, stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/useT';
import { ar } from '../../i18n/locales/ar';
import { en } from '../../i18n/locales/en';
import { es419 } from '../../i18n/locales/es-419';
import { ptBR } from '../../i18n/locales/pt-BR';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

afterEach(() => {
    act(() => useChatStore.getState().setLocale('en'));
    vi.useRealTimers();
});

function shell(id: number, command: string, opts: Partial<AgentStep> = {}): AgentStep {
    return {
        id, type: 'tool', label: 'Using tool', tool: 'run_shell_command', narration: `Running command: ${command}`,
        detail: `command: ${command}\ndescription: Look around`, active: false, success: true, result: `ran ${command}`,
        timestamp: id * 1000, latencyMs: 200, ...opts,
    };
}

const thought = (id: number, opts: Partial<AgentStep> = {}): AgentStep => ({
    id, type: 'thinking', label: 'Thinking', detail: 'Next, the history.', active: false, timestamp: id * 1000, ...opts,
});

const commands = ['ls -la', 'git log --oneline', 'cat README.md', 'wc -l src/*.py', 'mkdir out'];
const done = commands.map((c, i) => shell(i + 1, c));

describe('while the turn runs', () => {
    const live = [...done.slice(0, 3), shell(4, commands[3], { active: true, success: undefined, result: undefined, latencyMs: undefined })];

    it('shows one row: what it is doing now and for how long, opening to the steps so far', () => {
        vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
        vi.setSystemTime(13_000);
        const { container } = render(<AgentActivity steps={live} isActive running />);

        const row = screen.getByRole('button', { name: /^Running command: wc -l src\/\*\.py/ });
        expect(row).toHaveAttribute('aria-expanded', 'false');
        expect(within(row).getByText('12s').tagName).toBe('BDI');
        expect(container.querySelector('.flow-card')).toBeNull();

        fireEvent.click(row);
        expect(row).toHaveAttribute('aria-expanded', 'true');
        const card = container.querySelector('.flow-card')!;
        expect(row).toHaveAttribute('aria-controls', card.id);
        const rows = card.querySelectorAll('.flow-tool');
        expect(rows).toHaveLength(4);
        // The running step is last.
        expect(rows[3]).toHaveClass('active');
    });

    it('says it is waiting when the step waits on the user', () => {
        render(<AgentActivity steps={live} isActive running awaitingUser />);
        expect(screen.getByRole('button', { name: /^Waiting for you/ })).toBeInTheDocument();
    });

    it('names the reasoning when the agent is thinking', () => {
        render(<AgentActivity steps={[...done.slice(0, 2), thought(3, { active: true })]} isActive running />);
        expect(screen.getByRole('button', { name: /^Thinking/ })).toHaveAttribute('aria-expanded', 'false');
    });

    it('says what the model is doing between steps on the same line, not a second one', () => {
        vi.useFakeTimers();
        const { container } = render(<AgentActivity steps={done.slice(0, 2)} isActive running liveLine={<span>Reading the results</span>} />);
        act(() => { vi.advanceTimersByTime(600); });
        vi.useRealTimers();
        expect(screen.getByRole('button', { name: /^Reading the results/ })).toHaveAttribute('aria-expanded', 'false');
        expect(container.querySelector('.flow-live-line')).toBeNull();
    });

    it('folds when the turn finishes', () => {
        const { rerender } = render(<AgentActivity steps={done} isActive running />);
        rerender(<AgentActivity steps={done} isActive={false} running={false} />);
        expect(screen.getByRole('button', { name: /^Ran 5 commands$/ })).toHaveAttribute('aria-expanded', 'false');
    });
});

describe('once the turn ends', () => {
    it('folds to one muted line with a check, the counts, and the time last', () => {
        const { container } = render(<AgentActivity steps={done} isActive={false} workedMs={130_000} />);

        const line = screen.getByRole('button', { name: /^Ran 5 commands · 2m 10s$/ });
        expect(line).toHaveAttribute('aria-expanded', 'false');
        expect(line.querySelector('.lucide-circle-check, .lucide-check-circle-2')).not.toBeNull();
        expect(within(line).getByText('2m 10s').tagName).toBe('BDI');
        expect(container.querySelector('.flow-card')).toBeNull();

        fireEvent.click(line);
        const card = container.querySelector('.flow-card')!;
        // The card is the group: one row per step, nothing nested.
        expect(card.querySelectorAll(':scope > .flow-tool')).toHaveLength(5);
        expect(within(card as HTMLElement).getByText('Ran command: mkdir out')).toBeVisible();
    });

    it('counts a failed step in the line and marks its row', () => {
        const steps = [...done.slice(0, 2), shell(3, 'cat gone.txt', { success: false, result: 'No such file' })];
        const { container } = render(<AgentActivity steps={steps} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 3 commands, 1 didn't work$/ }));
        const failed = container.querySelector('.flow-tool.error')!;
        expect(within(failed as HTMLElement).getByText('failed')).toHaveClass('flow-tool-failure');
    });

    it('folds when it was stopped too, and says where it stopped without calling it a failure', () => {
        const { container } = render(<AgentActivity steps={done} isActive={false} workedMs={130_000} keepOpen />);
        expect(screen.getByRole('button', { name: /^Ran 5 commands · 2m 10s$/ })).toHaveAttribute('aria-expanded', 'false');
        expect(container.querySelector('.flow-card')).toBeNull();
    });

    it('shows thinking as a row of the card', () => {
        const { container } = render(<AgentActivity steps={[...done, thought(6)]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 5 commands$/ }));
        expect(container.querySelector('.flow-card > .flow-reasoning')).toHaveTextContent('Thought');
    });

    it('keeps the note that GAIA did not ask first inside its step', () => {
        const note: AgentStep = {
            id: 2, type: 'status', label: "Full access is on, so GAIA didn't ask first. Running command: ls", success: false, active: false, timestamp: 2000,
        };
        const { container } = render(<AgentActivity steps={[shell(1, 'ls'), note, shell(3, 'mkdir out')]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 2 commands$/ }));
        const card = container.querySelector('.flow-card')!;
        expect(card.querySelectorAll(':scope > *')).toHaveLength(2);
        expect(card.querySelector('.flow-warning')).toBeNull();

        fireEvent.click(screen.getByRole('button', { name: /^Ran command: ls/ }));
        expect(card.querySelector('.flow-tool-detail .flow-warning')).toHaveTextContent("Full access is on, so GAIA didn't ask first.");
    });

    it('finds that note before its step too', () => {
        const note: AgentStep = {
            id: 1, type: 'status', label: "Full access is on, so GAIA didn't ask first. Writing file: notes.txt", success: false, active: false, timestamp: 1000,
        };
        const { container } = render(<AgentActivity steps={[note, shell(2, 'ls'), shell(3, 'mkdir out')]} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 2 commands$/ }));
        expect(container.querySelectorAll('.flow-card > *')).toHaveLength(2);
        fireEvent.click(screen.getByRole('button', { name: /^Ran command: ls/ }));
        expect(container.querySelector('.flow-tool-detail .flow-warning')).not.toBeNull();
    });

    it('never shows ×N, even for identical calls', () => {
        const same = [...[1, 2, 3].map((id) => shell(id, 'ls')), shell(4, 'mkdir out')];
        const { container } = render(<AgentActivity steps={same} isActive={false} />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 4 commands$/ }));
        expect(screen.getByLabelText('3 identical calls')).toHaveTextContent('3 times');
        expect(container.textContent).not.toContain('×');
    });

    it('puts the final icon on the last thought of a turn that stays open', () => {
        const rows = consolidateSteps([...done, thought(6)], false);
        expect(finalGlyphSpot(rows, toTimeline(rows), false)).toEqual({ summary: true });
        expect(finalGlyphSpot(rows, toTimeline(rows), false, true)).toEqual({ rowId: 6 });
    });

    it('says it in Arabic, with the time kept left to right', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<AgentActivity steps={done} isActive={false} workedMs={130_000} />);
        const line = document.querySelector('.flow-steps-summary')!;
        expect(stripIsolates(line.querySelector('.flow-steps-text')!.textContent ?? '')).toBe('نفّذ أوامر (5) (Ran 5 commands)');
        expect(line.querySelector('bdi[dir="ltr"]')).toHaveTextContent('2m 10s');
    });
});

describe('one step opened', () => {
    it('shows the command and its output, with the rest behind Details', () => {
        render(<AgentActivity steps={done} isActive={false} keepOpen />);
        fireEvent.click(screen.getByRole('button', { name: /^Ran 5 commands$/ }));
        fireEvent.click(screen.getByRole('button', { name: /^Ran command: cat README\.md/ }));

        const body = document.querySelector('.flow-tool-detail')!;
        expect(body.querySelector('pre.flow-io-in')).toHaveTextContent(/^cat README\.md$/);
        expect(body.querySelector('pre.flow-io-in')).toHaveAttribute('dir', 'ltr');
        expect(body.querySelector('.flow-io-out')).toHaveTextContent('ran cat README.md');
        // The debug view stays out of the way until asked for.
        expect(body).not.toHaveTextContent(/run_shell_command|Arguments|description/);

        const details = within(body as HTMLElement).getByRole('button', { name: 'Details' });
        expect(details).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(details);
        expect(details).toHaveAttribute('aria-expanded', 'true');
        expect(body).toHaveTextContent('run_shell_command');
        expect(body).toHaveTextContent('Look around');
    });
});

describe('the folded line reads like plain speech', () => {
    const call = (id: number, tool: string, opts: Partial<AgentStep> = {}): ActivityRow => ({
        id, type: 'tool', label: 'Using tool', tool, active: false, success: true, result: 'ok', timestamp: id * 1000, ...opts,
    });
    const calls = (from: number, tool: string, n: number) => Array.from({ length: n }, (_, i) => call(from + i, tool));
    const turn = [...calls(1, 'run_shell_command', 9), call(10, 'search_web')];

    it('counts each kind of step in words', () => {
        expect(stepsSummary(turn)).toBe('Ran 9 commands, searched the web');
        expect(stepsSummary([...calls(1, 'read_file', 3), ...calls(4, 'list_directory', 2), ...calls(6, 'search_web', 2)]))
            .toBe('Read 3 files, listed 2 folders, searched the web 2 times');
        expect(stepsSummary([call(1, 'edit_file'), call(2, 'fetch_page')])).toBe('Changed 1 file, read 1 web page');
        // A kind with no counted phrase says how many times, in its own words.
        expect(stepsSummary(calls(1, 'get_system_info', 2))).toBe('Checked this PC 2 times');
        expect(stepsSummary([...calls(1, 'run_shell_command', 7), ...calls(8, 'read_file', 2), call(10, 'search_web'), call(11, 'read_file', { success: false })]))
            .toBe('Ran 7 commands, read 3 files, searched the web, 1 failed');
    });

    it('says it in every language', () => {
        expect(stripIsolates(stepsSummary(turn, translator('ar')))).toBe('نفّذ أوامر (9)، بحث في الويب (Ran 9 commands, searched the web)');
        expect(stripIsolates(stepsSummary(turn, translator('es-419')))).toMatch(/^Ejecutó 9 comandos, buscó en la web/);
        expect(stripIsolates(stepsSummary(turn, translator('pt-BR')))).toMatch(/^Executou 9 comandos, pesquisou na web/);
    });

    it('has both counted forms for every kind in every language, each for a step that has a label', () => {
        for (const locale of [en, ar, es419, ptBR]) {
            const keys = Object.keys(locale.messages);
            for (const key of keys.filter((k) => /^tool\.\w+\.count\.other$/.test(k))) {
                const tool = key.split('.')[1];
                expect(keys, key).toContain(`tool.${tool}.count.one`);
                expect(isMessageKey(`tool.${tool}.done`), key).toBe(true);
            }
        }
    });
});
