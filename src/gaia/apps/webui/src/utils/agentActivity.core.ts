// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The agent activity timeline's pure logic, shared by the Agent UI and the phone app. */

import { isMessageKey, ref, type MessageKey, type MessageRef } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import type { AgentStep, StageStatus } from '../types';
import { markStrayDirection, visibleName } from './calendarApproval.core';
import { TOOL_ACTION_ALIASES, localizeNarration } from './liveStatus';

export const SKILL_USE_TOOLS = new Set(['load_skill', 'use_skill']);

// Silent memory reads stay in the background unless they fail; memory writes always show.
const BACKGROUND_TOOLS = new Set(['recall']);

export function isBackgroundStep(step: AgentStep): boolean {
    return step.type === 'tool' && step.success !== false && BACKGROUND_TOOLS.has(step.tool ?? '');
}

export const say = (t: Translate, m: MessageRef) => t(m.ref, m.params);

/** Which connector an MCP call went to, as the server names it. */
type McpIdentity = Pick<AgentStep, 'mcpServerLabel' | 'mcpTool'>;

export interface ToolLabels {
    /** "Read file"; a message, so each language says it its own way. */
    label: MessageRef;
    /** "Reading file", also the stem of "Reading file failed". */
    activeLabel: MessageRef;
}

const DEFAULT_TOOL_LABELS: ToolLabels = { label: ref('tool.default.done'), activeLabel: ref('tool.default.active') };

const named = (what: string): ToolLabels => ({
    label: ref('tool.named.done', { what }), activeLabel: ref('tool.named.active', { what }),
});

export function getToolLabels(toolName?: string, mcp?: McpIdentity): ToolLabels {
    if (!toolName) return DEFAULT_TOOL_LABELS;
    if (toolName.startsWith('mcp_')) {
        const server = mcp?.mcpServerLabel;
        if (server) return named(mcp?.mcpTool ? `${server}: ${mcp.mcpTool}` : server);
        // Saved turns from before the server named the connector.
        return { label: ref('tool.mcp.done'), activeLabel: ref('tool.mcp.active') };
    }
    // A skill's tool is "skill/tool"; its labels and fallback name the tool alone.
    const bare = bareToolName(toolName);
    if (isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        return {
            label: ref(`tool.${bare}.done` as MessageKey),
            activeLabel: ref(`tool.${bare}.active` as MessageKey),
        };
    }
    // A tool with no entry still says what it was, not a bare "Used tool".
    const words = bare.replace(/[_-]+/g, ' ').trim();
    return words ? named(words) : DEFAULT_TOOL_LABELS;
}

/** A skill's "skill/tool" id as the tool alone. */
export function bareToolName(toolName: string): string {
    return toolName.slice(toolName.lastIndexOf('/') + 1);
}

/** Native gaiacpp tool names mapped to their flagship locale-key counterparts. */
const NATIVE_TOOL_ALIASES: Record<string, string> = {
    bash_execute: 'run_shell_command',
    file_read: 'read_file',
    file_write: 'write_file',
    file_edit: 'edit_file',
    file_search: 'glob_files',
};

/** Plain-language, localized action phrase for a tool ID (e.g. "run_shell_command" -> "running command"). */
export function toolActionLabel(
    toolName: string,
    sayFn: (key: MessageKey, params?: MessageRef['params']) => string,
): string {
    const trimmed = toolName.trim();
    if (!trimmed) return trimmed;
    const canonical = NATIVE_TOOL_ALIASES[trimmed] ?? trimmed;
    const meta = getToolLabels(canonical);
    const label = sayFn(meta.activeLabel.ref, meta.activeLabel.params);
    return /^[A-Z][a-z]/.test(label) ? label[0].toLowerCase() + label.slice(1) : label;
}

/** Steps GAIA takes itself, not the model: their own label is in the UI's language, unlike a narration. */
const GAIA_WRITTEN_TOOLS = new Set(['index_documents']);

/** Tools that run a command or script; their rows read "Running command: <it>", then "Ran command: <it>". */
const COMMAND_TOOLS = new Set(['run_shell_command', 'run_python', 'execute_python_file', 'wait_for_condition']);

/** The fallback line for a tool row that arrived without a narration (older saved turns). */
function toolFallbackLabel(step: AgentStep, t: Translate): string {
    const meta = getToolLabels(step.tool, step);
    // The done-label ("Wrote file") would claim a failed, denied or stopped call succeeded.
    const unfinished = step.success == null && !step.result;
    return step.active
        ? say(t, meta.activeLabel)
        : step.skipped ? t('tool.notSaved')
        : step.timedOut ? t('tool.timedOut', { label: meta.activeLabel })
        : step.autoDeclined ? t('tool.autoDeclined', { label: meta.activeLabel })
        : step.declined ? t('tool.declined', { label: meta.activeLabel })
        : step.refused ? t('tool.refused', { label: meta.activeLabel })
        : step.success === false ? t('tool.failed', { label: meta.activeLabel })
        : unfinished ? t('tool.unfinished', { label: meta.activeLabel }) : say(t, meta.label);
}

/** The detail of a narration that only spells out the tool's id ("Running calculators/show tip calculator"), or null. */
function nameOnlyNarration(step: AgentStep): { detail?: string } | null {
    if (!step.narration || !step.tool) return null;
    // Mirrors _humanize_tool in event_narration.py for a tool whose name opens with no known verb.
    const guess = `Running ${step.tool.split(/[_\-.\s]+/).filter(Boolean).join(' ').toLowerCase()}`;
    if (step.narration === guess) return {};
    return step.narration.startsWith(`${guess}: `) ? { detail: step.narration.slice(guess.length + 2) } : null;
}

const MEMORY_WRITE_ROWS = new Set(['remember', 'update_memory', 'forget']);

/** PRIVATE_MEMORY_PLACEHOLDER in event_narration.py: the server never sends a sensitive memory's text. */
const PRIVATE_MEMORY_PLACEHOLDER = '[private]';

/** "Saving to memory: <fact>" once the save succeeded: "Saved to memory: <fact>". Null for any other row. */
function finishedMemoryRow(step: AgentStep, bare: string | undefined, t: Translate): string | null {
    if (step.active || step.success !== true || !step.narration || !bare || !MEMORY_WRITE_ROWS.has(bare)) return null;
    const activeKey = `tool.${bare}.active` as MessageKey;
    const doneKey = `tool.${bare}.done` as MessageKey;
    const prefix = `${tEn(activeKey)}: `;
    if (!step.narration.startsWith(prefix)) return null;
    const detail = step.narration.slice(prefix.length);
    if (bare === 'forget' && detail === PRIVATE_MEMORY_PLACEHOLDER) return t('tool.forget.donePrivate');
    return t.bare('live.toolAction', { action: t(doneKey), detail });
}

const BROWSER_STEP_NAMED: Record<string, MessageKey> = {
    browser_click: 'activity.clickedOn',
    browser_type: 'activity.typedInto',
    browser_upload: 'activity.uploadedWith',
};

/** 'Clicked "Menu"': a browser step that worked, by what it used on the page; null when that is unknown. */
export function browserStepText(step: AgentStep, t: Translate): string | null {
    const target = step.params?.target;
    const key = BROWSER_STEP_NAMED[step.tool ? bareToolName(step.tool) : ''];
    const ranFine = step.success === true || (step.success == null && !!step.result);
    return target && key && !step.active && ranFine ? t(key, { name: compactDetail(target) }) : null;
}

const PRIVATE_MEMORY_RESULTS: MessageKey[] = ['tool.remember.resultPrivate', 'tool.update_memory.resultPrivate', 'tool.forget.resultPrivate'];

/** What an opened step says came back. GAIA's own fixed sentence for a private memory is shown in the UI's language. */
export function stepResultText(result: string, t: Translate): string {
    const key = PRIVATE_MEMORY_RESULTS.find((k) => tEn(k) === result);
    return key ? t(key) : result;
}

/** Keep a successful search's detail and use the past tense for the action in both apps. */
export function finishedToolNarration(step: AgentStep, t: Translate, bare: string): string | null {
    if (!step.narration || step.modelTitle) return null;
    const active = `tool.${bare}.active` as MessageKey;
    const done = `tool.${bare}.done` as MessageKey;
    const present = tEn(active);
    const alias = TOOL_ACTION_ALIASES.get(active);
    for (const said of alias && alias !== present ? [present, alias] : [present]) {
        if (step.narration === said) return t(done);
        if (step.narration.startsWith(`${said}: `)) {
            const detail = markStrayDirection(step.narration.slice(said.length + 2));
            return t.bare('live.toolAction', { action: t(done), detail: compactDetail(detail) });
        }
    }
    return null;
}

/** The one plain line a tool row shows by default, and the live line while it runs. */
export function toolRowText(step: AgentStep, t: Translate = tEn): string {
    // The server only knew the tool's id; GAIA's own label says it in the chosen language.
    const guessed = nameOnlyNarration(step);
    if (guessed) {
        const label = toolFallbackLabel(step, t);
        return guessed.detail ? t.bare('live.toolAction', { action: label, detail: compactDetail(guessed.detail) }) : label;
    }
    // Narration can only humanize the prefixed tool id; the connector's own name says more.
    if (step.mcpServerLabel) return toolFallbackLabel(step, t);
    // GAIA writes this row itself, so it can say it in the UI's language.
    if (step.tool === 'use_skill' && step.detail) return t('activity.usingSkill', { name: visibleName(step.detail) });
    if (GAIA_WRITTEN_TOOLS.has(step.tool ?? '')) return toolFallbackLabel(step, t);
    // A present-tense narration would read as if a call that never ran had run.
    if ((step.declined || step.timedOut || step.refused || step.autoDeclined || step.skipped) && !step.active) return toolFallbackLabel(step, t);
    const onPage = browserStepText(step, t);
    if (onPage) return onPage;
    // A bare present-tense label from tool_start ("Listing automations") switches to past tense once finished.
    const bare = step.tool ? bareToolName(step.tool) : undefined;
    if (!step.active && bare && isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        const present = tEn(`tool.${bare}.active` as MessageKey);
        if (step.narration === present) return toolFallbackLabel(step, t);
        // A command row names what it ran, and says "Ran" once it has.
        if (COMMAND_TOOLS.has(bare) && step.narration?.startsWith(`${present}: `)) {
            const detail = markStrayDirection(step.narration.slice(present.length + 2));
            return t.bare('live.toolAction', { action: toolFallbackLabel(step, t), detail: compactDetail(detail) });
        }
        if ((bare === 'query_documents' || bare === 'search_indexed_chunks') &&
            (step.success === true || (step.success == null && step.result))) {
            const finished = finishedToolNarration(step, t, bare);
            if (finished) return finished;
        }
    }
    const saved = finishedMemoryRow(step, bare, t);
    if (saved) return saved;
    return step.narration ? localizeNarration(t, compactNarration(markStrayDirection(step.narration)), bare) : toolFallbackLabel(step, t);
}

const COMPACT_DETAIL_CHARS = 48;

/** Lines of an MCP tool's output shown before "Show all". */
export const MCP_OUTPUT_PREVIEW_LINES = 5;

/** Below this many call rows the list is short enough to scan without a filter. */
export const FILTER_MIN_TOOL_ROWS = 6;

export type StepStatusFilter = 'all' | 'success' | 'error';

/** Whether a row survives the steps filter: only tool rows are sifted, by name (or row text) and by outcome. */
export function matchesStepFilter(row: AgentStep, nameFilter: string, statusFilter: StepStatusFilter, t: Translate = tEn): boolean {
    if (row.type !== 'tool' || (!nameFilter && statusFilter === 'all')) return true;
    const needle = nameFilter.toLowerCase();
    if (needle && !row.tool?.toLowerCase().includes(needle) && !toolRowText(row, t).toLowerCase().includes(needle)) return false;
    if (statusFilter === 'success' && row.success !== true) return false;
    if (statusFilter === 'error' && row.success !== false) return false;
    return true;
}

const FETCH_HTTP_STATUS = /(?:^Error fetching page:\s*|\bHTTP\s+)(\d{3})\b/;

/** What a failed page fetch shows on its row; the tool's own error stays in the opened step. */
export function failureText(step: AgentStep, t: Translate): string {
    const result = step.result ?? '';
    if (step.tool === 'search_web') {
        return t('tool.failed', { label: ref('tool.search_web.active') });
    }
    if (step.tool !== 'fetch_page') return result;
    const code = FETCH_HTTP_STATUS.exec(result)?.[1];
    if (code && ['401', '403', '429'].includes(code)) return t('activity.fetchBlocked', { code });
    return t('activity.fetchFailed');
}

/**
 * Shorten the detail of "Reading file: <long path>" to the part that differs
 * between similar rows (a path's tail, a URL's host and page) instead of
 * letting the row cut off at a shared prefix.
 */
export function compactNarration(text: string): string {
    const split = /^([^:\n]{1,40}): (.+)$/.exec(text);
    if (!split) return text;
    const [, base, detail] = split;
    const short = compactDetail(detail);
    return short === detail ? text : `${base}: ${short}`;
}

/** A URL as host and page, and a long path as its last two parts. */
function compactDetail(detail: string): string {
    if (/^https?:\/\//i.test(detail)) {
        const bare = detail.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/$/, '');
        const segments = bare.split('/').filter(Boolean);
        return bare.length > COMPACT_DETAIL_CHARS && segments.length > 2
            ? `${segments[0]}/…/${segments[segments.length - 1]}`
            : bare;
    }
    if (detail.length > COMPACT_DETAIL_CHARS && /[\\/]/.test(detail) && !/\s/.test(detail)) {
        const sep = detail.includes('\\') ? '\\' : '/';
        const segments = detail.split(/[\\/]/).filter(Boolean);
        if (segments.length > 2) return `…${sep}${segments.slice(-2).join(sep)}`;
    }
    return detail;
}

export type PlanItemStatus = 'done' | 'running' | 'failed' | 'stopped' | 'pending';

/** A display row: an agent step, plus how many identical calls it stands for. */
export interface ActivityRow extends AgentStep {
    /** Identical tool calls merged into this row (absent for a single call). */
    count?: number;
    /** Per-plan-step status, parallel to planSteps (plan rows with a known current step). */
    planStatuses?: PlanItemStatus[];
    /** The finished reasoning that led to this call, opened from the call's row. */
    thought?: ActivityRow;
}

/**
 * Fold each finished thought into the call it led to, so the list reads as steps
 * instead of "Thought" between every one. A thought still streaming, or one that
 * led to a note, a plan or the answer, keeps its own row.
 */
export function foldThoughts(rows: ActivityRow[]): ActivityRow[] {
    const out: ActivityRow[] = [];
    let pending: ActivityRow | undefined;
    for (const row of rows) {
        if (row.type === 'thinking' && !row.active && (row.detail || '').trim()) {
            if (pending) out.push(pending);
            pending = row;
            continue;
        }
        if (pending && row.type === 'tool') {
            out.push({ ...row, thought: pending });
            pending = undefined;
            continue;
        }
        if (pending) out.push(pending);
        pending = undefined;
        out.push(row);
    }
    if (pending) out.push(pending);
    return out;
}

/** The agent's own bookkeeping lines while it walks a plan; the checklist already says this. */
const PLAN_BOOKKEEPING_RE = /^(?:Executing step \d+ of the plan\.?|Following the plan to [\s\S]*)$/;

function samePlan(a?: string[], b?: string[]): boolean {
    return !!a && !!b && a.length === b.length && a.every((s, i) => s === b[i]);
}

export function sameCall(a: AgentStep, b: AgentStep): boolean {
    return a.tool === b.tool && (a.detail ?? '') === (b.detail ?? '') && a.mcpServer === b.mcpServer
        // A running call has no target yet.
        && (!!b.active || a.params?.target === b.params?.target);
}

/** Status of each plan step, from the step being executed and the calls made since. */
export function planStatuses(
    stepCount: number,
    current: number | undefined,
    callsSince: AgentStep[],
    isActive: boolean,
): PlanItemStatus[] | undefined {
    if (current == null || current < 0) return undefined;
    const last = callsSince[callsSince.length - 1];
    let currentStatus: PlanItemStatus;
    if (last?.active) currentStatus = 'running';
    else if (last?.success === false) currentStatus = 'failed';
    else if (last && (last.success === true || last.result)) currentStatus = 'done';
    else if (isActive) currentStatus = 'running';
    // A call with no outcome after the turn ended was cut short (Stop, timeout).
    else currentStatus = last ? 'stopped' : 'pending';
    return Array.from({ length: stepCount }, (_, i) =>
        i < current ? 'done' : i === current ? currentStatus : 'pending');
}

/** A call with no outcome once the turn ended was cut short (Stop, timeout). */
export function cutShort(calls: AgentStep[]): boolean {
    const last = calls[calls.length - 1];
    return !!last && !last.active && last.success == null && !last.result;
}

/**
 * The model's stage list as the checklist shows it. Once the turn is over a stage is
 * done if the model ticked it off, work ran under it (`worked`), or it was the one under
 * way when the answer came (the answer closes it); the rest were never started. A list
 * the model posted once and never ticked (`neverTicked`) says nothing about which stages
 * it did, so an answer closes all of them. A failed stage shows failed, and the stage a
 * turn stopped on shows stopped.
 */
export function stageItemStatuses(
    statuses: StageStatus[],
    running: boolean,
    stoppedShort: boolean,
    failedIndices?: boolean[],
    worked?: boolean[],
    neverTicked = false,
): PlanItemStatus[] {
    const activeIndex = stageUnderWay(statuses);
    const anyFailed = !running && Boolean(failedIndices?.some(Boolean));
    return statuses.map((s, i) => {
        if (!running && failedIndices?.[i]) return 'failed';
        if (s === 'completed') return 'done';
        if (running) return s === 'in_progress' ? 'running' : 'pending';
        if (neverTicked && !stoppedShort && !anyFailed) return 'done';
        if (i === activeIndex && !anyFailed) return stoppedShort ? 'stopped' : 'done';
        return worked?.[i] ? 'done' : 'pending';
    });
}

/** The stage a list has under way: the one in progress, else the first not done, else its last. */
export function stageUnderWay(marks: StageStatus[]): number {
    const at = marks.indexOf('in_progress');
    const next = at >= 0 ? at : marks.findIndex((m) => m !== 'completed');
    return next >= 0 ? next : marks.length - 1;
}

/**
 * Fold the raw step stream into display rows: merge runs of thinking/status,
 * keep one row per plan (the agent re-sends it before every step), and merge
 * identical tool calls into one ×N row.
 */
export function consolidateSteps(steps: AgentStep[], isActive: boolean): ActivityRow[] {
    const result: ActivityRow[] = [];
    // Per plan row: raw index of its latest copy, and where the next different plan starts.
    const planSpan = new Map<number, { anchor: number; end: number }>();
    let lastPlan: ActivityRow | undefined;
    let seenPlan = false;

    steps.forEach((step, rawIdx) => {
        if (isBackgroundStep(step)) return;
        const prev = result[result.length - 1];

        if (seenPlan && (step.type === 'thinking' || step.type === 'status')) {
            if (PLAN_BOOKKEEPING_RE.test((step.detail || step.label || '').trim())) return;
        }

        if (step.type === 'plan') {
            seenPlan = true;
            // Only a re-send of the latest plan folds in; a replan gets its own checklist.
            if (lastPlan && samePlan(lastPlan.planSteps, step.planSteps)) {
                if (step.currentStep != null) lastPlan.currentStep = step.currentStep;
                if (step.planNarrations) lastPlan.planNarrations = step.planNarrations;
                if (step.stageStatuses) lastPlan.stageStatuses = step.stageStatuses;
                planSpan.get(lastPlan.id)!.anchor = rawIdx;
                return;
            }
            if (lastPlan) planSpan.get(lastPlan.id)!.end = rawIdx;
            lastPlan = { ...step };
            result.push(lastPlan);
            planSpan.set(step.id, { anchor: rawIdx, end: steps.length });
            return;
        }

        if (step.type === 'tool') {
            // Look back past thinking/status only: a plan or error between two calls keeps them apart.
            let j = result.length - 1;
            while (j >= 0 && (result[j].type === 'thinking' || result[j].type === 'status')) j--;
            const prevTool = j >= 0 ? result[j] : undefined;
            if (prevTool && prevTool.type === 'tool' && !prevTool.active && sameCall(prevTool, step)
                && (step.active || (prevTool.success === step.success && sameOutcome(prevTool, step)))) {
                result[j] = { ...step, id: prevTool.id, count: (prevTool.count ?? 1) + 1 };
                return;
            }
            result.push({ ...step });
            return;
        }

        // Merge consecutive thinking steps; concatenate so accumulated text survives. A step
        // that has a duration ends a thought; saved token pieces have none until their last.
        if (step.type === 'thinking' && prev && prev.type === 'thinking') {
            const gap = prev.latencyMs != null && /\S$/.test(prev.detail || '') && /^\S/.test(step.detail || '') ? '\n\n' : '';
            const merged = (prev.detail || '') + gap + (step.detail || '');
            result[result.length - 1] = { ...step, timestamp: prev.timestamp, detail: merged || prev.detail };
            return;
        }
        // Merge consecutive status steps, never over a warning
        if (step.type === 'status' && prev && prev.type === 'status' && prev.success !== false && step.active !== false && !prev.kept && !step.kept) {
            result[result.length - 1] = { ...step, label: step.label || prev.label };
            return;
        }
        // Absorb thinking into adjacent status — keep thinking detail
        if (step.type === 'thinking' && prev && prev.type === 'status' && prev.active !== false) {
            result[result.length - 1] = { ...prev, type: 'thinking', detail: step.detail || prev.detail, active: step.active };
            return;
        }
        // Absorb status into adjacent thinking — preserve thinking detail
        if (step.type === 'status' && step.success !== false && !step.kept && prev && prev.type === 'thinking') {
            result[result.length - 1] = { ...prev, label: step.label || prev.label, active: step.active ?? prev.active };
            return;
        }
        result.push({ ...step });
    });

    for (const row of result) {
        const span = planSpan.get(row.id);
        if (row.type !== 'plan' || !row.planSteps || !span) continue;
        const callsSince = steps.slice(span.anchor + 1, span.end).filter((s) => s.type === 'tool');
        // A plan the agent replaced is no longer running, whatever the turn is doing.
        const running = isActive && row === lastPlan;
        row.planStatuses = row.stageStatuses
            ? stageItemStatuses(row.stageStatuses, running, !running && cutShort(callsSince))
            : planStatuses(row.planSteps.length, row.currentStep, callsSince, running);
    }
    return result;
}

/** `8` -> "8s", `125` -> "2m 05s". */
export function formatElapsed(seconds: number): string {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s}s`;
    return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
}

/** One stretch of the turn: a note the agent wrote, or the steps between two notes. */
export type TimelineItem =
    | { kind: 'note'; row: ActivityRow }
    | { kind: 'steps'; id: number; rows: ActivityRow[] };

function isBrowserTool(tool?: string): boolean {
    if (typeof tool !== 'string') return false;
    const bare = tool.slice(tool.lastIndexOf('/') + 1);
    return bare.startsWith('browser_');
}

function isPreBrowserCommentary(rows: ActivityRow[], index: number): boolean {
    for (let i = index + 1; i < rows.length; i++) {
        const candidate = rows[i];
        if (candidate.type === 'status' || candidate.type === 'thinking' || candidate.type === 'commentary') {
            continue;
        }
        return candidate.type === 'tool' && isBrowserTool(candidate.tool);
    }
    return false;
}

/**
 * Split display rows at the agent's notes, so the turn reads note, steps, note, steps.
 * Pre-tool browser commentary folds into the steps group rather than cluttering the chat thread.
 * A note the answer opens with is left out: text written beside a closing call leads the answer.
 */
export function toTimeline(rows: ActivityRow[], answer = ''): TimelineItem[] {
    const items: TimelineItem[] = [];
    const pushStep = (row: ActivityRow) => {
        const last = items[items.length - 1];
        if (last?.kind === 'steps') last.rows.push(row);
        else items.push({ kind: 'steps', id: row.id, rows: [row] });
    };
    rows.forEach((row, index) => {
        if (row.type === 'commentary') {
            const text = row.detail?.trim();
            if (!text || answer.trimStart().startsWith(text)) return;
            if (isPreBrowserCommentary(rows, index)) pushStep(row);
            else items.push({ kind: 'note', row });
            return;
        }
        pushStep(row);
    });
    return items;
}

/** The skill a skill pickup's narration names. */
export function skillName(row: ActivityRow): string | undefined {
    if (!SKILL_USE_TOOLS.has(row.tool ?? '')) return undefined;
    return /:\s*(.+)$/.exec(row.narration ?? '')?.[1]?.trim() || undefined;
}

/** Most kinds of step named in a folded run before "and N more". */
const SUMMARY_KINDS = 3;

/** Whether two settled calls ended the same way: a refused save never folds into a kept one as "×2". */
function sameOutcome(a: AgentStep, b: AgentStep): boolean {
    const flags = (s: AgentStep) => [s.skipped, s.declined, s.refused, s.autoDeclined, s.timedOut].map(Boolean).join();
    return flags(a) === flags(b);
}

/** The one line a folded run of steps shows: what it did, in order. */
export function stepsSummary(rows: ActivityRow[], t: Translate = tEn): string {
    const kinds: { label: MessageRef; failedLabel?: MessageRef; allFailed: boolean; failures: number; id: string; count: number; tool?: string }[] = [];
    // A refused save beside one that went through is counted on it: the two labels contradict.
    const saved = new Set(rows.filter((r) => r.type === 'tool' && !r.skipped && r.success !== false && r.tool).map((r) => r.tool));
    const notSaved = new Map<string, number>();
    for (const row of rows) {
        let label: MessageRef;
        let failedLabel: MessageRef | undefined;
        if (row.type === 'tool' && row.skipped && row.tool && saved.has(row.tool)) {
            notSaved.set(row.tool, (notSaved.get(row.tool) ?? 0) + (row.count ?? 1));
            continue;
        }
        if (row.type === 'tool' && row.timedOut) label = ref('activity.timedOut');
        else if (row.type === 'tool' && row.autoDeclined) label = ref('activity.autoDeclined');
        else if (row.type === 'tool' && row.skipped) label = ref('tool.notSaved');
        else if (row.type === 'tool' && row.declined) label = ref('activity.youDeclined');
        else if (row.type === 'tool' && row.refused) label = ref('activity.gaiaRefused');
        else if (row.type === 'tool') {
            const meta = getToolLabels(row.tool, row);
            const skill = skillName(row);
            label = skill ? ref('activity.usedSkill', { name: skill }) : meta.label;
            failedLabel = skill ? ref('activity.skillFailed', { name: skill }) : ref('tool.failed', { label: meta.activeLabel });
        }
        else if (row.type === 'policy_alert') label = ref('activity.blocked');
        else if (row.type === 'error') label = ref('activity.hitError');
        else if (row.type === 'plan') label = ref('activity.madePlan');
        else continue;
        const id = `${label.ref}:${JSON.stringify(label.params ?? {})}`;
        const failed = row.type === 'tool' && row.success === false;
        const seen = kinds.find((k) => k.id === id);
        const n = row.count ?? 1;
        if (seen) {
            seen.count += n;
            seen.allFailed &&= failed;
            seen.failures += failed ? n : 0;
        }
        else kinds.push({ label, failedLabel, allFailed: failed, failures: failed ? n : 0, id, count: n, tool: failedLabel ? row.tool : undefined });
    }
    // Written once per language, so a bracketed locale brackets the whole line, not each piece.
    return t.compose((sayIn) => {
        if (kinds.length === 0) return sayIn('activity.thoughtThrough');
        const parts = kinds.slice(0, SUMMARY_KINDS).map((k, i) => {
            // "Saved to memory" over calls that all failed would claim they worked.
            const shown = k.allFailed && k.failedLabel ? k.failedLabel : k.label;
            const label = sayIn(shown.ref, shown.params);
            const text = i === 0 ? label : label.charAt(0).toLowerCase() + label.slice(1);
            const counted = k.count > 1 ? `${text} ×${k.count}` : text;
            // "Ran command ×3" over one that failed would hide the failure.
            const some = k.failedLabel && !k.allFailed && k.failures > 0;
            const withFailures = some ? sayIn('activity.someFailed', { text: counted, n: k.failures }) : counted;
            const refused = k.tool ? notSaved.get(k.tool) : undefined;
            return refused ? sayIn('activity.someNotSaved', { text: withFailures, n: refused }) : withFailures;
        });
        const list = parts.join(sayIn('activity.summarySep'));
        const rest = kinds.length - parts.length;
        return rest > 0 ? sayIn('activity.summaryMore', { list, n: rest }) : list;
    });
}

/** A failed call the agent recovered from stays folded; a turn-level error never hides behind a click. */
export function isTurnError(row: ActivityRow): boolean {
    return row.type === 'error' || row.type === 'policy_alert';
}

/** A warning the agent raised mid-turn ("Execution paused"); it carries no phase for the live line, and stays with the turn. */
export function isWarning(row: ActivityRow): boolean {
    return row.type === 'status' && row.success === false && !autoApprovalMode(row);
}

export const AUTO_APPROVAL = /^(Full access|Accept edits|Auto mode|Workspace access) is on, so GAIA didn't ask first\.\s*(.*)$/s;
const AUTO_APPROVAL_MODES = { 'Full access': 'full', 'Accept edits': 'edits', 'Auto mode': 'auto', 'Workspace access': 'workspace' } as const;

/** Which permission mode ran this call without asking, for the status the server sends before each one. */
export function autoApprovalMode(row: ActivityRow | AgentStep): 'full' | 'edits' | 'auto' | 'workspace' | null {
    if (row.type !== 'status') return null;
    const m = AUTO_APPROVAL.exec(row.label);
    if (!m) return null;
    return AUTO_APPROVAL_MODES[m[1] as keyof typeof AUTO_APPROVAL_MODES];
}

/** The rows a finished timeline group shows, as the component draws them. */
function doneRows(rows: ActivityRow[]): ActivityRow[] {
    return foldThoughts(rows.filter((r) => shownWhenDone(r) || isWarning(r) || isKept(r)));
}

/**
 * Where a turn's final icon shows: on the row of the thought that led to the
 * answer, or, once the turn is done and that thought is folded away, on its
 * group's summary line. Nowhere when the turn ended on something else.
 */
export function finalGlyphSpot(rows: ActivityRow[], timeline: TimelineItem[], running: boolean): { rowId?: number; summary?: boolean } {
    const last = [...rows].reverse().find((r) => r.type === 'thinking' || r.type === 'tool');
    if (!last || last.type !== 'thinking') return {};
    if (running) return { rowId: last.id };
    const item = timeline[timeline.length - 1];
    if (!item || item.kind !== 'steps') return {};
    const visible = doneRows(item.rows);
    const end = visible[visible.length - 1];
    if (!end || end.type !== 'thinking') return {};
    if (visible.length === 1) return { rowId: end.id };
    const quiet = !visible.some(isTurnError) && !visible.some((r) => r.type === 'tool' && (r.declined || r.refused || r.autoDeclined || r.skipped));
    return quiet ? { summary: true } : {};
}

/** Whether a finished turn's timeline shows its final icon, so no line of its own is needed. */
export function timelineShowsFinalGlyph(steps: AgentStep[], answer = ''): boolean {
    const rows = consolidateSteps(steps, false);
    const spot = finalGlyphSpot(rows, toTimeline(rows, answer), false);
    return spot.rowId !== undefined || !!spot.summary;
}

/** Every call in the group failed, so its summary must not wear a done check. */
export function allCallsFailed(rows: ActivityRow[]): boolean {
    const calls = rows.filter((r) => r.type === 'tool');
    return calls.length > 0 && calls.every((r) => r.type === 'tool' && r.success === false);
}

/** A finished step the user waited on (a download); it stays with the turn, unlike a passing status. */
export function isKept(row: ActivityRow): boolean {
    return row.type === 'status' && row.kept === true;
}

/** Whether a row draws anything; the live line, not a row, says what the model is doing. */
export function shownWhenDone(row: ActivityRow): boolean {
    return row.type !== 'status' && !(row.type === 'thinking' && !(row.detail || '').trim());
}

/**
 * How long each stretch of reasoning ran, keyed by every piece's id: from its first
 * piece until the next step began, or for the turn's last stretch, until the answer did.
 */
export function thoughtDurations(steps: AgentStep[]): Map<number, number> {
    const out = new Map<number, number>();
    let run: AgentStep[] = [];
    const close = (end?: number) => {
        const last = run[run.length - 1];
        // A saved step with no timestamp (0, from before stamps were kept)
        // has no known start: fall back to a saved latency, else no duration
        // at all rather than a span measured from zero.
        const start = run[0].timestamp;
        const span = end != null && start > 0 && end > 0 ? end - start : last?.latencyMs;
        if (span != null && span >= 0) for (const piece of run) out.set(piece.id, span);
        run = [];
    };
    for (const step of steps) {
        if (step.type === 'thinking' || (run.length > 0 && step.type === 'status')) {
            if (step.type === 'thinking') run.push(step);
            continue;
        }
        if (run.length > 0) close(step.timestamp);
    }
    if (run.length > 0) close();
    return out;
}

/** Live reasoning shorter than this needs no clock. */
const THINKING_ELAPSED_MIN_MS = 3000;

/** "Thinking · 4s" while it runs, "Thought for 8s" once it is over and its length is known. */
export function thoughtLabel(live: boolean, durationMs?: number, t: Translate = tEn): string {
    if (live) {
        return durationMs != null && durationMs >= THINKING_ELAPSED_MIN_MS
            ? t('activity.thinkingFor', { time: formatElapsed(durationMs / 1000) })
            : t('activity.thinking');
    }
    if (durationMs == null || durationMs < 1000) return t('activity.thought');
    return t('activity.thoughtFor', { time: formatElapsed(durationMs / 1000) });
}

export function formatToolLatency(ms: number): string {
    if (ms < 1) return '<1ms';
    if (ms < 1000) return `${Math.round(ms)}ms`;
    // A minute or more reads as the running timer did, so a finished step keeps its format.
    if (ms >= 60_000) return formatElapsed(ms / 1000);
    return `${(ms / 1000).toFixed(1)}s`;
}

/** `['owner', 'task']` -> "owner, task"; anything else is returned as is. */
export function readableListValue(value: string): string {
    const list = /^\[(.*)\]$/s.exec(value);
    if (!list) return value;
    const items = list[1].split(/,\s*/).map((v) => v.trim().replace(/^(['"])(.*)\1$/s, '$2'));
    return items.filter(Boolean).join(', ');
}

/** One line of a call's arguments: a `key: value` pair, or a bare value. */
export interface ArgRow {
    key?: string;
    value: string;
}

/** `key: value` where the colon is followed by a space, so `C:\x` is never read as key `C`. */
const ARG_ROW_RE = /^([A-Za-z_][\w.-]{0,29}):(?:\s+([\s\S]*))?$/;

/**
 * A call's arguments as rows. Newline-joined `key: value` lines: a line that starts no
 * new key continues the value above, indentation kept. One line: split on ", " only
 * where a new `key: ` starts, so a list value stays on one row.
 */
export function argRows(detail: string): ArgRow[] {
    if (detail.includes('\n')) {
        const rows: { key?: string; lines: string[] }[] = [];
        for (const line of detail.split('\n')) {
            const row = ARG_ROW_RE.exec(line);
            const last = rows[rows.length - 1];
            if (row) rows.push({ key: row[1], lines: [row[2] ?? ''] });
            else if (last?.key) last.lines.push(line.replace(/^ {2}/, '').trimEnd());
            else if (line.trim()) rows.push({ lines: [line.trim()] });
        }
        return rows.map((r) => {
            const value = r.lines.join('\n').trim();
            return r.key !== undefined ? { key: r.key, value: readableListValue(value) } : { value };
        });
    }
    return detail.split(/, (?=[A-Za-z_][\w.-]{0,29}:(?:\s|$))/).filter(Boolean).map((part) => {
        const row = ARG_ROW_RE.exec(part.trim());
        return row ? { key: row[1], value: readableListValue((row[2] ?? '').trim()) } : { value: part };
    });
}

/** A memory id, as _MEMORY_ID_RE in event_narration.py: the Python agent's UUID, or gaiacpp's "m" plus hex digits. */
const MEMORY_ID_RE = /^(?:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|m[0-9a-f]{8,})$/i;

/** The arguments worth reading on an opened step: a memory's id says nothing to a person. */
export function readableArgRows(step: AgentStep): ArgRow[] {
    const rows = argRows(step.detail ?? '');
    return MEMORY_WRITE_ROWS.has(bareToolName(step.tool ?? '')) ? rows.filter((r) => !MEMORY_ID_RE.test(r.value)) : rows;
}

/** Whether `argRows` found a list of pairs worth a grid, rather than one plain value. */
export function argsAreRows(detail: string, rows: ArgRow[]): boolean {
    return rows.length > 1 || (detail.includes('\n') && rows[0]?.key !== undefined);
}
