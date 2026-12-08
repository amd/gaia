// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useState, useCallback, useContext, useEffect, useId, useMemo } from 'react';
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
    CircleDot,
    CircleStop,
    Sparkles,
    Link,
    AudioLines,
    Captions,
    Image as ImageIcon,
    Ban,
    Bell,
    Calculator,
    Clock,
    Hourglass,
    type LucideIcon,
} from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { SAFE_DISALLOWED_ELEMENTS, rehypeRemoteImageLinks, safeUrlTransform } from '../utils/markdown';
import type { AgentStep, CommandOutput, RetrievalChunk, StageStatus } from '../types';
import * as api from '../services/api';
import { CodeBlock } from './PermissionPrompt';
import { log } from '../utils/logger';
import { useCopyFeedback } from '../hooks/useCopyFeedback';
import { StepResult } from './LongContent';
import { isMessageKey, ref, type MessageKey, type MessageRef, type Say } from '../i18n/registry';
import { plainTranslator, tEn, useT, type Translate } from '../i18n/useT';
import { TOOL_ACTION_ALIASES, localizeCommandTitle, localizeLiveStatus, localizeNarration, splitToolAction } from '../utils/liveStatus';
import { ensureModel } from '../stores/modelNeededStore';
import { commandArg } from '../utils/commandArg';
import './AgentActivity.css';
import { MoodHostContext, StepGlyph } from './StepGlyph';
import { eyesPhase, type EyesGlyph, type EyesPhase } from '../utils/gaiaEyes';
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

/** The fallback line for a tool row that arrived without a narration (older saved turns); `title` names a call that never ran. */
function toolFallbackLabel(step: AgentStep, t: Translate, title?: string): string {
    const meta = getToolMeta(step.tool, step);
    const label = title ?? meta.activeLabel;
    // The done-label ("Wrote file") would claim a failed, denied or stopped call succeeded.
    const unfinished = step.success == null && !step.result;
    return step.active
        ? say(t, meta.activeLabel)
        : step.skipped ? t('tool.notSaved')
        : step.timedOut ? t('tool.timedOut', { label })
        : step.autoDeclined ? t('tool.autoDeclined', { label })
        : step.declined ? t('tool.declined', { label })
        : step.refused ? t('tool.refused', { label })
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
/** `settled` words a finished step in the past tense; the live line keeps its words while the next step starts. */
export function toolRowText(step: AgentStep, t: Translate = tEn, settled = true): string {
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
    const bare = step.tool?.slice(step.tool.lastIndexOf('/') + 1);
    // A present-tense narration alone would read as if a call that never ran had run; it says what was turned down.
    if ((step.declined || step.timedOut || step.refused || step.autoDeclined || step.skipped) && !step.active) {
        // Each language gets its own title, so a bracketed line brackets once.
        return t.compose((_, code) => {
            const own = plainTranslator(code);
            return toolFallbackLabel(step, own, notRunTitle(step, bare, own));
        });
    }
    // A bare present-tense label from tool_start ("Listing automations") switches to past tense once finished.
    if (!step.active && bare && isMessageKey(`tool.${bare}.done`) && isMessageKey(`tool.${bare}.active`)) {
        const present = tEn(`tool.${bare}.active` as MessageKey);
        if (step.narration === present) return toolFallbackLabel(step, t);
        // A command row names what it ran, and says "Ran" once it has.
        if (COMMAND_TOOLS.has(bare) && step.narration?.startsWith(`${present}: `)) {
            const detail = markStrayDirection(step.narration.slice(present.length + 2));
            return t.bare('live.toolAction', { action: toolFallbackLabel(step, t), detail: compactDetail(detail) });
        }
        // "Searching web: q" says "Searched web: q" once it worked; a failed call keeps its words.
        if (settled && ranFine(step) && step.narration && !step.modelTitle) {
            const doneKey = `tool.${bare}.done` as MessageKey;
            for (const said of presentForms(present)) {
                if (step.narration === said) return t(doneKey);
                if (step.narration.startsWith(`${said}: `)) {
                    const detail = markStrayDirection(step.narration.slice(said.length + 2));
                    return t.bare('live.toolAction', { action: t(doneKey), detail: compactDetail(detail) });
                }
            }
        }
    }
    // GAIA's own plain title for a command, in the chosen language; a model's own title stays as written.
    if (bare === 'run_shell_command' && step.narration && !step.modelTitle) {
        const titled = localizeCommandTitle(t, step.narration, settled && !step.active && ranFine(step));
        if (titled) return titled;
    }
    const saved = finishedMemoryRow(step, bare, t);
    if (saved) return saved;
    return step.narration ? localizeNarration(t, compactNarration(markStrayDirection(step.narration))) : toolFallbackLabel(step, t);
}

/** A finished call that worked: its row can say what it did, in the past tense. */
function ranFine(step: AgentStep): boolean {
    return step.success === true || (step.success == null && !!step.result);
}

/** A tool's present-tense label as GAIA's UI writes it, and as the backend may ("Searching the web"). */
function presentForms(present: string): string[] {
    return [present, ...Object.entries(TOOL_ACTION_ALIASES).filter(([, key]) => tEn(key) === present).map(([said]) => said)];
}

/** What a call that never ran would have done, in plain words ("Running command: ls -la", "Listing files in src"); none for a bare tool label. */
function notRunTitle(step: AgentStep, bare: string | undefined, t: Translate): string | undefined {
    if (!step.narration) return undefined;
    if (bare && isMessageKey(`tool.${bare}.active`) && step.narration === tEn(`tool.${bare}.active` as MessageKey)) return undefined;
    if (bare === 'run_shell_command' && !step.modelTitle) {
        const titled = localizeCommandTitle(t, step.narration);
        if (titled) return titled;
    }
    return localizeNarration(t, compactNarration(markStrayDirection(step.narration)));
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
                && (step.active || prevTool.success === step.success)) {
                result[j] = { ...step, id: prevTool.id, count: (prevTool.count ?? 1) + 1, autoApproved: step.autoApproved ?? prevTool.autoApproved };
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

/** A call with no outcome once the turn ended was cut short (Stop, timeout). */
function cutShort(calls: AgentStep[]): boolean {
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

export const isStageList = (s: AgentStep) => s.type === 'plan' && !!s.stageStatuses?.length && !!s.planSteps?.length;

/** The tool whose lists are the stages; never a step of its own. */
const PLAN_TOOL = 'update_plan';

/** A list of one stage says nothing a single line doesn't. */
const MIN_STAGES = 2;

const isStageWork = (s: AgentStep) => s.type === 'tool' && s.tool !== PLAN_TOOL;

const stageTexts = (list: AgentStep) =>
    list.planNarrations?.length === list.planSteps!.length ? list.planNarrations! : list.planSteps!;

const stageKey = (text: string) => text.trim().toLowerCase();

/** The stage a list has under way: the one in progress, else the first not done, else its last. */
function stageUnderWay(marks: StageStatus[]): number {
    const at = marks.indexOf('in_progress');
    const next = at >= 0 ? at : marks.findIndex((m) => m !== 'completed');
    return next >= 0 ? next : marks.length - 1;
}

/** The model's stages (its latest list), each with the steps taken while it was the one in progress. */
export interface StageView {
    texts: string[];
    statuses: PlanItemStatus[];
    segments: AgentStep[][];
    /** Whether each stage's segment contains a turn-ending error or policy alert. */
    failed: boolean[];
    /** The stage the latest steps fall under: the one in progress, else the first not done. */
    current: number;
    /** Steps taken under a stage the model dropped when it changed its plan. */
    earlier: AgentStep[];
    /** Whether those steps hit a turn-ending error. */
    earlierFailed: boolean;
}

/**
 * The checklist a turn shows, or null when it shows none: no stage list, a list of
 * one stage, or a finished turn that did no work under its stages (a plan, then a
 * direct answer). Steps fall under the stage in progress when they ran; after a
 * replan, work under a stage the new list kept by name stays with it, and work under
 * a dropped stage goes to `earlier`.
 */
export function stagesOf(steps: AgentStep[], running: boolean, stoppedShort: boolean): StageView | null {
    const latest = [...steps].reverse().find(isStageList);
    if (!latest) return null;
    const texts = stageTexts(latest);
    if (texts.length < MIN_STAGES) return null;
    const keys = texts.map(stageKey);
    // Where the steps after a list land: by place in the latest list, else by the stage's name, else earlier (-1).
    const placeOf = (list: AgentStep): number => {
        const at = stageUnderWay(list.stageStatuses!);
        const own = stageTexts(list);
        if (own.length === texts.length && own.every((text, i) => stageKey(text) === keys[i])) return Math.min(at, texts.length - 1);
        return own[at] === undefined ? -1 : keys.indexOf(stageKey(own[at]));
    };
    const segments: AgentStep[][] = texts.map(() => []);
    const earlier: AgentStep[] = [];
    // Steps before the first list belong to the stage it opened with.
    let home = placeOf(steps.find(isStageList)!);
    for (const step of steps) {
        if (isStageList(step)) {
            home = placeOf(step);
            continue;
        }
        (home < 0 ? earlier : segments[home]).push(step);
    }
    if (!running && !segments.some((segment) => segment.some(isStageWork)) && !earlier.some(isStageWork)) return null;
    const failedIn = (segment: AgentStep[]) => consolidateSteps(segment, false).some(isTurnError);
    const failed = segments.map(failedIn);
    const earlierFailed = failedIn(earlier);
    const worked = segments.map((segment) => segment.some(isStageWork));
    const cut = stoppedShort || failed.some(Boolean) || (!running && cutShort(steps.filter((s) => s.type === 'tool')));
    const lists = steps.filter(isStageList);
    const neverTicked = lists.length === 1 && !lists[0].stageStatuses!.includes('completed');
    return {
        texts,
        statuses: stageItemStatuses(latest.stageStatuses!, running, cut, failed, worked, neverTicked),
        segments,
        failed,
        current: placeOf(latest),
        earlier,
        earlierFailed,
    };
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

/**
 * The one line a folded turn shows: what it did, in order, then how many calls failed.
 * On a turn that went on and `answered`, a call that failed is said calmly ("1 didn't work",
 * "Tried searching web 3 times"); the row itself still says it failed.
 */
export function stepsSummary(rows: ActivityRow[], t: Translate = tEn, answered = false): string {
    // Written once per language, so a bracketed locale brackets the whole line, not each piece.
    return t.compose((sayIn) => summaryIn(rows, sayIn, answered));
}

/** Tools whose count names things ("Read 3 web pages"), so calls on the same thing count once. */
const TARGET_COUNTED_TOOLS = new Set([
    'fetch_page', 'fetch_webpage', 'read_file', 'write_file', 'edit_file', 'list_directory', 'browse_directory',
    'tree', 'get_file_info', 'file_info', 'query_specific_file', 'index_document', 'read_email', 'analyze_image',
    'answer_question_about_image', 'download_file', 'browser_open',
]);

/** "searching web": a tool's action in the middle of a sentence. */
function actionRef(tool: string | undefined, meta: ToolMeta): MessageRef {
    const bare = (tool ?? '').slice((tool ?? '').lastIndexOf('/') + 1);
    return isMessageKey(`tool.${bare}.action`) ? ref(`tool.${bare}.action` as MessageKey) : meta.activeLabel;
}

/** "Ran 3 commands" where a step has a counted phrase, else "Checked this PC 2 times". */
function countedPhrase(label: MessageRef, n: number, sayIn: Say): string {
    const done = /^tool\.(.+)\.done$/.exec(label.ref)?.[1];
    const counted = done && `tool.${done}.count.other`;
    if (counted && isMessageKey(counted)) return sayIn(counted, { n });
    return sayIn('activity.summary.times.other', { text: sayIn(label.ref, label.params), n });
}

function summaryIn(rows: ActivityRow[], sayIn: Say, answered = false): string {
    const kinds: { label: MessageRef; failedLabel?: MessageRef; id: string; count: number; failures: number; targets?: Set<string> }[] = [];
    for (const row of rows) {
        let label: MessageRef;
        let failedLabel: MessageRef | undefined;
        let counted = false;
        if (row.type === 'tool' && row.timedOut) label = ref('activity.timedOut');
        else if (row.type === 'tool' && row.autoDeclined) label = ref('activity.autoDeclined');
        else if (row.type === 'tool' && row.skipped) label = ref('tool.notSaved');
        else if (row.type === 'tool' && row.declined) label = ref('activity.youDeclined');
        else if (row.type === 'tool' && row.refused) label = ref('activity.gaiaRefused');
        else if (row.type === 'tool') {
            const skill = skillName(row);
            const meta = getToolMeta(row.tool, row);
            // Git's read tools (log, status, diff…) are one kind of looking: "Checked git", not "Used git log, used git status".
            const gitLook = !skill && /^git_/.test((row.tool ?? '').slice((row.tool ?? '').lastIndexOf('/') + 1));
            label = skill ? ref('activity.usedSkill', { name: skill }) : gitLook ? ref('activity.checkedGit') : meta.label;
            failedLabel = skill ? ref('activity.skillFailed', { name: skill })
                : answered ? ref('activity.summaryTried', { label: actionRef(row.tool, meta) })
                : ref('tool.failed', { label: meta.activeLabel });
            counted = !skill && !gitLook && TARGET_COUNTED_TOOLS.has((row.tool ?? '').slice((row.tool ?? '').lastIndexOf('/') + 1));
        }
        else if (row.type === 'policy_alert') label = ref('activity.blocked');
        else if (row.type === 'error') label = ref('activity.hitError');
        else if (row.type === 'plan') label = ref('activity.madePlan');
        else continue;
        // "Checked git" is said once however many looks it took.
        const n = label.ref === 'activity.checkedGit' ? 0 : row.count ?? 1;
        const failures = row.type === 'tool' && row.success === false && !declinedCall(row) && !row.timedOut ? n : 0;
        const id = `${label.ref}:${JSON.stringify(label.params ?? {})}`;
        // The same page read four times is one page: what it was read for is in the row.
        const target = counted ? (row.narration ?? row.detail ?? `#${row.id}`) : undefined;
        const seen = kinds.find((k) => k.id === id);
        if (seen) {
            seen.count += n;
            seen.failures += failures;
            if (target) seen.targets?.add(target);
        }
        else kinds.push({ label, failedLabel, id, count: Math.max(n, 1), failures, targets: target ? new Set([target]) : undefined });
    }
    // "Saved 1 thing to memory, 1 failed" would claim it saved; a kind that only failed says so in its own words.
    const allFailed = (k: (typeof kinds)[number]) => !!k.failedLabel && k.failures === k.count;
    const failed = kinds.reduce((n, k) => n + (allFailed(k) ? 0 : k.failures), 0);
    const lower = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);
    if (kinds.length === 0) return sayIn('activity.thoughtThrough');
    const phrase = (k: (typeof kinds)[number]): string => {
        const label = allFailed(k) ? k.failedLabel! : k.label;
        const things = k.targets?.size ?? k.count;
        if (things >= k.count) return countedPhrase(label, k.count, sayIn);
        // "Read web page 4 times", not "Read 4 web pages", when it was one page.
        if (things === 1) return sayIn('activity.summary.times.other', { text: sayIn(label.ref, label.params), n: k.count });
        return countedPhrase(label, things, sayIn);
    };
    const parts = kinds.slice(0, SUMMARY_KINDS).map((k, i) => {
        const text = phrase(k);
        return i === 0 ? text : lower(text);
    });
    const list = parts.join(sayIn('activity.summarySep'));
    const rest = kinds.length - parts.length;
    const said = rest > 0 ? sayIn('activity.summaryMore', { list, n: rest }) : list;
    // "Ran 3 commands" alone would hide that one of them failed.
    if (failed === 0) return said;
    return `${said}${sayIn('activity.summarySep')}${sayIn(answered ? 'activity.summaryUnworked.other' : 'activity.summaryFailed.other', { n: failed })}`;
}

/** The rows a finished stretch of steps shows, as the component draws them. */
function doneRows(rows: ActivityRow[]): ActivityRow[] {
    return foldThoughts(rows.filter((r) => shownWhenDone(r) || isWarning(r) || isKept(r)));
}

/** Every row a finished turn draws, notes left out. */
function allDoneRows(timeline: TimelineItem[]): ActivityRow[] {
    return timeline.flatMap((item) => (item.kind === 'steps' ? doneRows(item.rows) : []));
}

/**
 * Whether a finished turn folds behind its one summary line. A turn that hit an
 * error stays open so the user sees what happened, and so do steps shown `flat`
 * (an opened stage); a turn of one line has nothing to fold. A stopped turn folds like any other.
 */
export function foldsWhenDone(timeline: TimelineItem[], flat = false): boolean {
    if (flat) return false;
    const rows = allDoneRows(timeline);
    if (rows.some(isTurnError)) return false;
    return rows.length + timeline.filter((item) => item.kind === 'note').length >= 2;
}

function declinedCall(r: ActivityRow): boolean {
    return r.type === 'tool' && !!(r.declined || r.refused || r.autoDeclined || r.skipped);
}

/**
 * Where a turn's final icon shows: on the row of the thought that led to the
 * answer, or, once the turn is done and folded, on its summary line. Nowhere
 * when the turn ended on something else.
 */
export function finalGlyphSpot(rows: ActivityRow[], timeline: TimelineItem[], running: boolean, flat = false): { rowId?: number; summary?: boolean } {
    const last = [...rows].reverse().find((r) => r.type === 'thinking' || r.type === 'tool');
    if (!last || last.type !== 'thinking') return {};
    if (running) return { rowId: last.id };
    const item = timeline[timeline.length - 1];
    if (!item || item.kind !== 'steps') return {};
    const visible = doneRows(item.rows);
    const end = visible[visible.length - 1];
    if (!end || end.type !== 'thinking') return {};
    const all = allDoneRows(timeline);
    if (all.some(isTurnError)) return {};
    if (!foldsWhenDone(timeline, flat)) return { rowId: end.id };
    return all.some(declinedCall) ? {} : { summary: true };
}

/** The steps with the model's stage lists left out: those are the checklist, never a step. */
export function withoutStageLists(steps: AgentStep[]): AgentStep[] {
    return steps.some(isStageList) ? steps.filter((s) => !isStageList(s)) : steps;
}

/** Where a finished turn's final icon goes, staged or not; the timeline and the message share this one answer. */
function finishedGlyphSpot(steps: AgentStep[], answer = ''): { rowId?: number; summary?: boolean } {
    const rows = consolidateSteps(withoutStageLists(steps), false);
    return finalGlyphSpot(rows, toTimeline(rows, answer), false);
}

/** Whether a finished turn's timeline shows its final icon, so no line of its own is needed. */
export function timelineShowsFinalGlyph(steps: AgentStep[], answer = ''): boolean {
    const spot = finishedGlyphSpot(steps, answer);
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
    return row.type === 'status' && row.success === false;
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
    /** What the eyes show while the model works between steps: reading, searching, waiting on the user. */
    livePhase?: EyesPhase;
    /** Whether a step is running right now. */
    isActive: boolean;
    /** Whether the turn is still in flight, between steps included. */
    running?: boolean;
    /** The turn is blocked on the user (an approval or a question), so nothing is running. */
    awaitingUser?: boolean;
    /** What the model is doing between steps; drawn at the end of the timeline while no row is live. */
    liveLine?: React.ReactNode;
    /** The model is still working on this turn, so between steps the line names what it is doing. */
    modelWorking?: boolean;
    /** This turn may show GAIA's mood (streaming, or the chat's latest answer): its last step plays it. */
    moodHost?: boolean;
    /** What GAIA's eyes settle on for this reply, shown where the thought that led to it is. */
    finalGlyph?: EyesGlyph;
    /** What the running call's own model calls are doing (page progress, a server restart); shown on its row. */
    toolStatus?: string | null;
    /** The turn's answer, so a note it repeats is not shown twice. */
    answer?: string;
    /** How long the turn took; its folded line ends with it ("· 2m 10s"). */
    workedMs?: number;
    /** The turn was stopped, cut off or failed: its stages show where it stopped. It still folds like any finished turn. */
    keepOpen?: boolean;
    /** When the turn began, for the live line's clock; steps replayed after a chat switch carry the replay's time. */
    startedAt?: number;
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

/** A turn's steps: under the model's stages when it listed them, else as one run. */
export function AgentActivity(props: AgentActivityProps) {
    const { steps, isActive, running = isActive, keepOpen = false } = props;
    const stages = useMemo(() => stagesOf(steps, running, keepOpen), [steps, running, keepOpen]);
    // A stage list the turn doesn't draw is not a step either.
    const plain = useMemo(() => (stages ? null : withoutStageLists(steps)), [stages, steps]);
    // While the turn runs, its live line keeps one place under the stages, so the eyes never move or remount.
    const liveSteps = plain ?? (running ? stages!.segments[stages!.current] : null);
    return (
        <>
            {stages && <StageList key="stages" {...props} running={running} stages={stages} />}
            {liveSteps && (
                <StepsActivity
                    key="steps"
                    {...props}
                    steps={liveSteps}
                    startedAt={props.startedAt ?? steps[0]?.timestamp}
                    staged={!!stages}
                />
            )}
        </>
    );
}

/** What a stage has to show once opened: its notes and the steps it took. */
function stageHasRows(segment: AgentStep[], answer?: string): boolean {
    return toTimeline(consolidateSteps(segment, false), answer).some((item) => item.kind === 'note' || doneRows(item.rows).length > 0);
}

/** Most stages the checklist shows at once; the model is asked for two to five. */
const MAX_SHOWN_STAGES = 5;

/** The key the stage dropped by a replan toggles under; real stages use their index. */
const EARLIER_STAGE = -1;

/** A stage as the checklist marks it: the turn waiting on the user shows on the stage under way. */
type StageMark = PlanItemStatus | 'waiting';

/** What never hides behind a folded line: errors, blocks, warnings, and the download an image step asked for. */
function FoldedAlerts({ rows }: { rows: ActivityRow[] }) {
    return (
        <>
            {rows.filter((r) => isTurnError(r) || (isWarning(r) && !isAutoApprovalNotice(r))).map((r) =>
                r.type === 'error' ? <FlowError key={r.id} step={r} />
                : r.type === 'policy_alert' ? <FlowPolicyAlert key={r.id} step={r} />
                : <FlowWarning key={r.id} step={r} />)}
            {rows.some(needsVision) && <VisionOffer />}
        </>
    );
}

/**
 * The stages as a checklist. Each finished stage opens to the steps taken for it;
 * the one under way has its steps on the live line below. A finished turn folds to one line.
 */
function StageList({ steps, stages, running, awaitingUser = false, moodHost = false, finalGlyph = 'brain', answer, workedMs, keepOpen = false }: AgentActivityProps & { running: boolean; stages: StageView }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    const [allShown, setAllShown] = useState(false);
    const [toggled, setToggled] = useState<Set<number>>(() => new Set());
    const listId = useId();
    const rows = useMemo(() => consolidateSteps(withoutStageLists(steps), running), [steps, running]);
    const shown = useMemo(() => stages.segments.map((segment) => stageHasRows(segment, answer)), [stages, answer]);
    const earlierShown = useMemo(() => stageHasRows(stages.earlier, answer), [stages, answer]);
    // The same answer the message asks, so GAIA's icon shows in one place only.
    const spot = useMemo(() => (running ? {} : finishedGlyphSpot(steps, answer)), [steps, answer, running]);
    const failed = stages.failed;
    // A finished turn folds to one line, stopped or not; its errors stay in view under it.
    const folds = !running;
    const endStage = stages.current;
    // A stage that failed shows why; the one a stopped turn reached shows how far it got.
    const startsOpen = (i: number) => (i === EARLIER_STAGE ? stages.earlierFailed : failed[i] || stages.statuses[i] === 'stopped');
    const isOpen = (i: number) => toggled.has(i) !== startsOpen(i);
    const toggle = (i: number) => setToggled((prev) => {
        const next = new Set(prev);
        if (next.has(i)) next.delete(i);
        else next.add(i);
        return next;
    });
    // A long list shows a window around the stage under way; a failed stage always shows.
    const count = stages.texts.length;
    const start = Math.max(0, Math.min(endStage - 1, count - MAX_SHOWN_STAGES));
    const inView = (i: number) => allShown || count <= MAX_SHOWN_STAGES || (i >= start && i < start + MAX_SHOWN_STAGES) || failed[i];
    const hiddenBefore = stages.texts.filter((_, i) => i < start && !inView(i)).length;
    const hiddenAfter = stages.texts.filter((_, i) => i >= start && !inView(i)).length;
    const more = (n: number, key: string) => n > 0 && (
        <li key={key} className="flow-stage more">
            <button type="button" className="flow-stage-head" onClick={() => setAllShown(true)}>
                <span className="flow-stage-text">{t.plural('activity.stagesHidden', n)}</span>
            </button>
        </li>
    );

    const markOf = (i: number): StageMark => {
        const status = stages.statuses[i];
        return running && awaitingUser && status === 'running' ? 'waiting' : status;
    };

    const renderStage = (i: number, text: string, status: StageMark, segment: AgentStep[], hasRows: boolean) => {
        // The stage under way shows its steps on the live line instead.
        const opens = hasRows && !(running && i === endStage);
        const stageOpen = opens && isOpen(i);
        const stepsId = `${listId}-${i}`;
        const endsTurn = !running && i === endStage;
        const head = (
            <>
                {/* Keyed by status, so a stage being ticked off plays its change. */}
                <span key={status} role="img" className="flow-stage-icon" aria-label={t.bare(status === 'waiting' ? 'activity.waiting' : PLAN_STATUS_LABEL[status])}>
                    <StageIcon status={status} />
                </span>
                <span className="flow-stage-text" dir="auto">{text}</span>
                {opens && <ChevronRight size={12} className={`flow-tool-chevron ${stageOpen ? 'expanded' : ''}`} />}
            </>
        );
        return (
            <li key={i} className={`flow-stage ${status}${i === EARLIER_STAGE ? ' earlier' : ''}`}>
                {opens ? (
                    <button type="button" className="flow-stage-head" aria-expanded={stageOpen} aria-controls={stepsId} onClick={() => toggle(i)}>
                        {head}
                    </button>
                ) : (
                    <div className="flow-stage-head">{head}</div>
                )}
                {stageOpen && (
                    <div className="flow-stage-steps" id={stepsId}>
                        <StepsActivity
                            steps={segment}
                            isActive={false}
                            running={false}
                            flat
                            keepOpen={keepOpen}
                            answer={answer}
                            moodHost={moodHost && endsTurn}
                            finalGlyph={endsTurn && spot.rowId !== undefined ? finalGlyph : 'brain'}
                        />
                    </div>
                )}
            </li>
        );
    };

    return (
        <MoodHostContext.Provider value={moodHost}>
        <div className={`agent-activity ${running ? 'active' : 'done'} staged ${folds && !open ? 'folded' : 'open'}`}>
            {folds && (
                <TurnSummary
                    rows={rows}
                    open={open}
                    controls={listId}
                    workedMs={workedMs}
                    glyph={spot.summary && finalGlyph !== 'brain' ? finalGlyph : undefined}
                    hostsMood={!open && moodHost}
                    answered={!keepOpen}
                    stopped={keepOpen}
                    onToggle={() => setOpen((o) => !o)}
                />
            )}
            {/* An error or warning never hides behind the line, nor does the download an image step asked for. */}
            {folds && !open && <FoldedAlerts rows={rows} />}
            {(!folds || open) && (
                <ol className="flow-stages" id={listId} aria-label={t('activity.plan')}>
                    {earlierShown && renderStage(EARLIER_STAGE, t('activity.stagesEarlier'), stages.earlierFailed ? 'failed' : 'done', stages.earlier, true)}
                    {more(hiddenBefore, 'more-before')}
                    {stages.texts.map((text, i) => inView(i) && renderStage(i, text, markOf(i), stages.segments[i], shown[i]))}
                    {more(hiddenAfter, 'more-after')}
                </ol>
            )}
        </div>
        </MoodHostContext.Provider>
    );
}

/** A stage's mark: ticked, under way, waiting on the user, stopped short or not started. */
function StageIcon({ status }: { status: StageMark }) {
    if (status === 'done') return <CheckCircle2 size={14} className="plan-icon-done" />;
    if (status === 'running') return <CircleDot size={14} className="stage-icon-running" />;
    if (status === 'waiting') return <Hourglass size={14} className="stage-icon-waiting" />;
    if (status === 'failed') return <AlertCircle size={14} className="plan-icon-failed" />;
    if (status === 'stopped') return <CircleStop size={14} className="plan-icon-stopped" />;
    return <Circle size={14} className="plan-icon-pending" />;
}

function StepsActivity({ steps, isActive, running = isActive, awaitingUser = false, liveLine, modelWorking: workingProp, moodHost = false, finalGlyph = 'brain', toolStatus = null, answer, workedMs, keepOpen = false, livePhase = 'think', flat = false, startedAt, staged = false }: AgentActivityProps & {
    /** A stage the user opened: its steps show at once, with no line to fold behind. */
    flat?: boolean;
    /** The steps of the stage under way, under the checklist: the list already sums up what came before. */
    staged?: boolean;
}) {
    const t = useT();
    const modelWorking = workingProp ?? isActive;
    // Each run of steps between the model's own words sits behind its own line; saved chats reopen folded.
    const [openGroups, setOpenGroups] = useState<Set<number>>(new Set());
    // The live line is one line for the whole turn, so the card the user opened stays open as a stage is ticked off.
    const [liveOpen, setLiveOpen] = useState(false);
    const [earlierOpen, setEarlierOpen] = useState(false);
    const cardIdBase = useId();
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
    // A pause between two steps is usually a blink; the line only says so once it lasts.
    const pausing = running && modelWorking && !liveRow && !!liveLine;
    const pauseHeld = useHeld(pausing, PAUSE_SHOWN_MS);
    // Until the turn ends the eyes keep going, through the model's words too: they can't yet tell a note from the answer.
    const eyesOn = running && !liveRow;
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

    const renderRow = (step: ActivityRow, autoNote?: ActivityRow) => {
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
                    autoNote={autoNote}
                    onToggle={() => toggleTool(step.id)}
                />
            );
        }
        if (step.type === 'plan') {
            // While the turn runs, the live checklist below stands in for it.
            return step === livePlan ? null : <PlanChecklist key={step.id} step={step} />;
        }
        if (step.type === 'status') return step.kept ? <FlowDone key={step.id} step={step} /> : <FlowWarning key={step.id} step={step} />;
        if (step.type === 'error') return <FlowError key={step.id} step={step} />;
        if (step.type === 'policy_alert') return <FlowPolicyAlert key={step.id} step={step} />;
        return null;
    };

    // A call GAIA ran without asking carries its note inside, so the card keeps one row per step.
    const cardRows = (rows: ActivityRow[]) => {
        const notes = new Map<number, ActivityRow>();
        rows.forEach((row, i) => {
            if (!isAutoApprovalNotice(row)) return;
            const call = [rows[i - 1], rows[i + 1]].find((r) => r?.type === 'tool' && !notes.has(r.id));
            if (call) notes.set(call.id, row);
        });
        const carried = new Set([...notes.values()]);
        return rows.filter((row) => !carried.has(row)).map((row) => renderRow(row, notes.get(row.id)));
    };

    // With no step yet, a turn that is only writing its answer keeps the plain line, where GAIA's mood plays out.
    if (displaySteps.length === 0 && !pausing) {
        return liveLine ? <div className="agent-activity active"><div className="flow-live-line">{liveLine}</div></div> : null;
    }

    const visibleRows = (rows: ActivityRow[]) =>
        foldThoughts(rows.filter((r) => (shownWhenDone(r) || isWarning(r) || isKept(r)) && !isPlanShownLive(r, livePlan)));
    const spot = finalGlyphSpot(displaySteps, timeline, running, flat);
    const lastItem = timeline[timeline.length - 1];
    const stepGroups = timeline.flatMap((item) => (item.kind === 'steps' ? [item] : []));
    const toggleGroup = (id: number) => setOpenGroups((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
    });
    // The model's words split the turn into runs of steps, as a person would tell it.
    const groups = stepGroups.map((item) => {
        const rows = visibleRows(item.rows);
        // Only the run still growing is live; the ones before it are done.
        const live = running && item === lastItem;
        // A run that failed, or a turn stopped short, has no line to fold behind: its steps stay in view.
        const folds = !flat && !live && !rows.some(isTurnError) && rows.length >= 2;
        const cardOpen = !(live || folds) || (live ? liveOpen : openGroups.has(item.id));
        return { item, rows, live, folds, cardOpen };
    });
    // Earlier words and their steps fold behind one line so a long turn stays short:
    // all of it once the turn is done, and while it runs, all but the newest words and what follows them.
    const lastNote = timeline.map((item) => item.kind).lastIndexOf('note');
    const foldEnd = lastNote < 0 ? 0 : running ? lastNote : timeline.length;
    const earlier = timeline.slice(0, foldEnd);
    const earlierRows = groups.filter((g) => earlier.includes(g.item)).flatMap((g) => g.rows);
    // A failed turn keeps its steps in view; a lone run before the first words folds on its own line.
    const foldsEarlier = !flat && earlier.some((item) => item.kind === 'note') && earlierRows.length > 0 && !earlierRows.some(isTurnError);
    const hidden = (g: (typeof groups)[number]) => foldsEarlier && !earlierOpen && earlier.includes(g.item);
    // Under the checklist the stage under way needs no second summary line: what came before opens with the live card.
    const earlierInCard = staged && running && !flat && lastItem?.kind === 'steps' && earlierRows.length > 0 && !earlierRows.some(isTurnError);
    // Calls the user can see right now; a folded run has nothing to sift.
    const openCalls = groups.filter((g) => g.cardOpen && !hidden(g)).flatMap((g) => g.rows).filter((r) => r.type === 'tool').length;
    // Between steps the line says what the model is doing, so there is never a second live line.
    const between = pausing && pauseHeld ? liveLine : undefined;
    const anyOpen = groups.some((g) => g.cardOpen && !hidden(g));
    // A merged row stands for each identical call in it; the one still running isn't done.
    const doneSteps = groups.flatMap((g) => g.rows).filter((r) => r.type === 'tool').reduce((n, r) => n + (r.count ?? 1) - (r.active ? 1 : 0), 0);

    const renderGroup = ({ item, rows, live, folds, cardOpen }: (typeof groups)[number]) => {
        const cardId = `${cardIdBase}-${item.id}`;
        const open = live ? liveOpen : openGroups.has(item.id);
        const hosts = !open && hostId !== undefined && rows.some((r) => r.id === hostId || r.thought?.id === hostId);
        return (
            // The live run keeps one key as the turn moves on, so its line, and its eyes, never remount.
            <div key={live ? 'live-group' : `group-${item.id}`} className="flow-group">
                {live && (
                    <LiveRow
                        rows={rows}
                        now={now}
                        awaitingUser={awaitingUser}
                        status={toolStatus}
                        open={open}
                        controls={cardId}
                        host={hosts}
                        between={between}
                        pausing={eyesOn}
                        pausePhase={livePhase}
                        startedAt={startedAt}
                        writing={running && workingProp === false && !liveRow}
                        doneSteps={doneSteps}
                        onToggle={() => {
                            // The run keeps the choice once it is no longer live.
                            if (openGroups.has(item.id) === liveOpen) toggleGroup(item.id);
                            setLiveOpen(!liveOpen);
                        }}
                    />
                )}
                {folds && (
                    <TurnSummary
                        rows={rows}
                        open={open}
                        controls={cardId}
                        workedMs={stepGroups.length === 1 && !foldsEarlier ? workedMs : undefined}
                        glyph={item === stepGroups[stepGroups.length - 1] && spot.summary && finalGlyph !== 'brain' ? finalGlyph : undefined}
                        hostsMood={hosts}
                        answered={!running && !keepOpen}
                        stopped={!running && keepOpen && item === stepGroups[stepGroups.length - 1]}
                        onToggle={() => toggleGroup(item.id)}
                    />
                )}
                {/* One finished step needs no box around it: it reads as a quiet line between the words. */}
                {/* The live line above already wears the eyes, so the steps in its card keep still. */}
                {cardOpen && (
                    <EyesOnLine.Provider value={live}>
                        <div className={`flow-card${!live && rows.length === 1 ? ' lone' : ''}`} id={cardId}>
                            {live && earlierInCard && earlier.map((prior) => (prior.kind === 'note'
                                ? <FlowNote key={`note-${prior.row.id}`} text={prior.row.detail ?? ''} />
                                : cardRows(visibleRows(prior.rows).filter(keep))))}
                            {cardRows(rows.filter(keep))}
                        </div>
                    </EyesOnLine.Provider>
                )}
                {/* An error or warning never hides behind the line; the note on a call GAIA ran without asking goes with the call. */}
                {!cardOpen && <FoldedAlerts rows={rows} />}
            </div>
        );
    };

    const renderItem = (item: TimelineItem) => {
        if (item.kind === 'note') return <FlowNote key={`note-${item.row.id}`} text={item.row.detail ?? ''} />;
        const group = groups.find((g) => g.item === item);
        // A finished run with nothing to show draws nothing, not an empty box.
        return group && (group.live || group.rows.length > 0) ? renderGroup(group) : null;
    };

    return (
        <MoodHostContext.Provider value={hostId !== undefined}>
        <div className={`agent-activity ${running ? 'active' : 'done'} ${anyOpen ? 'open' : 'folded'}`}>
            {foldsEarlier && !earlierInCard && (
                <TurnSummary
                    rows={earlierRows}
                    open={earlierOpen}
                    controls={`${cardIdBase}-earlier`}
                    workedMs={running ? undefined : workedMs}
                    glyph={!running && !earlierOpen && spot.summary && finalGlyph !== 'brain' ? finalGlyph : undefined}
                    hostsMood={!earlierOpen && hostId !== undefined && earlierRows.some((r) => r.id === hostId || r.thought?.id === hostId)}
                    answered={!running && !keepOpen}
                    stopped={!running && keepOpen}
                    onToggle={() => setEarlierOpen((o) => !o)}
                />
            )}
            {foldsEarlier && !earlierInCard && earlierOpen && <div className="flow-earlier" id={`${cardIdBase}-earlier`}>{earlier.map(renderItem)}</div>}
            {/* An error or warning never hides behind the line. */}
            {(earlierInCard ? !liveOpen : foldsEarlier && !earlierOpen) && <FoldedAlerts rows={earlierRows} />}
            {[
                ...(foldsEarlier || earlierInCard ? timeline.slice(foldEnd) : timeline).map(renderItem),
                // Before the first step, or after the model's words, the line the next run will grow from.
                running && modelWorking && liveLine && lastItem?.kind !== 'steps' && (
                    <div key="live-group" className="flow-group">
                        <LiveRow rows={[]} now={now} awaitingUser={awaitingUser} status={toolStatus} open={false} controls="" host={false} between={liveLine} pausing pausePhase={livePhase} startedAt={startedAt} onToggle={() => {}} />
                    </div>
                ),
            ]}

            {livePlan && <PlanChecklist step={livePlan} />}

            {/* Filter: after the steps, and only once there are enough open calls to sift */}
            {!running && !flat && openCalls >= FILTER_MIN_TOOL_ROWS && (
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

/** The note GAIA adds after a call it ran without asking; it belongs to that call. */
function isAutoApprovalNotice(row: ActivityRow): boolean {
    return row.type === 'status' && row.success === false
        && /^(?:Full access|Accept edits) is on, so GAIA didn't ask first\./.test(row.label);
}

/** The one line a finished turn folds to: what it did, then, quieter, how long it took. */
function TurnSummary({ rows, open, controls, workedMs, glyph, hostsMood, answered = false, stopped = false, onToggle }: {
    rows: ActivityRow[];
    /** The turn went on and answered, so a failed call is said calmly. */
    answered?: boolean;
    /** The turn ended short here, so no check claims these steps finished. */
    stopped?: boolean;
    open: boolean;
    controls: string;
    workedMs?: number;
    /** GAIA's settled icon for the reply, when it lands on this line. */
    glyph?: EyesGlyph;
    /** The step playing GAIA's mood is folded away, so this line plays it. */
    hostsMood: boolean;
    onToggle: () => void;
}) {
    const t = useT();
    return (
        <button type="button" className="flow-steps-summary" onClick={onToggle} aria-expanded={open} aria-controls={controls}>
            {/* GAIA's mood or her reaction to the reply, else how the steps went. */}
            {glyph || hostsMood
                ? <StepGlyph live={false} phase="think" settled={glyph ?? null} host={hostsMood} />
                : <SummaryMark rows={rows} stopped={stopped} />}
            <span className="flow-steps-text">{stepsSummary(rows, t, answered)}</span>
            {workedMs != null && workedMs >= 1000 && (
                <span className="flow-steps-time">· <bdi dir="ltr">{formatElapsed(workedMs / 1000)}</bdi></span>
            )}
            <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />
        </button>
    );
}

/** A folded line's mark: an error or a run where every call failed, a step the user declined, where it stopped, else a check. */
function SummaryMark({ rows, stopped }: { rows: ActivityRow[]; stopped: boolean }) {
    if (rows.some(isTurnError)) return <AlertCircle size={13} className="agent-icon-error" />;
    if (allCallsFailed(rows)) return <AlertCircle size={13} className="flow-tool-icon is-error" />;
    if (rows.some(declinedCall)) return <Ban size={13} className="flow-steps-done" />;
    if (stopped) return <CircleStop size={13} className="flow-steps-done" />;
    return <CheckCircle2 size={13} className="flow-steps-done" />;
}

/** While the turn runs, one line: what it is doing now and for how long, opening to the steps so far. */
function LiveRow({ rows, now, awaitingUser, status, open, controls, host, between, pausing = false, pausePhase = 'think', startedAt, writing = false, doneSteps = 0, onToggle }: {
    rows: ActivityRow[];
    now: number;
    awaitingUser: boolean;
    status: string | null;
    open: boolean;
    controls: string;
    host: boolean;
    /** What the model is doing while no step runs; it takes the line's place. */
    between?: React.ReactNode;
    /** No step runs but the model is still at work, so the eyes keep going. */
    pausing?: boolean;
    pausePhase?: EyesPhase;
    startedAt?: number;
    /** No step runs and the model's words are streaming in, so the line says it is writing, not thinking. */
    writing?: boolean;
    /** Steps the turn has finished, so a long stretch of "Thinking" still shows it is moving. */
    doneSteps?: number;
    onToggle: () => void;
}) {
    const t = useT();
    const steps = rows.filter((r) => r.type === 'tool' || r.type === 'thinking');
    const current = [...steps].reverse().find((r) => r.active) ?? steps[steps.length - 1];
    const waiting = !!current?.active && current.type === 'tool' && awaitingUser;
    let title: string;
    if (writing && !current?.active) title = t('activity.writing');
    else if (!current) title = t('activity.thinking');
    // The line's clock already counts, so the title never carries a second time.
    else if (current.type === 'thinking') title = t('activity.thinking');
    else if (waiting) title = t('activity.waiting');
    else if (current.active && status) title = localizeLiveStatus(t, status);
    else title = toolRowText(current, t, false);
    // The turn's clock: it keeps counting while GAIA waits on the user, and never restarts mid-turn.
    const from = startedAt ?? rows[0]?.timestamp;
    const ms = from != null ? now - from : 0;
    const Icon = current?.type === 'tool' ? getToolMeta(current.tool, current).icon : undefined;
    const call = !between && current?.type === 'tool' ? current : undefined;
    // A title the model wrote is one hover away from the command it stands for.
    const ran = call?.modelTitle ? stepInput(call) : undefined;
    const rowText = call ? toolRowText(call, t, false) : '';
    return (
        <div className="flow-live">
            <button
                type="button"
                className="flow-live-row"
                onClick={onToggle}
                aria-expanded={rows.length > 0 ? open : undefined}
                aria-controls={rows.length > 0 ? controls : undefined}
                title={ran ? markStrayDirection(ran) : call && title !== rowText ? rowText : undefined}
            >
                {/* One set of eyes for the whole run: they never leave the line between steps, so nothing blinks. */}
                {/* The eyes stay on this line for the whole turn, the card open or shut. */}
                <StepGlyph
                    live
                    phase={pausing ? pausePhase : waiting ? 'wait' : current?.type === 'tool' ? eyesPhase(toolRowText(current), false) : 'think'}
                    host={host}
                    settled={Icon ? <Icon size={13} className="flow-tool-icon" /> : 'brain'}
                />
                {/* Keyed by what runs, so the words fade over when the turn moves on. */}
                <span key={between ? 'between' : current?.id ?? 'start'} className="flow-live-title" dir="auto">
                    {between ? <InLiveRow.Provider value={{ clock: ms >= 1000 }}>{between}</InLiveRow.Provider> : <RowLine text={title} />}
                </span>
                <UnaskedMark mode={call?.autoApproved} />
                {doneSteps > 0 && <span className="flow-live-count">{t.plural('activity.stepsDone', doneSteps)}</span>}
                {ms >= 1000 && <bdi className="flow-tool-latency" dir="ltr">{formatElapsed(ms / 1000)}</bdi>}
                {rows.length > 0 && <ChevronRight size={12} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} />}
            </button>
            {/* While the card is shut, a running command's output shows under the turn's line. */}
            {!between && !open && current?.type === 'tool' && current.active && !waiting && <LiveOutput lines={current.liveOutput} />}
        </div>
    );
}

/** Set inside the live run's card: the line above it wears the eyes, so its steps keep still. */
const EyesOnLine = createContext(false);

/** Set inside a run's live line, whose own eyes (and clock, once it shows one) stand in for the pause's. */
export const InLiveRow = createContext<{ clock: boolean } | null>(null);

/** How long the model must sit between two steps before the line says what it is doing. */
const PAUSE_SHOWN_MS = 500;

/** True once `on` has held for `ms` without a break. */
function useHeld(on: boolean, ms: number): boolean {
    const [held, setHeld] = useState(false);
    useEffect(() => {
        if (!on) {
            setHeld(false);
            return;
        }
        const timer = setTimeout(() => setHeld(true), ms);
        return () => clearTimeout(timer);
    }, [on, ms]);
    return on && held;
}

/** The last lines a running command printed, under its row. */
function LiveOutput({ lines }: { lines?: string[] }) {
    const t = useT();
    if (!lines?.length) return null;
    return (
        <div className="flow-tool-live" role="group" aria-label={t('activity.liveOutput')}>
            {/* Output is left-to-right code, in an Arabic page too. */}
            <pre dir="ltr">
                {lines.map((line, i) => (
                    <div key={i} className="flow-tool-live-line">{line}</div>
                ))}
            </pre>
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
            {/* An English line the UI has no words for reads left to right, its full stop at the end. */}
            <span dir="auto">{localizeLiveStatus(t, step.label)}</span>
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
        // An English note in the Arabic UI keeps its full stop at its own end.
        <div className="flow-note md-content" dir="auto">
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
    const onLine = useContext(EyesOnLine);

    if (!text) return null;

    return (
        <div className={`flow-reasoning ${live ? 'live' : ''}`}>
            <button
                className="flow-reasoning-toggle"
                onClick={() => setOpen((o) => !o)}
                aria-expanded={open}
            >
                <StepGlyph live={live && !onLine} phase="think" settled={live ? 'brain' : settled} host={host} watchMood={onLine} />
                <span>{thoughtLabel(live, live ? now - step.timestamp : durationMs, t)}</span>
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
    /** The note that GAIA ran this call without asking; it shows when the step is opened. */
    autoNote?: ActivityRow;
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

function FlowToolCard({ step, isExpanded, onToggle, now, awaitingUser = false, status = null, thoughtMs, host = false, autoNote }: FlowToolCardProps) {
    const t = useT();
    const Icon = getToolMeta(step.tool, step).icon;
    const onLine = useContext(EyesOnLine);
    // A call held for the user's answer hasn't started, so it neither runs nor times.
    const waiting = !!step.active && awaitingUser;
    const live = !waiting && !!step.active && status ? localizeLiveStatus(t, status) : '';
    const line = waiting ? t('activity.waiting') : live || toolRowText(step, t);
    const count = step.count ?? 1;
    const notRun = (!!step.declined || !!step.timedOut || !!step.refused || !!step.autoDeclined || !!step.skipped) && !step.active;
    // A missing vision model is said by the offer under the row, not by a failure mark.
    const failed = step.success === false && !notRun && !step.needsModel;
    // A title the model wrote can say anything; what really ran is one hover away.
    const ran = step.modelTitle ? stepInput(step) : undefined;

    return (
        <div className={`flow-tool ${step.active ? 'active' : ''} ${failed ? 'error' : ''} ${notRun ? 'declined' : ''} ${SKILL_USE_TOOLS.has(step.tool ?? '') ? 'skill' : ''}`}>
            <button
                className="flow-tool-header"
                onClick={onToggle}
                aria-expanded={isExpanded}
                title={
                    ran ? markStrayDirection(ran)
                    : waiting || live ? toolRowText(step, t)
                    : step.narration && step.narration !== line ? markStrayDirection(step.narration) : undefined
                }
            >
                <div className="flow-tool-left">
                    <StepGlyph
                        live={!!step.active && !waiting && !onLine}
                        phase={waiting ? 'wait' : eyesPhase(toolRowText(step), false)}
                        host={host}
                        watchMood={onLine}
                        settled={notRun ? <Ban size={13} className="flow-tool-icon" /> : <Icon size={13} className="flow-tool-icon" />}
                    />
                    {/* A narration GAIA has no label for stays English; it truncates at its own end. */}
                    <span className="flow-tool-label" dir="auto"><RowLine text={line} /></span>
                    <UnaskedMark mode={step.autoApproved} />
                    {count > 1 && (
                        <span className="flow-tool-count" aria-label={t('activity.identicalCalls', { n: count })}>{t('activity.repeated.other', { n: count })}</span>
                    )}
                    {failed && <span className="flow-tool-failure">{t('activity.rowFailed')}</span>}
                </div>
                <div className="flow-tool-right">
                    {step.active && !waiting && <bdi className="flow-tool-latency" dir="ltr">{formatElapsed((now - step.timestamp) / 1000)}</bdi>}
                    <span className={`flow-tool-chevron ${isExpanded ? 'expanded' : ''}`}>
                        <ChevronRight size={12} />
                    </span>
                </div>
            </button>

            {step.active && !waiting && <LiveOutput lines={step.liveOutput} />}

            {step.needsModel === 'vision' && !step.active && <VisionOffer />}

            {isExpanded && <StepBody step={step} thoughtMs={thoughtMs} failed={failed} reason={failed && step.result ? failureText(step, t) : ''} autoNote={autoNote} />}
        </div>
    );
}

/** A shield on a row GAIA ran without asking, so the row says so before it is opened. */
function UnaskedMark({ mode }: { mode?: AgentStep['autoApproved'] }) {
    const t = useT();
    if (!mode) return null;
    const said = t(mode === 'accept_edits' ? 'activity.unasked.edits' : 'activity.unasked.full');
    return (
        <span role="img" className="flow-tool-unasked-mark" aria-label={said} title={said}>
            <ShieldAlert size={12} aria-hidden="true" />
        </span>
    );
}

/** What a step was asked, in plain text: the command, or its arguments' values. */
function stepInput(step: ActivityRow): string | undefined {
    if (step.commandOutput?.command) return step.commandOutput.command;
    if (!step.detail) return undefined;
    const isCommand = COMMAND_TOOLS.has((step.tool ?? '').slice((step.tool ?? '').lastIndexOf('/') + 1));
    // One line of args can't be split at every ", word:" without cutting a command that holds one.
    if (isCommand && !step.detail.includes('\n')) {
        const command = commandArg(step.detail);
        if (command) return command;
    }
    // The model's short reason is the row's title, never part of what ran.
    const all = splitArgs(step.detail);
    const rows = all.filter((r) => r.key !== 'description');
    const command = rows.find((r) => r.key === 'command' || (!r.key && rows.length === 1));
    if (command && isCommand) return command.value;
    if (rows.length === 0) return undefined;
    if (rows.length === 1) return rows[0].value;
    if (rows.length === all.length) return step.detail;
    return rows.map((r) => (r.key ? `${r.key}: ${r.value}` : r.value)).join(step.detail.includes('\n') ? '\n' : ', ');
}

/** An opened step: what it was asked, then what came back, and a quiet toggle for the rest. */
function StepBody({ step, thoughtMs, failed, reason, autoNote }: { step: ActivityRow; thoughtMs?: number; failed: boolean; reason: string; autoNote?: ActivityRow }) {
    const t = useT();
    const [details, setDetails] = useState(false);
    const [thoughtOpen, setThoughtOpen] = useState(false);
    const input = stepInput(step);
    const output = step.commandOutput;
    return (
        <div className="flow-tool-detail">
            {autoNote && <FlowWarning step={autoNote} />}
            {step.autoApproved && (
                <div className="flow-tool-unasked">
                    <ShieldAlert size={12} aria-hidden="true" />
                    <span>{t(step.autoApproved === 'accept_edits' ? 'activity.unasked.edits' : 'activity.unasked.full')}</span>
                </div>
            )}
            {step.thought?.detail && (
                <div className="flow-tool-thought">
                    {/* The reasoning stays shut until asked for, so the step leads with what ran. */}
                    <button type="button" className="flow-details-toggle" aria-expanded={thoughtOpen} onClick={() => setThoughtOpen((o) => !o)}>
                        {thoughtLabel(false, thoughtMs, t)}
                        <ChevronRight size={11} className={`flow-tool-chevron ${thoughtOpen ? 'expanded' : ''}`} />
                    </button>
                    {thoughtOpen && <div className="flow-thought-hacker">{step.thought.detail.trim()}</div>}
                </div>
            )}
            {/* Why it failed, in plain words, before the raw output. */}
            {reason && reason !== step.result && <p className="flow-io-reason" dir="auto">{reason}</p>}
            {/* A command reads left to right even inside an Arabic answer. */}
            {input && <pre className="flow-io flow-io-in" dir="ltr">{markStrayDirection(input)}</pre>}
            {output && <CommandOutputView output={output} />}
            {step.mcpOutput && (
                <div className="flow-io-out">
                    <CodeBlock code={markStrayDirection(step.mcpOutput.text)} previewLines={MCP_OUTPUT_PREVIEW_LINES} testId="mcp-output" />
                    {step.mcpOutput.truncated && <div className="cmd-truncated">{t('activity.truncated')}</div>}
                </div>
            )}
            {step.result && !output && !step.mcpOutput && (
                <div className={`flow-io flow-io-out ${failed ? 'is-error' : ''}`}>
                    <StepResult text={step.result} renderShort={(text) => linkifyPaths(text, t)} />
                </div>
            )}
            {step.retrievalChunks && step.retrievalChunks.length > 0 && <ChunksView chunks={step.retrievalChunks} />}
            {step.fileList && step.fileList.files.length > 0 && <FileListView fileList={step.fileList} />}
            <button type="button" className="flow-details-toggle" aria-expanded={details} onClick={() => setDetails((d) => !d)}>
                {t('activity.details')}
                <ChevronRight size={11} className={`flow-tool-chevron ${details ? 'expanded' : ''}`} />
            </button>
            {details && (
                <div className="flow-details">
                    <div className="flow-tool-raw">
                        <span className="flow-io-label">{t('activity.detail.tool')}</span>
                        <code className="flow-tool-badge">{step.tool || 'unknown'}</code>
                        {step.mcpServer && <span className="flow-tool-mcp-server">{t('activity.detail.via', { server: step.mcpServer })}</span>}
                    </div>
                    {step.detail && !output && <div className="detail-args-content">{formatArgsDisplay(step.detail)}</div>}
                    {output && (
                        <div className="flow-tool-raw" dir="ltr">
                            {output.cwd && <span className="cmd-cwd">{output.cwd}</span>}
                            {output.durationSeconds != null && <span className="cmd-duration">{output.durationSeconds.toFixed(1)}s</span>}
                            {output.returnCode !== 0 && (
                                <span className={`cmd-exit-code${output.expectedExit ? ' cmd-exit-expected' : ''}`} title={output.expectedExit ?? undefined}>
                                    {t('activity.exit', { code: output.returnCode })}
                                </span>
                            )}
                        </div>
                    )}
                </div>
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
    if (status === 'stopped') return <CircleStop size={13} className="plan-icon-stopped" />;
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
        <div className={`flow-io flow-io-out cmd-output ${isError ? 'is-error' : ''}`}>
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
            {/* Output reads left to right even inside an Arabic answer. */}
            {output.stdout && <pre className="cmd-stdout" dir="ltr">{markStrayDirection(output.stdout)}</pre>}
            {output.stderr && <pre className="cmd-stderr" dir="ltr">{markStrayDirection(output.stderr)}</pre>}
            {output.truncated && <div className="cmd-truncated">{t('activity.truncated')}</div>}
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

function splitArgs(detail: string): { key?: string; value: string }[] {
    // Split on ", " only where a new `key: ` starts, so a list value stays on one row.
    return detail.includes('\n')
        ? argRows(detail)
        : detail.split(/, (?=[A-Za-z_][\w.-]{0,29}:(?:\s|$))/).filter(Boolean).map((part) => {
            const row = ARG_ROW_RE.exec(part.trim());
            return row ? { key: row[1], value: (row[2] ?? '').trim() } : { value: part };
        });
}

export function formatArgsDisplay(detail: string): React.ReactNode {
    const parts = splitArgs(detail);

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
