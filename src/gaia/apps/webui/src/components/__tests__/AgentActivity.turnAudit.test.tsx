// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What a running or finished turn says about itself: its clock, its folded line, and how its steps read. */

import { fireEvent, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, stepsSummary, toolRowText } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import { stripIsolates } from '../../i18n/registry';
import { tEn, translator } from '../../i18n/useT';
import { localizeLiveStatus } from '../../utils/liveStatus';
import type { AgentStep, StageStatus } from '../../types';

vi.mock('../../services/api');

afterEach(() => {
    useChatStore.setState({ locale: 'en' });
    vi.useRealTimers();
});

const STAGES = ['Get the price', 'Check market signals', 'Reason about a bottom'];
const stages = (id: number, marks: StageStatus[]): AgentStep => ({
    id, type: 'plan', label: 'Created plan', planSteps: STAGES, planNarrations: STAGES, stageStatuses: marks, active: false, success: true, timestamp: id,
});
const tool = (id: number, name: string, narration: string, opts: Partial<AgentStep> = {}): AgentStep => ({
    id, type: 'tool', label: 'Using tool', tool: name, narration, active: false, success: true, result: 'ok', timestamp: id * 1000, ...opts,
});
const thought = (id: number, detail: string, opts: Partial<AgentStep> = {}): AgentStep => ({
    id, type: 'thinking', label: 'Thinking', detail, active: false, timestamp: id * 1000, ...opts,
});
const clock = () => document.querySelector('.flow-live-row .flow-tool-latency')?.textContent;

describe("the live line's clock", () => {
    it('counts from the turn start, not from steps replayed after a chat switch', () => {
        vi.useFakeTimers({ now: 300_000 });
        // Replayed on return: every step is stamped with the replay's time.
        const steps = [thought(1, 'Where to look', { timestamp: 300_000 }), tool(2, 'search_web', 'Searching web: x', { active: true, success: undefined, result: undefined, timestamp: 300_000 })];
        render(<AgentActivity steps={steps} isActive running startedAt={175_000} />);
        expect(clock()).toBe('2m 05s');
    });

    it('does not restart when a thought folds into the call it led to', () => {
        vi.useFakeTimers({ now: 30_000 });
        const first = [thought(1, 'Look it up', { active: true, timestamp: 5_000 })];
        const { rerender } = render(<AgentActivity steps={first} isActive running />);
        expect(clock()).toBe('25s');
        const next = [thought(1, 'Look it up', { timestamp: 5_000 }), tool(2, 'fetch_page', 'Reading web page: wttr.in', { active: true, success: undefined, result: undefined, timestamp: 29_000 })];
        rerender(<AgentActivity steps={next} isActive running />);
        expect(clock()).toBe('25s');
    });

    it('keeps counting while GAIA waits for the user', () => {
        vi.useFakeTimers({ now: 60_000 });
        const steps = [tool(1, 'run_shell_command', 'Running command: ls', { active: true, success: undefined, result: undefined, timestamp: 50_000 })];
        render(<AgentActivity steps={steps} isActive running awaitingUser startedAt={20_000} />);
        expect(document.querySelector('.flow-live-row')!.textContent).toContain('Waiting for you');
        expect(clock()).toBe('40s');
    });
});

describe('a stopped turn with stages', () => {
    const stopped = [
        stages(1, ['in_progress', 'pending', 'pending']),
        ...Array.from({ length: 7 }, (_, i) => tool(i + 2, 'fetch_page', `Reading web page: site${i}.com`, { detail: `url: https://site${i}.com` })),
        tool(9, 'fetch_page', 'Reading web page: last.com', { success: undefined, result: undefined }),
    ];

    it('folds to one line like a finished turn', () => {
        render(<AgentActivity steps={stopped} isActive={false} running={false} keepOpen />);
        expect(document.querySelector('.flow-stages')).toBeNull();
        expect(document.querySelectorAll('.flow-steps-summary')).toHaveLength(1);
        // A calm stop mark, not a check that claims the work finished.
        expect(document.querySelector('.flow-steps-summary .status-ring.is-stopped')).not.toBeNull();
        expect(document.querySelector('.flow-steps-summary .status-ring.is-ready')).toBeNull();
    });

    it('marks a stopped turn without stages the same way', () => {
        render(<AgentActivity steps={stopped.slice(1)} isActive={false} running={false} keepOpen />);
        expect(document.querySelectorAll('.flow-steps-summary')).toHaveLength(1);
        expect(document.querySelector('.flow-steps-summary .status-ring.is-stopped')).not.toBeNull();
        expect(document.querySelector('.activity-filter-input')).toBeNull();
    });

    it('marks where it stopped calmly, its stage open without a filter box', () => {
        render(<AgentActivity steps={stopped} isActive={false} running={false} keepOpen />);
        fireEvent.click(document.querySelector('.flow-steps-summary')!);
        const stage = document.querySelector('.flow-stage.stopped')!;
        expect(stage.querySelector('.status-ring.is-failed')).toBeNull();
        expect(stage.querySelector('.status-ring.is-stopped')).not.toBeNull();
        expect(stage.querySelector('button.flow-stage-head')).toHaveAttribute('aria-expanded', 'true');
        expect(stage.querySelectorAll('.flow-tool')).toHaveLength(8);
        expect(document.querySelector('.activity-filter-input')).toBeNull();
    });
});

describe('the folded line', () => {
    it('says one page read four times, not four pages', () => {
        const rows = [1, 2, 3, 4].map((id) => tool(id, 'fetch_page', 'Reading web page: wttr.in/Austin?format=j1', { detail: `url: https://wttr.in/Austin?format=j1\nfind: x${id}` }));
        expect(stepsSummary(rows)).toBe('Read web page 4 times');
        const two = [...rows.slice(0, 3), tool(5, 'fetch_page', 'Reading web page: weather.gov')];
        expect(stepsSummary(two)).toBe('Read 2 web pages');
    });

    it('says what was done, not how GAIA got ready for it', () => {
        const ready = [
            tool(1, 'load_skill', 'Loading skill: automations'),
            tool(2, 'search_tools', 'Looking up tools: reminder'),
        ];
        expect(stepsSummary([...ready, tool(3, 'create_automation', 'Creating automation: Call dentist')], tEn, true)).toBe('Created automation');
        // With nothing else done, or a skill that didn't load, it is still said.
        expect(stepsSummary(ready)).toBe('Used automations skill, looked up tools');
        const broken = { ...ready[0], success: false };
        expect(stepsSummary([broken, tool(3, 'read_file', 'Reading file: a.md')], tEn, true)).toBe('Could not use automations skill, read 1 file');
    });

    it('leaves out a page another one replaced, once the turn answered', () => {
        const site = (id: number, tool_: string, at: string, success = true) => tool(id, tool_, `Reading web page: ${at}`, { success });
        const weather = [
            tool(1, 'search_web', 'Searching web: Seattle weather'), site(2, 'fetch_page', 'a.example'),
            site(3, 'fetch_page', 'b.example', false), site(4, 'fetch_page', 'c.example', false),
        ];
        expect(stepsSummary(weather, tEn, true)).toBe('Searched the web, read 1 web page');
        expect(stepsSummary(weather)).toBe('Searched the web, read 3 web pages, 2 failed');
        const shown = site(6, 'browser_open', 'localhost');
        expect(stepsSummary([site(5, 'browser_open', 'file', false), shown], tEn, true)).toBe('Opened 1 page');
        // The page it ended on is the one that failed, and a page that never opened at all: both are news.
        expect(stepsSummary([shown, site(7, 'browser_open', 'file', false)], tEn, true)).toContain("1 didn't work");
        expect(stepsSummary([weather[0], weather[2]], tEn, true)).toBe('Searched the web, tried reading web page');
    });

    it('says a failure calmly once the turn went on and answered', () => {
        const rows = [tool(1, 'run_shell_command', 'Running tests', { success: false }), tool(2, 'run_shell_command', 'Listing files in src')];
        expect(stepsSummary(rows)).toBe('Ran 2 commands, 1 failed');
        expect(stepsSummary(rows, tEn, true)).toBe("Ran 2 commands, 1 didn't work");
        const mixed = [rows[0], tool(3, 'read_file', 'Reading file: a.py')];
        expect(stepsSummary(mixed)).toBe('Running command failed, read 1 file');
        expect(stepsSummary(mixed, tEn, true)).toBe('Tried running command, read 1 file');
        const searches = [1, 2, 3].map((id) => tool(id, 'search_web', `Searching web: q${id}`, { success: false }));
        expect(stepsSummary(searches, tEn, true)).toBe('Tried searching web 3 times');
        expect(stripIsolates(stepsSummary(searches, translator('ar'), true))).not.toMatch(/فشل/);
    });

    it('counts only the files that were really written', () => {
        const write = (id: number, opts: Partial<AgentStep> = {}) => tool(id, 'write_file', `Writing file: f${id}.py`, opts);
        const cutOff = { success: undefined, result: undefined };
        const failed = [1, 2, 3, 4].map((id) => write(id, { success: false }));
        expect(stepsSummary([...failed, write(5)])).toBe('Wrote 1 file, 4 failed');
        // The prompt it waited on died with the backend: it has no outcome, and no file.
        expect(stepsSummary([...failed, write(5, cutOff)])).toBe("Writing file failed 4 times, writing file didn't finish");
        expect(stepsSummary([write(1), write(2, { success: false, timedOut: true }), write(3, { success: false, declined: true })]))
            .toBe('Wrote 1 file, a step timed out, you declined a step');
        // One file, refused once and then saved twice.
        const again = { narration: 'Writing file: a.py' };
        expect(stepsSummary([write(1, { ...again, success: false }), write(2, again), write(3, again)])).toBe('Wrote file 2 times, 1 failed');
    });

    it('says a save that was cut off did not finish', () => {
        const row = tool(1, 'write_file', 'Writing file: a.py', { success: undefined, result: undefined });
        expect(toolRowText(row)).toBe("Writing file: a.py didn't finish");
        expect(toolRowText({ ...row, active: true })).toBe('Writing file: a.py');
    });

    it('wears a check when its steps went fine', () => {
        render(<AgentActivity steps={[tool(1, 'search_web', 'Searching web: a'), tool(2, 'fetch_page', 'Reading web page: b')]} isActive={false} running={false} />);
        expect(document.querySelector('.flow-steps-summary .flow-steps-done')).not.toBeNull();
    });
});

describe('a step that never ran', () => {
    it('keeps its plain title when the user declined it', () => {
        const step = tool(1, 'run_shell_command', 'Listing files in src', { declined: true, success: false, result: 'denied' });
        expect(toolRowText(step)).toBe('You declined: Listing files in src');
        expect(toolRowText({ ...step, narration: 'Running command: curl x' })).toBe('You declined: Running command: curl x');
    });

    it('brackets its English once in Arabic', () => {
        const refused = tool(1, 'run_shell_command', 'Running git clone', { refused: true, success: false, result: 'Not run' });
        const text = stripIsolates(toolRowText(refused, translator('ar')));
        expect(text.match(/\(/g)).toHaveLength(1);
        expect(text).toMatch(/\(Blocked by GAIA: Running git clone\)$/);
    });
});

describe('while the answer streams', () => {
    it('says GAIA is writing, not thinking', () => {
        const steps = [tool(1, 'search_web', 'Searching web: a'), thought(2, 'I have enough')];
        render(<AgentActivity steps={steps} isActive={false} running modelWorking={false} />);
        expect(document.querySelector('.flow-live-row')!.textContent).toContain('Writing');
        expect(document.querySelector('.flow-live-row')!.textContent).not.toContain('Thinking');
    });
});

describe('the stage under way', () => {
    it('adds no second summary line between the checklist and the live line', () => {
        const steps: AgentStep[] = [
            stages(1, ['in_progress', 'pending', 'pending']),
            tool(2, 'search_web', 'Searching web: a', { detail: 'query: a' }),
            tool(3, 'fetch_page', 'Reading web page: b', { detail: 'url: b' }),
            { id: 4, type: 'commentary', label: 'Commentary', detail: 'Both pages loaded; now the articles.', timestamp: 4000 },
            tool(5, 'run_shell_command', 'Running command: curl x', { active: true, success: undefined, result: undefined }),
        ];
        render(<AgentActivity steps={steps} isActive running />);
        expect(document.querySelectorAll('.flow-steps-summary')).toHaveLength(0);
        expect(document.body.textContent).toContain('Both pages loaded');
        // What came before opens with the live card.
        fireEvent.click(document.querySelector('.flow-live-row')!);
        expect(document.querySelector('.flow-card')!.textContent).toContain('Searched web: a');
    });
});

describe('a finished step', () => {
    it('reads in the past tense once it worked', () => {
        expect(toolRowText(tool(1, 'search_web', 'Searching web: bitcoin'))).toBe('Searched web: bitcoin');
        expect(toolRowText(tool(1, 'search_web', 'Searching the web: bitcoin'))).toBe('Searched web: bitcoin');
        expect(toolRowText(tool(1, 'fetch_page', 'Reading web page: coindesk.com'))).toBe('Read web page: coindesk.com');
        expect(toolRowText(tool(1, 'run_shell_command', 'Listing files in src'))).toBe('Listed files in src');
        expect(toolRowText(tool(1, 'run_shell_command', 'Checking git status and 2 more steps'))).toBe('Checked git status and 2 more steps');
        expect(stripIsolates(toolRowText(tool(1, 'run_shell_command', 'Listing files in src'), translator('ar')))).toMatch(/^تم سرد الملفات في src/);
    });

    it('keeps its words when it failed, is still running, or the model titled it', () => {
        expect(toolRowText(tool(1, 'search_web', 'Searching web: bitcoin', { success: false }))).toBe('Searching web: bitcoin');
        expect(toolRowText(tool(1, 'run_shell_command', 'Listing files in src', { active: true, success: undefined, result: undefined }))).toBe('Listing files in src');
        expect(toolRowText(tool(1, 'run_shell_command', 'Listing files in src', { modelTitle: true }))).toBe('Listing files in src');
    });
});

describe('the live line wording', () => {
    it('reads the backend phases in plain words, in each language', () => {
        for (const line of ['Going over what it found', 'Thinking it through', 'Thinking it through — 1,234 words so far']) {
            expect(localizeLiveStatus(tEn, line)).toBe(line);
            expect(stripIsolates(localizeLiveStatus(translator('ar'), line))).toMatch(/[؀-ۿ]/);
        }
    });
});
