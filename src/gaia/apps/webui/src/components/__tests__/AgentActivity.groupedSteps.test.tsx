// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A long turn stays readable: look-only steps fold into one live row while it runs,
// and the whole turn folds to one line once it ends.

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, consolidateSteps, finalGlyphSpot, stepsSummary, toTimeline, turnSummary, type ActivityRow } from '../AgentActivity';
import { groupRuns, isReadOnlyCommand } from '../activityGroups';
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
        detail: `command: ${command}`, active: false, success: true, result: 'ok', timestamp: id * 1000, latencyMs: 200, ...opts,
    };
}

const thought = (id: number, opts: Partial<AgentStep> = {}): AgentStep => ({
    id, type: 'thinking', label: 'Thinking', detail: 'Next, the history.', active: false, timestamp: id * 1000, ...opts,
});

const notice = (id: number, command: string): AgentStep => ({
    id, type: 'status', label: `Full access is on, so GAIA didn't ask first. Running command: ${command}`,
    success: false, active: false, timestamp: id * 1000,
});

const looks = ['ls -la', 'git log --oneline | head -20', 'find . -name "*.py" | wc -l', 'cat README.md'];

describe('which commands only look', () => {
    it.each([
        'ls -la',
        'git log --oneline | head -20',
        'cd src && find . -name "*.py" | wc -l',
        'cat README.md 2>/dev/null',
        'git -C repo status',
        'git branch -a',
        'grep -rn TODO src || true',
        'echo "=== by type ==="; find . -type f -not -path \'./.git/*\' | sed \'s/.*\\.//\' | sort | uniq -c | sort -rn',
        'for f in src/*.py; do echo "== $f"; cat "$f"; done',
        'find . -name "*.py" | xargs wc -l',
        'wc -l $(git ls-files)',
        'awk \'{print $1}\' data.csv | head',
        'echo "a > b; rm -rf x"',
        'find . -type f -not -path \'./.git/*\' -exec wc -l {} + | sort -n',
        'find src -name "*.py" -exec grep -l TODO {} \\;',
    ])('counts "%s" as look-only', (command) => {
        expect(isReadOnlyCommand(command)).toBe(true);
    });

    it.each([
        'rm -rf build',
        'echo hi > notes.txt',
        'python3 -c "print(1)"',
        'find . -name "*.tmp" -delete',
        'git branch topic',
        'git commit -m "x"',
        'sed -i s/a/b/ f.txt',
        'ls; npm install',
        'sed -i.bak s/a/b/ f.txt',
        'ls $(rm -rf x)',
        'awk \'{system("rm " $1)}\' list.txt',
        'find . | xargs rm',
        'find . -name "*.pyc" -exec rm {} \\;',
        'ls src/; cd src && python3 -c "from app import main; print(main())" 2>&1',
        'for f in *.log; do rm "$f"; done',
    ])('counts "%s" as a change', (command) => {
        expect(isReadOnlyCommand(command)).toBe(false);
    });
});

describe('grouping a run of steps', () => {
    const rows = (steps: AgentStep[]) => consolidateSteps(steps, false) as ActivityRow[];

    it('folds three or more look-only steps into one group, reasoning between them included', () => {
        const grouped = groupRuns(rows([shell(1, looks[0]), thought(2), shell(3, looks[1]), shell(4, looks[2])]));
        expect(grouped).toHaveLength(1);
        expect(grouped[0]).toMatchObject({ kind: 'group', stepKind: 'explore', calls: 3 });
    });

    it('leaves two look-only steps as their own rows', () => {
        expect(groupRuns(rows([shell(1, looks[0]), shell(2, looks[1])])).map((g) => g.kind)).toEqual(['row', 'row']);
    });

    it('keeps a failed step, a change and a call waiting on the user on rows of their own', () => {
        const steps = [
            shell(1, looks[0]), shell(2, looks[1]), shell(3, looks[2]),
            shell(4, 'cat missing.txt', { success: false, result: 'No such file' }),
            shell(5, 'rm -rf build'),
            shell(6, looks[3], { active: true, success: undefined, result: undefined }),
        ];
        const grouped = groupRuns(rows(steps), true);
        expect(grouped.map((g) => (g.kind === 'group' ? `group:${g.calls}` : g.row.id))).toEqual(['group:3', 4, 5, 6]);
    });

    it('keeps the note on a call GAIA ran without asking with that call', () => {
        const steps = [shell(1, looks[0]), notice(2, looks[0]), shell(3, looks[1]), notice(4, looks[1]), shell(5, looks[2]), notice(6, looks[2])];
        const grouped = groupRuns(rows(steps));
        expect(grouped).toHaveLength(1);
        expect(grouped[0].kind === 'group' && grouped[0].rows.map((r) => r.id)).toEqual([1, 2, 3, 4, 5, 6]);
    });
});

describe('while the turn runs', () => {
    const live = [shell(1, looks[0]), shell(2, looks[1]), shell(3, looks[2]), shell(4, looks[3], { active: true, success: undefined, result: undefined, latencyMs: undefined })];

    it('shows a run as one row with its count, newest step and clock, opened on a click', () => {
        vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
        vi.setSystemTime(13_000);
        const { container } = render(<AgentActivity steps={live} isActive running />);

        const header = screen.getByRole('button', { name: /^Exploring files · 4 steps/ });
        expect(header).toHaveAttribute('aria-expanded', 'false');
        expect(within(header).getByText('Running command: cat README.md')).toBeInTheDocument();
        expect(within(header).getByText('12s').tagName).toBe('BDI');
        expect(container.querySelectorAll('.flow-tool')).toHaveLength(0);

        fireEvent.click(header);
        expect(header).toHaveAttribute('aria-expanded', 'true');
        expect(container.querySelectorAll('.flow-group-rows .flow-tool')).toHaveLength(4);
    });

    it('keeps the run live while the agent thinks about its next step', () => {
        const steps = [...live.slice(0, 3), thought(4, { active: true })];
        const { container } = render(<AgentActivity steps={steps} isActive running />);
        expect(container.querySelector('.flow-group')).toHaveClass('live');
    });

    it('shows a step that failed outside the run', () => {
        const steps = [...live.slice(0, 3), shell(4, 'cat gone.txt', { success: false, result: 'No such file' })];
        render(<AgentActivity steps={steps} isActive running />);
        // The run is over once the agent moves on, so it reads in the past tense.
        expect(screen.getByRole('button', { name: /^Explored files · 3 steps/ })).toBeInTheDocument();
        expect(screen.getByText(/Running command failed/)).toBeVisible();
    });
});

describe('once the turn ends', () => {
    const done = [shell(1, looks[0]), shell(2, looks[1]), shell(3, looks[2]), shell(4, looks[3]), shell(5, 'mkdir out')];

    it('folds to one line with how long it worked, and opens to the grouped steps', () => {
        const { container } = render(<AgentActivity steps={done} isActive={false} workedMs={130_000} />);

        const line = screen.getByRole('button', { name: /^Worked for 2m 10s · ran 5 commands$/ });
        expect(line).toHaveAttribute('aria-expanded', 'false');
        expect(container.querySelector('.agent-timeline')).toBeNull();

        fireEvent.click(line);
        expect(line).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByRole('button', { name: /^Explored files · 4 steps/ })).toHaveAttribute('aria-expanded', 'false');
        expect(screen.getByText('Ran command: mkdir out')).toBeVisible();
    });

    it('folds when a running turn finishes', () => {
        const { rerender } = render(<AgentActivity steps={done} isActive running />);
        expect(document.querySelector('.flow-steps-summary')).toBeNull();
        rerender(<AgentActivity steps={done} isActive={false} running={false} />);
        expect(screen.getByRole('button', { name: /^Ran 5 commands$/ })).toHaveAttribute('aria-expanded', 'false');
    });

    it('stays open when it was stopped or failed', () => {
        render(<AgentActivity steps={done} isActive={false} workedMs={130_000} keepOpen />);
        expect(document.querySelector('.flow-steps-summary')).toBeNull();
        expect(screen.getByRole('button', { name: /^Explored files · 4 steps/ })).toBeInTheDocument();
    });

    it('puts the final icon on the last thought of a turn that stays open', () => {
        const steps = [...done, thought(6)];
        const rows = consolidateSteps(steps, false);
        expect(finalGlyphSpot(rows, toTimeline(rows), false)).toEqual({ summary: true });
        expect(finalGlyphSpot(rows, toTimeline(rows), false, true)).toEqual({ rowId: 6 });
    });

    it('says it in Arabic, with the time kept left to right', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<AgentActivity steps={done} isActive={false} workedMs={130_000} />);

        const line = document.querySelector('.flow-steps-summary')!;
        expect(stripIsolates(line.textContent ?? '')).toMatch(/^عمل لمدة 2m 10s · .+ \(Worked for 2m 10s · ran 5 commands\)$/);
        // The time is isolated, so "2m 10s" can't be turned around by the Arabic around it.
        expect(line.textContent).toContain('\u20682m 10s\u2069');
        fireEvent.click(line);
        expect(stripIsolates(document.querySelector('.flow-group-title')!.textContent ?? '')).toBe('استكشف الملفات · الخطوات: 4 (Explored files · 4 steps)');
    });
});

describe('the folded line reads like plain speech', () => {
    const call = (id: number, tool: string, opts: Partial<AgentStep> = {}): ActivityRow => ({
        id, type: 'tool', label: 'Using tool', tool, active: false, success: true, result: 'ok', timestamp: id * 1000, ...opts,
    });
    const calls = (from: number, tool: string, n: number) => Array.from({ length: n }, (_, i) => call(from + i, tool));
    const turn = [...calls(1, 'run_shell_command', 9), call(10, 'search_web')];

    it('counts each kind of step in words, never with ×N', () => {
        expect(turnSummary(turn, translator('en'), 48_000)).toBe('Worked for 48s · ran 9 commands, searched the web');
        expect(stepsSummary([...calls(1, 'read_file', 3), ...calls(4, 'list_directory', 2), ...calls(6, 'search_web', 2)]))
            .toBe('Read 3 files, listed 2 folders, searched the web 2 times');
        expect(stepsSummary([call(1, 'edit_file'), call(2, 'fetch_page')])).toBe('Changed 1 file, read 1 web page');
        // A kind with no counted phrase says how many times, in its own words.
        expect(stepsSummary(calls(1, 'get_system_info', 2))).toBe('Checked this PC 2 times');
        expect(stepsSummary([...calls(1, 'run_shell_command', 3).map((r, i) => (i === 0 ? { ...r, success: false } : r))]))
            .toBe('Ran 3 commands (1 failed)');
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
