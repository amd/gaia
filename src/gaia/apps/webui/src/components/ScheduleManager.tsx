// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState, useCallback, useRef, useId } from 'react';
import { X, Plus, Clock, Play, Pause, Trash2, ChevronDown, ChevronUp, MessageSquare, Zap, Pencil, Bot, Undo2 } from 'lucide-react';
import { useChatStore } from '../stores/chatStore';
import { useScheduleStore } from '../stores/scheduleStore';
import { log } from '../utils/logger';
import type { Schedule, ScheduleResult, ParsedSchedule } from '../types';
import { ApiError } from '../services/api';
import { parseScheduleInput } from '../services/scheduleApi';
import { stripIsolates, type MessageKey, type Say } from '../i18n/registry';
import { dateLocale, translator, useT } from '../i18n/useT';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { everyPhrase, kindLabel } from './settings/AutomationsSettings';
import { automationRepeatPhrase } from '../utils/automationSchedule';
import type { Automation } from '../services/automationsApi';
import { REMOVE_UNDO_MS } from '../utils/undo';
import './ScheduleManager.css';

const STATUS_LABEL: Record<Schedule['status'], MessageKey> = {
    active: 'schedules.status.active',
    paused: 'schedules.status.paused',
    cancelled: 'schedules.status.cancelled',
};

import { describeSchedule, formatClock, formatNextRun, formatTime, formatTimeOfDay, isCountdownRange } from '../utils/scheduleText';
import { setVisibleInterval } from '../utils/visibleInterval';

// The session panel words a schedule the same way, without loading this dialog.
export { describeSchedule, formatNextRun };

/** Format days_of_week array to human string. */
function formatDays(days: number[], say: Say): string {
    if (days.length === 5 && !days.includes(5) && !days.includes(6)) return say('schedules.days.weekdays');
    if (days.length === 2 && days.includes(5) && days.includes(6)) return say('schedules.days.weekends');
    if (days.length === 7) return say('schedules.days.every');
    return days.map((d) => say(`schedules.day.${d}` as MessageKey)).join(say('schedules.days.join'));
}

/** Quick picks for "When to run"; the value is what the schedule parser reads. */
const WHEN_PRESETS: Array<{ label: MessageKey; value: string }> = [
    { label: 'schedules.preset.morning', value: 'daily at 8am' },
    { label: 'schedules.preset.weekdays', value: 'weekdays at 9am' },
    { label: 'schedules.preset.hourly', value: 'every 1h' },
];

/** What the user typed when the schedule was made, so Edit starts from their own words. */
export function scheduleInputText(schedule: Schedule): string {
    if (schedule.schedule_config) {
        try {
            const raw = (JSON.parse(schedule.schedule_config) as { raw_input?: unknown }).raw_input;
            if (typeof raw === 'string' && raw.trim()) return raw;
        } catch (err) {
            log.ui.warn(`Schedule "${schedule.name}" has an unreadable schedule_config`, err);
        }
    }
    // Rows saved before the input was kept: the description reads back for most shapes, and the preview says if not.
    return schedule.description;
}

function ScheduleCard({ schedule, onEdit, onDelete }: { schedule: Schedule; onEdit: (schedule: Schedule) => void; onDelete: (schedule: Schedule) => void }) {
    const t = useT();
    const { selectedSchedule, selectSchedule, updateScheduleStatus, runScheduleNow, results, resultsLoading, loadSchedules, loadResults } = useScheduleStore();
    const { setCurrentSession, setShowSchedules } = useChatStore();
    const isSelected = selectedSchedule === schedule.name;
    const described = describeSchedule(schedule.description_parts, t);

    // Live countdown: tick every second when next_run_at is < 60s away
    const [now, setNow] = useState(() => new Date());
    const tickRef = useRef<ReturnType<typeof setInterval> | null>(null);

    useEffect(() => {
        const needsTick = schedule.status === 'active' && isCountdownRange(schedule.next_run_at);
        if (needsTick && !tickRef.current) {
            tickRef.current = setInterval(() => {
                setNow(new Date());
                // When countdown reaches 0, refresh schedule list to get updated run info
                if (schedule.next_run_at && new Date(schedule.next_run_at).getTime() <= Date.now()) {
                    loadSchedules();
                }
            }, 1000);
        } else if (!needsTick && tickRef.current) {
            clearInterval(tickRef.current);
            tickRef.current = null;
        }
        return () => {
            if (tickRef.current) {
                clearInterval(tickRef.current);
                tickRef.current = null;
            }
        };
    }, [schedule.status, schedule.next_run_at, loadSchedules]);

    // Auto-refresh results when a new run completes (last_run_at changes)
    const prevRunRef = useRef(schedule.last_run_at);
    useEffect(() => {
        if (isSelected && schedule.last_run_at !== prevRunRef.current) {
            prevRunRef.current = schedule.last_run_at;
            loadResults(schedule.name);
        }
    }, [isSelected, schedule.last_run_at, schedule.name, loadResults]);

    // Flash effect when a run just completed (within last 5 seconds)
    const justRan = schedule.last_run_at && (Date.now() - new Date(schedule.last_run_at).getTime()) < 5000;

    const handleToggleStatus = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        const newStatus = schedule.status === 'active' ? 'paused' : 'active';
        log.ui.info(`Schedule "${schedule.name}": ${schedule.status} -> ${newStatus}`);
        updateScheduleStatus(schedule.name, newStatus);
    }, [schedule.name, schedule.status, updateScheduleStatus]);

    const handleRunNow = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        log.ui.info(`Schedule "${schedule.name}": run now`);
        void runScheduleNow(schedule.name);
    }, [schedule.name, runScheduleNow]);

    const handleDelete = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        onDelete(schedule);
    }, [onDelete, schedule]);

    const handleEdit = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        onEdit(schedule);
    }, [onEdit, schedule]);

    const handleToggleHistory = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        selectSchedule(isSelected ? null : schedule.name);
    }, [isSelected, schedule.name, selectSchedule]);

    const handleOpenChat = useCallback((e: React.MouseEvent) => {
        e.stopPropagation();
        if (schedule.session_id) {
            log.ui.info(`Opening chat session for schedule "${schedule.name}"`);
            setCurrentSession(schedule.session_id);
            setShowSchedules(false);
        }
    }, [schedule.session_id, schedule.name, setCurrentSession, setShowSchedules]);

    return (
        <div
            className={`schedule-card ${isSelected ? 'selected' : ''} ${justRan ? 'just-ran' : ''}`}
            onClick={() => selectSchedule(isSelected ? null : schedule.name)}
        >
            <div className="schedule-card-header">
                <span className="schedule-card-name" dir="auto" title={schedule.name}>{schedule.name}</span>
                <span className={`schedule-card-status ${schedule.status}`}>{t(STATUS_LABEL[schedule.status])}</span>
            </div>
            {schedule.allow_desktop && <div className="schedule-desktop-badge">{t('schedules.desktopAllowed')}</div>}
            <div className="schedule-card-prompt" dir="auto" title={schedule.prompt}>{schedule.prompt}</div>
            <div className="schedule-card-meta">
                <span title={stripIsolates(described ?? schedule.description)}><Clock size={11} /> {described ?? <bdi>{schedule.description}</bdi>}</span>
                <span>{t('schedules.card.runs', { n: schedule.run_count })}</span>
                {schedule.error_count > 0 && <span>{t('schedules.card.errors', { n: schedule.error_count })}</span>}
                <span>{t.compose((say, code) => say('schedules.card.last', { when: formatTime(schedule.last_run_at, say, undefined, dateLocale(translator(code))) }))}</span>
                <span>{t.compose((say, code) => say('schedules.card.next', { when: schedule.status === 'paused' ? say('schedules.status.paused') : formatNextRun(schedule.next_run_at, now, say, dateLocale(translator(code))) }))}</span>
            </div>
            {schedule.last_error && !(isSelected && !resultsLoading && results.some((r) => r.error)) && (
                <div className="schedule-card-error">{t('schedules.card.lastFailed', { error: schedule.last_error })}</div>
            )}
            <div className="schedule-card-actions">
                {schedule.session_id && (
                    <button className="btn-sm chat" onClick={handleOpenChat} title={t('schedules.card.openChatTitle')}>
                        <MessageSquare size={11} /> {t('schedules.card.openChat')}
                    </button>
                )}
                <button
                    className="btn-sm"
                    onClick={handleRunNow}
                    disabled={schedule.running}
                    title={t('schedules.card.runNowTitle')}
                >
                    <Zap size={11} /> {t(schedule.running ? 'schedules.card.running' : 'schedules.card.runNow')}
                </button>
                <button className="btn-sm" onClick={handleToggleStatus} title={t(schedule.status === 'active' ? 'schedules.card.pause' : 'schedules.card.resume')}>
                    {schedule.status === 'active'
                        ? <><Pause size={11} /> {t('schedules.card.pause')}</>
                        : <><Play size={11} /> {t('schedules.card.resume')}</>}
                </button>
                <button className="btn-sm" onClick={handleEdit} disabled={schedule.running} title={t('schedules.card.editTitle')}>
                    <Pencil size={11} /> {t('schedules.card.edit')}
                </button>
                <button className={`btn-sm danger`} onClick={handleDelete} title={t('schedules.card.delete')}>
                    <Trash2 size={11} /> {t('schedules.card.delete')}
                </button>
                <button className="btn-sm schedule-history-toggle" onClick={handleToggleHistory} aria-expanded={isSelected}>
                    {isSelected ? <ChevronUp size={11} /> : <ChevronDown size={11} />} {t('schedules.card.pastRuns')}
                </button>
            </div>
            {isSelected && (
                <div className="schedule-results">
                    <h4>{t('schedules.history')}</h4>
                    {resultsLoading ? (
                        <p className="schedule-results-empty">{t('schedules.historyLoading')}</p>
                    ) : results.length === 0 ? (
                        <p className="schedule-results-empty">{t('schedules.historyEmpty')}</p>
                    ) : (
                        <div className="schedule-results-list">
                            {results.map((r) => (
                                <div key={r.id} className="schedule-result-item">
                                    <div className="schedule-result-time">{t.compose((say, code) => formatTime(r.executed_at, say, undefined, dateLocale(translator(code))))}</div>
                                    {r.error ? (
                                        <div className="schedule-result-content schedule-result-error"><bdi>{r.error}</bdi></div>
                                    ) : (
                                        <div className="schedule-result-content">{r.result ? <bdi>{r.result}</bdi> : t('schedules.noOutput')}</div>
                                    )}
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}

/** The store's epoch seconds as the ISO string the schedule formatters read; null for never. */
function epochIso(seconds: number): string | null {
    return seconds > 0 ? new Date(seconds * 1000).toISOString() : null;
}

/** Something GAIA set up when asked in chat: the automations store, shown here so every schedule is in one place. */
function AutomationCard({ item, onDelete }: { item: Automation; onDelete: (item: Automation) => void }) {
    const t = useT();
    const { setAutomationPaused } = useScheduleStore();
    const repeat = item.every_seconds > 0
        ? (item.days ? automationRepeatPhrase(item, t) : null) ?? everyPhrase(item.every_seconds, t)
        : null;
    const detail = item.say || item.prompt;
    const status = item.paused ? 'paused' : 'active';
    return (
        <div className="schedule-card automation" data-automation={item.id}>
            <div className="schedule-card-header">
                <span className="schedule-card-name" dir="auto" title={item.name}>{item.name}</span>
                <span className="schedule-card-origin" title={t.bare('schedules.fromChat')}>
                    <Bot size={11} aria-hidden="true" /> {kindLabel(item, t)}
                </span>
                <span className={`schedule-card-status ${status}`}>{t(STATUS_LABEL[status])}</span>
            </div>
            {detail && <div className="schedule-card-prompt" dir="auto" title={detail}>{detail}</div>}
            <div className="schedule-card-meta">
                {repeat && <span title={repeat}><Clock size={11} /> {repeat}</span>}
                <span>{t('schedules.card.runs', { n: item.runs })}</span>
                <span>{t.compose((say, code) => say('schedules.card.last', { when: formatTime(epochIso(item.last_run_at), say, undefined, dateLocale(translator(code))) }))}</span>
                <span>{t.compose((say, code) => say('schedules.card.next', { when: item.paused ? say('schedules.status.paused') : formatNextRun(epochIso(item.next_at), undefined, say, dateLocale(translator(code))) }))}</span>
            </div>
            {item.failures > 0 && (
                <div className="schedule-card-error">{t.plural('settings.automations.failing', item.failures)}</div>
            )}
            <div className="schedule-card-actions">
                <button className="btn-sm" onClick={() => void setAutomationPaused(item.id, !item.paused)} title={t(item.paused ? 'schedules.card.resume' : 'schedules.card.pause')}>
                    {item.paused
                        ? <><Play size={11} /> {t('schedules.card.resume')}</>
                        : <><Pause size={11} /> {t('schedules.card.pause')}</>}
                </button>
                <button className="btn-sm danger" onClick={() => onDelete(item)} title={t('schedules.card.delete')}>
                    <Trash2 size={11} /> {t('schedules.card.delete')}
                </button>
            </div>
        </div>
    );
}

export function ScheduleManager() {
    const t = useT();
    const { setShowSchedules, openSettings } = useChatStore();
    const { schedules, automations, automationsDeliver, automationsError, loading, error, actionError, loadSchedules, loadAutomations, createSchedule, editSchedule, deleteSchedule, removeAutomation, dismissActionError } = useScheduleStore();
    const close = useCallback(() => setShowSchedules(false), [setShowSchedules]);
    useEscapeToClose(true, close);
    const dialogRef = useRef<HTMLDivElement>(null);
    useFocusTrap(dialogRef, true);
    useDialogFocus(dialogRef, true);

    // Create form state
    const [draft] = useState(() => useScheduleStore.getState().draft);
    const [showCreate, setShowCreate] = useState(draft !== null);
    const [nlInput, setNlInput] = useState(draft?.when ?? '');
    const [scheduleName, setScheduleName] = useState(draft?.name ?? '');
    const [allowDesktop, setAllowDesktop] = useState(false);
    const [schedulePrompt, setSchedulePrompt] = useState(draft?.prompt ?? '');
    const [parsed, setParsed] = useState<ParsedSchedule | null>(null);
    const [parsing, setParsing] = useState(false);
    const [creating, setCreating] = useState(false);
    const [formError, setFormError] = useState<string | null>(null);
    // The schedule the form is changing; null when it makes a new one.
    const [editing, setEditing] = useState<string | null>(null);
    const formRef = useRef<HTMLDivElement>(null);
    const [nameTaken, setNameTaken] = useState(false);
    const fieldId = useId();
    const scheduleFieldId = `${fieldId}-when`;
    const scheduleErrorId = `${fieldId}-when-error`;
    const scheduleHintId = `${fieldId}-when-hint`;
    const nameFieldId = `${fieldId}-name`;
    const nameErrorId = `${fieldId}-name-error`;
    const nameHintId = `${fieldId}-name-hint`;
    const promptFieldId = `${fieldId}-prompt`;
    const scheduleRejected = !parsing && parsed !== null && !parsed.valid;
    // The parser's reason is English; with no English in the input, the hint says what to fix.
    const showRejectReason = scheduleRejected && /[A-Za-z]/.test(nlInput);

    useEffect(() => {
        // A draft is an unsaved new schedule; an edit in progress is not one.
        if (editing) return;
        const filled = nlInput.trim() || scheduleName.trim() || schedulePrompt.trim();
        useScheduleStore.getState().setDraft(filled ? { when: nlInput, name: scheduleName, prompt: schedulePrompt } : null);
    }, [editing, nlInput, scheduleName, schedulePrompt]);

    // Debounced parse of NL input
    const parseTimerRef = useRef<number | null>(null);

    useEffect(() => {
        if (!nlInput.trim()) {
            setParsed(null);
            return;
        }
        if (parseTimerRef.current) clearTimeout(parseTimerRef.current);
        parseTimerRef.current = window.setTimeout(async () => {
            setParsing(true);
            try {
                const result = await parseScheduleInput(nlInput);
                setParsed(result);
            } catch {
                setParsed(null);
            } finally {
                setParsing(false);
            }
        }, 400);
        return () => { if (parseTimerRef.current) clearTimeout(parseTimerRef.current); };
    }, [nlInput]);

    // Load on mount + poll every 5s so we see updates when tasks fire
    useEffect(() => {
        log.ui.info('Schedule Manager opened');
        const load = () => { void loadSchedules(); void loadAutomations(); };
        load();
        const stop = setVisibleInterval(load, 5000);
        return () => {
            stop();
            dismissActionError();
        };
    }, [loadSchedules, loadAutomations, dismissActionError]);

    // Allow creation if all 3 fields are filled. parsed?.valid is a bonus
    // (shows preview) but not a hard gate — the backend validates on create.
    const canCreate = nlInput.trim() && scheduleName.trim() && schedulePrompt.trim()
        && (parsed === null || parsed.valid);  // block only if parse explicitly returned invalid

    const closeForm = useCallback(() => {
        setShowCreate(false);
        setEditing(null);
        setFormError(null);
        setNameTaken(false);
        setParsed(null);
        setNlInput('');
        setScheduleName('');
        setSchedulePrompt('');
        setAllowDesktop(false);
    }, []);

    const startEdit = useCallback((schedule: Schedule) => {
        setEditing(schedule.name);
        setScheduleName(schedule.name);
        setSchedulePrompt(schedule.prompt);
        setAllowDesktop(schedule.allow_desktop === true);
        setNlInput(scheduleInputText(schedule));
        setFormError(null);
        setShowCreate(true);
        log.ui.info(`Editing schedule "${schedule.name}"`);
    }, []);

    // The form sits above the list, so bring it into view when a card opens it.
    useEffect(() => {
        if (editing) formRef.current?.scrollIntoView?.({ block: 'nearest' });
    }, [editing]);

    const handleCreate = useCallback(async () => {
        if (!canCreate) return;
        setCreating(true);
        setFormError(null);
        setNameTaken(false);
        try {
            // Pass the raw NL input as interval - backend will re-parse it
            if (editing) {
                await editSchedule(editing, nlInput.trim(), schedulePrompt.trim(), allowDesktop);
                log.ui.info(`Schedule "${editing}" edited`);
            } else {
                await createSchedule(scheduleName.trim(), nlInput.trim(), schedulePrompt.trim(), allowDesktop);
                useScheduleStore.getState().setDraft(null);
                log.ui.info(`Schedule "${scheduleName}" created`);
            }
            closeForm();
        } catch (err) {
            if (!editing && err instanceof ApiError && err.httpStatus === 409) setNameTaken(true);
            else setFormError(err instanceof Error ? err.message : t(editing ? 'schedules.editFailed' : 'schedules.createFailed'));
        } finally {
            setCreating(false);
        }
    }, [canCreate, editing, scheduleName, nlInput, schedulePrompt, allowDesktop, createSchedule, editSchedule, closeForm, t]);

    // A deleted task stays on the server until its Undo runs out, as in the document library:
    // the card leaves the list at once, and only the timer (or closing) sends the delete.
    type PendingDelete = { kind: 'schedule'; name: string } | { kind: 'automation'; id: string; name: string };
    const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null);
    const pendingDeleteRef = useRef<PendingDelete | null>(null);
    const deleteTimer = useRef<number | null>(null);
    const commitPendingDelete = useCallback(() => {
        if (deleteTimer.current !== null) clearTimeout(deleteTimer.current);
        deleteTimer.current = null;
        const pending = pendingDeleteRef.current;
        pendingDeleteRef.current = null;
        setPendingDelete(null);
        if (!pending) return;
        if (pending.kind === 'schedule') void deleteSchedule(pending.name);
        else void removeAutomation(pending.id);
    }, [deleteSchedule, removeAutomation]);
    const flushOnClose = useRef(commitPendingDelete);
    flushOnClose.current = commitPendingDelete;
    // Unmount may not run on a reload or quit, so pagehide commits too.
    useEffect(() => {
        const flush = () => flushOnClose.current();
        window.addEventListener('pagehide', flush);
        return () => {
            window.removeEventListener('pagehide', flush);
            flush();
        };
    }, []);
    const askDelete = useCallback((pending: PendingDelete) => {
        commitPendingDelete();
        pendingDeleteRef.current = pending;
        setPendingDelete(pending);
        deleteTimer.current = window.setTimeout(commitPendingDelete, REMOVE_UNDO_MS);
    }, [commitPendingDelete]);
    const undoDelete = useCallback(() => {
        if (deleteTimer.current !== null) clearTimeout(deleteTimer.current);
        deleteTimer.current = null;
        pendingDeleteRef.current = null;
        setPendingDelete(null);
    }, []);
    const shownSchedules = schedules.filter((sk) => pendingDelete?.kind !== 'schedule' || sk.name !== pendingDelete.name);
    const shownAutomations = automations.filter((a) => pendingDelete?.kind !== 'automation' || a.id !== pendingDelete.id);

    return (
        <div ref={dialogRef} className="modal-overlay" onClick={() => setShowSchedules(false)} role="dialog" aria-modal="true" aria-label={t('schedules.title')}>
            <div className="modal-panel schedule-modal" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3>{t('schedules.title')}</h3>
                    <button className="btn-icon" onClick={() => setShowSchedules(false)} aria-label={t('schedules.close')}>
                        <X size={18} />
                    </button>
                </div>

                <div className="modal-body">
                    {pendingDelete && (
                        <div className="schedule-removed-notice" role="status">
                            <Trash2 size={14} />
                            <span>{t.compose((say) => say('schedules.deleted', { name: pendingDelete.name }))}</span>
                            <button type="button" className="schedule-undo" onClick={undoDelete} autoFocus>
                                <Undo2 size={12} /> {t('docs.undo')}
                            </button>
                        </div>
                    )}
                    {/* Create new schedule */}
                    <section className="schedule-section">
                        {!showCreate ? (
                            <div className="schedule-lead">
                                <p>{t('schedules.purpose')}</p>
                                <button className="btn-primary" onClick={() => setShowCreate(true)}>
                                    <Plus size={14} /> {t('schedules.new')}
                                </button>
                            </div>
                        ) : (
                            <div className="schedule-create-form" ref={formRef}>
                                {editing && <h4 className="schedule-form-title">{t('schedules.editingTitle', { name: editing })}</h4>}
                                {/* NL input */}
                                <div className="schedule-field">
                                    <label className="schedule-field-label" htmlFor={scheduleFieldId}>{t('schedules.when')}</label>
                                    <div className="schedule-presets">
                                        {WHEN_PRESETS.map((preset) => (
                                            <button
                                                key={preset.value}
                                                type="button"
                                                className={`schedule-preset${nlInput.trim() === preset.value ? ' is-picked' : ''}`}
                                                onClick={() => setNlInput(preset.value)}
                                                aria-pressed={nlInput.trim() === preset.value}
                                            >
                                                {t(preset.label)}
                                            </button>
                                        ))}
                                    </div>
                                    <textarea
                                        id={scheduleFieldId}
                                        className="schedule-nl-input"
                                        placeholder={t.bare('schedules.whenPlaceholder')}
                                        value={nlInput}
                                        onChange={(e) => setNlInput(e.target.value)}
                                        aria-invalid={scheduleRejected}
                                        aria-describedby={scheduleRejected ? `${scheduleErrorId} ${scheduleHintId}` : scheduleHintId}
                                        autoFocus
                                        rows={2}
                                    />
                                    <div id={scheduleHintId} className="schedule-field-hint">{t('schedules.whenHint')}</div>
                                </div>

                                {/* Parsed preview */}
                                {(parsed || parsing) && (
                                    <div
                                        className={`schedule-parsed-preview ${parsed?.valid ? 'valid' : 'invalid'}`}
                                        aria-live="polite"
                                    >
                                        {parsing ? (
                                            <span className="schedule-parsed-loading">{t('schedules.parsing')}</span>
                                        ) : parsed ? (
                                            <>
                                                {parsed.valid ? (
                                                    <div className="schedule-parsed-description">
                                                        {describeSchedule(parsed.description_parts, t) ?? <bdi>{parsed.description}</bdi>}
                                                    </div>
                                                ) : (
                                                    <div id={scheduleErrorId}>
                                                        <div className="schedule-parsed-description">{t('schedules.notUnderstood')}</div>
                                                        {showRejectReason && <div className="schedule-parsed-hint"><bdi>{parsed.description}</bdi></div>}
                                                    </div>
                                                )}
                                                {parsed.valid && parsed.next_run_at && (
                                                    <div className="schedule-parsed-next">
                                                        {t.compose((say, code) => say('schedules.nextRun', { when: formatNextRun(parsed.next_run_at, undefined, say, dateLocale(translator(code))) }))}
                                                    </div>
                                                )}
                                                {parsed.valid && (
                                                    <div className="schedule-parsed-details">
                                                        {parsed.time_of_day && (
                                                            <span className="schedule-parsed-tag">
                                                                <Clock size={10} /> {formatTimeOfDay(parsed.time_of_day, t)}
                                                            </span>
                                                        )}
                                                        {parsed.start_hour != null && parsed.end_hour != null && (
                                                            <span className="schedule-parsed-tag">
                                                                <Clock size={10} /> {t.compose((say, code) => say('schedules.hours', { start: formatClock(translator(code), parsed.start_hour!), end: formatClock(translator(code), parsed.end_hour!) }))}
                                                            </span>
                                                        )}
                                                        {parsed.days_of_week && (
                                                            <span className="schedule-parsed-tag">
                                                                {t.compose((say) => formatDays(parsed.days_of_week!, say))}
                                                            </span>
                                                        )}
                                                    </div>
                                                )}
                                            </>
                                        ) : null}
                                    </div>
                                )}

                                {/* Name and prompt fields - always shown */}
                                <div className="schedule-field">
                                    <label className="schedule-field-label" htmlFor={nameFieldId}>{t('schedules.name')}</label>
                                    <div className="schedule-form-row">
                                        <input
                                            id={nameFieldId}
                                            type="text"
                                            placeholder={t('schedules.namePlaceholder')}
                                            value={scheduleName}
                                            onChange={(e) => { setScheduleName(e.target.value); setNameTaken(false); }}
                                            readOnly={editing !== null}
                                            className={!scheduleName.trim() && nlInput.trim() ? 'schedule-field-missing' : ''}
                                            aria-invalid={nameTaken}
                                            aria-describedby={nameTaken ? nameErrorId : editing ? nameHintId : undefined}
                                        />
                                    </div>
                                    {editing && <div id={nameHintId} className="schedule-field-hint">{t('schedules.nameLocked')}</div>}
                                    {nameTaken && <p id={nameErrorId} className="schedule-form-error" role="alert">{t('schedules.nameTaken')}</p>}
                                </div>
                                <div className="schedule-field">
                                    <label className="schedule-field-label" htmlFor={promptFieldId}>{t('schedules.prompt')}</label>
                                    <textarea
                                        id={promptFieldId}
                                        className={`schedule-prompt-input ${!schedulePrompt.trim() && nlInput.trim() ? 'schedule-field-missing' : ''}`}
                                        placeholder={t('schedules.promptPlaceholder')}
                                        value={schedulePrompt}
                                        onChange={(e) => setSchedulePrompt(e.target.value)}
                                    />
                                </div>

                                <label className="schedule-desktop-grant">
                                    <input type="checkbox" checked={allowDesktop}
                                        onChange={e => setAllowDesktop(e.target.checked)} />
                                    <span>{t('schedules.allowDesktop')}
                                        <small>{t('schedules.desktopHint')}</small>
                                    </span>
                                </label>
                                {formError && <p className="schedule-form-error"><bdi>{formError}</bdi></p>}
                                <div className="schedule-create-actions">
                                    <button className="btn-secondary" onClick={closeForm}>
                                        {t('schedules.cancel')}
                                    </button>
                                    <button className="btn-primary" onClick={handleCreate} disabled={!canCreate || creating}>
                                        {editing
                                            ? t(creating ? 'schedules.saving' : 'schedules.save')
                                            : t(creating ? 'schedules.creating' : 'schedules.create')}
                                    </button>
                                </div>
                            </div>
                        )}
                    </section>

                    {/* Schedule list */}
                    <section className="schedule-section">
                        <h4>{t('schedules.list')}</h4>
                        {actionError && (
                            <div className="schedule-action-error" role="alert">
                                <span><bdi>{typeof actionError === 'string' ? actionError : t(actionError.ref, actionError.params)}</bdi></span>
                                <button className="btn-icon" onClick={dismissActionError} aria-label={t('schedules.dismissError')}>
                                    <X size={14} />
                                </button>
                            </div>
                        )}
                        {automations.length > 0 && automationsDeliver === false && (
                            <div className="schedule-delivery-note">
                                <span>{t('settings.automations.noDelivery')}</span>
                                <button className="btn-sm" onClick={() => { setShowSchedules(false); openSettings('messaging'); }}>
                                    {t('settings.automations.openMessaging')}
                                </button>
                            </div>
                        )}
                        {automationsError && <p className="schedule-form-error" role="alert">{t('settings.automations.loadFailed', { error: typeof automationsError === 'string' ? automationsError : t(automationsError.ref, automationsError.params) })}</p>}
                        {loading ? (
                            <p className="schedule-empty">{t('schedules.loading')}</p>
                        ) : error && automations.length === 0 ? (
                            <p className="schedule-empty">{t('schedules.loadFailed')}</p>
                        ) : shownSchedules.length === 0 && shownAutomations.length === 0 ? (
                            <p className="schedule-empty">{t('schedules.empty')}</p>
                        ) : (
                            <div className="schedule-list">
                                {error && <p className="schedule-form-error">{t('schedules.loadFailed')}</p>}
                                {shownSchedules.map((sk) => (
                                    <ScheduleCard key={sk.id} schedule={sk} onEdit={startEdit} onDelete={(one) => askDelete({ kind: 'schedule', name: one.name })} />
                                ))}
                                {shownAutomations.map((a) => (
                                    <AutomationCard key={`automation-${a.id}`} item={a} onDelete={(one) => askDelete({ kind: 'automation', id: one.id, name: one.name })} />
                                ))}
                            </div>
                        )}
                    </section>
                </div>
            </div>
        </div>
    );
}
