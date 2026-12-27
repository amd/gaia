// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The terminal panel's screens: one xterm per tab, tied to a shell in the
 * desktop app's main process.
 *
 * Screens live here rather than in React so a tab keeps its scrollback while
 * the panel is hidden or the user visits another chat. The panel mounts a
 * tab's screen with `attach`.
 *
 * Nothing here presses Enter. `offerCommand` types a command GAIA showed and
 * leaves it at the prompt for the user to run, change or delete.
 */

import { FitAddon } from '@xterm/addon-fit';
import { Terminal, type IMarker } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';
import { useTerminalStore, type TerminalStatus } from '../stores/terminalStore';
import type { GaiaTerminalBridge } from '../types/agent';
import { log } from '../utils/logger';
import { RESULT_MAX_LINES, resultFile, type CommandResult } from '../utils/shellCommand';

export interface Session {
    key: string;
    /** A shell the user drives, or the tab GAIA's own commands run in (agentRuns.ts). */
    kind: 'user' | 'gaia';
    /** Set on GAIA's tab: what to do when its command exits, and when the tab is closed. */
    onExit?: (exitCode: number) => void;
    onClose?: () => void;
    /** Set on GAIA's tab: the user typed into its command. */
    onUserInput?: (data: string) => void;
    term: Terminal;
    fit: FitAddon;
    /** Holds the screen; moved into the panel while the tab shows. */
    host: HTMLDivElement;
    opened: boolean;
    /** The shell's id in the main process, once it has started. */
    id: string | null;
    shellName: string;
    /** The shell has printed an end-of-command marker, so its prompts and exit codes can be followed. */
    hooked: boolean;
    /** Something has been typed at the current prompt. */
    typed: boolean;
    /** Enter was pressed and the shell hasn't reported the command's end. */
    awaiting: boolean;
    startedAt: number;
    /** The line the current prompt started on. */
    promptMarker: IMarker | null;
    /** A command to type once the shell is at a prompt and its screen has its real width. */
    offer: string | null;
    /** The shell has shown a prompt. */
    atPrompt: boolean;
    /** The screen has been sized to the panel. */
    fitted: boolean;
}

/** How long a shell has to print its first end-of-command marker before it is treated as one that never will. */
const UNHOOKED_AFTER_MS = 5000;

const sessions = new Map<string, Session>();
let nextKey = 1;
let unsubscribe: Array<() => void> = [];

export function bridge(): GaiaTerminalBridge {
    const api = window.gaiaTerminal;
    if (!api) throw new Error('The terminal is only available in the GAIA desktop app.');
    return api;
}

function store() {
    return useTerminalStore.getState();
}

export function setStatus(key: string, status: TerminalStatus) {
    store().patchTab(key, { status });
}

function statusOf(key: string): TerminalStatus['kind'] | null {
    return store().tabs.find((t) => t.key === key)?.status.kind ?? null;
}

/** A design token's value; the terminal takes its colours from the same tokens as code blocks. */
function cssVar(name: string): string {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function wire() {
    if (unsubscribe.length > 0) return;
    const api = bridge();
    unsubscribe = [
        api.onData(({ id, data }) => {
            for (const s of sessions.values()) if (s.id === id) s.term.write(data);
        }),
        api.onExit(({ id, exitCode }) => {
            for (const s of sessions.values()) {
                if (s.id !== id) continue;
                if (s.onExit) s.onExit(exitCode);
                else dispose(s);
            }
        }),
    ];
}

function dispose(session: Session) {
    sessions.delete(session.key);
    session.term.dispose();
    session.host.remove();
    store().removeTab(session.key);
}

/** The screen's logical lines from `start` up to (not including) `end`, wrapped rows joined. */
export function readLines(term: Terminal, start: number, end: number): string[] {
    const buffer = term.buffer.active;
    const lines: string[] = [];
    for (let y = Math.max(0, start); y < end; y++) {
        const line = buffer.getLine(y);
        if (!line) continue;
        const text = line.translateToString(true);
        if (line.isWrapped && lines.length > 0) lines[lines.length - 1] += text;
        else lines.push(text);
    }
    return lines;
}

function commandDone(session: Session, exitCode: number) {
    const { term } = session;
    const buffer = term.buffer.active;
    const end = buffer.baseY + buffer.cursorY;
    if (session.awaiting) {
        session.awaiting = false;
        // A marker that scrolled out of the scrollback, or was cleared, reports line -1; send the screen's end.
        const marked = session.promptMarker?.line ?? -1;
        const start = marked >= 0 ? marked : Math.max(0, end - RESULT_MAX_LINES);
        const [promptLine = '', ...output] = readLines(term, start, end);
        while (output.length > 0 && output[output.length - 1].trim() === '') output.pop();
        setStatus(session.key, {
            kind: 'done',
            result: { promptLine, output, exitCode, shellName: session.shellName },
            seconds: (Date.now() - session.startedAt) / 1000,
        });
        if (document.hidden) void window.gaiaAPI?.notification?.flash?.();
    }
    session.hooked = true;
    session.typed = false;
    session.promptMarker?.dispose();
    session.promptMarker = term.registerMarker(0);
    session.atPrompt = true;
    takeOffer(session);
}

/**
 * Type the command a new tab was opened for. Typed at the shell's first width,
 * a long command would wrap in the wrong place once the screen takes the panel's.
 */
function takeOffer(session: Session) {
    if (!session.offer || !session.id || !session.atPrompt || !session.fitted) return;
    const command = session.offer;
    session.offer = null;
    if (session.hooked) {
        typeOffer(session, command);
    } else {
        // A shell that can't be followed gets the command typed once, into the tab opened for it.
        bridge().write(session.id, command);
    }
}

function onInput(session: Session, data: string) {
    if (!session.id) return;
    session.onUserInput?.(data);
    // Recorded before the keys go out: the shell's answer can arrive within the same call.
    if (session.hooked && !session.awaiting) {
        const enter = data.includes('\r');
        if (data.replace(/\r/g, '') !== '') session.typed = true;
        // Enter on an empty prompt is not a command worth a status.
        if (enter && session.typed) {
            session.awaiting = true;
            session.startedAt = Date.now();
            setStatus(session.key, { kind: 'running' });
        } else if (!enter && statusOf(session.key) === 'offered') {
            // Once edited it is the user's command, not GAIA's.
            setStatus(session.key, { kind: 'idle' });
        }
    }
    bridge().write(session.id, data);
}

function typeOffer(session: Session, command: string) {
    if (!session.id) return;
    // A line that already holds text is abandoned with Ctrl+C; the command is typed at the fresh prompt.
    if (session.typed) {
        session.offer = command;
        session.atPrompt = false;
        setStatus(session.key, { kind: 'idle' });
        bridge().write(session.id, '\x03');
        return;
    }
    session.typed = true;
    bridge().write(session.id, command);
    setStatus(session.key, { kind: 'offered' });
}

/** A new tab with its screen, not yet tied to any process. */
export function createSession(kind: Session['kind'], offer: string | null = null): Session {
    wire();
    const key = `tab-${nextKey++}`;
    const term = new Terminal({
        cursorBlink: true,
        fontFamily: cssVar('--font-mono') || 'monospace',
        fontSize: 13,
        scrollback: 5000,
        // A program that clears the screen (every new process does on Windows) pushes what was
        // there into the scrollback instead of erasing it, so earlier output stays readable.
        scrollOnEraseInDisplay: true,
        theme: {
            background: cssVar('--bg-code'),
            foreground: cssVar('--text-code'),
            cursor: cssVar('--code-accent'),
            selectionBackground: cssVar('--border-code'),
            // PowerShell draws command options in this colour; the default is too dark to read here.
            brightBlack: cssVar('--text-code-dim'),
        },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    const host = document.createElement('div');
    host.className = 'terminal-screen';
    const session: Session = {
        key, kind, term, fit, host, opened: false, id: null, shellName: '', hooked: false, typed: false,
        awaiting: false, startedAt: 0, promptMarker: null, offer, atPrompt: false, fitted: false,
    };
    sessions.set(key, session);
    store().addTab({ key, kind, shellName: '', integrated: false, status: { kind: 'starting' } });

    term.onData((data) => onInput(session, data));
    term.onResize(({ cols, rows }) => {
        if (session.id) bridge().resize(session.id, cols, rows);
    });
    term.parser.registerOscHandler(133, (data) => {
        const [kind, code] = data.split(';');
        if (kind === 'D') commandDone(session, Number.parseInt(code, 10) || 0);
        return true;
    });
    term.attachCustomKeyEventHandler((e) => {
        // Ctrl+` belongs to the panel's show/hide shortcut.
        if (e.ctrlKey && e.key === '`') return false;
        if (e.type === 'keydown' && e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'c' && term.hasSelection()) {
            void navigator.clipboard.writeText(term.getSelection());
            term.clearSelection();
            return false;
        }
        // Let the browser's own paste reach xterm instead of sending ^V to the shell.
        if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'v') return false;
        return true;
    });
    return session;
}

/** Open a new tab and start its shell; returns the tab's key at once. */
export function openTab(offer: string | null = null): string {
    const session = createSession('user', offer);
    const { key, term } = session;
    bridge().open({ cols: term.cols, rows: term.rows }).then((info) => {
        if (!sessions.has(key)) {
            void bridge().close(info.id);
            return;
        }
        session.id = info.id;
        session.shellName = info.shellName;
        store().patchTab(key, { shellName: info.shellName, integrated: info.integrated, status: { kind: 'idle' } });
        if (session.opened) bridge().resize(info.id, term.cols, term.rows);
        // A shell that reports its prompts takes the offer at its first one. One that doesn't, or whose
        // startup files replaced it with another program, is given a moment and then left untracked.
        window.setTimeout(() => {
            if (session.hooked || !sessions.has(key)) return;
            store().patchTab(key, { integrated: false });
            session.atPrompt = true;
            takeOffer(session);
        }, info.integrated ? UNHOOKED_AFTER_MS : 600);
    }).catch((err: unknown) => {
        log.ui.error('Terminal failed to start', err);
        setStatus(key, { kind: 'error', message: err instanceof Error ? err.message : String(err) });
    });
    return key;
}

/** Show a tab's screen inside `container` and give it the keyboard. */
export function attach(key: string, container: HTMLElement) {
    const session = sessions.get(key);
    if (!session) return;
    container.replaceChildren(session.host);
    if (!session.opened) {
        session.term.open(session.host);
        session.opened = true;
    }
    refit(key);
    // The first fit can run before the font is measured; fit again once it has been.
    requestAnimationFrame(() => {
        refit(key);
        session.fitted = true;
        takeOffer(session);
    });
    // Nothing else on screen may use the code font yet, so ask for it, then measure its letters again.
    const { fontFamily, fontSize } = session.term.options;
    void document.fonts.load(`${fontSize}px ${fontFamily}`).then(() => {
        session.term.options.fontFamily = 'monospace';
        session.term.options.fontFamily = fontFamily;
        refit(key);
    });
    session.term.focus();
}

/** Match the screen's rows and columns to the space it has. */
export function refit(key: string) {
    const session = sessions.get(key);
    if (!session?.opened || session.host.clientWidth === 0) return;
    const size = session.fit.proposeDimensions();
    if (!size || !Number.isFinite(size.cols) || !Number.isFinite(size.rows)) return;
    if (size.cols !== session.term.cols || size.rows !== session.term.rows) session.term.resize(size.cols, size.rows);
}

export function focusTab(key: string) {
    sessions.get(key)?.term.focus();
}

export function closeTab(key: string) {
    const session = sessions.get(key);
    if (!session) {
        store().removeTab(key);
        return;
    }
    session.onClose?.();
    if (session.id) void bridge().close(session.id);
    dispose(session);
}

/**
 * Type a command GAIA showed at a prompt and open the panel on it. It waits
 * there for the user's Enter. A tab that is busy is left alone; the command
 * goes to a new one.
 */
export function offerCommand(command: string) {
    const { tabs, activeKey, setOpen } = store();
    const active = tabs.find((t) => t.key === activeKey);
    const candidate = active && ['idle', 'done', 'offered'].includes(active.status.kind) ? sessions.get(active.key) : null;
    // Only a shell whose prompts can be followed is known to be at one; any other may be inside a program.
    const free = candidate?.hooked && !candidate.awaiting ? candidate : null;
    if (free) {
        typeOffer(free, command);
        free.term.focus();
    } else {
        openTab(command);
    }
    setOpen(true);
}

/** Hand a finished command, or what is on screen, to the composer as an attachment. */
export function sendToGaia(key: string) {
    const session = sessions.get(key);
    const tab = store().tabs.find((t) => t.key === key);
    if (!session || !tab) return;
    let result: CommandResult;
    if (tab.status.kind === 'done') {
        result = tab.status.result;
    } else {
        const buffer = session.term.buffer.active;
        const end = buffer.baseY + buffer.cursorY + 1;
        const lines = readLines(session.term, end - RESULT_MAX_LINES, end);
        while (lines.length > 0 && lines[lines.length - 1].trim() === '') lines.pop();
        result = { promptLine: '(the end of what the terminal shows)', output: lines, exitCode: null, shellName: session.shellName };
    }
    store().sendToComposer(resultFile(result), result.exitCode !== null && result.exitCode !== 0);
}
