// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { GaiaTerminalBridge } from '../../types/agent';

const fonts = vi.hoisted(() => ({ set: [] as string[], load: vi.fn(async () => []) }));

/** xterm's own parser isn't under test; this stands in with just the end-of-command marker. */
vi.mock('@xterm/xterm', () => {
    class Terminal {
        options: { fontFamily: string; fontSize: number };
        constructor(options: { fontFamily: string; fontSize: number }) {
            const seen = fonts.set;
            this.options = { ...options, get fontFamily() { return seen[seen.length - 1] ?? options.fontFamily; }, set fontFamily(f) { seen.push(f); } };
        }
        cols = 80;
        rows = 24;
        buffer = { active: { baseY: 0, cursorY: 0, getLine: () => undefined } };
        parser = { registerOscHandler: (_id: number, cb: (data: string) => boolean) => { this.osc = cb; } };
        osc: (data: string) => boolean = () => true;
        input: (data: string) => void = () => {};
        loadAddon() {}
        onData(cb: (data: string) => void) { this.input = cb; }
        onResize() {}
        attachCustomKeyEventHandler() {}
        registerMarker() { return { line: 0, dispose() {} }; }
        open() {}
        focus() {}
        resize() {}
        dispose() {}
        write(data: string) {
            for (const match of data.matchAll(/\x1b\]133;([^\x07]*)\x07/g)) this.osc(match[1]);
        }
    }
    return { Terminal };
});
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class { proposeDimensions() { return undefined; } } }));
vi.mock('@xterm/xterm/css/xterm.css', () => ({}));

const PROMPT = '\x1b]133;D;0\x07PS> ';

function fakeBridge(integrated = true) {
    const written: string[] = [];
    let emit: (event: { id: string; data: string }) => void = () => {};
    let opened = 0;
    const bridge: GaiaTerminalBridge = {
        open: vi.fn(async () => ({ id: `t${++opened}`, shellName: integrated ? 'PowerShell' : 'fish', cwd: '/home', integrated })),
        write: (_id, data) => { written.push(data); },
        resize: () => {},
        agentRuns: vi.fn(async () => []),
        onAgent: () => () => {},
        close: vi.fn(async () => {}),
        onData: (cb) => { emit = cb; return () => {}; },
        onExit: () => () => {},
    };
    return { bridge, written, prompt: (id = 't1') => emit({ id, data: PROMPT }), opened: () => opened };
}

async function load(integrated = true) {
    const fake = fakeBridge(integrated);
    window.gaiaTerminal = fake.bridge;
    // A fresh copy of both modules per test, so tabs don't carry over.
    ({ useTerminalStore } = await import('../../stores/terminalStore'));
    const sessions = await import('../terminalSessions');
    return { ...fake, sessions };
}

/** Open a tab's screen so it counts as sized, and let its first frame pass. */
async function show(sessions: typeof import('../terminalSessions'), key: string) {
    sessions.attach(key, document.createElement('div'));
    await vi.advanceTimersByTimeAsync(20);
}

let useTerminalStore: typeof import('../../stores/terminalStore').useTerminalStore;
const active = () => useTerminalStore.getState().tabs.find((t) => t.key === useTerminalStore.getState().activeKey)!;

beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'Date'] });
    vi.resetModules();
    fonts.set.length = 0;
    fonts.load.mockClear();
    // jsdom has no font loader.
    Object.defineProperty(document, 'fonts', { configurable: true, value: { load: fonts.load } });
});

afterEach(() => {
    vi.useRealTimers();
    delete window.gaiaTerminal;
});

describe('a tab that opens before the code font has loaded', () => {
    it('asks for the font, then measures its letters again', async () => {
        document.documentElement.style.setProperty('--font-mono', 'Code Face');
        const { sessions } = await load();
        sessions.offerCommand('git status');
        await show(sessions, active().key);
        document.documentElement.style.removeProperty('--font-mono');
        expect(fonts.load).toHaveBeenCalledWith('13px Code Face');
        // xterm only measures again when the family really changes.
        expect(fonts.set).toEqual(['monospace', 'Code Face']);
    });
});

describe('a command GAIA offers', () => {
    it('is typed at the first prompt and never followed by Enter', async () => {
        const { sessions, written, prompt } = await load();
        sessions.offerCommand('git status');
        await show(sessions, active().key);
        expect(written).toEqual([]);

        prompt();
        expect(written).toEqual(['git status']);
        expect(written.join('')).not.toMatch(/[\r\n]/);
        expect(active().status.kind).toBe('offered');
        expect(useTerminalStore.getState().open).toBe(true);
    });

    it('replaces an earlier offer by abandoning that line, then typing at the new prompt', async () => {
        const { sessions, written, prompt } = await load();
        sessions.offerCommand('git status');
        await show(sessions, active().key);
        prompt();

        sessions.offerCommand('git log');
        expect(written).toEqual(['git status', '\x03']);
        prompt();
        expect(written).toEqual(['git status', '\x03', 'git log']);
        expect(written.join('')).not.toMatch(/[\r\n]/);
    });

    it('goes to a new tab while the first one is running something', async () => {
        const { sessions, written, prompt, opened } = await load();
        const first = sessions.openTab();
        await show(sessions, first);
        prompt();
        // The user runs something long.
        sessions.offerCommand('npm install');
        expect(written).toEqual(['npm install']);
        useTerminalStore.getState().patchTab(first, { status: { kind: 'running' } });

        sessions.offerCommand('git status');
        await vi.advanceTimersByTimeAsync(0);
        expect(opened()).toBe(2);
        expect(written).toEqual(['npm install']);
    });

    it('is never typed into an existing tab whose shell can\'t say it is at a prompt', async () => {
        const { sessions, written, opened } = await load(false);
        const first = sessions.openTab();
        await show(sessions, first);
        await vi.advanceTimersByTimeAsync(700);
        expect(active().status.kind).toBe('idle');

        sessions.offerCommand('rm -rf build');
        await vi.advanceTimersByTimeAsync(0);
        expect(opened()).toBe(2);
        expect(written).toEqual([]);

        // The tab opened for it gets the command once its shell has had a moment, still without Enter.
        await show(sessions, active().key);
        await vi.advanceTimersByTimeAsync(700);
        expect(written).toEqual(['rm -rf build']);
    });

    it('stops waiting for a shell that never reports a prompt, and stops calling it followable', async () => {
        const { sessions, written } = await load();
        sessions.offerCommand('git status');
        await show(sessions, active().key);
        await vi.advanceTimersByTimeAsync(4000);
        expect(written).toEqual([]);
        await vi.advanceTimersByTimeAsync(1500);
        expect(written).toEqual(['git status']);
        expect(active().integrated).toBe(false);
    });
});
