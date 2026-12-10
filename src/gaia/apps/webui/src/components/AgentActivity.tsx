// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef } from 'react';
import {
    ChevronRight,
    Wrench,
    ListChecks,
    AlertCircle,
    CheckCircle2,
    Loader2,
    Search,
    FileText,
    Terminal,
    BookOpen,
    Database,
    FolderOpen,
    Folder,
    BarChart3,
    Globe,
    FileEdit,
    Copy,
    Check,
    File,
    ShieldAlert,
    Brain,
    MessageCircleQuestionMark,
    Circle,
    Sparkles,
    Link,
    AudioLines,
    Captions,
    Image as ImageIcon,
    Ban,
    Bell,
    Calculator,
    Users,
    AlertTriangle,
    Clock,
    type LucideIcon,
} from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { SAFE_DISALLOWED_ELEMENTS, rehypeRemoteImageLinks, safeUrlTransform } from '../utils/markdown';
import type { AgentStep, CommandOutput, RetrievalChunk } from '../types';
import * as api from '../services/api';
import { CodeBlock } from './PermissionPrompt';
import { log } from '../utils/logger';
import { useCopyFeedback } from '../hooks/useCopyFeedback';
import { useFollowScroll } from '../hooks/useFollowScroll';
import { ExpandToggle, StepResult } from './LongContent';
import { QuietNote } from './QuietNote';
import { isMessageKey, pluralKey, ref, type MessageKey, type MessageRef } from '../i18n/registry';
import { tEn, useT, type Translate } from '../i18n/useT';
import { localizeLiveStatus, localizeNarration, splitToolAction } from '../utils/liveStatus';
import { useChatStore } from '../stores/chatStore';
import { ensureModel } from '../stores/modelNeededStore';
import { DELEGATE_TOOL, helperOutcome, helperRunSummary, helperTokens, isCancelled, parseHelperRun, parseLiveHelpers, type HelperItem, type HelperRun, type HelperState } from '../utils/helperRun';
import './AgentActivity.css';
import { MoodHostContext, StepGlyph } from './StepGlyph';
import { eyesPhase, type EyesGlyph } from '../utils/gaiaEyes';
import { visibleName, markStrayDirection } from './CalendarApproval';

// ── Tool metadata: friendly names, icons, colors ──────────────────────────

interface ToolMeta {
    /** "Read file"; a message, so each language says it its own way. */
    label: MessageRef;
    /** "Reading file", also the stem of "Reading file failed". */
    activeLabel: MessageRef;
    icon: LucideIcon;
}

/** Each known tool's icon; its labels are `tool.<name>.done` / `.active` in src/i18n/locales. */
const TOOL_ICON: Record<string, LucideIcon> = {
    // File operations
    search_file: Search,
    search_files: Search,
    search_file_content: Search,
    search_directory: Search,
    read_file: FileText,
    write_file: FileEdit,
    get_file_info: FileText,
    browse_directory: FolderOpen,
    list_directory: FolderOpen,
    list_recent_files: FolderOpen,
    analyze_data_file: BarChart3,
    // Shell & code
    run_shell_command: Terminal,
    read_terminal: Terminal,
    send_terminal_input: Terminal,
    stop_terminal_command: Terminal,
    run_python: Terminal,
    execute_python_file: Terminal,
    // Images
    analyze_image: ImageIcon,
    answer_question_about_image: ImageIcon,
    generate_image: ImageIcon,
    take_screenshot: ImageIcon,
    // RAG & documents
    query_documents: BookOpen,
    query_specific_file: BookOpen,
    search_indexed_chunks: BookOpen,
    evaluate_retrieval: BookOpen,
    index_document: Database,
    index_documents: Database,
    index_directory: Database,
    list_indexed_documents: Database,
    summarize_document: FileText,
    dump_document: FileText,
    rag_status: Database,
    add_watch_directory: FolderOpen,
    // Recordings
    transcribe_media: AudioLines,
    refine_transcript: FileText,
    analyze_transcript: ListChecks,
    export_transcript: Captions,
    // Web
    web_search: Globe,
    search_web: Globe,
    fetch_page: Link,
    fetch_webpage: Link,
    // GAIA agent: files, memory, questions
    find_files: Search,
    edit_file: FileEdit,
    recall: Brain,
    remember: Brain,
    update_memory: Brain,
    forget: Brain,
    forget_everything: Brain,
    search_past_conversations: Brain,
    request_user_input: MessageCircleQuestionMark,
    // Skills
    load_skill: Sparkles,
    use_skill: Sparkles,
    unload_skill: Sparkles,
    list_skills: Sparkles,
    search_skill_hub: Sparkles,
    install_skill: Sparkles,
    capture_skill: Sparkles,
    remove_skill: Sparkles,
    skill_status: Sparkles,
    // Cards from the bundled guides and calculators skills
    show_recipe: BookOpen,
    show_workout: ListChecks,
    show_how_to: BookOpen,
    show_checklist: ListChecks,
    show_itinerary: BookOpen,
    show_tip_calculator: Calculator,
    show_loan_calculator: Calculator,
    // Helpers
    delegate_task: Users,
    // Automations
    list_automations: Clock,
    create_automation: Bell,
    edit_automation: Clock,
    pause_automation: Clock,
    resume_automation: Clock,
    remove_automation: Clock,
};

// A tool added here without its labels would show a raw key; say so at load instead.
for (const name of Object.keys(TOOL_ICON)) {
    if (!isMessageKey(`tool.${name}.done`) || !isMessageKey(`tool.${name}.active`)) {
        throw new Error(`AgentActivity: tool "${name}" has an icon but no tool.${name}.done/.active labels in src/i18n/locales/en.ts.`);
    }
}

/** Rows that mark the agent picking up a skill; use_skill is one GAIA adds itself. */
const SKILL_USE_TOOLS = new Set(['load_skill', 'use_skill']);

// Silent memory reads stay in the background unless they fail; memory writes always show.
const BACKGROUND_TOOLS = new Set(['recall']);

function isBackgroundStep(step: AgentStep): boolean {
    return step.type === 'tool' && step.success !== false && BACKGROUND_TOOLS.has(step.tool ?? '');
}

const DEFAULT_TOOL_META: ToolMeta = {
    label: ref('tool.default.done'), activeLabel: ref('tool.default.active'), icon: Wrench,
};

const named = (what: string, icon: LucideIcon): ToolMeta => ({
    label: ref('tool.named.done', { what }), activeLabel: ref('tool.named.active', { what }), icon,
});

const say = (t: Translate, m: MessageRef) => t(m.ref, m.params);

/** Which connector an MCP call went to, as the server names it. */
type McpIdentity = Pick<AgentStep, 'mcpServerLabel' | 'mcpTool'>;

function getToolMeta(toolName?: string, mcp?: McpIdentity): ToolMeta {
    if (!toolName) return DEFAULT_TOOL_META;
    if (toolName.startsWith('mcp_')) {
        const server = mcp?.mcpServerLabel;
        if (server) return named(mcp?.mcpTool ? `${server}: ${mcp.mcpTool}` : server, Globe);
        // Saved turns from before the server named the connector.
        return { label: ref('tool.mcp.done'), activeLabel: ref('tool.mcp.active'), icon: Globe };
    }
    // A skill's tool is "skill/tool"; its labels and fallback name the tool alone.
    const bare = toolName.slice(toolName.lastIndexOf('/') + 1);
    if (isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        return {
            label: ref(`tool.${bare}.done` as MessageKey),
            activeLabel: ref(`tool.${bare}.active` as MessageKey),
            icon: Object.prototype.hasOwnProperty.call(TOOL_ICON, bare) ? TOOL_ICON[bare] : Wrench,
        };
    }
    // A tool with no entry still says what it was, not a bare "Used tool".
    const words = bare.replace(/[_-]+/g, ' ').trim();
    return words ? named(words, Wrench) : DEFAULT_TOOL_META;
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
    const meta = getToolMeta(canonical);
    const label = sayFn(meta.activeLabel.ref, meta.activeLabel.params);
    return /^[A-Z][a-z]/.test(label) ? label[0].toLowerCase() + label.slice(1) : label;
}

/** Steps GAIA takes itself, not the model: their own label is in the UI's language, unlike a narration. */
const GAIA_WRITTEN_TOOLS = new Set(['index_documents']);

/** Tools that run a command or script; their rows read "Running command: <it>", then "Ran command: <it>". */
const COMMAND_TOOLS = new Set(['run_shell_command', 'run_python', 'execute_python_file', 'wait_for_condition']);

/** The fallback line for a tool row that arrived without a narration (older saved turns). */
function toolFallbackLabel(step: AgentStep, t: Translate): string {
    const meta = getToolMeta(step.tool, step);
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

/** "Saving to memory: <fact>" once the save succeeded: "Saved to memory: <fact>". Null for any other row. */
function finishedMemoryRow(step: AgentStep, bare: string | undefined, t: Translate): string | null {
    if (step.active || step.success !== true || !step.narration || !bare || !MEMORY_WRITE_ROWS.has(bare)) return null;
    const activeKey = `tool.${bare}.active` as MessageKey;
    const doneKey = `tool.${bare}.done` as MessageKey;
    const prefix = `${tEn(activeKey)}: `;
    if (!step.narration.startsWith(prefix)) return null;
    return t.bare('live.toolAction', { action: t(doneKey), detail: step.narration.slice(prefix.length) });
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
    // Said in the UI's language; the row's summary carries the count.
    if (step.tool === DELEGATE_TOOL) return toolFallbackLabel(step, t);
    // A bare present-tense label from tool_start ("Listing automations") switches to past tense once finished.
    const bare = step.tool?.slice(step.tool.lastIndexOf('/') + 1);
    if (!step.active && bare && isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        const present = tEn(`tool.${bare}.active` as MessageKey);
        if (step.narration === present) return toolFallbackLabel(step, t);
        // A command row names what it ran, and says "Ran" once it has.
        if (COMMAND_TOOLS.has(bare) && step.narration?.startsWith(`${present}: `)) {
            const detail = markStrayDirection(step.narration.slice(present.length + 2));
            return t.bare('live.toolAction', { action: toolFallbackLabel(step, t), detail: compactDetail(detail) });
        }
    }
    const saved = finishedMemoryRow(step, bare, t);
    if (saved) return saved;
    return step.narration ? localizeNarration(t, compactNarration(markStrayDirection(step.narration))) : toolFallbackLabel(step, t);
}

const COMPACT_DETAIL_CHARS = 48;

/** Lines of an MCP tool's output shown before "Show all". */
const MCP_OUTPUT_PREVIEW_LINES = 5;

/** Below this many call rows the list is short enough to scan without a filter. */
const FILTER_MIN_TOOL_ROWS = 6;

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

function sameCall(a: AgentStep, b: AgentStep): boolean {
    return a.tool === b.tool && (a.detail ?? '') === (b.detail ?? '') && a.mcpServer === b.mcpServer;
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
        row.planStatuses = planStatuses(row.planSteps.length, row.currentStep, callsSince, running);
    }
    return result;
}

/** `8` -> "8s", `125` -> "2m 05s". */
export function formatElapsed(seconds: number): string {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s}s`;
    return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
}

/** Wall-clock milliseconds, re-rendering once a second while `ticking`. */
function useNow(ticking: boolean): number {
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        if (!ticking) return;
        setNow(Date.now());
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [ticking]);
    return now;
}

/** One stretch of the turn: a note the agent wrote, or the steps between two notes. */
export type TimelineItem =
    | { kind: 'note'; row: ActivityRow }
    | { kind: 'steps'; id: number; rows: ActivityRow[] };

/**
 * Split display rows at the agent's notes, so the turn reads note, steps, note, steps.
 * A note the answer opens with is left out: text written beside a closing call leads the answer.
 */
export function toTimeline(rows: ActivityRow[], answer = ''): TimelineItem[] {
    const items: TimelineItem[] = [];
    for (const row of rows) {
        if (row.type === 'commentary') {
            const text = row.detail?.trim();
            if (text && !answer.trimStart().startsWith(text)) items.push({ kind: 'note', row });
            continue;
        }
        const last = items[items.length - 1];
        if (last?.kind === 'steps') last.rows.push(row);
        else items.push({ kind: 'steps', id: row.id, rows: [row] });
    }
    return items;
}

/** The skill a skill pickup's narration names. */
function skillName(row: ActivityRow): string | undefined {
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
            const meta = getToolMeta(row.tool, row);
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
function allCallsFailed(rows: ActivityRow[]): boolean {
    const calls = rows.filter((r) => r.type === 'tool');
    return calls.length > 0 && calls.every((r) => r.type === 'tool' && r.success === false);
}

function isTurnError(row: ActivityRow): boolean {
    return row.type === 'error' || row.type === 'policy_alert';
}

/** A warning the agent raised mid-turn ("Execution paused"); it carries no phase for the live line, and stays with the turn. */
function isWarning(row: ActivityRow): boolean {
    return row.type === 'status' && row.success === false && !autoApprovalMode(row);
}

const AUTO_APPROVAL = /^(Full access|Accept edits) is on, so GAIA didn't ask first\.\s*(.*)$/s;

/** Which permission mode ran this call without asking, for the status the server sends before each one. */
export function autoApprovalMode(row: ActivityRow | AgentStep): 'full' | 'edits' | null {
    if (row.type !== 'status') return null;
    const m = AUTO_APPROVAL.exec(row.label);
    return m ? (m[1] === 'Full access' ? 'full' : 'edits') : null;
}

/** One chip for a group's calls Full access ran without asking, instead of a line before each. */
function AutoApprovedNote({ rows }: { rows: ActivityRow[] }) {
    const t = useT();
    const auto = rows.filter((r) => autoApprovalMode(r) === 'full');
    if (auto.length === 0) return null;
    return (
        <QuietNote
            className="flow-auto-approved"
            icon={<ShieldAlert size={12} aria-hidden="true" />}
            label={t.plural('activity.autoApproved', auto.length)}
            text={t('live.fullAccessAuto', { action: '' }).trim()}
        >
            <ul>
                {auto.map((r) => <li key={r.id}>{localizeNarration(t, AUTO_APPROVAL.exec(r.label)?.[2] ?? '')}</li>)}
            </ul>
        </QuietNote>
    );
}

/** A finished step the user waited on (a download); it stays with the turn, unlike a passing status. */
function isKept(row: ActivityRow): boolean {
    return row.type === 'status' && row.kept === true;
}

/** Whether a row draws anything; the live line, not a row, says what the model is doing. */
function shownWhenDone(row: ActivityRow): boolean {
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
        const span = end != null ? end - run[0].timestamp : last?.latencyMs;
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

// ── Component ─────────────────────────────────────────────────────────────

interface AgentActivityProps {
    steps: AgentStep[];
    /** Whether a step is running right now. */
    isActive: boolean;
    /** Whether the turn is still in flight, between steps included. */
    running?: boolean;
    /** The turn is blocked on the user (an approval or a question), so nothing is running. */
    awaitingUser?: boolean;
    /** What the model is doing between steps; drawn at the end of the timeline while no row is live. */
    liveLine?: React.ReactNode;
    /** This turn may show GAIA's mood (streaming, or the chat's latest answer): its last step plays it. */
    moodHost?: boolean;
    /** What GAIA's eyes settle on for this reply, shown where the thought that led to it is. */
    finalGlyph?: EyesGlyph;
    /** What the running call's own model calls are doing (page progress, a server restart); shown on its row. */
    toolStatus?: string | null;
    /** The turn's answer, so a note it repeats is not shown twice. */
    answer?: string;
}

const needsVision = (step: AgentStep) => step.type === 'tool' && step.needsModel === 'vision' && !step.active;

/** The download an image step needs, offered where the user is looking. */
function VisionOffer() {
    const t = useT();
    return (
        <div className="flow-tool-offer">
            <span>{t('activity.visionNeeded')}</span>
            <button type="button" className="btn-secondary" onClick={() => { void ensureModel('vision'); }}>
                {t('activity.getVisionModel')}
            </button>
        </div>
    );
}

/** The turn as a timeline: the agent's notes in full, the steps between them folded once done. */
export function AgentActivity({ steps, isActive, running = isActive, awaitingUser = false, liveLine, moodHost = false, finalGlyph = 'brain', toolStatus = null, answer }: AgentActivityProps) {
    const t = useT();
    const [openGroups, setOpenGroups] = useState<Map<number, boolean>>(new Map());
    const [expandedTools, setExpandedTools] = useState<Set<number>>(new Set());
    const [toolNameFilter, setToolNameFilter] = useState('');
    const [statusFilter, setStatusFilter] = useState<'all' | 'success' | 'error'>('all');

    const displaySteps = useMemo(() => consolidateSteps(steps, running), [steps, running]);
    const timeline = useMemo(() => toTimeline(displaySteps, answer), [displaySteps, answer]);
    const durations = useMemo(() => thoughtDurations(steps), [steps]);
    const now = useNow(running);

    // While the turn runs, the latest plan stays in view as a live checklist.
    const livePlan = running ? [...displaySteps].reverse().find((s) => s.type === 'plan' && s.planSteps?.length) : undefined;
    const liveRow = running && displaySteps.some((s) => s.active && s.type !== 'status');
    // The turn's last step plays GAIA's mood for the reply before it settles.
    const hostId = moodHost
        ? [...displaySteps].reverse().find((s) => s.type === 'thinking' || s.type === 'tool')?.id
        : undefined;
    const statusRowId = running && toolStatus
        ? [...displaySteps].reverse().find((s) => s.type === 'tool' && s.active)?.id
        : undefined;
    const filtering = !!toolNameFilter || statusFilter !== 'all';

    const toggleTool = useCallback((id: number) => {
        setExpandedTools((prev) => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    }, []);

    const keep = (row: ActivityRow): boolean => {
        if (row.type !== 'tool' || !filtering) return true;
        const needle = toolNameFilter.toLowerCase();
        if (needle && !row.tool?.toLowerCase().includes(needle)
            && !toolRowText(row, t).toLowerCase().includes(needle)) return false;
        if (statusFilter === 'success' && row.success !== true) return false;
        if (statusFilter === 'error' && row.success !== false) return false;
        return true;
    };

    const renderRow = (step: ActivityRow) => {
        if (step.type === 'thinking') {
            return <FlowThought key={step.id} step={step} live={running && !!step.active} durationMs={durations.get(step.id)} now={now} host={step.id === hostId} settled={step.id === spot.rowId ? finalGlyph : 'brain'} />;
        }
        if (step.type === 'tool') {
            return (
                <FlowToolCard
                    key={step.id}
                    step={step}
                    isExpanded={expandedTools.has(step.id)}
                    thoughtMs={step.thought ? durations.get(step.thought.id) : undefined}
                    now={now}
                    awaitingUser={running && awaitingUser}
                    status={step.id === statusRowId ? toolStatus : null}
                    host={step.id === hostId}
                    onToggle={() => toggleTool(step.id)}
                />
            );
        }
        if (step.type === 'plan') {
            // While the turn runs, the live checklist below stands in for it.
            return step === livePlan ? null : <PlanChecklist key={step.id} step={step} />;
        }
        if (step.type === 'status') {
            if (autoApprovalMode(step)) return null;
            return step.kept ? <FlowDone key={step.id} step={step} /> : <FlowWarning key={step.id} step={step} />;
        }
        if (step.type === 'error') return <FlowError key={step.id} step={step} />;
        if (step.type === 'policy_alert') return <FlowPolicyAlert key={step.id} step={step} />;
        return null;
    };

    if (displaySteps.length === 0) {
        return liveLine ? <div className="agent-activity active"><div className="flow-live-line">{liveLine}</div></div> : null;
    }

    const lastIndex = timeline.length - 1;
    const visibleRows = (rows: ActivityRow[]) =>
        foldThoughts(rows.filter((r) => (shownWhenDone(r) || isWarning(r) || isKept(r)) && !isPlanShownLive(r, livePlan)));
    const spot = finalGlyphSpot(displaySteps, timeline, running);
    // Calls in the runs that are open; folded runs and lone rows have nothing to sift.
    const openCalls = timeline.reduce((n, item, i) => {
        if (item.kind !== 'steps') return n;
        const live = running && i === lastIndex;
        const visible = visibleRows(item.rows);
        if (visible.length < 2 && !live) return n;
        const open = openGroups.get(item.id) ?? (live || visible.some(isTurnError));
        return open ? n + visible.filter((r) => r.type === 'tool').length : n;
    }, 0);

    return (
        <MoodHostContext.Provider value={hostId !== undefined}>
        <div className={`agent-activity ${running ? 'active' : 'done'}`}>
            <div className="agent-timeline">
                {timeline.map((item, i) => {
                    if (item.kind === 'note') {
                        return <FlowNote key={item.row.id} text={item.row.detail ?? ''} />;
                    }
                    const live = running && i === lastIndex;
                    const visible = visibleRows(item.rows);
                    if (visible.length === 0) return null;
                    const failed = visible.some(isTurnError);
                    // A lone row is already one line; folding it would only add a click.
                    if (visible.length === 1 && !live) {
                        return keep(visible[0])
                            ? <div key={item.id} className="flow-steps single">{renderRow(visible[0])}<AutoApprovedNote rows={item.rows} /></div>
                            : null;
                    }
                    const open = openGroups.get(item.id) ?? (live || failed);
                    const shown = visible.filter(keep);
                    // The step playing GAIA's mood is folded away: its group's icon plays it instead.
                    const hostsMood = !open && hostId !== undefined && visible.some((r) => r.id === hostId);
                    const done = i === lastIndex && spot.summary && finalGlyph !== 'brain'
                        ? finalGlyph
                        : <CheckCircle2 size={13} className="flow-steps-done" />;
                    return (
                        <div key={item.id} className={`flow-steps ${open ? 'open' : 'folded'} ${live ? 'live' : ''}`}>
                            {!live && (
                                <button
                                    className="flow-steps-summary"
                                    onClick={() => setOpenGroups((prev) => new Map(prev).set(item.id, !open))}
                                    aria-expanded={open}
                                >
                                    {failed
                                        ? <AlertCircle size={13} className="agent-icon-error" />
                                        : allCallsFailed(visible)
                                            ? <AlertCircle size={13} className="flow-tool-icon is-error" />
                                        : visible.some((r) => r.type === 'tool' && (r.declined || r.refused || r.autoDeclined || r.skipped))
                                            ? <Ban size={13} className="flow-steps-done" />
                                            : hostsMood || typeof done === 'string'
                                                ? <StepGlyph live={false} phase="think" settled={done} host={hostsMood} />
                                                : done}
                                    <span className="flow-steps-text">{stepsSummary(visible, t)}</span>
                                    <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />
                                </button>
                            )}
                            {open && (live || shown.length >= STEPS_WINDOW_MIN_ROWS
                                ? (
                                    <>
                                        <StepsWindow rows={shown.length} follow={live} label={t('activity.stepsWindow')}>
                                            {shown.filter((r) => !isTurnError(r)).map(renderRow)}
                                        </StepsWindow>
                                        {/* A turn error never scrolls out of view. */}
                                        {shown.filter(isTurnError).map(renderRow)}
                                    </>
                                )
                                : <div className="flow-steps-rows">{shown.map(renderRow)}</div>)}
                            {/* A warning never hides behind the fold. */}
                            {!open && visible.filter(isWarning).map(renderRow)}
                            <AutoApprovedNote rows={item.rows} />
                            {/* Nor does the download an image step asked for. */}
                            {!open && !live && visible.some(needsVision) && <VisionOffer />}
                        </div>
                    );
                })}
            </div>

            {livePlan && <PlanChecklist step={livePlan} />}
            {running && !liveRow && liveLine && <div className="flow-live-line">{liveLine}</div>}

            {/* Filter: after the steps, and only once there are enough open calls to sift */}
            {!running && openCalls >= FILTER_MIN_TOOL_ROWS && (
                <div className="activity-filter-bar">
                    <input
                        type="text"
                        className="activity-filter-input"
                        placeholder={t('activity.filterPlaceholder')}
                        aria-label={t('activity.filterByTool')}
                        value={toolNameFilter}
                        onChange={(e) => setToolNameFilter(e.target.value)}
                    />
                    <select
                        className="activity-filter-select"
                        aria-label={t('activity.filterByStatus')}
                        value={statusFilter}
                        onChange={(e) => setStatusFilter(e.target.value as 'all' | 'success' | 'error')}
                    >
                        <option value="all">{t.bare('activity.filter.all')}</option>
                        <option value="success">{t.bare('activity.filter.success')}</option>
                        <option value="error">{t.bare('activity.filter.error')}</option>
                    </select>
                </div>
            )}
        </div>
        </MoodHostContext.Provider>
    );
}

/** A finished run this long opens in a capped window; a live run always uses one, so it never remounts. */
const STEPS_WINDOW_MIN_ROWS = 8;

/** A capped, scrollable run of steps; a live one sticks to its newest row until the user scrolls up. */
function StepsWindow({ rows, follow, label, children }: { rows: number; follow: boolean; label: string; children: React.ReactNode }) {
    const scrollRef = useRef<HTMLDivElement>(null);
    const followRef = useRef(follow);
    // An edge fades only while rows sit past it, so the first and newest rows are never dimmed.
    const markFade = useCallback(() => {
        const el = scrollRef.current;
        if (!el) return;
        el.classList.toggle('scrolled', el.scrollTop > 0);
        el.classList.toggle('more', el.scrollHeight - el.scrollTop - el.clientHeight > 1);
    }, []);
    const { userScrolling, listProps } = useFollowScroll(scrollRef, followRef, markFade);
    useLayoutEffect(() => {
        const el = scrollRef.current;
        if (el && follow && followRef.current && !userScrolling()) el.scrollTop = el.scrollHeight;
        markFade();
    }, [rows, follow, userScrolling, markFade]);
    return (
        // Focusable so the keyboard can scroll it.
        <div ref={scrollRef} className="flow-steps-rows flow-steps-window" role="region" aria-label={label} tabIndex={0} {...listProps}>
            {children}
        </div>
    );
}

function isPlanShownLive(row: ActivityRow, livePlan?: ActivityRow): boolean {
    return row.type === 'plan' && row === livePlan;
}

// ── Flow: a warning raised while the turn runs ──────────────────────────────

function FlowWarning({ step }: { step: AgentStep }) {
    const t = useT();
    return (
        <div className="flow-warning" role="status">
            <AlertCircle size={13} />
            <span>{localizeLiveStatus(t, step.label)}</span>
        </div>
    );
}

function FlowDone({ step }: { step: AgentStep }) {
    const t = useT();
    return (
        <div className="flow-done" role="status">
            <Check size={13} aria-hidden="true" />
            {/* Saved in English; translated when drawn so a reopened chat follows the language. */}
            <span>{localizeLiveStatus(t, step.label)}</span>
        </div>
    );
}

// ── Flow: a note the agent wrote between steps ────────────────────────────

function FlowNote({ text }: { text: string }) {
    return (
        <div className="flow-note md-content">
            <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                rehypePlugins={[rehypeRemoteImageLinks]}
                disallowedElements={[...SAFE_DISALLOWED_ELEMENTS]}
                urlTransform={safeUrlTransform}
            >
                {text}
            </ReactMarkdown>
        </div>
    );
}

// ── Flow: Reasoning (collapsed unless it is streaming right now) ──────────

/** The live phase a long tool call reports while it is written (sse_handler._report_call_progress). */
const TOOL_CALL_PHASE = 'tool_call';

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

/** Reasoning stays one line, live or done, until the user opens it. */
function FlowThought({ step, live, durationMs, now, host = false, settled = 'brain' }: { step: AgentStep; live: boolean; durationMs?: number; now: number; host?: boolean; settled?: EyesGlyph }) {
    const t = useT();
    const text = (step.detail || '').trim();
    const [open, setOpen] = useState(false);
    // A long tool call being written says so, rather than "Thinking" for a minute.
    const preparing = useChatStore((s) => (live && s.livePhase === TOOL_CALL_PHASE ? s.liveStatus : null));

    if (!text) return null;

    return (
        <div className={`flow-reasoning ${live ? 'live' : ''}`}>
            <button
                className="flow-reasoning-toggle"
                onClick={() => setOpen((o) => !o)}
                aria-expanded={open}
            >
                <StepGlyph live={live} phase="think" settled={settled} host={host} />
                <span>{preparing ? localizeLiveStatus(t, preparing) : thoughtLabel(live, live ? now - step.timestamp : durationMs, t)}</span>
                <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />
            </button>
            {open && <div className="flow-thought-hacker">{text}</div>}
        </div>
    );
}

// ── Path Linkification (for tool results) ────────────────────────────────

/** Detect Windows absolute paths in text and make them clickable. */
export function linkifyPaths(text: string, t: Translate = tEn): React.ReactNode {
    // A quoted path ('C:\My Docs\a.txt') runs to its closing quote, spaces
    // included, and the quotes stay outside the link. An unquoted one
    // (C:\...\file.ext, (C:\Users\...)) stops at whitespace or punctuation.
    // The lookbehind keeps the "s:/" in "https://" from reading as a drive.
    const pathRe = /(['"`])([A-Z]:[\\/][^'"`\n]*?)\1|(?<![\w/\\])[A-Z]:[\\/](?:[^\s*?"'`<>|,;)}\]]+[\\/])*[^\s*?"'`<>|,;)}\]]*/gi;
    const parts: React.ReactNode[] = [];
    let lastIndex = 0;
    let match: RegExpExecArray | null;

    while ((match = pathRe.exec(text)) !== null) {
        const quote = match[1] ?? '';
        if (match.index > lastIndex || quote) {
            parts.push(markStrayDirection(text.slice(lastIndex, match.index)) + quote);
        }
        const rawMatch = quote ? match[2] : match[0];
        const filePath = rawMatch.replace(/[)}\]]+$/, ''); // trim trailing brackets
        const handleClick = () => {
            api.openFileOrFolder(filePath).catch((err) => log.ui.error('Failed to open path', err));
        };
        parts.push(
            <span
                key={match.index}
                className="tool-result-path"
                onClick={handleClick}
                title={t('activity.openPath', { path: visibleName(filePath) })}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => { if (e.key === 'Enter') handleClick(); }}
            >
                <FolderOpen size={10} style={{ flexShrink: 0, opacity: 0.7 }} />
                {visibleName(filePath)}
            </span>
        );
        // Advance past the full raw match; push trimmed trailing brackets as plain text
        if (filePath.length < rawMatch.length || quote) {
            parts.push(rawMatch.slice(filePath.length) + quote);
        }
        lastIndex = match.index + match[0].length;
    }

    if (parts.length === 0) return markStrayDirection(text);
    if (lastIndex < text.length) parts.push(markStrayDirection(text.slice(lastIndex)));
    return <>{parts}</>;
}

// ── Flow: File list from file search and folder listing tools ────────────

function FileListView({ fileList }: { fileList: { files: Array<Record<string, unknown>>; total: number } }) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const PREVIEW_COUNT = 5;
    const displayFiles = expanded ? fileList.files : fileList.files.slice(0, PREVIEW_COUNT);
    const remaining = fileList.total - PREVIEW_COUNT;

    const getFileName = (f: Record<string, unknown>, i: number): string => {
        const name = f.name || f.filename || f.file_name;
        if (name) return String(name);
        if (f.file_path) return String(f.file_path).replace(/\\/g, '/').split('/').pop() || t('activity.files.file', { n: i + 1 });
        return t('activity.files.file', { n: i + 1 });
    };

    const getDirectory = (f: Record<string, unknown>): string => {
        return f.directory ? String(f.directory) : '';
    };

    return (
        <div className="file-list-view">
            {displayFiles.map((f, i) => (
                <div key={i} className="file-list-item">
                    {f.kind === 'folder'
                        ? <Folder size={11} className="file-list-icon" data-kind="folder" />
                        : <File size={11} className="file-list-icon" />}
                    <span className="file-list-name">{visibleName(getFileName(f, i))}</span>
                    {getDirectory(f) && <span className="file-list-dir">{visibleName(getDirectory(f))}</span>}
                </div>
            ))}
            {remaining > 0 && !expanded && (
                <button className="file-list-more" onClick={() => setExpanded(true)}>
                    {t('activity.files.more', { n: remaining })}
                </button>
            )}
            {expanded && fileList.files.length < fileList.total && (
                <span className="file-list-truncated">{t('activity.files.showing', { shown: fileList.files.length, total: fileList.total })}</span>
            )}
        </div>
    );
}

// ── Flow: Tool Card ──────────────────────────────────────────────────────

interface FlowToolCardProps {
    step: ActivityRow;
    isExpanded: boolean;
    onToggle: () => void;
    /** Wall-clock ms, for a running call's timer. */
    now: number;
    /** The turn is waiting on the user (an approval or a question). */
    awaitingUser?: boolean;
    /** Live line from this running call's own model calls; replaces its label. */
    status?: string | null;
    /** How long the reasoning folded into this call ran. */
    thoughtMs?: number;
    /** The turn's last step, which plays GAIA's mood before it settles. */
    host?: boolean;
}

const RTL_LETTER = /[\u0590-\u08FF]/;

/** In a right-to-left row the cut end of a left-to-right command is its start; split the detail off so it is cut at its own end. */
function RowLine({ text }: { text: string }) {
    const t = useT();
    const split = RTL_LETTER.test(text) ? splitToolAction(t, text) : null;
    if (!split) return <>{text}</>;
    return (
        <>
            <span className="flow-tool-lead">{split[0]}:</span>{' '}
            <bdi className="flow-tool-arg" dir="auto">{split[1]}</bdi>
        </>
    );
}

function FlowToolCard({ step, isExpanded, onToggle, now, awaitingUser = false, status = null, thoughtMs, host = false }: FlowToolCardProps) {
    const t = useT();
    const Icon = getToolMeta(step.tool, step).icon;
    // A call held for the user's answer hasn't started, so it neither runs nor times.
    const waiting = !!step.active && awaitingUser;
    const live = !waiting && !!step.active && status ? localizeLiveStatus(t, status) : '';
    const line = waiting ? t('activity.waiting') : live || toolRowText(step, t);
    const count = step.count ?? 1;
    // A failed call's reason belongs on its row; a success's output stays one click deeper.
    const notRun = (!!step.declined || !!step.timedOut || !!step.refused || !!step.autoDeclined || !!step.skipped) && !step.active;
    const delegated = step.tool === DELEGATE_TOOL && !step.active;
    const run = delegated ? parseHelperRun(step.helpers) : null;
    // While the call runs, each helper's row as last reported.
    const liveHelpers = step.tool === DELEGATE_TOOL && step.active ? parseLiveHelpers(step.liveHelpers) : [];
    // Some helpers stopped short or failed, but some work came back: a warning, not a failure.
    const partial = run?.status === 'partial' && step.success !== false;
    // A missing vision model is said by the offer under the row, not by the tool's raw error.
    const failure = step.success === false && step.result && !notRun && !step.needsModel
        ? run ? helperRunSummary(run, t) : failureText(step, t)
        : '';
    // A delegate_task row says how its helpers did; a result that isn't a helper list keeps its own line.
    const outcome = delegated && step.success !== false && !notRun
        ? run ? helperRunSummary(run, t) : step.result ?? ''
        : '';
    const timing = waiting
        ? ''
        : step.active
        ? formatElapsed((now - step.timestamp) / 1000)
        : step.latencyMs != null ? formatToolLatency(step.latencyMs) : '';

    return (
        <div className={`flow-tool ${step.active ? 'active' : ''} ${step.success === false && !notRun ? 'error' : ''} ${partial ? 'partial' : ''} ${notRun ? 'declined' : ''} ${SKILL_USE_TOOLS.has(step.tool ?? '') ? 'skill' : ''}`}>
            <button
                className="flow-tool-header"
                onClick={onToggle}
                aria-expanded={isExpanded}
                title={
                    waiting || live
                        ? toolRowText(step, t)
                        : step.narration && step.narration !== line ? markStrayDirection(step.narration) : undefined
                }
            >
                <div className="flow-tool-left">
                    {/* What the step did, not whether it worked: only a running or failed step says otherwise. */}
                    <StepGlyph
                        live={!!step.active}
                        phase={waiting ? 'wait' : eyesPhase(toolRowText(step), false)}
                        host={host}
                        settled={
                            notRun ? <Ban size={13} className="flow-tool-icon is-muted" />
                                : step.success === false ? <AlertCircle size={13} className="flow-tool-icon is-error" />
                                : partial ? <AlertTriangle size={13} className="flow-tool-warn-icon" />
                                : <Icon size={13} className="flow-tool-icon" />
                        }
                    />
                    {/* A narration GAIA has no label for stays English; it truncates at its own end. */}
                    <span className="flow-tool-label" dir="auto"><RowLine text={line} /></span>
                    {count > 1 && (
                        <span className="flow-tool-count" aria-label={t('activity.identicalCalls', { n: count })}>{'×'}{count}</span>
                    )}
                    {failure && <span className="flow-tool-failure" dir="auto">{failure}</span>}
                    {outcome && <span className={`flow-tool-outcome${partial ? ' warn' : ''}`} dir="auto">{outcome}</span>}
                </div>
                <div className="flow-tool-right">
                    {step.thought && (
                        <span className="flow-tool-thought-mark" title={t('activity.thoughtFirst')} aria-hidden="true">
                            <Brain size={11} />
                        </span>
                    )}
                    {timing && <span className="flow-tool-latency">{timing}</span>}
                    <span className={`flow-tool-chevron ${isExpanded ? 'expanded' : ''}`}>
                        <ChevronRight size={12} />
                    </span>
                </div>
            </button>

            {step.needsModel === 'vision' && !step.active && <VisionOffer />}

            {isExpanded && (
                <div className="flow-tool-detail">
                    {step.thought?.detail && (
                        <div className="flow-tool-thought">
                            <span className="detail-section-label">{thoughtLabel(false, thoughtMs, t)}</span>
                            <div className="flow-thought-hacker">{step.thought.detail.trim()}</div>
                        </div>
                    )}
                    <div className="flow-tool-raw">
                        <span className="detail-section-label">{t('activity.detail.tool')}</span>
                        <code className="flow-tool-badge">{step.tool || 'unknown'}</code>
                        {step.mcpServer && (
                            <span className="flow-tool-mcp-server">{t('activity.detail.via', { server: step.mcpServer })}</span>
                        )}
                    </div>
                    {/* Helpers: the list already shows each task, so no arguments or raw result */}
                    {run && <HelpersView run={run} />}
                    {liveHelpers.length > 0 && <HelpersList helpers={liveHelpers} />}

                    {/* Arguments (except for commands and helpers) */}
                    {step.detail && !step.commandOutput && !run && liveHelpers.length === 0 && (
                        <div className="step-detail-args">
                            <span className="detail-section-label">{t('activity.detail.arguments')}</span>
                            <div className="detail-args-content">
                                {formatArgsDisplay(step.detail)}
                            </div>
                        </div>
                    )}

                    {/* Command output - terminal style */}
                    {step.commandOutput && (
                        <CommandOutputView output={step.commandOutput} />
                    )}

                    {step.mcpOutput && (
                        <div className="step-detail-result result-success">
                            <span className="detail-section-label">{t('activity.detail.output')}</span>
                            <CodeBlock code={markStrayDirection(step.mcpOutput.text)} previewLines={MCP_OUTPUT_PREVIEW_LINES} testId="mcp-output" />
                            {step.mcpOutput.truncated && (
                                <div className="cmd-truncated">{t('activity.truncated')}</div>
                            )}
                        </div>
                    )}

                    {/* Generic result */}
                    {step.result && !step.commandOutput && !step.mcpOutput && !run && (
                        <div className={`step-detail-result ${step.success === false ? 'result-error' : 'result-success'}`}>
                            <span className="detail-section-label">
                                {step.success === false ? t('activity.detail.error') : t('activity.detail.result')}
                            </span>
                            <StepResult text={step.result} renderShort={(text) => linkifyPaths(text, t)} />
                        </div>
                    )}
                    {/* Retrieved document chunks */}
                    {step.retrievalChunks && step.retrievalChunks.length > 0 && (
                        <ChunksView chunks={step.retrievalChunks} />
                    )}
                    {/* File list from file search tools */}
                    {step.fileList && step.fileList.files.length > 0 && (
                        <FileListView fileList={step.fileList} />
                    )}
                </div>
            )}
        </div>
    );
}

// ── Flow: Helpers a delegate_task call ran ────────────────────────────────

const HELPER_STATUS_LABEL: Record<HelperState, MessageKey> = {
    ok: 'activity.helpers.status.ok',
    partial: 'activity.helpers.status.partial',
    failed: 'activity.helpers.status.failed',
    running: 'activity.helpers.status.running',
    waiting: 'activity.helpers.status.waiting',
};

/** Token counts with the same separators whatever the browser's locale. */
const TOKEN_COUNT = new Intl.NumberFormat('en');

/** Digits kept left to right inside a line of either direction. */
function ltrNumbers(text: string): React.ReactNode {
    const parts = text.split(/(\d+(?:[.,]\d+)*)/);
    if (parts.length === 1) return text;
    return parts.map((part, i) => (i % 2 ? <bdi key={i} dir="ltr">{part}</bdi> : part));
}

function HelperStatusIcon({ status, label, cancelled }: { status: HelperState; label: string; cancelled?: boolean }) {
    if (cancelled) return <Ban size={13} className="helper-icon-cancelled" role="img" aria-label={label} />;
    if (status === 'running') return <Loader2 size={13} className="flow-tool-spinner" role="img" aria-label={label} />;
    if (status === 'waiting') return <Circle size={13} className="helper-icon-waiting" role="img" aria-label={label} />;
    if (status === 'ok') return <CheckCircle2 size={13} className="plan-icon-done" role="img" aria-label={label} />;
    if (status === 'partial') return <AlertTriangle size={13} className="helper-icon-partial" role="img" aria-label={label} />;
    return <AlertCircle size={13} className="plan-icon-failed" role="img" aria-label={label} />;
}

function HelperRow({ item }: { item: HelperItem }) {
    const t = useT();
    const noteRef = useRef<HTMLDivElement>(null);
    const noteId = useId();
    const [open, setOpen] = useState(false);
    const [cut, setCut] = useState(false);
    const task = item.task.trim() || t.bare('activity.helpers.untitled', { n: item.id });
    const cancelled = isCancelled(item);
    const status = cancelled ? t.bare('activity.helpers.cancelled') : t.bare(HELPER_STATUS_LABEL[item.status]);
    // A helper at work or in line says so where a finished one says what went wrong.
    const outcome = item.status === 'running' || item.status === 'waiting' ? status : helperOutcome(item, t);
    const conclusion = item.conclusion?.trim() ?? '';
    const said = [outcome, conclusion].filter(Boolean).join(' · ');

    useLayoutEffect(() => {
        const el = noteRef.current;
        if (!el || open) return;
        const measure = () => setCut(el.scrollHeight > el.clientHeight + 1);
        measure();
        if (typeof ResizeObserver === 'undefined') return;
        const ro = new ResizeObserver(measure);
        ro.observe(el);
        return () => ro.disconnect();
    }, [conclusion, open]);

    const meta: React.ReactNode[] = [];
    if (item.steps != null && item.steps > 0) meta.push(ltrNumbers(t.bare(pluralKey('activity.helpers.steps', item.steps), { n: item.steps })));
    // The unit stays with its number in either direction.
    if (item.wallS != null && item.status !== 'waiting') meta.push(<bdi dir="ltr">{formatToolLatency(item.wallS * 1000)}</bdi>);
    if (item.tokens != null && item.tokens > 0) {
        meta.push(ltrNumbers(t.bare(pluralKey('activity.helpers.tokens', item.tokens), { n: TOKEN_COUNT.format(item.tokens) })));
    }

    return (
        <li
            className={`helper-item ${cancelled ? 'cancelled' : item.status}`}
            aria-label={said
                ? t.bare('activity.helpers.item', { task, status, text: said })
                : t.bare('activity.helpers.itemNoText', { task, status })}
        >
            <HelperStatusIcon status={item.status} label={status} cancelled={cancelled} />
            <div className="helper-main">
                <div className="helper-body">
                    <span className="helper-task" dir="auto" title={item.task || undefined}>{task}</span>
                    {outcome && <span className={`helper-outcome ${cancelled ? 'cancelled' : item.status}`}>{outcome}</span>}
                    {conclusion && (
                        // Its own words' direction, so a clamped line's "…" falls at their end.
                        <div id={noteId} ref={noteRef} className={`helper-note${open ? ' is-open' : ''}`} dir="auto">
                            {conclusion}
                        </div>
                    )}
                    {(cut || open) && (
                        <ExpandToggle
                            expanded={open}
                            onToggle={() => setOpen((v) => !v)}
                            controls={noteId}
                            collapsedLabel={t('activity.helpers.showMore')}
                            expandedLabel={t('activity.helpers.showLess')}
                            className="helper-more-toggle"
                        />
                    )}
                </div>
                {meta.length > 0 && (
                    <span className="helper-meta">
                        {meta.map((m, i) => (
                            <span key={i}>
                                {i > 0 && ' · '}
                                {m}
                            </span>
                        ))}
                    </span>
                )}
            </div>
        </li>
    );
}

/** One row per helper, in the order they were asked; a running call's list also totals the tokens so far. */
function HelpersList({ helpers, bare = false }: { helpers: HelperItem[]; bare?: boolean }) {
    const t = useT();
    const tokens = bare ? 0 : helperTokens(helpers);
    const list = (
        <ol className="helpers-list" aria-label={t('activity.helpers.list')}>
            {helpers.map((item, i) => <HelperRow key={`${item.id}-${i}`} item={item} />)}
        </ol>
    );
    if (bare) return list;
    return (
        <div className="helpers-view live">
            {tokens > 0 && (
                <div className="helpers-head">
                    <span className="helpers-total">{ltrNumbers(t.bare(pluralKey('activity.helpers.totalTokens', tokens), { n: TOKEN_COUNT.format(tokens) }))}</span>
                </div>
            )}
            {list}
        </div>
    );
}

/** Each helper's task, how it went and what it found, in the order they were asked. */
function HelpersView({ run }: { run: HelperRun }) {
    const t = useT();
    const tokens = helperTokens(run.helpers);
    return (
        <div className="helpers-view">
            <div className="helpers-head">
                <span className="helpers-summary" dir="auto">{helperRunSummary(run, t)}</span>
                {tokens > 0 && (
                    <span className="helpers-total">{ltrNumbers(t.bare(pluralKey('activity.helpers.totalTokens', tokens), { n: TOKEN_COUNT.format(tokens) }))}</span>
                )}
                {run.oneAtATime && <span className="helpers-width-note">{t('activity.helpers.oneAtATime')}</span>}
            </div>
            {run.helpers.length > 0 && <HelpersList helpers={run.helpers} bare />}
            {run.hidden > 0 && (
                <div className="helpers-hidden">{t.plural('activity.helpers.more', run.hidden)}</div>
            )}
        </div>
    );
}

// ── Flow: Plan ───────────────────────────────────────────────────────────

const PLAN_STATUS_LABEL: Record<PlanItemStatus, MessageKey> = {
    done: 'activity.planStatus.done',
    running: 'activity.planStatus.running',
    failed: 'activity.planStatus.failed',
    stopped: 'activity.planStatus.stopped',
    pending: 'activity.planStatus.pending',
};

function PlanStatusIcon({ status }: { status?: PlanItemStatus }) {
    if (status === 'done') return <CheckCircle2 size={13} className="plan-icon-done" />;
    if (status === 'running') return <Loader2 size={13} className="flow-tool-spinner" />;
    if (status === 'failed') return <AlertCircle size={13} className="plan-icon-failed" />;
    if (status === 'stopped') return <AlertCircle size={13} className="plan-icon-stopped" />;
    return <Circle size={13} className="plan-icon-pending" />;
}

/** The plan as a checklist: each step done, running, failed or not started. */
export function PlanChecklist({ step }: { step: ActivityRow }) {
    const t = useT();
    const items = step.planSteps ?? [];
    if (items.length === 0) return null;
    const statuses = step.planStatuses;
    const done = statuses?.filter((s) => s === 'done').length ?? 0;

    return (
        <div className="flow-plan">
            <div className="flow-plan-header">
                <ListChecks size={13} />
                <span>{t('activity.plan')}</span>
                {statuses && <span className="flow-plan-count">{t('activity.planDone', { done, total: items.length })}</span>}
            </div>
            <ol className="flow-plan-list">
                {items.map((raw, i) => {
                    const status = statuses?.[i];
                    const text = compactNarration(step.planNarrations?.[i] || raw);
                    return (
                        <li
                            key={i}
                            className={`flow-plan-item ${status ?? ''}`}
                            title={raw}
                            aria-label={status ? t('activity.planItem', { status: ref(PLAN_STATUS_LABEL[status]), text }) : undefined}
                        >
                            <PlanStatusIcon status={status} />
                            <span className="flow-plan-text">{text}</span>
                        </li>
                    );
                })}
            </ol>
        </div>
    );
}

// ── Flow: Error ──────────────────────────────────────────────────────────

function FlowError({ step }: { step: AgentStep }) {
    const t = useT();
    return (
        <div className="flow-error">
            <AlertCircle size={13} />
            <span dir="auto">{step.detail || step.label || t('activity.errorOccurred')}</span>
        </div>
    );
}

function FlowPolicyAlert({ step }: { step: AgentStep }) {
    const t = useT();
    return (
        <div className="flow-policy-alert">
            <div className="flow-policy-alert-header">
                <ShieldAlert size={14} />
                <span className="flow-policy-alert-title">{t('activity.policy.title')}</span>
                <span className="flow-policy-alert-decision">{step.decision || 'BLOCK'}</span>
            </div>
            <div className="flow-policy-alert-body">
                <div className="flow-policy-alert-line">
                    <span>{t('activity.policy.tool')}</span>
                    <code>{step.tool || 'unknown tool'}</code>
                </div>
                <div className="flow-policy-alert-reason">{step.reason || step.detail}</div>
                {step.ruleIds && step.ruleIds.length > 0 && (
                    <div className="flow-policy-alert-line">
                        <span>{t('activity.policy.rules')}</span>
                        <code>{step.ruleIds.join(', ')}</code>
                    </div>
                )}
                {step.policyVersion && (
                    <div className="flow-policy-alert-line">
                        <span>{t('activity.policy.policy')}</span>
                        <code>{step.policyVersion}</code>
                    </div>
                )}
                <div className="flow-policy-alert-line">
                    <span>{t('activity.policy.receipt')}</span>
                    {step.receiptId ? <code>{step.receiptId}</code> : <em>{t('activity.policy.receiptUnavailable')}</em>}
                </div>
            </div>
        </div>
    );
}

// ── Retrieval Chunks View ──────────────────────────────────────────────

function ChunksView({ chunks }: { chunks: RetrievalChunk[] }) {
    const t = useT();
    const [expandedChunks, setExpandedChunks] = useState<Set<number>>(new Set());

    const toggleChunk = (id: number) => {
        setExpandedChunks((prev) => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    };

    return (
        <div className="chunks-view">
            <span className="detail-section-label">
                {t('activity.chunks', { n: chunks.length })}
            </span>
            <div className="chunks-list">
                {chunks.map((chunk) => {
                    const isExpanded = expandedChunks.has(chunk.id);
                    return (
                        <div key={chunk.id} className={`chunk-card ${isExpanded ? 'expanded' : ''}`}>
                            <button
                                className="chunk-header"
                                onClick={() => toggleChunk(chunk.id)}
                            >
                                <div className="chunk-header-left">
                                    <BookOpen size={11} style={{ color: 'var(--accent-cyan)', flexShrink: 0 }} />
                                    {chunk.source && (
                                        <span className="chunk-source">{visibleName(chunk.source)}</span>
                                    )}
                                    {chunk.page != null && (
                                        <span className="chunk-page">{t('activity.chunkPage', { page: chunk.page })}</span>
                                    )}
                                    {chunk.score != null && chunk.score > 0 && (
                                        <span className="chunk-score">{chunk.score.toFixed(2)}</span>
                                    )}
                                </div>
                                <span className={`chunk-chevron ${isExpanded ? 'expanded' : ''}`}>
                                    <ChevronRight size={11} />
                                </span>
                            </button>
                            <div className={`chunk-body ${isExpanded ? 'show' : ''}`}>
                                {isExpanded ? (
                                    <pre className="chunk-content">{markStrayDirection(chunk.content)}</pre>
                                ) : (
                                    <div className="chunk-preview">{markStrayDirection(chunk.preview)}</div>
                                )}
                            </div>
                        </div>
                    );
                })}
            </div>
        </div>
    );
}

// ── Command Output View (Terminal Style) ──────────────────────────────────

function CommandOutputView({ output }: { output: CommandOutput }) {
    const t = useT();
    const [copyState, copy] = useCopyFeedback();

    const hasOutput = !!(output.stdout || output.stderr);
    const isError = output.returnCode !== 0 && !output.expectedExit;

    return (
        <div className={`cmd-output ${isError ? 'cmd-error' : ''}`}>
            <div className="cmd-header">
                <div className="cmd-header-left">
                    <Terminal size={12} className="cmd-header-icon" />
                    <span className="cmd-header-title">{t('activity.terminal')}</span>
                    {output.cwd && <span className="cmd-cwd">{output.cwd}</span>}
                </div>
                <div className="cmd-header-right">
                    {output.durationSeconds != null && (
                        <span className="cmd-duration">{output.durationSeconds.toFixed(1)}s</span>
                    )}
                    {output.returnCode !== 0 && (
                        <span
                            className={`cmd-exit-code${isError ? '' : ' cmd-exit-expected'}`}
                            title={output.expectedExit ?? undefined}
                        >
                            {t('activity.exit', { code: output.returnCode })}
                        </span>
                    )}
                    {hasOutput && (
                        <button
                            className={`cmd-copy ${copyState === 'idle' ? '' : copyState}`}
                            onClick={() => copy(output.stdout || output.stderr || '')}
                            title={copyState === 'copied' ? t('msg.copied') : copyState === 'failed' ? t('msg.copyFailed') : t('activity.copyOutput')}
                            aria-label={copyState === 'copied' ? t('msg.copiedAria') : copyState === 'failed' ? t('msg.copyFailed') : t('activity.copyOutputAria')}
                        >
                            {copyState === 'copied' ? <Check size={11} /> : copyState === 'failed' ? <AlertCircle size={11} /> : <Copy size={11} />}
                        </button>
                    )}
                </div>
            </div>
            {/* A terminal reads left to right even inside an Arabic answer. */}
            <div className="cmd-line" dir="ltr">
                <span className="cmd-prompt">$</span>
                <span className="cmd-text">{markStrayDirection(output.command)}</span>
            </div>
            {output.stdout && <pre className="cmd-stdout" dir="ltr">{markStrayDirection(output.stdout)}</pre>}
            {output.stderr && <pre className="cmd-stderr" dir="ltr">{markStrayDirection(output.stderr)}</pre>}
            {output.truncated && (
                <div className="cmd-truncated">{t('activity.truncated')}</div>
            )}
            {!hasOutput && <div className="cmd-empty">{t('activity.noOutput')}</div>}
        </div>
    );
}

// ── Helpers ───────────────────────────────────────────────────────────────

/** `47031` -> "47.0s", `312.4` -> "312ms", `0.3` -> "<1ms". */
export function formatToolLatency(ms: number): string {
    if (ms < 1) return '<1ms';
    if (ms < 1000) return `${Math.round(ms)}ms`;
    return `${(ms / 1000).toFixed(1)}s`;
}

/** `['owner', 'task']` -> "owner, task"; anything else is returned as is. */
export function readableListValue(value: string): string {
    const list = /^\[(.*)\]$/s.exec(value);
    if (!list) return value;
    const items = list[1].split(/,\s*/).map((v) => v.trim().replace(/^(['"])(.*)\1$/s, '$2'));
    return items.filter(Boolean).join(', ');
}

/** `key: value`, where the colon is followed by a space — so `C:\x` is never read as key `C`. */
const ARG_ROW_RE = /^([A-Za-z_][\w.-]{0,29}):(?:\s+([\s\S]*))?$/;

/** Newline-joined `key: value` lines as rows; a line that starts no new key continues the value above, indentation kept. */
function argRows(detail: string): { key?: string; value: string }[] {
    const rows: { key?: string; lines: string[] }[] = [];
    for (const line of detail.split('\n')) {
        const row = ARG_ROW_RE.exec(line);
        const last = rows[rows.length - 1];
        if (row) rows.push({ key: row[1], lines: [row[2] ?? ''] });
        else if (last?.key) last.lines.push(line.replace(/^ {2}/, '').trimEnd());
        else if (line.trim()) rows.push({ lines: [line.trim()] });
    }
    return rows.map((r) => ({ key: r.key, value: r.lines.join('\n').trim() }));
}

export function formatArgsDisplay(detail: string): React.ReactNode {
    // Split on ", " only where a new `key: ` starts, so a list value stays on one row.
    const parts = detail.includes('\n')
        ? argRows(detail)
        : detail.split(/, (?=[A-Za-z_][\w.-]{0,29}:(?:\s|$))/).filter(Boolean).map((part) => {
            const row = ARG_ROW_RE.exec(part.trim());
            return row ? { key: row[1], value: (row[2] ?? '').trim() } : { value: part };
        });

    if (parts.length <= 1 && !(detail.includes('\n') && parts[0]?.key)) {
        return <span className="arg-value">{markStrayDirection(detail)}</span>;
    }

    return (
        <div className="args-grid">
            {parts.map((part, i) => {
                if (part.key) {
                    return (
                        <div key={i} className="arg-row">
                            <span className="arg-key">{part.key}</span>
                            <span className="arg-value">{markStrayDirection(readableListValue(part.value))}</span>
                        </div>
                    );
                }
                return <div key={i} className="arg-row"><span className="arg-value">{markStrayDirection(part.value)}</span></div>;
            })}
        </div>
    );
}
