// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ChevronRight, ShieldQuestion } from 'lucide-react';
import { desktopPermissionTarget } from '../utils/agentActivity.core';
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
    COMMAND_SUMMARY_TOOLS,
    CONNECTOR_QUESTION,
    EXACT_SUMMARY_TOOLS,
    PROMPT_CODE_PREVIEW_LINES,
    SCOPE_COMMAND_CHARS,
    chatOnlyCommand,
    chatOnlyScope,
    exactCommandRef,
    formatCountdown,
    isChatOnlyGrant,
    offeredScope,
    shortScope,
    mcpCallParts,
    splitCommandSummary,
    summarize,
} from '../utils/permissionPrompts.core';
import { pluralKey, type MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { automationArgsPhrase } from '../utils/automationSchedule';
import { MarkedText, markLtr } from './MarkedText';
import { ChangePreview, fileChange } from './PermissionChangePreview';
import { FilesApproval, FilesCover, PathList } from './PermissionFiles';
import { askedFiles, askedFilesText, askedPaths } from '../utils/permissionFiles.core';
import { isForwardedNote, riskNoteText } from './riskNote';
import './PermissionPrompt.css';

/** Auto's fixed reasons, shown in the user's language; the model's own is shown as written. */
const AUTO_REASONS: Record<string, MessageKey> = {
    always_asked: 'prompt.autoWhy.alwaysAsked',
    too_long: 'prompt.autoWhy.tooLong',
    no_model: 'prompt.autoWhy.noModel',
    check_failed: 'prompt.autoWhy.checkFailed',
    flagged_blank: 'prompt.autoWhy.flagged',
};

/** A command keeps its layout, a search query reads as prose, and anything else is a name. */
function shownField(key: string, text: string): { shown: string; coded: boolean } {
    if (COMMAND_ARG.test(key)) return { shown: visibleCommand(text), coded: unseenCommand(text) };
    if (key === 'query') return { shown: visibleText(text, true), coded: unseen(text) };
    return { shown: visibleStrict(text), coded: unseenStrict(text) };
}

/** Keys that hold a command, read with the command rule wherever they show. */
const COMMAND_ARG = /^(command|cmd|argv)$/;

/**
 * Keys read as a name or a command: `summarize`'s list less `query` (prose), plus any key
 * shaped like a path, folder, file, URL, name, id or move end, so a tool's `output_path`
 * or an MCP server's `destination` gets the name rule without being listed by hand.
 */
const NAME_LIKE_ARG = new RegExp(
    '^(command|cmd|argv|_site|to|from|href)$'
    + '|(^|_)(files?|urls?|uris?|ids?|guids?|uuids?|cwds?|src|dest|source|destination|target|location|branch|repo)$'
    + '|(paths?|dirs?|director(y|ies)|folders?|names?)(_hint)?$',
);

/** Whether a key, snake_case or camelCase (`baseURI`, `HTTPUrl`, `path2`), names a thing rather than holding prose. */
function nameLikeArg(key: string): boolean {
    const snake = key
        .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
        .replace(/([A-Z])([A-Z][a-z])/g, '$1_$2')
        .toLowerCase()
        .replace(/\d+$/, '');
    return NAME_LIKE_ARG.test(snake);
}

/** Nesting past this depth is printed without further indent, so the text stays as long as the payload. */
const ARGS_INDENT_DEPTH = 64;

/**
 * The arguments as `JSON.stringify(args, null, 2)` prints them, with each name-like string,
 * alone or in a list, marked with the main field's rule, so the expanded view reads like the
 * card above it. The rest — code, prose, the approved-exact text — stay as written for the
 * prose pass. Built with a stack, not recursion: no nesting depth can overflow it.
 */
function argsText(args: Record<string, unknown>): string {
    type Step = { text: string } | { key: string; value: unknown; indent: string; depth: number };
    const out: string[] = [];
    const steps: Step[] = [{ key: '', value: args, indent: '', depth: 0 }];
    while (steps.length) {
        const step = steps.pop()!;
        if ('text' in step) {
            out.push(step.text);
            continue;
        }
        const { key, value, indent, depth } = step;
        if (typeof value === 'string') {
            out.push(JSON.stringify(nameLikeArg(key) ? shownField(key, value).shown : value));
            continue;
        }
        if (value === null || typeof value !== 'object') {
            out.push(JSON.stringify(value) ?? 'null');
            continue;
        }
        const list = Array.isArray(value);
        // A list's items keep its key's rule; an object's values take their own keys'.
        const items: Array<[string, unknown]> = list
            ? (value as unknown[]).map((item) => [key, item])
            : Object.entries(value).filter(([, v]) => v !== undefined && typeof v !== 'function');
        if (!items.length) {
            out.push(list ? '[]' : '{}');
            continue;
        }
        const inner = depth < ARGS_INDENT_DEPTH ? `${indent}  ` : indent;
        const next: Step[] = [{ text: list ? '[' : '{' }];
        items.forEach(([k, v], i) => {
            next.push({ text: `${i ? ',' : ''}\n${inner}${list ? '' : `${JSON.stringify(k)}: `}` });
            next.push({ key: k, value: v, indent: inner, depth: depth + 1 });
        });
        next.push({ text: `\n${indent}${list ? ']' : '}'}` });
        for (let i = next.length - 1; i >= 0; i--) steps.push(next[i]);
    }
    return out.join('');
}

/**
 * One line of JSON for a nested connector argument, each string marked by its nearest
 * key's rule (list items keep their list's key, as in `argsText`), and each object
 * key marked strict, so a hidden character nested inside cannot reorder the reading
 * of the call unmarked. Built with a stack, not recursion, like `argsText`.
 */
function inlineMarked(value: unknown, key: string): { shown: string; coded: boolean } {
    type Step = { text: string } | { value: unknown; key: string; depth: number };
    const out: string[] = [];
    let coded = false;
    const steps: Step[] = [{ value, key, depth: 0 }];
    while (steps.length) {
        const step = steps.pop()!;
        if ('text' in step) {
            out.push(step.text);
            continue;
        }
        const { value: v, key: k, depth } = step;
        if (typeof v === 'string') {
            if (nameLikeArg(k)) {
                const ruled = shownField(k, v);
                coded = coded || ruled.coded;
                out.push(JSON.stringify(ruled.shown));
            } else {
                coded = coded || unseen(v);
                out.push(JSON.stringify(visibleText(v, true)));
            }
            continue;
        }
        if (v === null || typeof v !== 'object') {
            out.push(JSON.stringify(v) ?? String(v));
            continue;
        }
        if (depth >= ARGS_INDENT_DEPTH) {
            out.push(Array.isArray(v) ? '[…]' : '{…}');
            continue;
        }
        const list = Array.isArray(v);
        const entries: Array<[string, unknown]> = list
            ? (v as unknown[]).map((item) => [k, item])
            : Object.entries(v as Record<string, unknown>).filter(([, x]) => x !== undefined && typeof x !== 'function');
        const next: Step[] = [{ text: list ? '[' : '{' }];
        entries.forEach(([entryKey, x], i) => {
            let keyText = '';
            if (!list) {
                coded = coded || unseenStrict(entryKey);
                keyText = `${JSON.stringify(visibleStrict(entryKey))}:`;
            }
            next.push({ text: `${i ? ',' : ''}${keyText}` });
            next.push({ value: x, key: entryKey, depth: depth + 1 });
        });
        next.push({ text: list ? ']' : '}' });
        for (let i = next.length - 1; i >= 0; i--) steps.push(next[i]);
    }
    return { shown: out.join(''), coded };
}

/**
 * A connector call's line, each argument marked by its own key's rule: a name-like
 * key (a URL, a path, a command) takes the strict rule `shownField` applies on main,
 * so a hidden joiner in a web address shows as its code and warns; ordinary prose
 * keeps its line breaks as written, unflagged. Argument names and the tool name are
 * marked strict too.
 */
function mcpShownDetail(notification: GaiaNotification): { shown: string; coded: boolean } {
    const parts = mcpCallParts(notification);
    let coded = unseenStrict(parts.head);
    const segments = parts.args.map(({ key, value }) => {
        coded = coded || unseenStrict(key);
        const shownKey = visibleStrict(key);
        if (typeof value !== 'string') {
            const marked = inlineMarked(value, key);
            coded = coded || marked.coded;
            return `${shownKey}: ${marked.shown}`;
        }
        if (nameLikeArg(key)) {
            const ruled = shownField(key, value);
            coded = coded || ruled.coded;
            return `${shownKey}: ${ruled.shown}`;
        }
        coded = coded || unseen(value);
        return `${shownKey}: ${visibleText(value, true)}`;
    });
    return { shown: [visibleStrict(parts.head), ...segments].filter(Boolean).join(' · '), coded };
}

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

/** Tools that run code GAIA hands over whole (`CODE_SUMMARY_TOOLS` in sse_translation.py). */
const CODE_TOOLS = new Set(['run_python', 'execute_python_file']);

// The header lines `render_preview` in outgoing.py writes, longest label first so the regex picks it.
const MAIL_FIELDS: ReadonlyArray<[string, MessageKey]> = [
    ['Attachments left out, not sent', 'permission.mail.leftOut'],
    ['Attachments', 'permission.mail.attachments'],
    ['Subject', 'permission.mail.subject'],
    ['Format', 'permission.mail.format'],
    ['From', 'permission.mail.from'],
    ['Bcc', 'permission.mail.bcc'],
    ['Cc', 'permission.mail.cc'],
    ['To', 'permission.mail.to'],
];
const MAIL_FIELD = new RegExp(`^(${MAIL_FIELDS.map(([label]) => label).join('|')}): (.*)$`);
const MAIL_ADDRESS_FIELDS = new Set(['From', 'To', 'Cc', 'Bcc']);

export interface MailHeader {
    /** Text above the header, such as a note about hidden characters. */
    before: string;
    fields: Array<[label: string, value: string]>;
    body: string;
}

/**
 * An email being approved, split into its header lines and its body so the
 * labels can be translated. Every value stays exactly as it will be sent.
 * `null` when the text is not a header GAIA wrote, which then shows whole.
 */
export function splitMailHeader(text: string): MailHeader | null {
    const lines = text.split('\n');
    const opens = (line: string | undefined) => !!line && /^(From|To): /.test(line);
    // Notes come first, each its own paragraph; the header is the first paragraph that opens like one.
    let start = 0;
    while (!opens(lines[start])) {
        const gap = lines.indexOf('', start);
        if (gap < 0) return null;
        start = gap + 1;
    }
    const fields: MailHeader['fields'] = [];
    let at = start;
    for (; at < lines.length && lines[at] !== ''; at++) {
        const match = MAIL_FIELD.exec(lines[at]);
        if (!match) return null;
        fields.push([match[1], match[2]]);
    }
    if (!fields.some(([label]) => label === 'To')) return null;
    return { before: lines.slice(0, Math.max(0, start - 1)).join('\n'), fields, body: lines.slice(at + 1).join('\n') };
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

/** The tool whose prompt carries the file it runs (`SCRIPT_TOOL` in script_preview.py). */
const SCRIPT_TOOL = 'execute_python_file';

/** Why a script is not on its card (`unreadable` in script_preview.py), as message keys. */
const SCRIPT_UNREADABLE = {
    missing: 'prompt.scriptUnreadable.missing',
    not_text: 'prompt.scriptUnreadable.not_text',
    too_large: 'prompt.scriptUnreadable.too_large',
    unreadable: 'prompt.scriptUnreadable.unreadable',
} as const;

/**
 * The script a file-running call runs, as GAIA read it when it built the prompt
 * (`SCRIPT_ARG` in call_risk.py): its text and the lines past the cap, or why there is none.
 */
export function shownScript(tool: string | undefined, args: Record<string, unknown>): {
    text: string | null;
    hiddenLines: number;
    unreadable: keyof typeof SCRIPT_UNREADABLE | null;
} | null {
    const script = args._script;
    if (tool !== SCRIPT_TOOL || typeof script !== 'object' || script === null) return null;
    const { text, hidden_lines: hidden, unreadable } = script as Record<string, unknown>;
    if (typeof text === 'string') {
        return { text, hiddenLines: typeof hidden === 'number' && hidden > 0 ? hidden : 0, unreadable: null };
    }
    const reason = typeof unreadable === 'string' && unreadable in SCRIPT_UNREADABLE
        ? unreadable as keyof typeof SCRIPT_UNREADABLE
        : 'unreadable';
    return { text: null, hiddenLines: 0, unreadable: reason };
}

function shortCommand(cmd: string): string {
    if (cmd.length <= SCOPE_COMMAND_CHARS) return cmd;
    return `${cmd.slice(0, SCOPE_COMMAND_CHARS - 20)} … ${cmd.slice(-16)}`;
}

/** A grant's folder by its name alone, for a button; the full path stays in its tooltip. */
function shortPath(path: string): string {
    if (!/^(?:[A-Za-z]:)?[\\/]/.test(path)) return path;
    return path.split(/[\\/]/).filter(Boolean).pop() ?? path;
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

export { formatCountdown, shortScope, splitCommandSummary };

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
 * always allow (in this chat, or in every chat when "Keep for every chat" is
 * ticked; a connector's tool stays this chat's), or deny.
 *
 * Enter never answers it: focus moves to the card, not a button, so a keystroke
 * meant for the composer can't approve. Esc denies; Tab reaches the buttons.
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
    const [showMore, setShowMore] = useState(false);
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
    const scope = offeredScope(notification);
    // Opens a folder outside the chat's own, so it ends with the chat: "Keep for every chat" isn't offered on it.
    const chatOnly = chatOnlyScope(scope);
    const chatOnlyAnswer = isChatOnlyGrant(notification);
    const changesFolder = notification.changesScope && alwaysScopeRef({ ...notification, alwaysScope: visibleStrict(notification.changesScope) }, shortPath);
    // Shell scopes are already the command itself, so only file and skill grants carry a label.
    // It names a file or skill the model chose, so its hidden characters show as codes.
    const markedScope = notification.alwaysScope && visibleStrict(notification.alwaysScope);
    const markedNotice = { ...notification, alwaysScope: markedScope };
    const scopeLabel = notification.alwaysLabel ?? scope ?? '';
    const scopeText = alwaysScopeText(markedNotice, t)
        ?? visibleStrict(notification.tool === 'pc_app' ? scopeLabel.replace(/ in this chat$/, '') : scopeLabel);
    // A multi-line grant that isn't the command shown is spelled out, its line breaks as "↵".
    const buttonScope = notification.alwaysScope && /^(?:bash_execute|wait_for_condition):(?:exact|cmd|chat):/.test(notification.alwaysScope)
        ? visibleStrict(notification.alwaysScope.replace(/\r?\n/g, ' ↵ '))
        : markedScope;
    const thisCommand = exactCommandRef(notification);
    const alwaysButtonScope = thisCommand
        ?? alwaysCommandScopeRef(buttonScope, (cmd) => markLtr(shortCommand(cmd)))
        ?? alwaysScopeRef(markedNotice, shortPath)
        // A command grant is the command: no path in it is shortened.
        ?? (COMMAND_SUMMARY_TOOLS.has(notification.tool ?? '') ? shortCommand(scopeText) : shortScope(scopeText));
    const alwaysHintScope = thisCommand
        ?? alwaysCommandScopeRef(markedScope, markLtr)
        ?? alwaysScopeRef(markedNotice)
        ?? scopeText;
    const repeats = useNotificationStore((s) => repeatedAllowCount(s.notifications, notification));
    const suggestAlways = !!scope && repeats > 0;
    const desktopOnly = notification.tool === 'pc_app' || scope?.startsWith('pc_app:');
    const codeOnly = chatOnlyCommand(scope);
    const [keepEverywhere, setEverywhere] = useState(readEverywhere);
    const everywhere = keepEverywhere && !codeOnly && !desktopOnly;
    const scopeEverywhere = everywhere && !chatOnlyAnswer;
    const onEverywhere = (on: boolean) => {
        setEverywhere(on);
        saveEverywhere(on);
    };
    const automation = AUTOMATION_WRITE_TOOLS.has(notification.tool ?? '');
    const args = notification.toolArgs ?? {};
    const route = desktopOnly
        ? (args.operation === 'compose_slide' ? t('activity.composeSlide') : desktopPermissionTarget(args))
        : undefined;
    const hasArgs = Object.keys(args).length > 0;
    const showAutomationFacts = automation && hasAutomationFacts(args);
    const asked = askedFiles(notification);
    const paths = askedPaths(args);
    const field = automation || asked ? { key: '', text: '' } : summarize(notification);
    // The sidecar summary identifies the server and quotes its question.
    // Showing the raw args as well repeats it and can hide the attribution.
    const connectorQuestion = notification.tool === CONNECTOR_QUESTION && !!notification.summary;
    const detail = desktopOnly || connectorQuestion ? '' : field.text;
    // A call GAIA's own checks don't cover is approved on its exact text, once:
    // show that text unwrapped, the folder it runs in, and its risk note.
    // Hidden characters are marked before translation adds its own bidi isolates; a forwarding note's two addresses stay LTR.
    // A files card says its own note in the user's language.
    const rawNote = typeof args._risk_note === 'string' && !asked ? args._risk_note : '';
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
    // The script is on the card already; the raw arguments don't repeat it. On a
    // connector call GAIA's own risk note is spoken as the note above, never listed.
    const detailArgs = Object.fromEntries(Object.entries(args).filter(([key]) => (key !== '_risk_note' || field.key !== '_mcp_args') && (!script || key !== '_script')));
    // An email is approved as it will be sent, so all of it shows, uncollapsed.
    // Over the sidecar relay it arrives as the summary.
    // A skill review binds consent to both sections in the native summary.
    const skillReview = notification.tool === 'review_skill_suggestion';
    const exactText = skillReview ? notification.summary ?? '' : typeof args._exact_text === 'string'
        ? args._exact_text
        : EXACT_SUMMARY_TOOLS.has(notification.tool ?? '') ? notification.summary ?? '' : '';
    const relayed = !hasArgs && COMMAND_SUMMARY_TOOLS.has(notification.tool ?? '')
        ? splitCommandSummary(notification.summary ?? '')
        : null;
    const mail = exactText && !skillReview ? splitMailHeader(exactText) : null;
    const isPath = notification.tool === PATH_ACCESS_TOOL;
    // Characters that don't show are shown as [U+XXXX]: the card is approved as it reads.
    const { heading, question } = permissionPromptText(notification, t, (s) => markLtr(visibleStrict(s)));
    // A re-run of a call the user declined (#9855): the backend says what was
    // declined and what is asked now, so it replaces the generic question.
    const rerunQuestion = (notification.rerunQuestion ?? '').trim();
    const { shown: shownDetail, coded: detailCoded } = field.key === '_mcp_args' ? mcpShownDetail(notification) : shownField(field.key, detail);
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

    const expired = remaining !== null && remaining <= 0;
    const everywhereBox = (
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
    );
    return (
        <section
            ref={cardRef}
            tabIndex={-1}
            className="perm-card"
            role="alertdialog"
            aria-labelledby={`perm-${notification.id}`}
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
                            {autoKey ? (
                                <bdi>{visibleText(autoReason, false)}</bdi>
                            ) : (
                                <>{t('prompt.autoReason')} <bdi>{visibleText(autoReason, false)}</bdi></>
                            )}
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
                    {route && <p className="perm-card-detail" dir="ltr"><strong>{route}</strong></p>}
                    {desktopOnly && <p className="perm-card-detail">{t('prompt.desktopAccess')}</p>}
                    {!desktopOnly && !detail && !asked && !paths.length && !code && !exactText && !calendar && !showAutomationFacts && notification.summary && !relayed && (
                        <p className={connectorQuestion ? 'perm-card-detail perm-card-question' : 'perm-card-detail'}
                            dir={connectorQuestion ? 'auto' : undefined}>
                            <bdi>{visibleText(notification.summary, true)}</bdi>
                        </p>
                    )}
                    {freshConsent && !connectorQuestion && <p className="perm-card-detail perm-card-question"><MarkedText text={question} /></p>}
                    {paths.length > 0 && <PathList paths={paths} />}
                    {asked ? (
                        <FilesApproval asked={asked}>
                            <ChangePreview args={args} />
                        </FilesApproval>
                    ) : <ChangePreview args={args} />}
                </div>
                {remaining !== null && !expired && (
                    <span className="perm-card-timer" title={t('prompt.timer')}>{t('prompt.timeLeft', { time: formatCountdown(remaining) })}</span>
                )}
            </div>
            {(asked || chatOnly) && !expired && <FilesCover asked={asked} folder={chatOnly ? visibleStrict(shortPath(chatOnly.folder)) : undefined} />}
            {hasArgs && !exactText && (
                <div className="perm-card-args">
                    <button
                        type="button"
                        className="perm-card-args-toggle"
                        onClick={() => setShowArgs((v) => !v)}
                        aria-expanded={showArgs}
                    >
                        <ChevronRight size={13} className={showArgs ? 'is-open' : ''} aria-hidden="true" />
                        {t(fileChange(args) || asked ? 'prompt.technicalDetails' : 'prompt.details')}
                    </button>
                    {showArgs && <pre dir="ltr" className="perm-card-pre"><IsolatedRuns text={visibleText(argsText(detailArgs), true)} /></pre>}
                </div>
            )}
            {suggestAlways && !chatOnlyAnswer && !expired && (
                <p className="perm-card-hint">
                    <MarkedText
                        text={t.compose((say) => `${say(pluralKey('prompt.repeated', repeats), { n: repeats })} ${say(scopeEverywhere ? 'prompt.alwaysHintEverywhere' : 'prompt.alwaysHint', { scope: alwaysHintScope })}`)}
                    />
                </p>
            )}
            {codeOnly && !expired && <p className="perm-card-hint" data-testid="perm-code-reach">{t('prompt.always.codeReach')}</p>}
            {scope && !chatOnlyAnswer && !codeOnly && !desktopOnly && !expired && everywhereBox}
            {changesFolder && !expired && (
                <div className="perm-card-more">
                    <button type="button" className="perm-card-args-toggle" onClick={() => setShowMore((v) => !v)} aria-expanded={showMore}>
                        <ChevronRight size={13} className={showMore ? 'is-open' : ''} aria-hidden="true" />
                        {t('prompt.files.more')}
                    </button>
                    {showMore && everywhereBox}
                    {showMore && (
                        <button
                            type="button"
                            className="perm-btn is-lasting"
                            onClick={() => answer(everywhere ? 'always_changes_everywhere' : 'always_changes')}
                            disabled={busy}
                            title={visibleStrict(notification.changesScope!)}
                            data-testid="perm-always-changes"
                        >
                            <span className="perm-btn-label"><MarkedText text={t(everywhere ? 'prompt.alwaysAllowEverywhere' : 'prompt.alwaysAllow', { scope: changesFolder })} /></span>
                        </button>
                    )}
                </div>
            )}
            {expired ? (
                <p className="perm-card-detail">{t('prompt.expired')}</p>
            ) : (
                <div className="perm-card-actions">
                    <button type="button" className="perm-btn is-primary" onClick={() => answer('allow')} disabled={busy} title={asked ? t('prompt.allowOnce') : undefined}>
                        {/* Granting a path lasts for the chat, as the question says. */}
                        {asked ? askedFilesText(asked, t, markLtr).save : t(notification.tool === PROJECT_TRUST_TOOL ? 'prompt.trust.allow' : isPath ? 'prompt.allowForChat' : 'prompt.allowOnce')}
                    </button>
                    {scope && (
                        <button
                            type="button"
                            className={`perm-btn is-lasting${suggestAlways ? ' is-suggested' : ''}`}
                            onClick={() => answer(scopeEverywhere ? 'always_everywhere' : 'always')}
                            disabled={busy}
                            title={scopeText}
                            data-testid="perm-always"
                        >
                            <span className="perm-btn-label"><MarkedText
                                text={chatOnly
                                    ? t(chatOnly.kind === 'new' ? 'prompt.files.allowFolder' : 'prompt.files.allowReading', { folder: markLtr(visibleStrict(shortPath(chatOnly.folder))) })
                                    : t(scopeEverywhere ? 'prompt.alwaysAllowEverywhere' : 'prompt.alwaysAllow', { scope: alwaysButtonScope })}
                            /></span>
                        </button>
                    )}
                    <button type="button" className="perm-btn" onClick={() => answer('deny')} disabled={busy}>
                        {t('prompt.deny')}
                    </button>
                </div>
            )}
            {error && <p className="perm-card-error" role="alert">{error}</p>}
        </section>
    );
}
