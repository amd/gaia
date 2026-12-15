// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import {
    BarChart3, Bell, Brain, Check, ChevronDown, Clock, EyeOff, FileText, Folder, FolderInput, FolderMinus, FolderPlus,
    MoreHorizontal, PanelLeft, Pencil, Pin, PinOff, Plug, Search, Settings, Smartphone,
    Sparkles, Square, SquarePen, TabletSmartphone, Trash2, Undo2, Ungroup, X,
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useChatStore } from '../stores/chatStore';
import { ModelStatusPill } from './ModelStatusPill';
import { DownloadChip } from './setup/DownloadChip';
import { useNotificationStore, selectUnreadCount, selectPromptingSessionIds } from '../stores/notificationStore';
import { useDeviceStore } from '../stores/deviceStore';
import * as api from '../services/api';
import { log } from '../utils/logger';
import {
    childrenToShow, chatGroup, groupNames, groupSessionsForList, hiddenAutomatedCount, isAutomated, isChildSession, listedParent,
    sessionRowStatus, SHOWN_CHILDREN, type ListGroup, type LiveRuns, type RowStatus,
} from '../utils/sessionGrouping';
import { placeInLine } from '../utils/chatAlerts';
import { formatShortcut } from '../utils/platform';
import { cleanupAbandonedDraft } from '../utils/sessionCleanup';
import { CHAT_DELETE_UNDO_MS } from '../utils/undo';
import { APP_NAME, MAX_GROUP_NAME_CHARS, MAX_SESSION_TITLE_CHARS, MOBILE_MAX_PX } from '../utils/constants';
import { requestErrorParam, requestErrorText } from '../utils/requestErrors';
import { shownTitle as shownChatTitle } from '../utils/sessionTitle';
import { CLAIMS_ESCAPE } from '../hooks/useEscapeToClose';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useToday } from '../hooks/useToday';
import { Popover } from './Popover';
import { newChatShortcut } from './ShortcutsDialog';
import { SessionContextMenu, SessionRowMenuItems } from './SessionRowMenu';
import gaiaRobot from '../assets/gaia-robot.png';
import { useSidebarWidth } from './SidebarResizer';
import { StateMark } from './StartedChats';
import type { Session } from '../types';
import { pluralKey, ref, type MessageKey } from '../i18n/registry';
import { getT, useT } from '../i18n/useT';
import type { SessionSearchResult } from '../types/api.gen';
import { foldText, splitMatch, type MatchParts } from '../utils/chatSearch';
import './Sidebar.css';
import { markStrayDirection } from './CalendarApproval';

interface SidebarProps {
    onNewChat: () => void;
    onMobileAccess?: () => void;
    tunnelActive?: boolean;
}

const STATUS_LABEL: Record<RowStatus, MessageKey> = {
    running: 'row.status.running',
    queued: 'row.status.queued',
    waiting: 'row.status.waiting',
    done: 'row.status.done',
    failed: 'row.status.failed',
};

const GROUP_LABEL: Record<Exclude<ListGroup['label'], 'Group'>, MessageKey> = {
    'Needs you': 'sidebar.group.needsYou',
    Pinned: 'sidebar.group.pinned',
    Today: 'sidebar.group.today',
    Yesterday: 'sidebar.group.yesterday',
    'Previous 7 days': 'sidebar.group.prev7',
    'Previous 30 days': 'sidebar.group.prev30',
    Older: 'sidebar.group.older',
};

const SHOW_AUTOMATED_KEY = 'gaia-show-automated-runs';
export const FOLDED_GROUPS_KEY = 'gaia-folded-chat-groups';
/** How long Undo is offered after a chat is moved or a group changed. */
export const UNDO_OFFER_MS = 15000;
const SEARCH_DEBOUNCE_MS = 200;
const NO_HITS = new Map<string, SessionSearchResult>();

function Highlight({ parts }: { parts: MatchParts }) {
    return <>{markStrayDirection(parts.before)}<mark className="sb-hit">{markStrayDirection(parts.match)}</mark>{markStrayDirection(parts.after)}</>;
}

function readShowAutomated(): boolean {
    try {
        return localStorage.getItem(SHOW_AUTOMATED_KEY) === '1';
    } catch (err) {
        log.system.warn('Chat-list filter unreadable (site data blocked); hiding eval and scheduled runs.', err);
        return false;
    }
}

function readFoldedGroups(): Set<string> {
    try {
        const raw = localStorage.getItem(FOLDED_GROUPS_KEY);
        const names: unknown = raw ? JSON.parse(raw) : [];
        if (!Array.isArray(names)) throw new Error(`${FOLDED_GROUPS_KEY} is not a list`);
        return new Set(names.filter((n): n is string => typeof n === 'string'));
    } catch (err) {
        log.system.warn('Folded chat groups unreadable; showing every group open.', err);
        return new Set();
    }
}

function saveFoldedGroups(names: ReadonlySet<string>): void {
    try {
        localStorage.setItem(FOLDED_GROUPS_KEY, JSON.stringify([...names]));
    } catch (err) {
        log.system.warn('Folded chat groups not saved; they will open again on reload.', err);
    }
}

/** A group name on one line, as the backend stores it. */
const cleanGroupName = (name: string) => name.replace(/\s+/g, ' ').trim().slice(0, MAX_GROUP_NAME_CHARS).trim();

const resultRowId = (id: string) => `sb-result-${id}`;

/** The groups a chat can move to, a new one, and out of its own. */
function GroupMenu({ groups, current, onChoose }: {
    groups: string[];
    current: string | null;
    onChoose: (group: string | null) => void;
}) {
    const t = useT();
    const [draft, setDraft] = useState<string | null>(null);
    const [invalid, setInvalid] = useState(false);
    const save = () => {
        const name = cleanGroupName(draft ?? '');
        if (!name) { setInvalid(true); return; }
        onChoose(name);
    };
    return (
        <div className="sb-row-menu sb-group-menu">
            {groups.map((g) => (
                <button
                    key={g}
                    type="button"
                    className="popover-item"
                    aria-current={g === current ? 'true' : undefined}
                    onClick={() => onChoose(g)}
                >
                    {g === current ? <Check size={15} aria-hidden="true" /> : <Folder size={15} aria-hidden="true" />}
                    <bdi dir="auto" className="sb-group-menu-name">{g}</bdi>
                </button>
            ))}
            {groups.length > 0 && <div className="popover-divider" role="separator" />}
            {draft === null ? (
                <button type="button" className="popover-item" onClick={() => setDraft('')}>
                    <FolderPlus size={15} aria-hidden="true" />
                    {t('group.new')}
                </button>
            ) : (
                <input
                    className="sb-row-edit sb-group-new"
                    value={draft}
                    maxLength={MAX_GROUP_NAME_CHARS}
                    onChange={(e) => { setDraft(e.target.value); setInvalid(false); }}
                    onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); save(); }
                    }}
                    {...CLAIMS_ESCAPE}
                    autoFocus
                    placeholder={t.bare('group.name')}
                    aria-label={t('group.name')}
                    aria-invalid={invalid || undefined}
                    dir="auto"
                />
            )}
            {current && (
                <button type="button" className="popover-item" onClick={() => onChoose(null)}>
                    <FolderMinus size={15} aria-hidden="true" />
                    {t('group.remove')}
                </button>
            )}
        </div>
    );
}

/** A user's group: folds, and can be renamed or emptied. */
function GroupHeader({ name, count, folded, status, phone, focusToggle, onFold, onRename, onUngroup }: {
    name: string;
    /** Renamed by keyboard and remounted under its new name: focus its toggle once. */
    focusToggle: boolean;
    /** Chats filed under it. */
    count: number;
    folded: boolean;
    /** Shown while folded: work going on inside it. */
    status: 'running' | 'waiting' | null;
    phone: boolean;
    onFold: () => void;
    onRename: (name: string, draft: string, byKey: boolean) => void;
    onUngroup: (name: string) => void;
}) {
    const t = useT();
    const [draft, setDraft] = useState<string | null>(null);
    const [menuOpen, setMenuOpen] = useState(false);
    const moreRef = useRef<HTMLButtonElement>(null);
    const toggleRef = useRef<HTMLButtonElement>(null);
    const settled = useRef(false);
    const refocus = useRef(false);
    const editing = draft !== null;
    const startEdit = () => { settled.current = false; setDraft(name); };
    const finishEdit = (save: boolean, byKey = false) => {
        if (draft === null || settled.current) return;
        settled.current = true;
        refocus.current = byKey;
        setDraft(null);
        if (save) onRename(name, draft, byKey);
    };
    useEffect(() => {
        if (!editing && refocus.current) {
            refocus.current = false;
            toggleRef.current?.focus();
        }
    }, [editing]);
    useEffect(() => {
        if (focusToggle) toggleRef.current?.focus();
    }, [focusToggle]);
    const closeMenu = useCallback(() => setMenuOpen(false), []);
    const keepFocus = (e: React.PointerEvent | React.MouseEvent) => e.preventDefault();
    const dotLabel = status === 'waiting' ? t('group.needsYou') : status === 'running' ? t('group.working') : null;

    return (
        <div className={`sb-group-head${editing ? ' is-editing' : ''}`}>
            {editing ? (
                <input
                    className="sb-row-edit sb-group-edit"
                    value={draft}
                    maxLength={MAX_GROUP_NAME_CHARS}
                    onChange={(e) => setDraft(e.target.value)}
                    onBlur={() => finishEdit(true)}
                    onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); finishEdit(true, true); }
                        if (e.key === 'Escape') { e.preventDefault(); finishEdit(false, true); }
                    }}
                    {...CLAIMS_ESCAPE}
                    autoFocus
                    onFocus={(e) => e.currentTarget.select()}
                    aria-label={t('group.renameAria', { name })}
                    dir="auto"
                />
            ) : (
                <h2 className="sb-group-label sb-group-title">
                    <button
                        ref={toggleRef}
                        type="button"
                        className="sb-group-toggle"
                        aria-expanded={!folded}
                        onClick={onFold}
                        onDoubleClick={startEdit}
                    >
                        <ChevronDown size={13} className="sb-group-chevron" aria-hidden="true" />
                        <bdi dir="auto" className="sb-group-name">{name}</bdi>
                        <span className="sb-group-count">
                            <span aria-hidden="true">{count}</span>
                            <span className="sb-sr-only">{t.plural('group.count', count)}</span>
                        </span>
                        {folded && status && dotLabel && (
                            <span className={`sb-state is-${status}`} role="img" aria-label={dotLabel} title={dotLabel}>
                                <StateMark status={status} />
                            </span>
                        )}
                    </button>
                </h2>
            )}
            {phone && editing && (
                <>
                    <button type="button" className="sb-row-edit-btn is-save" onPointerDown={keepFocus} onMouseDown={keepFocus} onClick={() => finishEdit(true)} aria-label={t('row.saveName')}>
                        <Check size={18} aria-hidden="true" />
                    </button>
                    <button type="button" className="sb-row-edit-btn" onPointerDown={keepFocus} onMouseDown={keepFocus} onClick={() => finishEdit(false)} aria-label={t('row.cancelRename')}>
                        <X size={18} aria-hidden="true" />
                    </button>
                </>
            )}
            {!editing && (phone ? (
                <>
                    <button
                        ref={moreRef}
                        type="button"
                        className="sb-row-more"
                        onClick={() => setMenuOpen((o) => !o)}
                        aria-haspopup="dialog"
                        aria-expanded={menuOpen}
                        aria-label={t('group.moreActions', { name })}
                    >
                        <MoreHorizontal size={18} aria-hidden="true" />
                    </button>
                    <Popover open={menuOpen} onClose={closeMenu} anchor={moreRef} label={t('group.actions')} placement="below" align="end">
                        <div className="sb-row-menu">
                            <button type="button" className="popover-item" onClick={() => { closeMenu(); startEdit(); }}>
                                <Pencil size={15} aria-hidden="true" />
                                {t('group.rename')}
                            </button>
                            <button type="button" className="popover-item" onClick={() => { closeMenu(); onUngroup(name); }}>
                                <Ungroup size={15} aria-hidden="true" />
                                {t('group.ungroup')}
                            </button>
                        </div>
                    </Popover>
                </>
            ) : (
                <span className="sb-row-actions sb-group-actions">
                    <button type="button" className="sb-row-rename" onClick={startEdit} aria-label={t('group.renameAria', { name })} title={t('group.rename')}>
                        <Pencil size={13} />
                    </button>
                    <button type="button" className="sb-row-rename" onClick={() => onUngroup(name)} aria-label={t('group.ungroupAria', { name })} title={t('group.ungroup')}>
                        <Ungroup size={13} />
                    </button>
                </span>
            ))}
        </div>
    );
}

/** Memoised: a long list otherwise redraws every row when one chat opens or a dialog does. */
const SessionRow = memo(function SessionRow({ session, active, phone, moved, finished, focusPin, focusRow, contextOpen, startRename, status, queuePlace, unsent, failed, onSelect, onDelete, onPin, onRename, onCopyId, onCopyTitle, onContextMenu, onStop, onMoveToGroup, groups = [], nested = false, origin = null, rowId, kbdActive, titleMatch, snippet }: {
    session: Session;
    /** Group names a chat can move to; with `onMoveToGroup`, set only on a top-level chat. */
    groups?: string[];
    onMoveToGroup?: (id: string, group: string | null) => void;
    /** Shown indented under its parent. */
    nested?: boolean;
    /** The parent's title, for a child listed away from it. */
    origin?: string | null;
    active: boolean;
    /** Just pinned or unpinned from the phone menu: the row jumped groups, so scroll to it and mark it. */
    moved: boolean;
    /** Pinned by keyboard and remounted in its new group: focus its pin button once. */
    focusPin: boolean;
    /** Restored by Undo after a pending delete: focus the row itself once. */
    focusRow: boolean;
    /** Desktop right-click menu is currently open for this row. */
    contextOpen: boolean;
    /** One-shot trigger from the desktop context menu to start renaming this row. */
    startRename: boolean;
    /** Phone width: the row's actions sit behind one ⋯ menu instead of three icons. */
    phone: boolean;
    /** DOM id the search box points at while this row is the keyboard pick. */
    rowId?: string;
    kbdActive?: boolean;
    /** Where the search query sits in the title, and in the chat's text. */
    titleMatch?: MatchParts | null;
    snippet?: MatchParts | null;
    /** Its turn ended while the user was reading another chat. */
    finished: boolean;
    status: RowStatus | null;
    /** 1-based place in line for the GPU while queued; 0 otherwise. */
    queuePlace: number;
    /** Messages typed into this chat that have not gone out yet, and how many of them failed. */
    unsent: number;
    failed: number;
    onSelect: (id: string) => void;
    onDelete: (id: string) => void;
    onPin: (id: string, pinned: boolean, follow?: boolean, byKeyboard?: boolean) => void;
    onRename: (id: string, title: string) => void;
    /** Set while a child chat's turn can be stopped. */
    onStop?: (id: string) => void;
    onCopyId: (id: string) => void;
    onCopyTitle: (title: string) => void;
    onContextMenu: (id: string, x: number, y: number, returnFocusTo: HTMLElement | null) => void;
}) {
    const t = useT();
    const [menuOpen, setMenuOpen] = useState(false);
    const moreRef = useRef<HTMLButtonElement>(null);
    const closeMenu = useCallback(() => { setMenuOpen(false); }, []);
    const [groupMenuOpen, setGroupMenuOpen] = useState(false);
    const groupRef = useRef<HTMLButtonElement>(null);
    const closeGroupMenu = useCallback(() => setGroupMenuOpen(false), []);
    const chooseGroup = (group: string | null) => {
        setGroupMenuOpen(false);
        if (group !== chatGroup(session)) onMoveToGroup?.(session.id, group);
    };
    const [draft, setDraft] = useState<string | null>(null);
    const editing = draft !== null;
    const settled = useRef(false);
    const latestTitle = useRef(session.title);
    latestTitle.current = session.title;
    const startEdit = useCallback(() => { settled.current = false; setDraft(latestTitle.current); }, []);
    const mainRef = useRef<HTMLButtonElement>(null);
    const pinRef = useRef<HTMLButtonElement>(null);
    const refocus = useRef(false);
    const finishEdit = (save: boolean, byKey = false) => {
        // Unmounting the focused input fires blur again; ignore it.
        if (draft === null || settled.current) return;
        settled.current = true;
        refocus.current = byKey;
        setDraft(null);
        if (save) onRename(session.id, draft);
    };
    useEffect(() => {
        if (startRename) startEdit();
    }, [startRename, startEdit]);
    useEffect(() => {
        if (!editing && refocus.current) {
            refocus.current = false;
            mainRef.current?.focus();
        }
    }, [editing]);
    useEffect(() => {
        if (focusPin) pinRef.current?.focus();
    }, [focusPin]);
    useEffect(() => {
        if (focusRow) mainRef.current?.focus();
    }, [focusRow]);
    const rowRef = useRef<HTMLLIElement>(null);
    useEffect(() => {
        if (moved) rowRef.current?.scrollIntoView?.({ block: 'nearest' });
    }, [moved]);
    // Keeps the field focused, so tapping Save or Cancel isn't preceded by a blur that saves.
    const keepFocus = (e: React.PointerEvent | React.MouseEvent) => e.preventDefault();

    const unread = !!session.unread && !active;
    // Done is news only until read; failed stays until the next turn. A chat another
    // chat started is a task with an outcome, so it keeps its mark.
    const dot = status === 'done' && !unread && !nested ? null : status;
    const place = queuePlace > 0 ? placeInLine(t, 'row.queuePlace', queuePlace) : null;
    const label = dot ? [t(STATUS_LABEL[dot]), place].filter(Boolean).join(', ') : undefined;
    const waiting = failed > 0 ? t.plural('row.notSent', failed) : unsent > 0 ? t.plural('row.toSend', unsent) : null;
    const note = [place, waiting].filter(Boolean).join(' · ');
    const snippetText = snippet ? `${snippet.before}${snippet.match}${snippet.after}` : null;
    const shownTitle = shownChatTitle(t, session);
    const pinnable = !isChildSession(session);
    const title = <span className="sb-row-title" dir="auto">{titleMatch ? <Highlight parts={titleMatch} /> : shownTitle}</span>;
    return (
        <li
            ref={rowRef}
            className={`sb-row${nested ? ' is-child' : ''}${active ? ' is-active' : ''}${unread ? ' is-unread' : ''}${status === 'running' ? ' is-running' : ''}${finished ? ' is-finished' : ''}${moved ? ' is-moved' : ''}${kbdActive ? ' is-kbd-active' : ''}${contextOpen ? ' is-menu-open' : ''}`}
            data-status={dot ?? undefined}
            onContextMenu={!phone && !editing ? (e) => {
                e.preventDefault();
                const rect = rowRef.current?.getBoundingClientRect();
                const keyboard = e.clientX === 0 && e.clientY === 0;
                const rtl = rowRef.current ? getComputedStyle(rowRef.current).direction === 'rtl' : false;
                const x = keyboard && rect ? (rtl ? rect.right - 16 : rect.left + 16) : e.clientX;
                const y = keyboard && rect ? rect.bottom - 4 : e.clientY;
                onContextMenu(session.id, x, y, mainRef.current);
            } : undefined}
        >
            {editing ? (
                <input
                    className="sb-row-edit"
                    value={draft}
                    maxLength={MAX_SESSION_TITLE_CHARS}
                    onChange={(e) => setDraft(e.target.value)}
                    onBlur={() => finishEdit(true)}
                    onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                            e.preventDefault(); // else the Enter also presses the button that takes focus
                            finishEdit(true, true);
                        }
                        if (e.key === 'Escape') { e.preventDefault(); finishEdit(false, true); }
                    }}
                    {...CLAIMS_ESCAPE}
                    autoFocus
                    onFocus={(e) => e.currentTarget.select()}
                    aria-label={t('row.renameAria', { title: shownTitle })}
                    dir="auto"
                />
            ) : (
                <button
                    ref={mainRef}
                    type="button"
                    id={rowId}
                    className="sb-row-main"
                    onClick={() => onSelect(session.id)}
                    onDoubleClick={startEdit}
                    aria-current={active ? 'page' : undefined}
                    aria-label={[shownTitle, label, waiting, unread ? t('row.unread') : null, origin && `${t('session.startedBy')} ${origin}`, snippetText && markStrayDirection(snippetText)].filter(Boolean).join(', ')}
                    title={shownTitle}
                >
                    {dot && (
                        <span className={`sb-state is-${dot}`} title={label}>
                            <StateMark status={dot} stopped={session.last_run_status === 'stopped'} />
                        </span>
                    )}
                    {session.private && <EyeOff size={12} className="sb-row-icon" aria-label={t('row.private')} />}
                    {snippet || note || origin ? (
                        <span className="sb-row-text">
                            {title}
                            {origin && (
                                // No English gloss: the row is too narrow to keep the parent's name beside it.
                                <span className="sb-row-origin"><span>{t.bare('session.startedBy')}</span><bdi dir="auto">{origin}</bdi></span>
                            )}
                            {snippet && <span className="sb-row-snippet" dir="auto"><Highlight parts={snippet} /></span>}
                            {/* Its own line, so the notes never cut a long title short; the second wraps rather than clip. */}
                            {note && (
                                <span className={`sb-row-queue${failed > 0 ? ' is-failed' : ''}`} title={note}>
                                    {place && <span className="sb-row-note">{place}</span>}
                                    {waiting && <span className="sb-row-note">{waiting}</span>}
                                </span>
                            )}
                        </span>
                    ) : title}
                </button>
            )}
            {phone && editing && (
                <>
                    <button
                        type="button"
                        className="sb-row-edit-btn is-save"
                        onPointerDown={keepFocus}
                        onMouseDown={keepFocus}
                        onClick={() => finishEdit(true)}
                        aria-label={t('row.saveName')}
                    >
                        <Check size={18} aria-hidden="true" />
                    </button>
                    <button
                        type="button"
                        className="sb-row-edit-btn"
                        onPointerDown={keepFocus}
                        onMouseDown={keepFocus}
                        onClick={() => finishEdit(false)}
                        aria-label={t('row.cancelRename')}
                    >
                        <X size={18} aria-hidden="true" />
                    </button>
                </>
            )}
            {phone ? (!editing && (
                <>
                    <button
                        ref={moreRef}
                        type="button"
                        className="sb-row-more"
                        onClick={() => (menuOpen || groupMenuOpen ? (closeMenu(), closeGroupMenu()) : setMenuOpen(true))}
                        aria-haspopup="dialog"
                        aria-expanded={menuOpen || groupMenuOpen}
                        aria-label={t('row.moreActions', { title: shownTitle })}
                    >
                        <MoreHorizontal size={18} aria-hidden="true" />
                    </button>
                    <Popover open={menuOpen} onClose={closeMenu} anchor={moreRef} label={t('row.actions')} placement="below" align="end">
                        <SessionRowMenuItems
                            session={session}
                            variant="popover"
                            onRename={() => { closeMenu(); startEdit(); }}
                            onStop={onStop ? () => { closeMenu(); onStop(session.id); } : undefined}
                            onMoveToGroup={onMoveToGroup ? () => { closeMenu(); setGroupMenuOpen(true); } : undefined}
                            pinnable={pinnable}
                            onPin={() => { closeMenu(); onPin(session.id, !session.pinned, true); }}
                            onCopyId={() => { closeMenu(); onCopyId(session.id); }}
                            onCopyTitle={() => { closeMenu(); onCopyTitle(shownTitle); }}
                            onDelete={() => { closeMenu(); onDelete(session.id); }}
                        />
                    </Popover>
                </>
            )) : (
                <span className={`sb-row-actions${editing ? ' is-editing' : ''}`}>
                    {!editing && (
                        <button
                            type="button"
                            className="sb-row-rename"
                            onClick={startEdit}
                            aria-label={t('row.renameAria', { title: shownTitle })}
                            title={t('row.rename')}
                        >
                            <Pencil size={13} />
                        </button>
                    )}
                    {!editing && onStop && (
                        <button
                            type="button"
                            className="sb-row-stop"
                            onClick={() => onStop(session.id)}
                            aria-label={t('row.stopAria', { title: shownTitle })}
                            title={t('row.stop')}
                        >
                            <Square size={12} />
                        </button>
                    )}
                    {!editing && onMoveToGroup && (
                        <button
                            ref={groupRef}
                            type="button"
                            className="sb-row-move"
                            onClick={() => setGroupMenuOpen((o) => !o)}
                            aria-haspopup="dialog"
                            aria-expanded={groupMenuOpen}
                            aria-label={t('group.moveToAria', { title: shownTitle })}
                            title={t('group.moveTo')}
                        >
                            <FolderInput size={13} />
                        </button>
                    )}
                    {pinnable && (
                        <button
                            ref={pinRef}
                            type="button"
                            className={`sb-row-pin${session.pinned ? ' is-pinned' : ''}`}
                            onClick={(e) => onPin(session.id, !session.pinned, false, e.detail === 0)}
                            aria-label={t(session.pinned ? 'row.unpinAria' : 'row.pinAria', { title: shownTitle })}
                            aria-pressed={!!session.pinned}
                            title={session.pinned ? t('row.unpin') : t('row.pinToTop')}
                        >
                            {session.pinned ? <PinOff size={13} /> : <Pin size={13} />}
                        </button>
                    )}
                    <button
                        type="button"
                        className="sb-row-delete"
                        onClick={() => onDelete(session.id)}
                        aria-label={t('row.deleteAria', { title: shownTitle })}
                        title={`${t('row.delete')}\n${t('row.deleteMemoryNote')}`}
                    >
                        <Trash2 size={13} />
                    </button>
                </span>
            )}
            {onMoveToGroup && (
                <Popover open={groupMenuOpen} onClose={closeGroupMenu} anchor={phone ? moreRef : groupRef} label={t('group.moveTo')} placement="below" align="end">
                    <GroupMenu groups={groups} current={chatGroup(session)} onChoose={chooseGroup} />
                </Popover>
            )}
        </li>
    );
});

export function Sidebar({ onNewChat, onMobileAccess, tunnelActive }: SidebarProps) {
    // Shown whenever paired devices can reach this PC, so the open port is never a secret.
    const devicesListening = useDeviceStore((s) => s.available === true && s.status?.listening === true);
    const t = useT();
    const sessions = useChatStore((s) => s.sessions);
    const currentSessionId = useChatStore((s) => s.currentSessionId);
    const runningSessionIds = useChatStore((s) => s.runningSessionIds);
    const queuedSessionIds = useChatStore((s) => s.queuedSessionIds);
    const awaitingBySession = useChatStore((s) => s.awaitingBySession);
    const messageQueues = useChatStore((s) => s.messageQueues);
    const updateSessionInList = useChatStore((s) => s.updateSessionInList);
    const prompting = useNotificationStore(useShallow(selectPromptingSessionIds));
    const sidebarOpen = useChatStore((s) => s.sidebarOpen);
    const collapsed = useChatStore((s) => s.sidebarCollapsed);
    const toggleCollapsed = useChatStore((s) => s.toggleSidebarCollapsed);
    const setSidebarOpen = useChatStore((s) => s.setSidebarOpen);
    const setCurrentSession = useChatStore((s) => s.setCurrentSession);
    const setMessages = useChatStore((s) => s.setMessages);
    const removeSession = useChatStore((s) => s.removeSession);
    const addPendingDelete = useChatStore((s) => s.addPendingDelete);
    const removePendingDelete = useChatStore((s) => s.removePendingDelete);
    const openSettings = useChatStore((s) => s.openSettings);
    const skillsOpen = useChatStore((s) => s.settingsSection === 'skills');
    const setShowMemoryDashboard = useChatStore((s) => s.setShowMemoryDashboard);
    const setShowUsageDashboard = useChatStore((s) => s.setShowUsageDashboard);
    const setShowSchedules = useChatStore((s) => s.setShowSchedules);
    const setShowDocLibrary = useChatStore((s) => s.setShowDocLibrary);
    const showMemory = useChatStore((s) => s.showMemoryDashboard);
    const showUsage = useChatStore((s) => s.showUsageDashboard);
    const showSchedules = useChatStore((s) => s.showSchedules);
    const unread = useNotificationStore(selectUnreadCount);
    const showNotifications = useNotificationStore((s) => s.showPanel);
    const setShowNotifications = useNotificationStore((s) => s.setShowPanel);

    const [query, setQuery] = useState('');
    const [hits, setHits] = useState<{ query: string; results: SessionSearchResult[]; truncated: boolean } | null>(null);
    const [searchError, setSearchError] = useState<string | null>(null);
    const [activeIdx, setActiveIdx] = useState(-1);
    const [deleteError, setDeleteError] = useState<string | null>(null);
    // A deleted chat stays on the server until its Undo runs out, as in the document library.
    const [pendingRemoval, setPendingRemoval] = useState<{ id: string } | null>(null);
    const pendingRemovalRef = useRef<{ id: string } | null>(null);
    const removalTimer = useRef<number | null>(null);
    const [rowError, setRowError] = useState<string | null>(null);
    const [copyNotice, setCopyNotice] = useState<string | null>(null);
    const copyNoticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const [contextMenu, setContextMenu] = useState<{
        sessionId: string;
        x: number;
        y: number;
        returnFocusTo: HTMLElement | null;
    } | null>(null);
    const [renameTargetId, setRenameTargetId] = useState<string | null>(null);
    const [showAutomated, setShowAutomated] = useState(readShowAutomated);

    useEffect(() => {
        if (renameTargetId) setRenameTargetId(null);
    }, [renameTargetId]);

    useEffect(() => () => {
        if (copyNoticeTimer.current) clearTimeout(copyNoticeTimer.current);
    }, []);
    const [foldedGroups, setFoldedGroups] = useState(readFoldedGroups);
    const [allChildrenOf, setAllChildrenOf] = useState<ReadonlySet<string>>(() => new Set());
    const phone = useMediaQuery(`(max-width: ${MOBILE_MAX_PX}px)`);
    // No hover to reveal a row's actions: give it the one menu a phone gets.
    const touch = useMediaQuery('(hover: none)');
    const searchRef = useRef<HTMLInputElement>(null);
    // What had focus before search took it, so Esc can give it back.
    const beforeSearch = useRef<HTMLElement | null>(null);

    // Opening or leaving a chat ends the search, so the full list comes back.
    useEffect(() => setQuery(''), [currentSessionId]);

    useEffect(() => {
        const focusSearch = () => {
            const active = document.activeElement;
            if (active instanceof HTMLElement && active !== searchRef.current) beforeSearch.current = active;
            if (collapsed) toggleCollapsed();
            requestAnimationFrame(() => searchRef.current?.focus());
        };
        window.addEventListener('gaia:focus-search', focusSearch);
        return () => window.removeEventListener('gaia:focus-search', focusSearch);
    }, [collapsed, toggleCollapsed]);

    const live: LiveRuns = useMemo(() => ({
        running: runningSessionIds,
        queued: queuedSessionIds,
        awaiting: awaitingBySession,
        prompting,
    }), [runningSessionIds, queuedSessionIds, awaitingBySession, prompting]);

    // Kept here, not in the row: a row is rebuilt when its chat moves to Needs you and back.
    // A first turn has no status between running and done, so "ran" outlives that gap.
    const ranIds = useRef(new Set<string>());
    const [finishedIds, setFinishedIds] = useState<ReadonlySet<string>>(() => new Set());
    useEffect(() => {
        const ran = ranIds.current;
        const started: string[] = [];
        const ended: string[] = [];
        for (const s of sessions) {
            const status = sessionRowStatus(s, live);
            if (status === 'running') { ran.add(s.id); started.push(s.id); continue; }
            if (status !== 'done' && status !== 'failed') continue;
            if (ran.delete(s.id) && s.id !== currentSessionId) ended.push(s.id);
        }
        setFinishedIds((was) => {
            const next = new Set(was);
            for (const id of started) next.delete(id);
            for (const id of ended) next.add(id);
            if (currentSessionId) next.delete(currentSessionId);
            return next.size === was.size && [...next].every((id) => was.has(id)) ? was : next;
        });
    }, [sessions, live, currentSessionId]);

    // Titles filter on every keystroke; message text comes from the backend.
    const q = query.trim();
    useEffect(() => {
        setActiveIdx(-1);
        setSearchError(null);
        if (!q) {
            setHits(null);
            return;
        }
        const ctrl = new AbortController();
        const timer = setTimeout(() => {
            api.searchSessions(q, showAutomated, ctrl.signal)
                .then(({ results, truncated }) => setHits({ query: q, results, truncated: !!truncated }))
                .catch((err) => {
                    if (ctrl.signal.aborted) return;
                    log.chat.error('Chat search failed', err);
                    setSearchError(getT()('sidebar.searchFailed', { error: requestErrorParam(err) }));
                    setHits({ query: q, results: [], truncated: false });
                });
        }, SEARCH_DEBOUNCE_MS);
        return () => {
            clearTimeout(timer);
            ctrl.abort();
        };
    }, [q, showAutomated]);
    const pending = !!q && hits?.query !== q;
    const contentHits = useMemo(
        () => (hits && hits.query === q ? new Map(hits.results.map((r) => [r.session_id, r])) : NO_HITS),
        [hits, q],
    );

    // The chat waiting on Undo is already gone from the list, so from the count too.
    const shownSessions = useMemo(
        () => (pendingRemoval ? sessions.filter((s) => s.id !== pendingRemoval.id) : sessions),
        [sessions, pendingRemoval],
    );
    const hiddenCount = hiddenAutomatedCount(shownSessions);
    const today = useToday();
    const groups = useMemo(() => {
        const needle = foldText(q);
        const list = q
            ? shownSessions.filter((s) => foldText(s.title).includes(needle) || contentHits.has(s.id))
            : shownSessions;
        return groupSessionsForList(list, live, { showAutomated, nest: !q, now: today });
    }, [shownSessions, q, contentHits, live, showAutomated, today]);
    const byId = useMemo(() => new Map(sessions.map((s) => [s.id, s])), [sessions]);
    const allGroups = useMemo(() => groupNames(sessions), [sessions]);
    const results = useMemo(() => (q ? groups.flatMap((g) => g.sessions) : []), [q, groups]);
    const picked = activeIdx >= 0 && results.length > 0 ? results[Math.min(activeIdx, results.length - 1)] : undefined;

    useEffect(() => {
        if (picked) document.getElementById(resultRowId(picked.id))?.scrollIntoView?.({ block: 'nearest' });
    }, [picked]);

    const toggleAutomated = useCallback(() => {
        setShowAutomated((on) => {
            try {
                localStorage.setItem(SHOW_AUTOMATED_KEY, on ? '0' : '1');
            } catch (err) {
                log.system.warn('Chat-list filter not saved; it will reset on reload.', err);
            }
            return !on;
        });
    }, []);

    const markRead = useCallback((id: string) => {
        updateSessionInList(id, { unread: false });
        // No rollback: flipping unread back would re-fire this effect in a tight loop.
        api.markSessionRead(id).catch((err) => {
            log.chat.error(`Could not mark chat ${id} read`, err);
            setRowError(getT()('sidebar.markReadFailed', { error: requestErrorParam(err) }));
        });
    }, [updateSessionInList]);

    // A reply that lands while you're looking at the chat is already read.
    const currentUnread = sessions.find((s) => s.id === currentSessionId)?.unread;
    useEffect(() => {
        if (!currentSessionId || !currentUnread) return;
        if (document.hasFocus()) {
            markRead(currentSessionId);
            return;
        }
        const onFocus = () => markRead(currentSessionId);
        window.addEventListener('focus', onFocus, { once: true });
        return () => window.removeEventListener('focus', onFocus);
    }, [currentSessionId, currentUnread, markRead]);

    // The row a phone user just pinned or unpinned; it changes groups, so it is followed and marked briefly.
    const [movedId, setMovedId] = useState<string | null>(null);
    // Pinning regroups the row and remounts it; a keyboard user's focus goes back to its pin button.
    const [pinFocusId, setPinFocusId] = useState<string | null>(null);
    useEffect(() => {
        if (pinFocusId) setPinFocusId(null);
    }, [pinFocusId]);
    // Undo brings the row back; a keyboard user's focus goes back onto it.
    const [restoreFocusId, setRestoreFocusId] = useState<string | null>(null);
    useEffect(() => {
        if (restoreFocusId) setRestoreFocusId(null);
    }, [restoreFocusId]);
    useEffect(() => {
        if (!movedId) return;
        const timer = setTimeout(() => setMovedId(null), 1200);
        return () => clearTimeout(timer);
    }, [movedId]);

    const pin = useCallback(async (id: string, pinned: boolean) => {
        setRowError(null);
        updateSessionInList(id, { pinned });
        try {
            await api.pinSession(id, pinned);
        } catch (err) {
            log.chat.error(`Could not ${pinned ? 'pin' : 'unpin'} chat ${id}`, err);
            updateSessionInList(id, { pinned: !pinned });
            setRowError(err instanceof Error ? err.message : getT()(pinned ? 'sidebar.pinFailed' : 'sidebar.unpinFailed'));
        }
    }, [updateSessionInList]);

    const rename = useCallback(async (id: string, draft: string) => {
        const title = draft.trim().slice(0, MAX_SESSION_TITLE_CHARS).trim();
        const previous = useChatStore.getState().sessions.find((x) => x.id === id)?.title;
        // Untouched draft: never cut an old over-long title the user didn't edit.
        if (!title || draft === previous || title === previous) return;
        setRowError(null);
        updateSessionInList(id, { title });
        try {
            // Explicit rename: pin against the auto-retitler (#2165).
            await api.updateSession(id, { title, title_is_custom: true });
        } catch (err) {
            log.chat.error(`Could not rename chat ${id}`, err);
            if (previous !== undefined) updateSessionInList(id, { title: previous });
            setRowError(err instanceof Error ? err.message : getT()('sidebar.renameFailed'));
        }
    }, [updateSessionInList]);

    const putFolded = useCallback((next: Set<string>) => {
        setFoldedGroups(next);
        saveFoldedGroups(next);
    }, []);

    const toggleFold = useCallback((name: string) => {
        const next = new Set(foldedGroups);
        if (!next.delete(name)) next.add(name);
        putFolded(next);
    }, [foldedGroups, putFolded]);

    // The last filing change, offered back for a few seconds.
    const [undo, setUndo] = useState<{ text: string; back: () => Promise<void> } | null>(null);
    const undoTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const holdUndo = useCallback(() => {
        if (undoTimer.current) clearTimeout(undoTimer.current);
        undoTimer.current = null;
    }, []);
    const startUndoClock = useCallback(() => {
        holdUndo();
        undoTimer.current = setTimeout(() => setUndo(null), UNDO_OFFER_MS);
    }, [holdUndo]);
    const offerUndo = useCallback((text: string, back: () => Promise<void>) => {
        setUndo({ text, back });
        startUndoClock();
    }, [startUndoClock]);
    useEffect(() => () => { if (undoTimer.current) clearTimeout(undoTimer.current); }, []);
    const takeUndo = useCallback(async () => {
        const offered = undo;
        if (!offered) return;
        if (undoTimer.current) clearTimeout(undoTimer.current);
        setUndo(null);
        setRowError(null);
        try {
            await offered.back();
        } catch (err) {
            log.chat.error('Could not undo the last filing change', err);
            setRowError(t('group.undoFailed', { error: err instanceof Error ? err.message : String(err) }));
        }
    }, [undo, t]);

    const fileUnder = useCallback(async (id: string, group: string | null) => {
        const updated = await api.setSessionGroup(id, group);
        updateSessionInList(id, { group: updated.group ?? null });
    }, [updateSessionInList]);

    const moveToGroup = useCallback(async (id: string, group: string | null) => {
        setRowError(null);
        const before = chatGroup(useChatStore.getState().sessions.find((x) => x.id === id) ?? ({} as Session));
        try {
            await fileUnder(id, group);
            setMovedId(id);
            offerUndo(group ? t('group.moved', { group }) : t('group.removed'), () => fileUnder(id, before));
        } catch (err) {
            log.chat.error(`Could not move chat ${id} to group ${group}`, err);
            setRowError(t('group.moveFailed', { error: err instanceof Error ? err.message : String(err) }));
        }
    }, [t, fileUnder, offerUndo]);

    /** Rename every chat in `name`'s group; null takes them all out of it. */
    const regroup = useCallback(async (name: string, to: string | null) => {
        const members = useChatStore.getState().sessions.filter((x) => chatGroup(x) === name).map((x) => x.id);
        setRowError(null);
        for (const id of members) updateSessionInList(id, { group: to });
        const before = foldedGroups;
        if (before.has(name)) {
            const next = new Set(before);
            next.delete(name);
            if (to) next.add(to);
            putFolded(next);
        }
        try {
            await api.renameSessionGroup(name, to);
            offerUndo(
                to === null ? t('group.ungrouped', { group: name }) : t('group.renamed', { group: to }),
                async () => {
                    if (to === null) for (const id of members) await fileUnder(id, name);
                    else {
                        await api.renameSessionGroup(to, name);
                        for (const id of members) updateSessionInList(id, { group: name });
                    }
                },
            );
        } catch (err) {
            log.chat.error(`Could not ${to === null ? 'ungroup' : 'rename'} group ${name}`, err);
            for (const id of members) updateSessionInList(id, { group: name });
            if (before.has(name)) putFolded(new Set(before));
            const error = err instanceof Error ? err.message : String(err);
            setRowError(t(to === null ? 'group.ungroupFailed' : 'group.renameFailed', { error }));
        }
    }, [foldedGroups, putFolded, t, updateSessionInList, fileUnder, offerUndo]);

    const [groupFocus, setGroupFocus] = useState<string | null>(null);
    useEffect(() => {
        if (groupFocus) setGroupFocus(null);
    }, [groupFocus]);
    const renameGroup = useCallback((name: string, draft: string, byKey: boolean) => {
        const to = cleanGroupName(draft);
        if (!to || to === name) return;
        if (byKey) setGroupFocus(to);
        void regroup(name, to);
    }, [regroup]);

    const stop = useCallback(async (id: string) => {
        setRowError(null);
        try {
            await api.cancelStream(id);
        } catch (err) {
            log.chat.error(`Could not stop chat ${id}`, err);
            setRowError(t('row.stopFailed', { error: err instanceof Error ? err.message : String(err) }));
        }
    }, [t]);

    const closeOnMobile = useCallback(() => {
        if (window.innerWidth <= MOBILE_MAX_PX) setSidebarOpen(false);
    }, [setSidebarOpen]);

    // Reads the open chat when called, so every row keeps the same handler across switches.
    const select = useCallback((id: string) => {
        const openId = useChatStore.getState().currentSessionId;
        if (id === openId) {
            // Still leaves Memory / Scheduled tasks for the open chat.
            setCurrentSession(id);
            closeOnMobile();
            return;
        }
        void cleanupAbandonedDraft(openId);
        setCurrentSession(id);
        setMessages([]);
        closeOnMobile();
    }, [setCurrentSession, setMessages, closeOnMobile]);
    const pinRow = useCallback((id: string, pinned: boolean, follow?: boolean, byKeyboard?: boolean) => {
        if (follow) setMovedId(id);
        if (byKeyboard) setPinFocusId(id);
        void pin(id, pinned);
    }, [pin]);
    const renameRow = useCallback((id: string, title: string) => void rename(id, title), [rename]);

    const onSearchKey = (e: KeyboardEvent<HTMLInputElement>) => {
        if (e.key === 'Escape') {
            e.preventDefault();
            setQuery('');
            // Back to where typing was, as closing a dialog does; the message box when nothing had focus.
            const back = beforeSearch.current;
            beforeSearch.current = null;
            const to = back?.isConnected && back !== document.body ? back : document.querySelector<HTMLElement>('.composer-input');
            if (to) to.focus(); else searchRef.current?.blur();
            return;
        }
        if (!q || results.length === 0 || e.nativeEvent.isComposing) return;
        const at = picked ? results.indexOf(picked) : -1;
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActiveIdx(Math.min(at + 1, results.length - 1));
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActiveIdx(Math.max(at - 1, 0));
        } else if (e.key === 'Enter') {
            e.preventDefault();
            select((picked ?? results[0]).id);
        }
    };

    const copyToClipboard = useCallback(async (text: string, noticeKey: 'row.sessionIdCopied' | 'row.titleCopied') => {
        setRowError(null);
        try {
            if (!navigator.clipboard?.writeText) {
                throw new Error('Clipboard is not available');
            }
            await navigator.clipboard.writeText(text);
            setCopyNotice(t(noticeKey));
            if (copyNoticeTimer.current) clearTimeout(copyNoticeTimer.current);
            copyNoticeTimer.current = setTimeout(() => setCopyNotice(null), 2000);
        } catch (err) {
            log.ui.warn('Could not copy chat details to clipboard', err);
            setCopyNotice(null);
            setRowError(t('row.copyFailed', { error: requestErrorText(err, t) }));
        }
    }, [t]);

    const openContextMenu = useCallback((sessionId: string, x: number, y: number, returnFocusTo: HTMLElement | null) => {
        setContextMenu({ sessionId, x, y, returnFocusTo });
    }, []);
    const copyId = useCallback((id: string) => void copyToClipboard(id, 'row.sessionIdCopied'), [copyToClipboard]);
    const copyTitle = useCallback((title: string) => void copyToClipboard(title, 'row.titleCopied'), [copyToClipboard]);

    const closeContextMenu = useCallback(() => setContextMenu(null), []);

    const commitPendingDelete = useCallback(async ({ id }: { id: string }, keepalive = false) => {
        // The guard against a poll resurrecting the chat covers only this in-flight
        // request; the Undo window itself must keep the chat in the store (shownSessions hides it).
        addPendingDelete(id);
        try {
            if (keepalive) await api.deleteSession(id, { keepalive: true });
            else await api.deleteSession(id);
            removeSession(id);
        } catch (err) {
            log.chat.error(`Delete failed for session ${id}`, err);
            setDeleteError(err instanceof Error ? err.message : getT()('sidebar.deleteFailed'));
        } finally {
            removePendingDelete(id);
            setPendingRemoval((p) => (p?.id === id ? null : p));
        }
    }, [addPendingDelete, removePendingDelete, removeSession]);

    /** Deletes the chat waiting on Undo now, if there is one. */
    const flushPendingDelete = useCallback((keepalive = false) => {
        if (removalTimer.current !== null) clearTimeout(removalTimer.current);
        removalTimer.current = null;
        const pending = pendingRemovalRef.current;
        pendingRemovalRef.current = null;
        if (pending) void commitPendingDelete(pending, keepalive);
    }, [commitPendingDelete]);

    // A running turn keeps running through the window; the backend delete cancels it at commit.
    const startDelete = useCallback((id: string) => {
        setDeleteError(null);
        flushPendingDelete();
        const pending = { id };
        pendingRemovalRef.current = pending;
        setPendingRemoval(pending);
        removalTimer.current = window.setTimeout(() => flushPendingDelete(), CHAT_DELETE_UNDO_MS);
    }, [flushPendingDelete]);

    const undoPendingDelete = useCallback(() => {
        if (removalTimer.current !== null) clearTimeout(removalTimer.current);
        removalTimer.current = null;
        const pending = pendingRemovalRef.current;
        pendingRemovalRef.current = null;
        setPendingRemoval(null);
        if (pending) {
            setRestoreFocusId(pending.id);
        }
    }, []);

    // Closing or reloading doesn't cancel a deletion; only Undo does. The delete goes out with
    // keepalive on unload so it lands after the page is gone.
    const flushOnClose = useRef(flushPendingDelete);
    flushOnClose.current = flushPendingDelete;
    useEffect(() => {
        const flush = () => flushOnClose.current(true);
        window.addEventListener('pagehide', flush);
        window.addEventListener('beforeunload', flush);
        return () => {
            window.removeEventListener('pagehide', flush);
            window.removeEventListener('beforeunload', flush);
            flush();
        };
    }, []);

    const isCollapsed = collapsed && !phone;
    const contextSession = contextMenu && !phone && !isCollapsed
        ? sessions.find((s) => s.id === contextMenu.sessionId) ?? null
        : null;
    const setSidebarCollapsed = useChatStore((s) => s.setSidebarCollapsed);
    const collapse = useCallback(() => setSidebarCollapsed(true), [setSidebarCollapsed]);
    const pane = useSidebarWidth(collapse);
    const resizable = !phone && !isCollapsed;

    const activity = useMemo(() => {
        let working = 0;
        let waiting = 0;
        for (const s of sessions) {
            if (!showAutomated && isAutomated(s)) continue;
            const status = sessionRowStatus(s, live);
            if (status === 'waiting') waiting++;
            else if (status === 'running' || status === 'queued') working++;
        }
        return { working, waiting };
    }, [sessions, live, showAutomated]);
    const busy = activity.working + activity.waiting > 0;
    const listRef = useRef<HTMLElement>(null);
    const [listScrolls, setListScrolls] = useState(false);
    useLayoutEffect(() => {
        const el = listRef.current;
        if (!el) { setListScrolls(false); return; }
        const measure = () => setListScrolls(el.scrollHeight > el.clientHeight + 1);
        measure();
        if (typeof ResizeObserver === 'undefined') return;
        const watch = new ResizeObserver(measure);
        watch.observe(el);
        return () => watch.disconnect();
    }, [groups, foldedGroups, allChildrenOf, isCollapsed]);
    /** Bring the first row (or folded group) that is working, or waiting on the user, into view and focus it. */
    const jumpTo = (kind: 'working' | 'waiting') => {
        const selector = kind === 'waiting'
            ? '.sb-row[data-status="waiting"] .sb-row-main, .sb-group-toggle .sb-dot.is-waiting'
            : '.sb-row[data-status="running"] .sb-row-main, .sb-row[data-status="queued"] .sb-row-main, .sb-group-toggle .sb-dot.is-running';
        const target = listRef.current?.querySelector(selector)?.closest('button');
        if (!target) return;
        target.scrollIntoView?.({ block: 'nearest' });
        target.focus();
    };
    const activityLabel = () => {
        const working = ref(pluralKey('session.activity.working', activity.working), { n: activity.working });
        const waiting = ref(pluralKey('session.activity.waiting', activity.waiting), { n: activity.waiting });
        const both = activity.working > 0 && activity.waiting > 0;
        return t('session.activity.rail', {
            activity: both ? ref('session.activity.both', { working, waiting }) : activity.working > 0 ? working : waiting,
        });
    };

    const renderRow = (s: Session, g: ListGroup, nested: boolean) => {
        const status = sessionRowStatus(s, live);
        const parent = !nested && g.label === 'Needs you' ? listedParent(s, byId) : undefined;
        const canStop = status === 'running' || status === 'queued' || status === 'waiting';
        return (
            <SessionRow
                key={s.id}
                session={s}
                nested={nested}
                origin={parent ? shownChatTitle(t, parent) : null}
                onStop={isChildSession(s) && canStop ? (id) => void stop(id) : undefined}
                groups={allGroups}
                onMoveToGroup={isChildSession(s) ? undefined : (id, group) => void moveToGroup(id, group)}
                // Memory and Usage replace the chat on screen, so its row is the one selected.
                active={s.id === currentSessionId && !showMemory && !showUsage}
                phone={phone || touch}
                moved={s.id === movedId}
                finished={finishedIds.has(s.id)}
                focusPin={s.id === pinFocusId}
                focusRow={s.id === restoreFocusId}
                contextOpen={contextSession?.id === s.id}
                startRename={renameTargetId === s.id}
                status={status}
                queuePlace={queuedSessionIds.indexOf(s.id) + 1}
                unsent={messageQueues[s.id]?.length ?? 0}
                failed={messageQueues[s.id]?.filter((m) => m.state === 'failed').length ?? 0}
                onSelect={select}
                onDelete={startDelete}
                onPin={pinRow}
                onRename={renameRow}
                onCopyId={copyId}
                onCopyTitle={copyTitle}
                onContextMenu={openContextMenu}
                rowId={q ? resultRowId(s.id) : undefined}
                kbdActive={picked?.id === s.id}
                titleMatch={q ? splitMatch(s.title, q) : null}
                snippet={contentHits.get(s.id)?.field === 'message' ? contentHits.get(s.id)!.snippet : null}
            />
        );
    };

    const nav = [
        { key: 'memory', label: t('sidebar.memory'), icon: Brain, on: showMemory, onClick: () => { setShowMemoryDashboard(true); closeOnMobile(); } },
        { key: 'usage', label: t('sidebar.usage'), icon: BarChart3, on: showUsage, onClick: () => { setShowUsageDashboard(true); closeOnMobile(); } },
        { key: 'schedules', label: t('sidebar.schedules'), icon: Clock, on: showSchedules, onClick: () => { setShowSchedules(true); closeOnMobile(); } },
        { key: 'connectors', label: t('settings.section.connectors'), icon: Plug, on: false, onClick: () => { openSettings('connectors'); closeOnMobile(); } },
        { key: 'documents', label: t('sidebar.documents'), icon: FileText, on: false, onClick: () => { setShowDocLibrary(true); closeOnMobile(); } },
        { key: 'skills', label: t('settings.section.skills'), icon: Sparkles, on: skillsOpen, onClick: () => { openSettings('skills'); closeOnMobile(); } },
    ];

    return (
        <aside
            className={`sb${sidebarOpen ? ' is-open' : ''}${isCollapsed ? ' is-collapsed' : ''}${pane.resizing ? ' is-resizing' : ''}`}
            style={resizable ? { width: pane.width, minWidth: pane.width } : undefined}
            aria-label={t('sidebar.label')}
        >
            {resizable && pane.handle}
            <div className="sb-top">
                {/* The icon stays when collapsed: with no title bar it is the app's mark. */}
                <div className="sb-brand">
                    <img src={gaiaRobot} alt="" width={22} height={22} />
                    {!isCollapsed && <span>{APP_NAME}</span>}
                </div>
                <button
                    type="button"
                    className="sb-icon-btn"
                    onClick={phone ? () => setSidebarOpen(false) : toggleCollapsed}
                    aria-label={isCollapsed ? t('sidebar.expand') : t('sidebar.collapse')}
                    title={t.hint(isCollapsed ? t('sidebar.expand') : t('sidebar.collapse'), formatShortcut('Mod+B'))}
                >
                    {phone ? <X size={17} /> : <PanelLeft size={17} />}
                </button>
            </div>

            <div className="sb-actions">
                {isCollapsed ? (
                    <button type="button" className="sb-nav-item" onClick={() => window.dispatchEvent(new CustomEvent('gaia:focus-search'))} aria-label={t('sidebar.search')}>
                        <Search size={16} aria-hidden="true" />
                    </button>
                ) : (
                    <label className="sb-search">
                        <Search size={14} aria-hidden="true" />
                        <input
                            ref={searchRef}
                            type="search"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            onKeyDown={onSearchKey}
                            onFocus={(e) => { if (e.relatedTarget instanceof HTMLElement) beforeSearch.current = e.relatedTarget; }}
                            {...CLAIMS_ESCAPE}
                            placeholder={t.bare('sidebar.search')}
                            aria-label={t.hint(t('sidebar.search'), formatShortcut('Mod+K'))}
                            aria-controls="sb-chat-list"
                            aria-activedescendant={picked ? resultRowId(picked.id) : undefined}
                        />
                    </label>
                )}
                <p className="sb-sr-only" role="status" aria-live="polite">
                    {q && !pending
                        ? results.length === 0
                            ? t('sidebar.noMatch')
                            : t.plural('sidebar.matchCount', results.length)
                        : ''}
                </p>
                <button type="button" className="sb-nav-item" onClick={() => { onNewChat(); closeOnMobile(); }} title={t.hint(t('sidebar.newChat'), formatShortcut(newChatShortcut()))}>
                    <SquarePen size={16} aria-hidden="true" />
                    {!isCollapsed && <span className="sb-nav-label">{t('sidebar.newChat')}</span>}
                    {!isCollapsed && !phone && (
                        <kbd className="sb-nav-kbd" dir="ltr" aria-hidden="true">{formatShortcut(newChatShortcut())}</kbd>
                    )}
                </button>
                {nav.map(({ key, label, icon: Icon, on, onClick }) => (
                    <button
                        key={key}
                        type="button"
                        className={`sb-nav-item${on ? ' is-active' : ''}`}
                        onClick={onClick}
                        aria-current={on ? 'page' : undefined}
                        aria-label={label}
                        title={isCollapsed ? label : undefined}
                    >
                        <Icon size={16} aria-hidden="true" />
                        {!isCollapsed && <span>{label}</span>}
                    </button>
                ))}
                {isCollapsed && busy && (
                    <button type="button" className="sb-nav-item sb-activity" onClick={toggleCollapsed} aria-label={activityLabel()} title={activityLabel()}>
                        {activity.working > 0 && (
                            <span className="sb-activity-part"><span className="sb-dot is-running" aria-hidden="true" />{activity.working}</span>
                        )}
                        {activity.waiting > 0 && (
                            <span className="sb-activity-part"><StateMark status="waiting" />{activity.waiting}</span>
                        )}
                    </button>
                )}
            </div>

            {!isCollapsed && (
                <nav ref={listRef} className="sb-list" id="sb-chat-list" aria-label={t('sidebar.recent')}>
                    {!q && listScrolls && busy && (
                        <div className="sb-activity-line" role="group" aria-label={t('session.activity.label')}>
                            {activity.working > 0 && (
                                <button type="button" onClick={() => jumpTo('working')}>
                                    <span className="sb-dot is-running" aria-hidden="true" />
                                    {t('session.activity.workingShort', { n: activity.working })}
                                </button>
                            )}
                            {activity.working > 0 && activity.waiting > 0 && <span aria-hidden="true">·</span>}
                            {activity.waiting > 0 && (
                                <button type="button" onClick={() => jumpTo('waiting')}>
                                    <StateMark status="waiting" />
                                    {t.plural('session.activity.waiting', activity.waiting)}
                                </button>
                            )}
                        </div>
                    )}
                    {groups.length === 0 && (
                        <p className="sb-empty">{q ? (pending ? t('sidebar.searching') : t('sidebar.noMatch')) : t('sidebar.empty')}</p>
                    )}
                    {groups.map((g) => {
                        const top = g.sessions.filter((s) => !g.nested.has(s.id));
                        const named = g.label === 'Group' && g.name ? g.name : null;
                        const folded = !!named && foldedGroups.has(named);
                        // Folded, a group still shows where you are: the open chat, under the chat that started it.
                        const holdsOpen = (s: Session) => s.id === currentSessionId
                            || (g.children.get(s.id) ?? []).some((k) => k.id === currentSessionId);
                        const open = folded ? top.filter(holdsOpen) : top;
                        const statuses = g.sessions.map((s) => sessionRowStatus(s, live));
                        const working = statuses.includes('waiting') ? 'waiting'
                            : statuses.some((st) => st === 'running' || st === 'queued') ? 'running' : null;
                        return (
                            <section key={named ? `group:${named}` : g.label} className={`sb-group${g.label === 'Needs you' ? ' is-needs-you' : ''}${named ? ' is-named' : ''}${folded ? ' is-folded' : ''}`}>
                                {named ? (
                                    <GroupHeader
                                        name={named}
                                        count={top.length}
                                        folded={folded}
                                        status={working}
                                        phone={phone || touch}
                                        focusToggle={groupFocus === named}
                                        onFold={() => toggleFold(named)}
                                        onRename={renameGroup}
                                        onUngroup={(name) => void regroup(name, null)}
                                    />
                                ) : (
                                    <h2 className="sb-group-label">{t(GROUP_LABEL[g.label as keyof typeof GROUP_LABEL])}</h2>
                                )}
                                {open.length > 0 && (
                                    <ul>
                                        {open.flatMap((s) => {
                                            const kids = g.children.get(s.id) ?? [];
                                            const all = allChildrenOf.has(s.id);
                                            const shown = folded
                                                ? kids.filter((k) => k.id === currentSessionId)
                                                : all ? kids : childrenToShow(kids, live, currentSessionId);
                                            const rows = [renderRow(s, g, false), ...shown.map((k) => renderRow(k, g, true))];
                                            if (!folded && kids.length > SHOWN_CHILDREN) {
                                                rows.push(
                                                    <li key={`${s.id}:more`} className="sb-row is-child sb-row-more-kids">
                                                        <button
                                                            type="button"
                                                            className="sb-row-main sb-more-kids"
                                                            aria-expanded={all}
                                                            onClick={() => setAllChildrenOf((was) => {
                                                                const next = new Set(was);
                                                                if (!next.delete(s.id)) next.add(s.id);
                                                                return next;
                                                            })}
                                                        >
                                                            {all ? t('group.showFewer') : t.plural('group.showMore', kids.length - shown.length)}
                                                        </button>
                                                    </li>,
                                                );
                                            }
                                            return rows;
                                        })}
                                    </ul>
                                )}
                            </section>
                        );
                    })}
                    {hiddenCount > 0 && (
                        <button
                            type="button"
                            className="sb-filter"
                            onClick={toggleAutomated}
                            aria-pressed={showAutomated}
                        >
                            {showAutomated
                                ? t('sidebar.hideBackground')
                                : t.plural('sidebar.showBackground', hiddenCount)}
                        </button>
                    )}
                    {q && hits?.query === q && hits.truncated && (
                        <p className="sb-empty">{t('sidebar.searchCapped', { n: hits.results.length })}</p>
                    )}
                    {undo && (
                        <p className="sb-notice" role="status" onMouseEnter={holdUndo} onMouseLeave={startUndoClock} onFocus={holdUndo} onBlur={startUndoClock}>
                            <span><bdi dir="auto">{undo.text}</bdi></span>
                            <button type="button" className="sb-notice-undo" onClick={() => void takeUndo()}>{t('group.undo')}</button>
                        </p>
                    )}
                    {searchError && <p className="sb-error" role="alert">{searchError}</p>}
                    {deleteError && <p className="sb-error" role="alert">{deleteError}</p>}
                    {rowError && <p className="sb-error" role="alert">{rowError}</p>}
                </nav>
            )}

            {!isCollapsed && copyNotice && (
                <div className="sb-copy-toast" role="status" aria-live="polite">
                    <Check size={13} aria-hidden="true" />
                    <span>{copyNotice}</span>
                </div>
            )}
            {!isCollapsed && pendingRemoval && (
                <div key={pendingRemoval.id} className="sb-copy-toast sb-delete-toast" role="status">
                    <Trash2 size={13} aria-hidden="true" />
                    <span>{t('sidebar.chatDeleted')}</span>
                    {/* The Delete button just left with its row; keep keyboard focus in the sidebar. */}
                    <button type="button" className="sb-delete-undo" onClick={undoPendingDelete} autoFocus>
                        <Undo2 size={12} aria-hidden="true" /> {t('docs.undo')}
                    </button>
                </div>
            )}
            {!isCollapsed && <DownloadChip />}
            <div className="sb-bottom">
                {!isCollapsed && <ModelStatusPill />}
                <div className="sb-bottom-actions">
                    <button
                        type="button"
                        className={`sb-icon-btn${showNotifications ? ' is-active' : ''}`}
                        onClick={() => setShowNotifications(!showNotifications)}
                        aria-label={unread > 0 ? t('sidebar.notificationsUnread', { n: unread }) : t('sidebar.notifications')}
                        aria-expanded={showNotifications}
                        title={t('sidebar.notifications')}
                    >
                        <Bell size={16} />
                        {unread > 0 && <span className="sb-badge" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}
                    </button>
                    {onMobileAccess && (
                        <button
                            type="button"
                            className={`sb-icon-btn${tunnelActive ? ' is-active' : ''}`}
                            onClick={onMobileAccess}
                            aria-label={tunnelActive ? t('sidebar.mobileAccessOn') : t('sidebar.mobileAccess')}
                            title={t('sidebar.mobileAccess')}
                        >
                            <Smartphone size={16} />
                        </button>
                    )}
                    {devicesListening && (
                        <button
                            type="button"
                            className="sb-icon-btn is-active"
                            onClick={() => openSettings('devices')}
                            aria-label={t('sidebar.devicesOn')}
                            title={t('sidebar.devicesOn')}
                        >
                            <TabletSmartphone size={16} />
                        </button>
                    )}
                    <button type="button" className="sb-icon-btn" onClick={() => openSettings()} aria-label={t('sidebar.settings')} title={t.hint(t('sidebar.settings'), formatShortcut('Mod+,'))}>
                        <Settings size={16} />
                    </button>
                </div>
            </div>
            {contextMenu && contextSession && (
                <SessionContextMenu
                    session={contextSession}
                    x={contextMenu.x}
                    y={contextMenu.y}
                    returnFocusTo={contextMenu.returnFocusTo}
                    onClose={closeContextMenu}
                    onRename={() => {
                        const id = contextSession.id;
                        closeContextMenu();
                        setRenameTargetId(id);
                    }}
                    onPin={() => {
                        const id = contextSession.id;
                        const next = !contextSession.pinned;
                        closeContextMenu();
                        void pin(id, next);
                    }}
                    onCopyId={() => {
                        const id = contextSession.id;
                        closeContextMenu();
                        void copyToClipboard(id, 'row.sessionIdCopied');
                    }}
                    onCopyTitle={() => {
                        const title = shownChatTitle(t, contextSession);
                        closeContextMenu();
                        void copyToClipboard(title, 'row.titleCopied');
                    }}
                    onDelete={() => {
                        const id = contextSession.id;
                        closeContextMenu();
                        startDelete(id);
                    }}
                    onStop={isChildSession(contextSession)
                        && ['running', 'queued', 'waiting'].includes(sessionRowStatus(contextSession, live) ?? '')
                        ? () => {
                            const id = contextSession.id;
                            closeContextMenu();
                            void stop(id);
                        }
                        : undefined}
                    pinnable={!isChildSession(contextSession)}
                />
            )}
        </aside>
    );
}
