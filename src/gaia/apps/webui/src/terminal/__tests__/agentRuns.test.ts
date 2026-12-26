// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** GAIA's commands in the terminal: nothing they print is lost while the terminal's code is still loading. */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentTerminalEvent, AgentTerminalRun, GaiaTerminalBridge } from '../../types/agent';

/** What each terminal screen was given, in the order the screens were made. */
const screens: string[] = [];

class Terminal {
    cols = 80;
    rows = 24;
    parser = { registerOscHandler() {} };
    screen = screens.push('') - 1;
    write(data: string) { screens[this.screen] += data; }
    loadAddon() {}
    onData() {}
    onResize() {}
    attachCustomKeyEventHandler() {}
    focus() {}
    dispose() {}
}

vi.mock('@xterm/addon-fit', () => ({ FitAddon: class {} }));
vi.mock('@xterm/xterm/css/xterm.css', () => ({}));

const start = (id: string): AgentTerminalEvent => ({ kind: 'start', id, sessionId: `chat-${id}`, display: 'git clone x' });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

/** A window whose terminal code loads, or fails to, only when `loaded` is called. */
async function open({ existing = [] as AgentTerminalRun[], fails = false } = {}) {
    let finish = () => {};
    const gate = new Promise<void>((resolve) => { finish = resolve; });
    // Not vi.mock: resetModules keeps its result, and with it a terminal already loaded.
    vi.doMock('@xterm/xterm', async () => {
        await gate;
        if (fails) throw new Error('chunk missing');
        return { Terminal };
    });
    const data = new Set<(e: { id: string; data: string }) => void>();
    let agent: (e: AgentTerminalEvent) => void = () => {};
    window.gaiaTerminal = {
        onData: (cb) => { data.add(cb); return () => { data.delete(cb); }; },
        onExit: () => () => {},
        onAgent: (cb) => { agent = cb; return () => {}; },
        agentRuns: async () => existing,
        resize: () => {},
    } as Partial<GaiaTerminalBridge> as GaiaTerminalBridge;
    const { startAgentTerminal } = await import('../terminalActions');
    const { useTerminalStore } = await import('../../stores/terminalStore');
    startAgentTerminal();
    return {
        event: (e: AgentTerminalEvent) => agent(e),
        print: (id: string, text: string) => data.forEach((cb) => cb({ id, data: text })),
        loaded: async () => {
            finish();
            await import('../agentRuns').catch(() => {});
            await settle();
        },
        status: () => useTerminalStore.getState().tabs.map((t) => t.status.kind),
    };
}

beforeEach(() => {
    vi.resetModules();
    screens.length = 0;
    window.localStorage.setItem('gaia.terminal.agentRuns', '1');
});

afterEach(() => {
    window.localStorage.clear();
    delete window.gaiaTerminal;
});

describe("what GAIA's command prints", () => {
    it('is all shown, in order, whether it comes before, during or after the terminal loads', async () => {
        const run = await open();
        run.event(start('g1'));
        run.print('g1', 'before\r\n');
        await settle();
        run.print('g1', 'during\r\n');
        expect(screens).toEqual([]);
        await run.loaded();
        run.print('g1', 'after\r\n');
        expect(screens).toEqual([expect.stringMatching(/\$ git clone x\S*\r\nbefore\r\nduring\r\nafter\r\n$/)]);
    });

    it('is shown for a command that ended before the terminal loaded', async () => {
        const run = await open();
        run.event(start('g1'));
        run.print('g1', 'fatal: no\r\n');
        run.event({ kind: 'end', id: 'g1', exitCode: 128, stopped: false });
        await run.loaded();
        expect(screens).toEqual([expect.stringMatching(/fatal: no\r\n$/)]);
        expect(run.status()).toEqual(['ran']);
    });

    it('stays with its own command when two start before the terminal loads', async () => {
        const run = await open();
        run.event(start('g1'));
        run.event(start('g2'));
        run.print('g2', 'two\r\n');
        run.print('g1', 'one\r\n');
        await run.loaded();
        expect(screens).toEqual([expect.stringMatching(/\none\r\n$/), expect.stringMatching(/\ntwo\r\n$/)]);
    });

    it('follows the screen so far when the window was reloaded, once each', async () => {
        const run = await open({ existing: [{
            id: 'g1', sessionId: 'chat-g1', display: 'npm install', running: true, exitCode: null, stopped: false, screen: 'added 12',
        }] });
        await settle();
        run.print('g1', 'added 200\r\n');
        await run.loaded();
        run.print('g1', 'done\r\n');
        expect(screens).toEqual(['added 12\r\nadded 200\r\ndone\r\n']);
    });

    it("isn't kept for another program's tab, or when the terminal can't load", async () => {
        const { log } = await import('../../utils/logger');
        const error = vi.spyOn(log.ui, 'error').mockImplementation(() => {});
        const run = await open({ fails: true });
        const { takeOutput } = await import('../earlyOutput');
        run.event(start('g1'));
        run.print('g1', 'x');
        run.print('t1', 'x');
        await run.loaded();
        run.print('g1', 'x');
        expect(error).toHaveBeenCalled();
        expect([takeOutput('g1'), takeOutput('t1')]).toEqual(['', '']);
    });
});
