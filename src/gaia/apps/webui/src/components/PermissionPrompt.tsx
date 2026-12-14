// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react';
import { ChevronRight, ShieldQuestion } from 'lucide-react';
import {
    useNotificationStore,
    selectSessionPermissionPrompt,
    requiresFreshConsent,
    repeatedAllowCount,
    PATH_ACCESS_TOOL,
    PROJECT_TRUST_TOOL,
    permissionPromptText,
    alwaysCommandScopeRef,
    alwaysScopeRef,
    alwaysScopeText,
    type PermissionDecision,
} from '../stores/notificationStore';
import { useChatStore } from '../stores/chatStore';
import type { GaiaNotification } from '../types/agent';
import { isEscapeClaimed } from '../hooks/useEscapeToClose';
import {
    CalendarApproval, CALENDAR_WRITE_TOOLS, IsolatedRuns, unseen, unseenCommand, unseenStrict, visibleCommand, visibleStrict, visibleText,
} from './CalendarApproval';
import { cmdReading, decodedPowerShell } from './shownText';
import {
    APPROVAL_ARM_MS,
    argsText,
    CODE_TOOLS,
    COMMAND_SUMMARY_TOOLS,
    EXACT_SUMMARY_TOOLS,
    MAIL_ADDRESS_FIELDS,
    MAIL_FIELDS,
    PROMPT_CODE_PREVIEW_LINES,
    SCRIPT_UNREADABLE,
    formatCountdown,
    shortCommand,
    shortPath,
    shortScope,
    shownField,
    shownScript,
    splitCommandSummary,
    splitMailHeader,
    summarizeField,
    type MailHeader,
} from '../utils/permissionPrompts.core';
import { pluralKey, type MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { automationArgsPhrase } from '../utils/automationSchedule';
import { MarkedText, markLtr } from './MarkedText';
import { ChangePreview, fileChange } from './PermissionChangePreview';
import { isForwardedNote, riskNoteText } from './riskNote';
import { Presence } from './motion';
import './PermissionPrompt.css';

/** Auto's fixed reasons, shown in the user's language; the model's own is shown as written. */
const AUTO_REASONS: Record<string, MessageKey> = {
    always_asked: 'prompt.autoWhy.alwaysAsked',
    too_long: 'prompt.autoWhy.tooLong',
    no_model: 'prompt.autoWhy.noModel',
    check_failed: 'prompt.autoWhy.checkFailed',
    flagged_blank: 'prompt.autoWhy.flagged',
};

/** Automation write tools whose cadence, days, and action must stay visible instead of collapsing to `args.name`. */
const AUTOMATION_WRITE_TOOLS = new Set(['create_automation', 'edit_automation']);

const AUTOMATION_FACT_KEYS = ['ref', 'name', 'every', 'at', 'days', 'quiet', 'check', 'say', 'prompt'] as const;

function hasAutomationFacts(args: Record<string, unknown>): boolean {
    return args.alert === true
        || AUTOMATION_FACT_KEYS.some((k) => typeof args[k] === 'string' && (args[k] as string).trim() !== '');
}

function AutomationFacts({ tool, args }: { tool: string; args: Record<string, unknown> }) {
    const t = useT();
    const str = (key: string) => (typeof args[key] === 'string' ? (args[key] as string).trim() : '');
    const rows: Array<[string, ReactNode]> = [];
    const pushText = (labelKey: MessageKey, raw: string, dir: 'auto' | 'ltr' = 'auto', multiline = false) => {
        if (!raw) return;
        const shown = dir === 'ltr' ? visibleStrict(raw) : visibleText(raw, multiline);
        rows.push([t(labelKey), <bdi dir={dir}>{shown}</bdi>]);
    };

    if (tool === 'edit_automation') {
        pushText('permission.automation.target', str('ref'));
        pushText('permission.automation.newName', str('name'));
    } else {
        pushText('permission.automation.name', str('name'));
    }
    // One phrase for the schedule; any part it can't read stays as sent, so the card never says less.
    const schedule = automationArgsPhrase({ every: str('every'), at: str('at'), days: str('days') }, t);
    if (schedule) {
        rows.push([t('permission.automation.when'), <bdi>{schedule}</bdi>]);
    } else {
        pushText('permission.automation.every', str('every'), 'ltr');
        pushText('permission.automation.when', str('at'));
        pushText('permission.automation.days', str('days'));
    }
    pushText('permission.automation.quiet', str('quiet'), 'ltr');
    if (args.alert === true) {
        rows.push([t('permission.automation.mode'), t('permission.automation.alertOnly')]);
    }
    const check = str('check');
    if (check) {
        rows.push([t('permission.automation.check'), <code dir="ltr">{visibleCommand(check)}</code>]);
    }
    pushText('permission.automation.say', str('say'), 'auto', true);
    pushText('permission.automation.prompt', str('prompt'), 'auto', true);

    if (rows.length === 0) return null;
    return (
        <dl className="perm-card-facts" data-testid="perm-automation">
            {rows.map(([label, value]) => (
                <Fragment key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                </Fragment>
            ))}
        </dl>
    );
}

function MailFacts({ header }: { header: MailHeader }) {
    const t = useT();
    const key = new Map(MAIL_FIELDS);
    return (
        <dl className="perm-card-facts perm-mail-header" data-testid="perm-mail-header">
            {header.fields.map(([label, value], i) => (
                <Fragment key={i}>
                    <dt>{t(key.get(label)!)}</dt>
                    <dd className={label === 'From' ? 'perm-mail-from' : undefined}>
                        <bdi dir={MAIL_ADDRESS_FIELDS.has(label) ? 'ltr' : 'auto'}>{value}</bdi>
                    </dd>
                </Fragment>
            ))}
        </dl>
    );
}

/** Whether "Always allow" keeps the grant for every chat; the person's last choice, unticked at first. */
const EVERYWHERE_KEY = 'gaia:always-allow-everywhere';

function readEverywhere(): boolean {
    try {
        return localStorage.getItem(EVERYWHERE_KEY) === '1';
    } catch (err) {
        console.warn('[permissions] could not read the "every chat" choice; it starts unticked', err);
        return false;
    }
}

function saveEverywhere(on: boolean): void {
    try {
        if (on) localStorage.setItem(EVERYWHERE_KEY, '1');
        else localStorage.removeItem(EVERYWHERE_KEY);
    } catch (err) {
        console.warn('[permissions] could not save the "every chat" choice; the next prompt starts unticked', err);
    }
}

/** Lines of code a prompt shows before "Show all". */
export const CODE_PREVIEW_LINES = PROMPT_CODE_PREVIEW_LINES;

export { formatCountdown, shortScope, shownScript, splitCommandSummary, splitMailHeader, type MailHeader };

/** Long text, collapsed past `previewLines` lines (the code a gated call runs, a tool's output). */
export function CodeBlock({ code, previewLines = CODE_PREVIEW_LINES, testId = 'perm-code', exact = false, isolateRuns = false }: {
    code: string;
    previewLines?: number;
    testId?: string;
    /** Keep every blank line; only the final line break is dropped. */
    exact?: boolean;
    /** Wrap RTL runs in their own `<bdi>`; approval previews only, not tool output. */
    isolateRuns?: boolean;
}) {
    const t = useT();
    const [expanded, setExpanded] = useState(false);
    const lines = (exact ? code.replace(/\n$/, '') : code.replace(/^\n+|\n+$/g, '')).split('\n');
    const long = lines.length > previewLines;
    const shown = (long && !expanded ? lines.slice(0, previewLines) : lines).join('\n');
    return (
        <>
            <pre dir="ltr" className={`perm-card-pre perm-card-code${expanded ? ' is-expanded' : ''}`} data-testid={testId}>{isolateRuns ? shown.split('\n').map((line, i) => (
                <Fragment key={i}>{i > 0 && '\n'}<IsolatedRuns text={line} /></Fragment>
            )) : shown}</pre>
            {long && (
                <button
                    type="button"
                    className="perm-card-args-toggle"
                    onClick={() => setExpanded((v) => !v)}
                    aria-expanded={expanded}
                >
                    {expanded ? t('prompt.showLess') : t('prompt.showAllLines', { n: lines.length })}
                </button>
            )}
        </>
    );
}

/**
 * The permission question for this chat, inline above the composer: allow once,
 * always allow this exact call (in this chat, or in every chat when "Keep for
 * every chat" is ticked), or deny.
 *
 * Enter never answers it: focus moves to the card, not a button, so a keystroke
 * meant for the composer can't approve. Esc denies; Tab reaches the buttons.
 * A mouse or touch click counts only once the card has been still for APPROVAL_ARM_MS,
 * since it appears where the transcript was; a keyboard or screen reader click counts at once.
 */
export function PermissionPrompt({ sessionId }: { sessionId: string }) {
    const selector = useMemo(() => selectSessionPermissionPrompt(sessionId), [sessionId]);
    const prompt = useNotificationStore(selector);
    if (!prompt) return null;
    return <PromptCard key={prompt.id} notification={prompt} />;
}

function PromptCard({ notification }: { notification: GaiaNotification }) {
    const t = useT();
    const autoKey = notification.autoReasonCode ? AUTO_REASONS[notification.autoReasonCode] : undefined;
    const autoReason = autoKey
        ? t(autoKey, { detail: notification.autoReasonDetail ?? '' })
        : notification.autoReason;
    const respond = useNotificationStore((s) => s.respondToPermission);
    // Where the command runs; until the backend has said, this device, which the desktop app shares with it.
    const onWindows = useChatStore((s) => (s.systemStatus?.host_os
        ? s.systemStatus.host_os === 'windows'
        : /Win/i.test(navigator.platform)));
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [showArgs, setShowArgs] = useState(false);
    const hasTimeout = notification.timeoutSeconds != null && notification.timeoutSeconds > 0;
    // A deadline, not a tick count: background tabs throttle timers, and the
    // backend denies at its own deadline regardless of how often we ticked.
    // A prompt replayed after a reload keeps the deadline it was asked with.
    const deadline = useRef(hasTimeout ? notification.expiresAt ?? Date.now() + notification.timeoutSeconds! * 1000 : null);
    const [remaining, setRemaining] = useState<number | null>(
        deadline.current === null ? null : Math.max(0, Math.ceil((deadline.current - Date.now()) / 1000)),
    );
    const cardRef = useRef<HTMLElement>(null);
    const freshConsent = requiresFreshConsent(notification.tool);
    const scope = freshConsent ? undefined : notification.alwaysScope;
    // Shell scopes are already the command itself, so only file and skill grants carry a label.
    // It names a file or skill the model chose, so its hidden characters show as codes.
    const markedScope = notification.alwaysScope && visibleStrict(notification.alwaysScope);
    const markedNotice = { ...notification, alwaysScope: markedScope };
    const scopeText = alwaysScopeText(markedNotice, t)
        ?? visibleStrict(notification.alwaysLabel ?? scope ?? '');
    // The button is one line, so a shell command's line breaks read as "↵" there; the card above shows them whole.
    const buttonScope = notification.alwaysScope && /^bash_execute:(?:exact|cmd):/.test(notification.alwaysScope)
        ? visibleStrict(notification.alwaysScope.replace(/\r?\n/g, ' ↵ '))
        : markedScope;
    const alwaysButtonScope = alwaysCommandScopeRef(buttonScope, (cmd) => markLtr(shortCommand(cmd)))
        ?? alwaysScopeRef(markedNotice, shortPath)
        // A command grant is the command: no path in it is shortened.
        ?? (COMMAND_SUMMARY_TOOLS.has(notification.tool ?? '') ? shortCommand(scopeText) : shortScope(scopeText));
    const alwaysHintScope = alwaysCommandScopeRef(markedScope, markLtr)
        ?? alwaysScopeRef(markedNotice)
        ?? scopeText;
    const repeats = useNotificationStore((s) => repeatedAllowCount(s.notifications, notification));
    const suggestAlways = !!scope && repeats > 0;
    const [everywhereOn, setEverywhere] = useState(readEverywhere);
    // The backend refuses "every chat" for a prompt it can't name, so one without an id isn't offered it.
    const offerEverywhere = !!scope && !!notification.confirmId;
    const everywhere = everywhereOn && offerEverywhere;
    const onEverywhere = (on: boolean) => {
        setEverywhere(on);
        saveEverywhere(on);
    };
    const automation = AUTOMATION_WRITE_TOOLS.has(notification.tool ?? '');
    const args = notification.toolArgs ?? {};
    const hasArgs = Object.keys(args).length > 0;
    const showAutomationFacts = automation && hasAutomationFacts(args);
    const field = automation ? { key: '', text: '' } : summarizeField(notification);
    const detail = field.text;
    // A call GAIA's own checks don't cover is approved on its exact text, once:
    // show that text unwrapped, the folder it runs in, and its risk note.
    // Hidden characters are marked before translation adds its own bidi isolates; a forwarding note's two addresses stay LTR.
    const rawNote = typeof args._risk_note === 'string' ? args._risk_note : '';
    const forwarded = isForwardedNote(rawNote);
    const riskNote = !rawNote ? ''
        : forwarded ? riskNoteText(rawNote, t, (s) => markLtr(visibleStrict(s)))
        : riskNoteText(visibleText(rawNote, true), t);
    // A web read runs in no folder, so its card names none.
    const folder = riskNote && notification.tool !== 'fetch_page' && typeof args.working_directory === 'string'
        ? args.working_directory : '';
    // Code is approved as written, so all of it is one click away, never only a summary.
    // A file is approved on its content too: the path alone does not say what runs.
    const script = shownScript(notification.tool, args);
    const code = typeof args.code === 'string' && args.code.trim() ? args.code : script?.text?.trim() ? script.text : '';
    // GAIA screens a script's text but can't see what it does when it runs.
    const codeNote = (code || CODE_TOOLS.has(notification.tool ?? '')) && !riskNote ? t('prompt.codeRisk') : '';
    // The script is on the card already; the raw arguments don't repeat it.
    const detailArgs = script ? Object.fromEntries(Object.entries(args).filter(([key]) => key !== '_script')) : args;
    // An email is approved as it will be sent, so all of it shows, uncollapsed.
    // Over the sidecar relay it arrives as the summary.
    const exactText = typeof args._exact_text === 'string'
        ? args._exact_text
        : EXACT_SUMMARY_TOOLS.has(notification.tool ?? '') ? notification.summary ?? '' : '';
    const relayed = !hasArgs && COMMAND_SUMMARY_TOOLS.has(notification.tool ?? '')
        ? splitCommandSummary(notification.summary ?? '')
        : null;
    const mail = exactText ? splitMailHeader(exactText) : null;
    const isPath = notification.tool === PATH_ACCESS_TOOL;
    // Characters that don't show are shown as [U+XXXX]: the card is approved as it reads.
    const { heading, question } = permissionPromptText(notification, t, (s) => markLtr(visibleStrict(s)));
    // A re-run of a call the user declined (#9855): the backend says what was
    // declined and what is asked now, so it replaces the generic question.
    const rerunQuestion = (notification.rerunQuestion ?? '').trim();
    const { shown: shownDetail, coded: detailCoded } = shownField(field.key, detail);
    const command = typeof args.command === 'string' ? args.command : relayed?.command ?? '';
    // What the command runs when its own text hides it: base64 PowerShell, cmd's ^ escapes.
    const decoded = command ? decodedPowerShell(command) : '';
    const reading = onWindows && command.includes('^') ? cmdReading(command) : '';
    const automationHidden = showAutomationFacts && (
        [args.name, args.ref, args.say, args.prompt, args.days, args.at].some(unseen)
        || [args.every, args.quiet].some(unseenStrict)
        || unseenCommand(args.check)
    );
    const hidden = detailCoded || automationHidden || [code, relayed?.extras].some(unseen) || [command, decoded].some(unseenCommand)
        || [args.path, folder, relayed?.folder].some(unseenStrict);

    const calendar = CALENDAR_WRITE_TOOLS.has(notification.tool ?? '');

    // Take focus from the composer so its Enter can't land on a button here.
    useEffect(() => { cardRef.current?.focus({ preventScroll: true }); }, []);

    // A ref for the check, so a click in the same frame as a resize reads it disarmed; state only marks the card.
    const ready = useRef(false);
    const [armed, setArmed] = useState(false);
    useEffect(() => {
        let timer: ReturnType<typeof setTimeout> | undefined;
        const rearm = () => {
            ready.current = false;
            setArmed(false);
            clearTimeout(timer);
            timer = setTimeout(() => {
                ready.current = true;
                setArmed(true);
            }, APPROVAL_ARM_MS);
        };
        rearm();
        // The composer pins the card from below, so the card or anything in its column (the composer, a notice, a
        // queued message) changing size moves the buttons.
        const card = cardRef.current;
        const resized = card && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(rearm) : null;
        for (const el of [card, card?.parentElement]) if (el) resized?.observe(el);
        return () => {
            clearTimeout(timer);
            resized?.disconnect();
        };
    }, []);

    // The backend denies on its own when the wait runs out; this only shows it.
    useEffect(() => {
        if (deadline.current === null) return;
        const t = setInterval(() => {
            const left = Math.max(0, Math.ceil((deadline.current! - Date.now()) / 1000));
            setRemaining(left);
            if (left === 0) clearInterval(t);
        }, 1000);
        return () => clearInterval(t);
    }, []);

    const answer = useCallback(async (decision: PermissionDecision) => {
        setBusy(true);
        setError(null);
        try {
            await respond(notification.id, decision);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            setBusy(false);
        }
    }, [notification.id, respond]);

    // Esc denies. Enter is deliberately unbound — only a focused button approves.
    // Capture phase, so this runs before ChatView's Escape-stops-the-reply.
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== 'Escape' || isEscapeClaimed(e)) return;
            if (remaining !== null && remaining <= 0) return;
            // Claimed even mid-answer: a second Esc would otherwise stop the whole reply.
            e.preventDefault();
            if (!busy) void answer('deny');
        };
        window.addEventListener('keydown', onKey, true);
        return () => window.removeEventListener('keydown', onKey, true);
    }, [answer, busy, remaining]);

    // `detail` is 0 for a click from the keyboard or a screen reader, which is aimed by focus, not by position.
    const clicked = (decision: PermissionDecision) => (e: ReactMouseEvent) => {
        if (e.detail > 0 && !ready.current) return;
        void answer(decision);
    };

    const expired = remaining !== null && remaining <= 0;
    return (
        <section
            ref={cardRef}
            tabIndex={-1}
            className="perm-card"
            role="alertdialog"
            aria-labelledby={`perm-${notification.id}`}
            data-armed={armed || undefined}
        >
            <div className="perm-card-head">
                <ShieldQuestion size={16} className="perm-card-icon" aria-hidden="true" />
                <div className="perm-card-text">
                    <h2 id={`perm-${notification.id}`} className="perm-card-title">
                        <MarkedText text={heading} />
                    </h2>
                    {/* Said first: why this call is unusual, before what it would run.
                        Its blank lines are kept: the backend sets the call off that
                        way, and run together it reads as the tail of the sentence
                        before it. */}
                    {rerunQuestion && (
                        <p className="perm-card-detail perm-card-question" data-testid="perm-rerun-question">
                            <bdi><MarkedText text={visibleText(rerunQuestion, true)} /></bdi>
                        </p>
                    )}
                    {autoReason && (
                        <p className="perm-card-detail perm-card-auto" data-testid="perm-auto-reason" role="note">
                            {t('prompt.autoReason')} <bdi>{visibleText(autoReason, false)}</bdi>
                        </p>
                    )}
                    {detail && riskNote && <pre dir="ltr" className="perm-card-pre perm-card-exact">{shownDetail}</pre>}
                    {detail && !riskNote && <p className="perm-card-detail"><code dir="ltr" className="perm-card-command">{shownDetail}</code></p>}
                    {folder && <p className="perm-card-detail">{t.bare('prompt.in')} <code dir="ltr">{visibleStrict(folder)}</code></p>}
                    {riskNote && (
                        <p className="perm-card-risk" role="note">
                            <bdi>{forwarded ? <MarkedText text={riskNote} /> : riskNote}</bdi>
                        </p>
                    )}
                    {code && <CodeBlock code={visibleText(code, true)} isolateRuns />}
                    {script?.text != null && !script.text.trim() && (
                        <p className="perm-card-detail" data-testid="perm-script-empty">{t('prompt.scriptEmpty')}</p>
                    )}
                    {!!script?.hiddenLines && (
                        <p className="perm-card-risk" role="note" data-testid="perm-script-more">
                            <bdi>{t.plural('prompt.scriptMoreLines', script.hiddenLines, { n: script.hiddenLines })}</bdi>
                        </p>
                    )}
                    {script?.unreadable && (
                        <p className="perm-card-risk" role="note" data-testid="perm-script-unreadable">
                            <bdi>{t(SCRIPT_UNREADABLE[script.unreadable])}</bdi>
                        </p>
                    )}
                    {codeNote && <p className="perm-card-risk" role="note" data-testid="perm-code-risk"><bdi>{codeNote}</bdi></p>}
                    {mail?.before && <pre dir="ltr" className="perm-card-pre perm-card-exact">{mail.before}</pre>}
                    {mail && <MailFacts header={mail} />}
                    {exactText && <pre dir="ltr" className="perm-card-pre perm-card-exact" data-testid="perm-exact-text">{mail ? mail.body : exactText}</pre>}
                    {relayed && <pre dir="ltr" className="perm-card-pre perm-card-exact">{visibleCommand(relayed.command)}</pre>}
                    {decoded && <p className="perm-card-detail">{t('prompt.decodedCommand')}</p>}
                    {decoded && <pre dir="ltr" className="perm-card-pre perm-card-exact" data-testid="perm-decoded">{visibleCommand(decoded)}</pre>}
                    {reading && reading !== command && <p className="perm-card-detail">{t('prompt.cmdReading')}</p>}
                    {reading && reading !== command && <pre dir="ltr" className="perm-card-pre perm-card-exact" data-testid="perm-cmd-reading">{visibleCommand(reading)}</pre>}
                    {hidden && <p className="perm-card-risk" role="note" data-testid="perm-hidden-note"><bdi>{t('prompt.hiddenChars')}</bdi></p>}
                    {relayed?.folder && <p className="perm-card-detail">{t.bare('prompt.in')} <code dir="ltr">{visibleStrict(relayed.folder)}</code></p>}
                    {relayed?.extras && <p className="perm-card-detail"><bdi>{visibleText(relayed.extras, false)}</bdi></p>}
                    {relayed?.note && <p className="perm-card-risk" role="note"><bdi>{relayed.note}</bdi></p>}
                    {calendar && hasArgs && <CalendarApproval tool={notification.tool!} args={args} />}
                    {calendar && !hasArgs && notification.summary && <pre dir="ltr" className="perm-card-pre perm-card-exact" data-testid="perm-exact-summary">{notification.summary}</pre>}
                    {showAutomationFacts && <AutomationFacts tool={notification.tool!} args={args} />}
                    {!detail && !code && !exactText && !calendar && !showAutomationFacts && notification.summary && !relayed && <p className="perm-card-detail"><bdi>{visibleText(notification.summary, true)}</bdi></p>}
                    {freshConsent && <p className="perm-card-detail perm-card-question"><MarkedText text={question} /></p>}
                    <ChangePreview args={args} />
                </div>
                {remaining !== null && !expired && (
                    <span className="perm-card-timer" title={t('prompt.timer')}><MarkedText text={t('countdown.left', { time: markLtr(formatCountdown(remaining)) })} /></span>
                )}
            </div>
            {hasArgs && !exactText && (
                <div className="perm-card-args">
                    <button
                        type="button"
                        className="perm-card-args-toggle"
                        onClick={() => setShowArgs((v) => !v)}
                        aria-expanded={showArgs}
                    >
                        <ChevronRight size={13} className={showArgs ? 'is-open' : ''} aria-hidden="true" />
                        {t(fileChange(args) ? 'prompt.technicalDetails' : 'prompt.details')}
                    </button>
                    {showArgs && <pre dir="ltr" className="perm-card-pre"><IsolatedRuns text={visibleText(argsText(detailArgs), true)} /></pre>}
                </div>
            )}
            <Presence show={suggestAlways && !expired} kind="height">
                <p className="perm-card-hint">
                    <MarkedText
                        text={t.compose((say) => `${say(pluralKey('prompt.repeated', repeats), { n: repeats })} ${say(everywhere ? 'prompt.alwaysHintEverywhere' : 'prompt.alwaysHint', { scope: alwaysHintScope })}`)}
                    />
                </p>
            </Presence>
            <Presence show={offerEverywhere && !expired} kind="height">
                <label className="perm-card-everywhere">
                    <input
                        type="checkbox"
                        checked={everywhere}
                        onChange={(e) => onEverywhere(e.target.checked)}
                        disabled={busy}
                        data-testid="perm-everywhere"
                    />
                    <span>{t('prompt.everywhere')}</span>
                </label>
            </Presence>
            {expired ? (
                <p className="perm-card-detail">{t('prompt.expired')}</p>
            ) : (
                <div className="perm-card-actions">
                    <button type="button" className="perm-btn is-primary" onClick={clicked('allow')} disabled={busy}>
                        {/* Granting a path lasts for the chat, as the question says. */}
                        {t(notification.tool === PROJECT_TRUST_TOOL ? 'prompt.trust.allow' : isPath ? 'prompt.allowForChat' : 'prompt.allowOnce')}
                    </button>
                    {scope && (
                        <button
                            type="button"
                            className={`perm-btn is-lasting${suggestAlways ? ' is-suggested' : ''}`}
                            onClick={clicked(everywhere ? 'always_everywhere' : 'always')}
                            disabled={busy}
                            title={scopeText}
                            data-testid="perm-always"
                        >
                            <span className="perm-btn-label"><MarkedText text={t(everywhere ? 'prompt.alwaysAllowEverywhere' : 'prompt.alwaysAllow', { scope: alwaysButtonScope })} /></span>
                        </button>
                    )}
                    <button type="button" className="perm-btn" onClick={clicked('deny')} disabled={busy}>
                        {t('prompt.deny')}
                    </button>
                </div>
            )}
            <Presence show={!!error} kind="height">
                {error ? <p className="perm-card-error" role="alert">{error}</p> : null}
            </Presence>
        </section>
    );
}
