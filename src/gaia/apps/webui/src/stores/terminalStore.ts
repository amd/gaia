// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The terminal panel: whether it shows, how tall it is, and its tabs.
 *
 * The shells themselves live in the desktop app's main process and the xterm
 * screens in `terminal/terminalSessions.ts`; this store holds only what the
 * panel draws. Desktop only: without `window.gaiaTerminal` there is no panel.
 */

import { create } from 'zustand';
import { log } from '../utils/logger';
import type { CommandResult } from '../utils/shellCommand';

const HEIGHT_KEY = 'gaia.terminal.height';
export const TERMINAL_MIN_HEIGHT = 140;
export const TERMINAL_MAX_HEIGHT = 720;
export const TERMINAL_DEFAULT_HEIGHT = 260;

export function clampTerminalHeight(height: number): number {
    return Math.min(TERMINAL_MAX_HEIGHT, Math.max(TERMINAL_MIN_HEIGHT, Math.round(height)));
}

function readHeight(): number {
    try {
        const stored = Number(window.localStorage.getItem(HEIGHT_KEY));
        return stored > 0 ? clampTerminalHeight(stored) : TERMINAL_DEFAULT_HEIGHT;
    } catch (err) {
        log.ui.warn('Terminal height unavailable; using the default', err);
        return TERMINAL_DEFAULT_HEIGHT;
    }
}

export type TerminalStatus =
    | { kind: 'starting' }
    | { kind: 'idle' }
    /** A command GAIA showed is typed at the prompt and waits for Enter. */
    | { kind: 'offered' }
    | { kind: 'running' }
    /** GAIA's command is waiting for the user to type (a password, a code). */
    | { kind: 'waiting' }
    /** GAIA's command has ended; `exitCode` is null when it was stopped. */
    | { kind: 'ran'; exitCode: number | null; seconds: number }
    | { kind: 'done'; result: CommandResult; seconds: number }
    | { kind: 'error'; message: string };

export interface TerminalTab {
    /** The panel's own key for the tab, stable from before its shell starts. */
    key: string;
    /** A shell the user drives, or the tab GAIA's own commands run in. */
    kind: 'user' | 'gaia';
    shellName: string;
    /** False when the shell can't say when a command ends. */
    integrated: boolean;
    status: TerminalStatus;
    /** GAIA's tab: the command it shows, as GAIA wrote it. The command's own screen clear can scroll the tab's label away. */
    command?: string;
}

interface TerminalState {
    available: boolean;
    open: boolean;
    height: number;
    tabs: TerminalTab[];
    activeKey: string | null;
    /** A finished command on its way to the composer; ChatView takes it and clears it. */
    outbox: { file: File; failed: boolean } | null;

    setOpen: (open: boolean) => void;
    setHeight: (height: number) => void;
    addTab: (tab: TerminalTab) => void;
    removeTab: (key: string) => void;
    setActive: (key: string) => void;
    patchTab: (key: string, patch: Partial<Omit<TerminalTab, 'key'>>) => void;
    sendToComposer: (file: File, failed: boolean) => void;
    takeOutbox: () => void;
}

export const useTerminalStore = create<TerminalState>((set) => ({
    available: typeof window !== 'undefined' && !!window.gaiaTerminal,
    open: false,
    height: readHeight(),
    tabs: [],
    activeKey: null,
    outbox: null,

    setOpen: (open) => set({ open }),
    setHeight: (height) => {
        const next = clampTerminalHeight(height);
        try {
            window.localStorage.setItem(HEIGHT_KEY, String(next));
        } catch (err) {
            log.ui.warn('Could not remember the terminal height', err);
        }
        set({ height: next });
    },
    // GAIA's tab never takes the screen from a tab the user is looking at.
    addTab: (tab) => set((s) => ({
        tabs: [...s.tabs, tab],
        activeKey: tab.kind === 'gaia' && s.activeKey ? s.activeKey : tab.key,
    })),
    removeTab: (key) => set((s) => {
        const tabs = s.tabs.filter((t) => t.key !== key);
        const activeKey = s.activeKey === key ? tabs[tabs.length - 1]?.key ?? null : s.activeKey;
        return { tabs, activeKey, open: tabs.length > 0 && s.open };
    }),
    setActive: (activeKey) => set({ activeKey }),
    patchTab: (key, patch) => set((s) => ({
        tabs: s.tabs.map((t) => (t.key === key ? { ...t, ...patch } : t)),
    })),
    sendToComposer: (file, failed) => set({ outbox: { file, failed } }),
    takeOutbox: () => set({ outbox: null }),
}));
