// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The panel's GAIA tabs: GAIA's own commands, as the desktop app runs them
 * (services/terminal-manager.cjs, reached by the agent over the desktop bridge).
 *
 * Display only. The desktop app starts each command, models its screen and
 * answers GAIA; a tab shows the same output, lets the user type into the
 * command or stop it, and says how it ended. Nothing here reports to GAIA, so
 * a reload or a hidden panel never changes what GAIA is told.
 *
 * One tab per chat: a command left running in one chat keeps its own output,
 * end and Stop button while another chat runs its own. GAIA's tabs are
 * separate from the user's: nothing types into a shell the user opened.
 */

import { useChatStore } from '../stores/chatStore';
import { useTerminalStore } from '../stores/terminalStore';
import type { AgentTerminalEvent, AgentTerminalRun } from '../types/agent';
import { takeOutput } from './earlyOutput';
import { createSession, focusTab, setStatus, type Session } from './terminalSessions';

interface ChatTab {
    session: Session;
    /** The command the tab shows, and when it started. */
    current: { id: string; startedAt: number } | null;
}

const tabs = new Map<string, ChatTab>();

function tabFor(chat: string): ChatTab {
    const known = tabs.get(chat);
    if (known && useTerminalStore.getState().tabs.some((t) => t.key === known.session.key)) return known;
    const session = createSession('gaia');
    useTerminalStore.getState().patchTab(session.key, { shellName: 'GAIA', status: { kind: 'idle' } });
    const entry: ChatTab = { session, current: null };
    // Closing the tab stops the command it shows (terminalSessions.closeTab closes session.id).
    session.onClose = () => {
        if (tabs.get(chat) === entry) tabs.delete(chat);
    };
    tabs.set(chat, entry);
    return entry;
}

/** The tab showing command `id`, if any. */
function tabRunning(id: string): ChatTab | undefined {
    for (const entry of tabs.values()) if (entry.current?.id === id) return entry;
    return undefined;
}

/** Text safe to print on the screen as a label: no control characters. */
function printable(text: string): string {
    // eslint-disable-next-line no-control-regex
    return text.replace(/[\x00-\x1f\x7f-\x9f]/g, ' ');
}

function show(entry: ChatTab, id: string, display: string, startedAt: number) {
    const { session } = entry;
    session.id = id;
    session.onUserInput = undefined;
    entry.current = { id, startedAt };
    // The command as GAIA wrote it, dimmed. Only this tab shows it; GAIA's own capture never includes it.
    session.term.write(`\r\n\x1b[2m$ ${printable(display)}\x1b[0m\r\n${takeOutput(id)}`);
    useTerminalStore.getState().patchTab(session.key, { command: printable(display) });
    setStatus(session.key, { kind: 'running' });
}

function ended(id: string, exitCode: number | null) {
    const entry = tabRunning(id);
    if (!entry?.current) return;
    const { session, current } = entry;
    setStatus(session.key, { kind: 'ran', exitCode, seconds: (Date.now() - current.startedAt) / 1000 });
    session.id = null;
    session.onUserInput = undefined;
    entry.current = null;
    if (exitCode !== null && document.hidden) void window.gaiaAPI?.notification?.flash?.();
}

/** A `terminal:agent` event from the desktop app. */
export function onAgentEvent(event: AgentTerminalEvent) {
    if (event.kind === 'start') {
        show(tabFor(event.sessionId), event.id, event.display, Date.now());
        return;
    }
    if (event.kind === 'end') {
        ended(event.id, event.stopped ? null : event.exitCode);
        return;
    }
    // The command is waiting for the user: say so, and give it the keyboard if its chat is the one on screen.
    const entry = (event.id && tabRunning(event.id)) || (event.sessionId ? tabFor(event.sessionId) : undefined);
    if (!entry) return;
    const { session } = entry;
    if (entry.current && entry.current.id === event.id) {
        setStatus(session.key, { kind: 'waiting' });
        // Their Enter is the answer; the command carries on from there.
        session.onUserInput = (data) => {
            if (!data.includes('\r')) return;
            session.onUserInput = undefined;
            if (entry.current) setStatus(session.key, { kind: 'running' });
        };
    }
    // Another chat's command never takes the keyboard from what the user is doing; its tab says it waits.
    if (event.sessionId && useChatStore.getState().currentSessionId !== event.sessionId) return;
    const { setActive, setOpen } = useTerminalStore.getState();
    setActive(session.key);
    setOpen(true);
    focusTab(session.key);
}

/** After a reload: show each chat's command the desktop app still holds, with its screen so far. */
export function restore(runs: AgentTerminalRun[]) {
    for (const run of runs) {
        const entry = tabFor(run.sessionId);
        const { session } = entry;
        session.term.write(`${run.screen.replace(/\r?\n/g, '\r\n')}\r\n`);
        useTerminalStore.getState().patchTab(session.key, { command: printable(run.display) });
        if (run.running) {
            session.id = run.id;
            session.term.write(takeOutput(run.id));
            entry.current = { id: run.id, startedAt: Date.now() };
            setStatus(session.key, { kind: 'running' });
        } else {
            setStatus(session.key, { kind: 'ran', exitCode: run.stopped ? null : run.exitCode, seconds: 0 });
        }
    }
}

/** A GAIA tab's own Stop button. GAIA learns of it from the desktop app. */
export function stopAgentRun(key: string) {
    for (const entry of tabs.values()) {
        if (entry.session.key === key && entry.current) void window.gaiaTerminal?.close(entry.current.id);
    }
}
