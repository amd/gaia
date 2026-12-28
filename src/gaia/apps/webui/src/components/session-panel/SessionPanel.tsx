// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The session panel (#5279): one docked, resizable pane per chat that keeps
 * the facts that build trust in view — this answer's sources, where the chat
 * runs and what it may touch, what fills the context, what it produced, what
 * it changed, and which tools its agent has. It absorbs the per-answer side
 * rail (#5222) as its first section, so the transcript loses one column's
 * width, not two.
 *
 * Sections read on open, on expand, and when a reply ends. Only the latest
 * answer's files are rechecked while Outputs is expanded. A closed panel
 * is unmounted and reads nothing.
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, PanelRight, X } from 'lucide-react';
import { useSessionPanelStore, clampWidth, isFreshFocus, PANEL_DEFAULT_WIDTH, PANEL_MAX_WIDTH, PANEL_MIN_WIDTH } from '../../stores/sessionPanelStore';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { useDockedResize } from '../../hooks/useDockedResize';
import { liveDataFailed, railState, ThisAnswer } from '../SideRail';
import { ContextDetails } from '../ContextPanel';
import { formatWindow } from '../modelMeta';
import { ChatContextSize } from './ChatContextSize';
import { PanelSection } from './PanelSection';
import { PanelDialogContext } from './usePanelDialog';
import { EnvironmentSection } from './EnvironmentSection';
import { OutputsSection, useOutputs } from './OutputsSection';
import { ChangesSection, useChanges } from './ChangesSection';
import { SlidePreview } from './SlidePreview';
import { BrowserPaneToggle } from '../browser-pane/BrowserPane';
import { AgentInfoSection } from './AgentInfoSection';
import { SkillsSection } from './SkillsSection';
import { SessionInfoSection } from './SessionInfoSection';
import { CommandsSection, DocumentsSection, FocusBar, PlanSection, ScheduleSection } from './FocusSections';
import { fileKey, useSessionFocus } from './sessionFocus';
import { PanelSettled, useSettled } from './appear';
import { useTurnEnd } from '../../hooks/useTurnEnd';
import { useBrowserPaneOpen } from '../../stores/browserPaneStore';
import { isDocumentPaneOpen } from '../../stores/artifactStore';
import type { ContextUsage, Message, TurnSummary } from '../../types';
import { useT } from '../../i18n/useT';
import './SessionPanel.css';

/** Below this window width the panel opens over the chat instead of beside it. */
export const PANEL_OVERLAY_QUERY = '(max-width: 1099px)';

/** A turn created or changed a file: what Outputs and Changes are there to show. */
export function madeFiles(summary: TurnSummary | undefined): boolean {
    if (!summary) return false;
    return (summary.files?.length ?? 0) > 0
        || (summary.outputs ?? []).some((o) => (o.kind === 'image' || o.kind === 'audio') && !!o.path);
}

/**
 * Open the docked panel when a reply that just ended in view is the chat's
 * first to make a file. Never as an overlay, never past the user's close, and
 * never over the browser pane, which shares the right side.
 */
function useOpenOnFirstFile(messages: Message[], busy: boolean, overlay: boolean): void {
    const autoOpen = useSessionPanelStore((s) => s.autoOpen);
    const browserOpen = useBrowserPaneOpen();
    useTurnEnd(busy, () => {
        if (overlay || browserOpen) return;
        const last = messages[messages.length - 1];
        // The document the reply wrote is already beside the chat; opening here would close it.
        if (isDocumentPaneOpen(last?.session_id ?? null)) return;
        if (last?.role !== 'assistant' || !madeFiles(last.turnSummary)) return;
        if (messages.slice(0, -1).some((m) => madeFiles(m.turnSummary))) return;
        autoOpen();
    });
}

interface SessionPanelProps {
    sessionId: string;
    messages: Message[];
    /** A reply is running; sections refresh when it ends. */
    busy: boolean;
    onUsage?: (usage: ContextUsage) => void;
    /** The chat's measured context use, when the host has one. */
    usage?: ContextUsage | null;
    /** Scroll the transcript to the answer with this id. */
    onJumpToMessage: (messageId: number) => boolean;
}

export function SessionPanel({ sessionId, messages, busy, usage, onUsage, onJumpToMessage }: SessionPanelProps) {
    const t = useT();
    const overlay = useMediaQuery(PANEL_OVERLAY_QUERY);
    const open = useSessionPanelStore((s) => (overlay ? s.overlayOpen : s.open));
    const width = useSessionPanelStore((s) => s.width);
    const setWidth = useSessionPanelStore((s) => s.setWidth);
    const setOpen = useSessionPanelStore((s) => s.setOpen);
    const setOverlayOpen = useSessionPanelStore((s) => s.setOverlayOpen);
    const focus = useSessionPanelStore((s) => s.focus);
    const closeRef = useRef<HTMLButtonElement>(null);
    const [dialogOpen, setDialogOpen] = useState(false);
    const resize = useDockedResize({
        width,
        setWidth,
        clamp: clampWidth,
        min: PANEL_MIN_WIDTH,
        max: PANEL_MAX_WIDTH,
        defaultWidth: PANEL_DEFAULT_WIDTH,
    });

    const close = useCallback(() => {
        if (overlay) setOverlayOpen(false);
        else setOpen(false);
    }, [overlay, setOpen, setOverlayOpen]);

    useOpenOnFirstFile(messages, busy, overlay);
    const activeOverlay = open && overlay && !dialogOpen;
    useEscapeToClose(activeOverlay, close);
    const panelRef = useRef<HTMLElement>(null);
    useFocusTrap(panelRef, activeOverlay);

    // An overlay takes focus when it opens, as a dialog does.
    useEffect(() => {
        if (activeOverlay && !panelRef.current?.contains(document.activeElement)) closeRef.current?.focus();
    }, [activeOverlay]);

    // Asked to show a section (e.g. the context meter's "Details"): open where we are.
    useEffect(() => {
        if (overlay && isFreshFocus(focus)) setOverlayOpen(true);
    }, [focus, overlay, setOverlayOpen]);

    // The action's result and focus target belong to the panel. Keep both
    // available if a resize switches to a layout where the panel was closed.
    useLayoutEffect(() => {
        if (dialogOpen && !open) useSessionPanelStore.getState().followDialog(overlay);
    }, [dialogOpen, open, overlay]);
    if (!open && !dialogOpen) return null;

    return (
        <PanelDialogContext.Provider value={setDialogOpen}>
            {overlay && <div className="sp-backdrop" onClick={close} aria-hidden="true" />}
            <aside
                ref={panelRef}
                className={`session-panel ${overlay ? 'is-overlay' : 'is-docked'}`}
                style={overlay ? undefined : { width: resize.width }}
                aria-label={t('sp.label')}
                role={overlay ? 'dialog' : 'complementary'}
                aria-modal={activeOverlay || undefined}
            >
                {!overlay && (
                    <div
                        className={`sp-resize${resize.dragging ? ' is-dragging' : ''}`}
                        aria-label={t('sp.resize')}
                        {...resize.separatorProps}
                    />
                )}
                <header className="sp-header">
                    <h2 className="sp-title">{t('sp.title')}</h2>
                    <button
                        ref={closeRef}
                        type="button"
                        className="btn-icon-sm"
                        onClick={close}
                        aria-label={t('sp.close')}
                        title={t('sp.closeShort')}
                    >
                        {overlay ? <X size={14} /> : <PanelRight size={14} />}
                    </button>
                </header>
                <PanelBody
                    key={sessionId}
                    sessionId={sessionId}
                    messages={messages}
                    busy={busy}
                    usage={usage}
                    onUsage={onUsage}
                    onJumpToMessage={onJumpToMessage}
                />
            </aside>
        </PanelDialogContext.Provider>
    );
}

/**
 * The panel's content, shaped by what the chat is doing: Environment is always
 * there, and each kind of work brings its own section when it starts.
 */
function PanelBody({ sessionId, messages, busy, usage, onUsage, onJumpToMessage }: SessionPanelProps) {
    const t = useT();
    const focus = useSessionFocus(sessionId, messages, busy);
    const settled = useSettled(sessionId);
    const outputs = useOutputs(sessionId, busy);
    const review = useChanges(sessionId, busy);
    const latest = railState(messages, busy);
    const answer = latest?.kind === 'turn' ? latest.turn : undefined;
    const byPath = useMemo(
        () => new Map(review.changes?.files.map((f) => [fileKey(f.path), f])),
        [review.changes],
    );
    // If Outputs fails to load, the user can still inspect every tracked change.
    const outputPaths = useMemo(() => {
        if (outputs.error) return new Set<string>();
        if (!outputs.items) return null;
        // Observations show no tracked change details. Keep any separate edit in Changes.
        return new Set(outputs.items.flatMap((item) => item.path && !item.observed_only ? [fileKey(item.path)] : []));
    }, [outputs.error, outputs.items]);
    const changeSection = (
        <ChangesSection
            key="changes"
            sessionId={sessionId}
            busy={busy}
            data={review}
            outputPaths={outputPaths}
            onJumpToMessage={onJumpToMessage}
        />
    );
    return (
        <PanelSettled.Provider value={settled}>
            <div className="sp-body">
                <FocusBar facets={focus.facets} />
                <SlidePreview sessionId={sessionId} />
                <EnvironmentSection sessionId={sessionId} busy={busy} usage={usage} hideDocuments />
                <PlanSection plan={focus.plan} />
                <ScheduleSection schedules={focus.schedules} />
                {/* Coding leads with what changed; other chats with what they read and made. One key, so moving keeps its state. */}
                {focus.coding && changeSection}
                <CommandsSection commands={focus.commands} onJumpToMessage={onJumpToMessage} />
                <DocumentsSection documents={focus.documents} messages={messages} />
                {focus.showAnswer && (
                    <PanelSection id="answer" title={t('sp.section.answer')}>
                        <ThisAnswer messages={messages} busy={busy} />
                    </PanelSection>
                )}
                <OutputsSection
                    sessionId={sessionId}
                    outputs={outputs}
                    changes={byPath}
                    latestFiles={answer?.turnSummary?.files}
                    latestMessageId={answer?.id}
                    onJumpToMessage={onJumpToMessage}
                />
                {!focus.coding && changeSection}
                <SkillsSection sessionId={sessionId} busy={busy} />
                <h3 className="sp-group-title">{t('sp.details')}</h3>
                <PanelSection
                    id="context"
                    title={t('sp.section.context')}
                    summary={usage ? <bdi dir="ltr">{formatWindow(usage.window)}</bdi> : undefined}
                >
                    <div className="sp-context">
                        <ChatContextSize sessionId={sessionId} busy={busy} />
                        <ContextDetails sessionId={sessionId} busy={busy} onUsage={onUsage} live={usage} />
                    </div>
                </PanelSection>
                <AgentInfoSection sessionId={sessionId} busy={busy} />
                <SessionInfoSection sessionId={sessionId} />
            </div>
        </PanelSettled.Provider>
    );
}

/** The chat header's buttons for the right side: the browser pane's (desktop app) and the panel's. */
export function SessionPanelToggle({ messages, busy }: { messages: Message[]; busy: boolean }) {
    const t = useT();
    const overlay = useMediaQuery(PANEL_OVERLAY_QUERY);
    const open = useSessionPanelStore((s) => (overlay ? s.overlayOpen : s.open));
    const setOpen = useSessionPanelStore((s) => s.setOpen);
    const setOverlayOpen = useSessionPanelStore((s) => s.setOverlayOpen);
    const state = railState(messages, busy);
    const warn = !open && state?.kind === 'turn' && state.turn.turnSummary
        ? liveDataFailed(state.turn.turnSummary)
        : false;
    const label = open ? t('sp.hide') : warn ? t('sp.showWarn') : t('sp.show');
    return (
        <>
            <BrowserPaneToggle />
            <button
                type="button"
                className={`btn-icon-sm sp-toggle${open ? ' active' : ''}${warn ? ' is-warn' : ''}`}
                onClick={() => (overlay ? setOverlayOpen(!open) : setOpen(!open))}
                aria-label={label}
                aria-pressed={open}
                title={label}
            >
                {warn ? <AlertTriangle size={15} /> : <PanelRight size={15} />}
            </button>
        </>
    );
}
