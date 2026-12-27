// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The activity timeline's shared logic, which the phone app renders from. The
 * Agent UI keeps its own copy in AgentActivity.tsx, so these are tested here.
 */

import { describe, expect, it } from 'vitest';
import { stripIsolates, type MessageKey, type MessageRef } from '../../i18n/registry';
import { tEn } from '../../i18n/translator';
import type { AgentStep } from '../../types';
import {
    allCallsFailed, argRows, argsAreRows, autoApprovalMode, bareToolName, compactNarration,
    consolidateSteps, failureText, finalGlyphSpot, foldThoughts, formatElapsed, formatToolLatency,
    getToolLabels, isBackgroundStep, isKept, isTurnError, isWarning, matchesStepFilter, planStatuses,
    readableListValue, say, shownWhenDone, skillName, stepsSummary, thoughtDurations, thoughtLabel,
    timelineShowsFinalGlyph, toTimeline, toolActionLabel, toolRowText, type ActivityRow,
} from '../agentActivity.core';

let nextId = 1;
function step(partial: Partial<AgentStep> & { type: AgentStep['type'] }): AgentStep {
    return { id: nextId++, label: '', timestamp: 0, ...partial };
}

const tool = (name: string, over: Partial<AgentStep> = {}) => step({ type: 'tool', tool: name, ...over });
const done = (name: string, over: Partial<AgentStep> = {}) => tool(name, { success: true, result: 'ok', ...over });

describe('tool labels', () => {
    const label = (name?: string, mcp?: Pick<AgentStep, 'mcpServerLabel' | 'mcpTool'>) => say(tEn, getToolLabels(name, mcp).label);

    it('names a known tool, a skill tool by its own name, and an unknown tool by its words', () => {
        expect(label()).toBe('Used tool');
        expect(label('read_file')).toBe('Read file');
        expect(label('reports/read_file')).toBe('Read file');
        expect(label('my_custom-tool')).toBe('Used my custom tool');
        expect(label('___')).toBe('Used tool');
        expect(bareToolName('reports/read_file')).toBe('read_file');
    });

    it('names the connector an MCP call went to, and falls back for older saved turns', () => {
        expect(label('mcp_drive_list', { mcpServerLabel: 'Drive', mcpTool: 'list_files' })).toBe('Used Drive: list_files');
        expect(label('mcp_drive_list', { mcpServerLabel: 'Drive' })).toBe('Used Drive');
        expect(label('mcp_drive_list')).toBe('MCP tool');
    });

    it('gives a native tool the flagship action phrase, lower-cased', () => {
        const sayFn = (key: MessageKey, params?: MessageRef['params']) => tEn(key, params);
        expect(toolActionLabel('bash_execute', sayFn)).toBe('running command');
        expect(toolActionLabel('file_read', sayFn)).toBe('reading file');
        expect(toolActionLabel('  ', sayFn)).toBe('');
    });
});

describe('toolRowText', () => {
    it('names what a browser step used, once it worked', () => {
        const click = { narration: 'Clicking in the browser', params: { target: '"Menu"' } };
        expect(stripIsolates(toolRowText(done('browser_click', click)))).toBe('Clicked "Menu"');
        expect(stripIsolates(toolRowText(done('browser_click', { ...click, narration: 'Clicking on page' })))).toBe('Clicked "Menu"');
        expect(toolRowText(tool('browser_click', { ...click, success: false, result: 'gone' }))).not.toContain('Menu');
        expect(toolRowText(done('browser_click', { narration: 'Clicking in the browser' }))).not.toContain('Menu');
    });

    it.each(['query_documents', 'search_indexed_chunks'])('keeps the subject when %s finishes on the phone', (name) => {
        const narration = 'Searching your documents: budget';
        expect(toolRowText(tool(name, { narration, active: true }))).toBe(narration);
        expect(toolRowText(done(name, { narration }))).toBe('Searched your documents: budget');
        expect(toolRowText(done(name, { narration, modelTitle: true }))).toBe(narration);
    });

    it('says a finished call in the past tense, and never claims an unfinished one worked', () => {
        expect(toolRowText(done('read_file', { narration: 'Reading file' }))).toBe('Read file');
        expect(toolRowText(tool('read_file', { active: true }))).toBe('Reading file');
        expect(toolRowText(tool('read_file'))).toBe("Reading file didn't finish");
        expect(toolRowText(tool('read_file', { success: false, result: 'missing' }))).toBe('Reading file failed');
    });

    it('says what happened to a call that never ran', () => {
        const narration = 'Reading file: a.txt';
        expect(toolRowText(tool('read_file', { narration, declined: true }))).toBe('You declined: Reading file');
        expect(toolRowText(tool('read_file', { narration, timedOut: true }))).toBe('Timed out, nothing ran: Reading file');
        expect(toolRowText(tool('read_file', { narration, refused: true }))).toBe('Blocked by GAIA: Reading file');
        expect(toolRowText(tool('read_file', { narration, autoDeclined: true }))).toBe('Not run, not needed for this request: Reading file');
        expect(toolRowText(tool('remember', { narration, skipped: true }))).toBe('Nothing was saved to memory');
    });

    it('names the command a command row ran, and says "Ran" once it has', () => {
        expect(toolRowText(done('run_shell_command', { narration: 'Running command: ls -la' }))).toBe('Ran command: ls -la');
        expect(toolRowText(tool('run_shell_command', { narration: 'Running command: ls -la', success: false, result: 'x' })))
            .toBe('Running command failed: ls -la');
    });

    it('says a memory save happened once it succeeded, and keeps a sensitive memory unnamed', () => {
        expect(toolRowText(done('remember', { narration: 'Saving to memory: likes tea' }))).toBe('Saved to memory: likes tea');
        expect(toolRowText(done('forget', { narration: 'Deleting from memory: [private]' }))).toBe('Deleted a sensitive memory');
    });

    it('replaces a narration that only spells the tool id with GAIA\u2019s own label', () => {
        expect(toolRowText(done('show_tip', { narration: 'Running show tip' }))).toBe('Used show tip');
        expect(toolRowText(done('show_tip', { narration: 'Running show tip: 15%' }))).toBe('Used show tip: 15%');
    });

    it('names the connector and the skill instead of the narration', () => {
        const mcp = tool('mcp_drive_list', { mcpServerLabel: 'Drive', mcpTool: 'list_files', narration: 'Listing files', active: true });
        expect(toolRowText(mcp)).toBe('Using Drive: list_files');
        expect(toolRowText(tool('use_skill', { detail: 'pdf', active: true }))).toBe('Using skill: pdf');
    });

    it('shows the narration, shortened to the part that differs', () => {
        expect(toolRowText(done('search_web', { narration: 'Searching web: cats' }))).toBe('Searching web: cats');
        const url = 'https://www.example.com/docs/guides/very/long/path/more/page.html';
        expect(toolRowText(done('fetch_page', { narration: `Reading web page: ${url}` }))).toBe('Reading web page: example.com/…/page.html');
    });
});

describe('compactNarration', () => {
    it('keeps a path\u2019s last two parts and a URL\u2019s host and page', () => {
        expect(compactNarration('Reading file: C:\\Users\\someone\\Documents\\projects\\gaia\\notes\\todo.txt'))
            .toBe('Reading file: …\\notes\\todo.txt');
        expect(compactNarration('Reading file: /home/someone/documents/projects/gaia/notes/todo.txt'))
            .toBe('Reading file: …/notes/todo.txt');
        expect(compactNarration('Reading web page: https://example.com/')).toBe('Reading web page: example.com');
    });

    it('leaves a short detail and a line with no detail alone', () => {
        expect(compactNarration('Reading file: notes/todo.txt')).toBe('Reading file: notes/todo.txt');
        expect(compactNarration('Thinking it over')).toBe('Thinking it over');
        expect(compactNarration('Searching web: a long query with words that is well over forty-eight chars'))
            .toBe('Searching web: a long query with words that is well over forty-eight chars');
    });
});

describe('matchesStepFilter', () => {
    const ok = done('search_web', { narration: 'Searching web: cats' });
    const bad = tool('read_file', { success: false, result: 'missing' });

    it('passes every row that is not a call, and every call with no filter', () => {
        expect(matchesStepFilter(step({ type: 'thinking', detail: 'x' }), 'zzz', 'error')).toBe(true);
        expect(matchesStepFilter(bad, '', 'all')).toBe(true);
    });

    it('matches the tool id or the row text, and the outcome', () => {
        expect(matchesStepFilter(ok, 'SEARCH', 'all')).toBe(true);
        expect(matchesStepFilter(ok, 'cats', 'all')).toBe(true);
        expect(matchesStepFilter(ok, 'dogs', 'all')).toBe(false);
        expect(matchesStepFilter(ok, '', 'success')).toBe(true);
        expect(matchesStepFilter(ok, '', 'error')).toBe(false);
        expect(matchesStepFilter(bad, '', 'success')).toBe(false);
        expect(matchesStepFilter(bad, '', 'error')).toBe(true);
    });
});

describe('failureText', () => {
    it('says a blocked page was blocked, and any other failed fetch could not load', () => {
        expect(failureText(tool('fetch_page', { result: 'HTTP 403 Forbidden' }), tEn)).toBe('Site blocked it (403)');
        expect(failureText(tool('fetch_page', { result: 'Error fetching page: 429' }), tEn)).toBe('Site blocked it (429)');
        expect(failureText(tool('fetch_page', { result: 'Error fetching page: 500' }), tEn)).toBe("Couldn't be loaded");
        expect(failureText(tool('fetch_page'), tEn)).toBe("Couldn't be loaded");
    });

    it('says a web search failed, and shows any other tool\u2019s own error', () => {
        expect(failureText(tool('search_web', { result: 'quota' }), tEn)).toBe('Searching web failed');
        expect(failureText(tool('read_file', { result: 'No such file' }), tEn)).toBe('No such file');
        expect(failureText(tool('read_file'), tEn)).toBe('');
    });
});

describe('foldThoughts', () => {
    it('folds a finished thought into the call it led to', () => {
        const thought = step({ type: 'thinking', detail: 'check the file' });
        const call = done('read_file');
        const out = foldThoughts([thought, call]);
        expect(out).toHaveLength(1);
        expect(out[0]).toMatchObject({ id: call.id, thought: { id: thought.id } });
    });

    it('keeps a thought that led to no call, a live thought, and an empty one as rows', () => {
        const a = step({ type: 'thinking', detail: 'a' });
        const b = step({ type: 'thinking', detail: 'b' });
        const status = step({ type: 'status', label: 'Working' });
        const live = step({ type: 'thinking', detail: 'c', active: true });
        const last = step({ type: 'thinking', detail: 'd' });
        expect(foldThoughts([a, b, status, live, last]).map((r) => r.id)).toEqual([a.id, b.id, status.id, live.id, last.id]);
    });
});

describe('planStatuses', () => {
    it('has none until the agent says which step it is on', () => {
        expect(planStatuses(3, undefined, [], true)).toBeUndefined();
        expect(planStatuses(3, -1, [], true)).toBeUndefined();
    });

    it('marks earlier steps done and the current one by its latest call', () => {
        expect(planStatuses(3, 1, [tool('a', { active: true })], false)).toEqual(['done', 'running', 'pending']);
        expect(planStatuses(2, 1, [tool('a', { success: false })], false)).toEqual(['done', 'failed']);
        expect(planStatuses(2, 0, [done('a')], false)).toEqual(['done', 'pending']);
        expect(planStatuses(2, 0, [], true)).toEqual(['running', 'pending']);
        expect(planStatuses(2, 0, [], false)).toEqual(['pending', 'pending']);
        expect(planStatuses(2, 0, [tool('a')], false)).toEqual(['stopped', 'pending']);
    });
});

describe('consolidateSteps', () => {
    it('drops silent memory reads unless they fail', () => {
        const recall = tool('recall', { success: true });
        const failed = tool('recall', { success: false });
        expect(isBackgroundStep(recall)).toBe(true);
        expect(consolidateSteps([recall, failed], false).map((r) => r.id)).toEqual([failed.id]);
    });

    it('merges identical calls into one counted row, but not ones that ended differently', () => {
        const first = done('read_file', { detail: 'path: a' });
        const rows = consolidateSteps([first, done('read_file', { detail: 'path: a' }), done('read_file', { detail: 'path: a' })], false);
        expect(rows).toHaveLength(1);
        expect(rows[0]).toMatchObject({ id: first.id, count: 3 });

        const refused = consolidateSteps([done('remember', { detail: 'x' }), done('remember', { detail: 'x', skipped: true })], false);
        expect(refused).toHaveLength(2);
    });

    it('keeps one checklist per plan, follows its current step, and drops the plan bookkeeping', () => {
        const plan = step({ type: 'plan', planSteps: ['find', 'read'], currentStep: 0 });
        const steps = [
            plan,
            done('search_web'),
            step({ type: 'plan', planSteps: ['find', 'read'], currentStep: 1, planNarrations: ['Finding', 'Reading'] }),
            step({ type: 'status', label: 'Executing step 2 of the plan.' }),
            tool('read_file', { active: true }),
        ];
        const rows = consolidateSteps(steps, true);
        expect(rows.map((r) => r.type)).toEqual(['plan', 'tool', 'tool']);
        expect(rows[0]).toMatchObject({ id: plan.id, currentStep: 1, planNarrations: ['Finding', 'Reading'], planStatuses: ['done', 'running'] });
    });

    it("shows the agent's own ticks on its stages, whatever calls succeed under them", () => {
        const stages = (stageStatuses: AgentStep['stageStatuses'], currentStep: number) =>
            step({ type: 'plan', planSteps: ['Build', 'Check'], currentStep, stageStatuses });
        const steps = [stages(['in_progress', 'pending'], 0), done('load_skill')];
        expect(consolidateSteps(steps, true)[0].planStatuses).toEqual(['running', 'pending']);
        steps.push(done('write_file'), stages(['completed', 'in_progress'], 1));
        expect(consolidateSteps(steps, true)[0].planStatuses).toEqual(['done', 'running']);
    });

    it('gives a replan its own checklist, and stops the plan it replaced', () => {
        const steps = [
            step({ type: 'plan', planSteps: ['a'], currentStep: 0 }),
            done('search_web'),
            step({ type: 'plan', planSteps: ['x', 'y'], currentStep: 0 }),
            tool('read_file', { active: true }),
        ];
        const plans = consolidateSteps(steps, true).filter((r) => r.type === 'plan');
        expect(plans.map((p) => p.planStatuses)).toEqual([['done'], ['running', 'pending']]);
    });

    it('joins streamed reasoning, and keeps a gap between two finished thoughts', () => {
        const a = step({ type: 'thinking', detail: 'a', timestamp: 10 });
        const [joined] = consolidateSteps([a, step({ type: 'thinking', detail: 'b', timestamp: 20 })], false);
        expect(joined).toMatchObject({ detail: 'ab', timestamp: 10 });
        const ended = step({ type: 'thinking', detail: 'a', latencyMs: 5 });
        const [apart] = consolidateSteps([ended, step({ type: 'thinking', detail: 'b' })], false);
        expect(apart.detail).toBe('a\n\nb');
    });

    it('merges a run of statuses, and folds statuses and thoughts into each other', () => {
        const statuses = consolidateSteps([step({ type: 'status', label: 'A', active: true }), step({ type: 'status', label: 'B', active: true })], false);
        expect(statuses.map((r) => r.label)).toEqual(['B']);

        const status = step({ type: 'status', label: 'Working', active: true });
        const [thinking] = consolidateSteps([status, step({ type: 'thinking', detail: 'x', active: true })], false);
        expect(thinking).toMatchObject({ id: status.id, type: 'thinking', detail: 'x' });

        const thought = step({ type: 'thinking', detail: 'x', active: true });
        const [labeled] = consolidateSteps([thought, step({ type: 'status', label: 'Reading' })], false);
        expect(labeled).toMatchObject({ id: thought.id, type: 'thinking', label: 'Reading', active: true });
    });

    it('never merges a status over a warning', () => {
        const warning = step({ type: 'status', label: 'Execution paused', success: false });
        expect(consolidateSteps([warning, step({ type: 'status', label: 'B' })], false)).toHaveLength(2);
    });
});

describe('toTimeline', () => {
    it('splits the turn at the agent\u2019s notes, and leaves out the note the answer opens with', () => {
        const call = done('read_file');
        const note = step({ type: 'commentary', detail: 'Found it.' });
        const later = done('search_web');
        const items = toTimeline([call, note, later]);
        expect(items.map((i) => i.kind)).toEqual(['steps', 'note', 'steps']);
        expect(toTimeline([call, note], 'Found it. The answer is 4.').map((i) => i.kind)).toEqual(['steps']);
        expect(toTimeline([step({ type: 'commentary', detail: '  ' })])).toEqual([]);
    });

    it('folds what the agent says before a browser call into the steps', () => {
        const note = step({ type: 'commentary', detail: 'Opening the site.' });
        const items = toTimeline([note, step({ type: 'thinking', detail: 'go' }), tool('web/browser_open', { active: true })]);
        expect(items).toHaveLength(1);
        expect(items[0]).toMatchObject({ kind: 'steps', id: note.id });
        expect(toTimeline([note, done('read_file')]).map((i) => i.kind)).toEqual(['note', 'steps']);
        expect(toTimeline([note]).map((i) => i.kind)).toEqual(['note']);
    });
});

describe('stepsSummary', () => {
    it('says the turn only thought when it made no step', () => {
        expect(stepsSummary([step({ type: 'thinking', detail: 'x' })])).toBe('Thought it through');
    });

    it('counts repeated steps, and names failures among them', () => {
        expect(stepsSummary([{ ...done('read_file'), count: 3 } as ActivityRow])).toBe('Read file ×3');
        expect(stepsSummary([done('read_file'), tool('read_file', { success: false })])).toBe('Read file ×2 (1 failed)');
        expect(stepsSummary([tool('run_shell_command', { success: false })])).toBe('Running command failed');
    });

    it('names the skill a pickup loaded', () => {
        const pickup = done('load_skill', { narration: 'Loading skill: pdf' });
        expect(skillName(pickup)).toBe('pdf');
        expect(skillName(done('read_file', { narration: 'Reading file: a' }))).toBeUndefined();
        expect(stepsSummary([pickup])).toBe('Used pdf skill');
        expect(stepsSummary([tool('load_skill', { narration: 'Loading skill: pdf', success: false })])).toBe('Could not use pdf skill');
    });

    it('counts a refused save on the save that went through', () => {
        expect(stepsSummary([done('remember'), done('remember', { skipped: true })])).toBe('Saved to memory (1 not saved)');
    });

    it('says what happened to calls that never ran, and other turn events', () => {
        expect(stepsSummary([tool('a', { timedOut: true })])).toBe('A step timed out');
        expect(stepsSummary([tool('a', { autoDeclined: true })])).toBe("Skipped a step that wasn't needed");
        expect(stepsSummary([tool('remember', { skipped: true })])).toBe('Nothing was saved to memory');
        expect(stepsSummary([tool('a', { declined: true })])).toBe('You declined a step');
        expect(stepsSummary([tool('a', { refused: true })])).toBe('A step was blocked by GAIA');
        expect(stepsSummary([step({ type: 'policy_alert' })])).toBe('Blocked by policy');
    });

    it('names the first three kinds, then how many more', () => {
        const rows = [done('read_file'), done('search_web'), step({ type: 'plan', planSteps: ['a'] }), step({ type: 'error', label: 'boom' })];
        expect(stepsSummary(rows)).toBe('Read file, searched web, made a plan and 1 more');
    });
});

describe('row kinds', () => {
    const autoNote = step({ type: 'status', label: "Full access is on, so GAIA didn't ask first. Ran ls", success: false });

    it('reads which permission mode ran a call without asking', () => {
        expect(autoApprovalMode(autoNote)).toBe('full');
        expect(autoApprovalMode(step({ type: 'status', label: "Accept edits is on, so GAIA didn't ask first." }))).toBe('edits');
        expect(autoApprovalMode(step({ type: 'status', label: 'Working' }))).toBeNull();
        expect(autoApprovalMode(step({ type: 'thinking', label: autoNote.label }))).toBeNull();
    });

    it('tells warnings, turn errors, kept steps and silent statuses apart', () => {
        expect(isWarning(step({ type: 'status', label: 'Execution paused', success: false }))).toBe(true);
        expect(isWarning(autoNote)).toBe(false);
        expect(isTurnError(step({ type: 'error' }))).toBe(true);
        expect(isTurnError(step({ type: 'policy_alert' }))).toBe(true);
        expect(isTurnError(tool('a', { success: false }))).toBe(false);
        expect(isKept(step({ type: 'status', kept: true }))).toBe(true);
        expect(isKept(step({ type: 'status' }))).toBe(false);
        expect(shownWhenDone(step({ type: 'status' }))).toBe(false);
        expect(shownWhenDone(step({ type: 'thinking', detail: ' ' }))).toBe(false);
        expect(shownWhenDone(step({ type: 'thinking', detail: 'x' }))).toBe(true);
    });

    it('says a group failed only when every call in it did', () => {
        expect(allCallsFailed([tool('a', { success: false }), step({ type: 'thinking', detail: 'x' })])).toBe(true);
        expect(allCallsFailed([tool('a', { success: false }), done('b')])).toBe(false);
        expect(allCallsFailed([step({ type: 'thinking', detail: 'x' })])).toBe(false);
    });
});

describe('the final icon', () => {
    const spot = (steps: AgentStep[], running: boolean, answer = '') => {
        const rows: ActivityRow[] = consolidateSteps(steps, running);
        return finalGlyphSpot(rows, toTimeline(rows, answer), running);
    };

    it('sits on the last thought while the turn runs, and on the summary once it folds', () => {
        const thought = step({ type: 'thinking', detail: 'that answers it' });
        expect(spot([done('read_file'), thought], true)).toEqual({ rowId: thought.id });
        expect(spot([done('read_file'), thought], false)).toEqual({ summary: true });
        expect(timelineShowsFinalGlyph([done('read_file'), thought])).toBe(true);
    });

    it('sits on a lone thought\u2019s own row', () => {
        const thought = step({ type: 'thinking', detail: 'easy' });
        expect(spot([thought], false)).toEqual({ rowId: thought.id });
    });

    it('shows nowhere when the turn ended on a call, a note, or a step that never ran', () => {
        const thought = () => step({ type: 'thinking', detail: 'then' });
        expect(spot([step({ type: 'thinking', detail: 'x' }), done('read_file')], false)).toEqual({});
        expect(timelineShowsFinalGlyph([done('read_file')])).toBe(false);
        expect(spot([thought(), step({ type: 'commentary', detail: 'A note.' })], false)).toEqual({});
        expect(spot([tool('read_file', { declined: true }), thought()], false)).toEqual({});
        expect(spot([], false)).toEqual({});
    });
});

describe('thought timing', () => {
    it('times each stretch of reasoning until the next step, or by its saved latency at the end', () => {
        const a = step({ type: 'thinking', detail: 'a', timestamp: 1000 });
        const b = step({ type: 'thinking', detail: 'b', timestamp: 1500 });
        const status = step({ type: 'status', label: 'Working', timestamp: 1700 });
        const call = done('read_file', { timestamp: 4000 });
        const last = step({ type: 'thinking', detail: 'c', timestamp: 5000, latencyMs: 700 });
        const out = thoughtDurations([a, b, status, call, last]);
        expect(out.get(a.id)).toBe(3000);
        expect(out.get(b.id)).toBe(3000);
        expect(out.has(status.id)).toBe(false);
        expect(out.get(last.id)).toBe(700);
    });

    it('gives a saved thought with no timestamp and no latency no duration', () => {
        const old = step({ type: 'thinking', detail: 'a', timestamp: 0 });
        expect(thoughtDurations([old, done('read_file', { timestamp: 2000 })]).has(old.id)).toBe(false);
    });

    it('labels live and finished reasoning', () => {
        expect(thoughtLabel(true)).toBe('Thinking');
        expect(thoughtLabel(true, 1000)).toBe('Thinking');
        expect(thoughtLabel(true, 4000)).toBe('Thinking · 4s');
        expect(thoughtLabel(false)).toBe('Thought');
        expect(thoughtLabel(false, 500)).toBe('Thought');
        expect(thoughtLabel(false, 8000)).toBe('Thought for 8s');
    });
});

describe('time formats', () => {
    it('formats elapsed time and call latency', () => {
        expect(formatElapsed(8)).toBe('8s');
        expect(formatElapsed(125)).toBe('2m 05s');
        expect(formatElapsed(-3)).toBe('0s');
        expect(formatToolLatency(0.5)).toBe('<1ms');
        expect(formatToolLatency(250.4)).toBe('250ms');
        expect(formatToolLatency(1500)).toBe('1.5s');
        expect(formatToolLatency(125_000)).toBe('2m 05s');
    });
});

describe('call arguments', () => {
    it('reads a list value as plain words', () => {
        expect(readableListValue("['owner', 'task']")).toBe('owner, task');
        expect(readableListValue('plain')).toBe('plain');
    });

    it('splits one line only where a new key starts, and never reads a drive letter as a key', () => {
        expect(argRows('path: a.txt, mode: r')).toEqual([{ key: 'path', value: 'a.txt' }, { key: 'mode', value: 'r' }]);
        expect(argRows('query: a, b, c')).toEqual([{ key: 'query', value: 'a, b, c' }]);
        expect(argRows('C:\\x')).toEqual([{ value: 'C:\\x' }]);
        expect(argsAreRows('query: a, b, c', argRows('query: a, b, c'))).toBe(false);
        expect(argsAreRows('path: a.txt, mode: r', argRows('path: a.txt, mode: r'))).toBe(true);
    });

    it('keeps a multi-line value together under its key', () => {
        const detail = "command: echo hi\n  more\nworking_directory: /tmp\nlabels: ['a', 'b']";
        expect(argRows(detail)).toEqual([
            { key: 'command', value: 'echo hi\nmore' },
            { key: 'working_directory', value: '/tmp' },
            { key: 'labels', value: 'a, b' },
        ]);
        expect(argRows('loose line\nkey: v')).toEqual([{ value: 'loose line' }, { key: 'key', value: 'v' }]);
        expect(argsAreRows('command: x\n', argRows('command: x\n'))).toBe(true);
    });
});
