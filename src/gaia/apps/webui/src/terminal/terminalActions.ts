// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What the rest of the app may ask of the terminal panel. The terminal library
 * loads on the first call, so a chat that never opens the panel never pays for it.
 */

import { TerminalPanelPage } from '../components/terminal/terminalPanelPage';
import { useTerminalStore } from '../stores/terminalStore';
import { log } from '../utils/logger';
import { keepOutput, onEarlyData, takeOutput } from './earlyOutput';

const sessions = () => import('./terminalSessions');

function report(err: unknown) {
    log.ui.error('The terminal could not be loaded', err);
}

/** Show the panel, starting a first tab when there is none. */
export function showTerminal() {
    Promise.all([sessions(), TerminalPanelPage.load()]).then(([{ openTab, focusTab }]) => {
        const { tabs, activeKey, setOpen } = useTerminalStore.getState();
        if (tabs.length === 0) openTab();
        setOpen(true);
        if (activeKey) focusTab(activeKey);
    }).catch(report);
}

export function toggleTerminal() {
    const { open, setOpen } = useTerminalStore.getState();
    if (open) setOpen(false);
    else showTerminal();
}

const AGENT_RUNS_KEY = 'gaia.terminal.agentRuns';

/**
 * Whether this window offers to run GAIA's own commands in its terminal.
 * Off unless switched on by hand, until the agent evals have covered it
 * (docs/plans/desktop-terminal.mdx, "Proving it").
 */
export function agentTerminalEnabled(): boolean {
    if (typeof window === 'undefined' || !window.gaiaTerminal?.agentRuns) return false;
    try {
        return window.localStorage.getItem(AGENT_RUNS_KEY) === '1';
    } catch (err) {
        log.ui.warn("Can't read whether GAIA's commands run in the terminal; running them hidden", err);
        return false;
    }
}

let mirroring = false;

/**
 * Tell the desktop app whether GAIA may run its commands here, and show the
 * ones it runs in the GAIA tab. Once per window; the desktop app forgets the
 * switch until a window says it again, so a closed window runs nothing.
 */
export function startAgentTerminal() {
    const api = window.gaiaTerminal;
    if (mirroring || !api?.agentRuns) return;
    mirroring = true;
    const enabled = agentTerminalEnabled();
    // Loaded ahead, so the tab is quick to show; a command that starts sooner has its output kept.
    const runs = enabled ? import('./agentRuns') : null;
    const tabs = () => runs ?? import('./agentRuns');
    const notShown = (ids: string[]) => (err: unknown) => {
        ids.forEach(takeOutput);
        report(err);
    };
    api.onData(onEarlyData);
    api.onAgent((event) => {
        if (event.kind === 'start') keepOutput(event.id);
        tabs().then((m) => m.onAgentEvent(event)).catch(event.kind === 'start' ? notShown([event.id]) : report);
    });
    api.agentRuns(enabled).then((existing) => {
        if (existing.length === 0) return undefined;
        const running = existing.filter((run) => run.running).map((run) => run.id);
        running.forEach(keepOutput);
        return tabs().then((m) => m.restore(existing)).catch(notShown(running));
    }).catch(report);
}

/** Stop the command running in GAIA tab `key`. */
export function stopAgentRun(key: string) {
    import('./agentRuns').then((runs) => runs.stopAgentRun(key)).catch(report);
}

/** Type a command GAIA showed at the terminal's prompt. The user presses Enter. */
export function offerCommand(command: string) {
    sessions().then((m) => m.offerCommand(command)).catch(report);
}
