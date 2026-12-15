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
    ShieldHalf,
    FolderLock,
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
import { isMessageKey, pluralKey, ref, type MessageKey } from '../i18n/registry';
import {
    FILTER_MIN_TOOL_ROWS, matchesStepFilter, MCP_OUTPUT_PREVIEW_LINES, SKILL_USE_TOOLS, consolidateSteps, failureText, foldThoughts, thoughtLabel,
    formatElapsed, formatToolLatency, compactNarration, argRows, argsAreRows, getToolLabels, isKept, isTurnError, isWarning, shownWhenDone, stepsSummary, thoughtDurations,
    toTimeline, toolRowText, AUTO_APPROVAL, allCallsFailed, autoApprovalMode, bareToolName, finalGlyphSpot,
    type ActivityRow, type PlanItemStatus, type ToolLabels,
} from '../utils/agentActivity.core';
import { tEn, useT, type Translate } from '../i18n/useT';
import { localizeLiveStatus, localizeNarration, splitToolAction } from '../utils/liveStatus';
import { warningText } from '../utils/streamSteps';
import { useChatStore } from '../stores/chatStore';
import { ensureModel } from '../stores/modelNeededStore';
import { DELEGATE_TOOL, helperOutcome, helperRunSummary, helperTokens, isCancelled, parseHelperRun, parseLiveHelpers, type HelperItem, type HelperRun, type HelperState } from '../utils/helperRun';
import './AgentActivity.css';
import { MoodHostContext, StepGlyph } from './StepGlyph';
import { eyesPhase, type EyesGlyph } from '../utils/gaiaEyes';
import { serverMessageText } from '../utils/failedTurn';
import { visibleName, markStrayDirection } from './CalendarApproval';

// ── Tool metadata: friendly names, icons, colors ──────────────────────────

interface ToolMeta extends ToolLabels {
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

function getToolMeta(toolName?: string, mcp?: Pick<AgentStep, 'mcpServerLabel' | 'mcpTool'>): ToolMeta {
    const bare = toolName ? bareToolName(toolName) : undefined;
    const icon = toolName?.startsWith('mcp_') ? Globe
        : bare && Object.prototype.hasOwnProperty.call(TOOL_ICON, bare) ? TOOL_ICON[bare] : Wrench;
    return { ...getToolLabels(toolName, mcp), icon };
}

export {
    argRows, autoApprovalMode, timelineShowsFinalGlyph, toolActionLabel, compactNarration, formatToolLatency, readableListValue, thoughtLabel, consolidateSteps, failureText, foldThoughts, formatElapsed, planStatuses, stepsSummary,
    thoughtDurations, toTimeline, toolRowText,
} from '../utils/agentActivity.core';
export type { ActivityRow, PlanItemStatus, TimelineItem } from '../utils/agentActivity.core';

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

/** One chip for a group's calls Full access, Auto or Workspace ran without asking, instead of a line before each. */
function AutoApprovedNote({ rows }: { rows: ActivityRow[] }) {
    return (
        <>
            <AutoApprovedChip rows={rows} mode="full" />
            <AutoApprovedChip rows={rows} mode="auto" />
            <AutoApprovedChip rows={rows} mode="workspace" />
        </>
    );
}

/** Each chip's look and words, by the mode that ran the calls. */
const APPROVED_CHIP = {
    full: { Icon: ShieldAlert, label: 'activity.autoApproved', text: 'live.fullAccessAuto' },
    auto: { Icon: ShieldHalf, label: 'activity.autoModeApproved', text: 'live.autoModeAuto' },
    workspace: { Icon: FolderLock, label: 'activity.workspaceApproved', text: 'live.workspaceAuto' },
} as const;

function AutoApprovedChip({ rows, mode }: { rows: ActivityRow[]; mode: keyof typeof APPROVED_CHIP }) {
    const t = useT();
    const ran = rows.filter((r) => autoApprovalMode(r) === mode);
    if (ran.length === 0) return null;
    const { Icon, label, text } = APPROVED_CHIP[mode];
    return (
        <QuietNote
            className="flow-auto-approved"
            icon={<Icon size={12} aria-hidden="true" />}
            label={t.plural(label, ran.length)}
            text={t(text, { action: '' }).trim()}
        >
            <ul>
                {ran.map((r) => <li key={r.id}>{localizeNarration(t, AUTO_APPROVAL.exec(r.label)?.[2] ?? '')}</li>)}
            </ul>
        </QuietNote>
    );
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

    const toggleTool = useCallback((id: number) => {
        setExpandedTools((prev) => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    }, []);

    const keep = (row: ActivityRow): boolean => matchesStepFilter(row, toolNameFilter, statusFilter, t);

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
    // A saved structured warning (#7116) renders from its key and params, so a
    // reopened chat reads in the reader's language like the live one did.
    const text = warningText(step.key, step.params, localizeLiveStatus(t, step.label));
    return (
        <div className="flow-warning" role="status">
            <AlertCircle size={13} />
            <span>{text}</span>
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
            <span dir="auto">{step.detail ? serverMessageText(t, step.detail) : step.label || t('activity.errorOccurred')}</span>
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
export function formatArgsDisplay(detail: string): React.ReactNode {
    const rows = argRows(detail);
    if (!argsAreRows(detail, rows)) {
        return <span className="arg-value">{markStrayDirection(detail)}</span>;
    }

    return (
        <div className="args-grid">
            {rows.map((row, i) => (
                <div key={i} className="arg-row">
                    {row.key !== undefined && <span className="arg-key">{row.key}</span>}
                    <span className="arg-value">{markStrayDirection(row.value)}</span>
                </div>
            ))}
        </div>
    );
}
