// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it } from 'vitest';
import {
    TERMINAL_DEFAULT_HEIGHT,
    TERMINAL_MAX_HEIGHT,
    TERMINAL_MIN_HEIGHT,
    useTerminalStore,
    type TerminalTab,
} from '../terminalStore';

const tab = (key: string): TerminalTab => ({ key, kind: 'user', shellName: 'PowerShell', integrated: true, status: { kind: 'idle' } });

beforeEach(() => {
    window.localStorage.clear();
    useTerminalStore.setState({ open: false, height: TERMINAL_DEFAULT_HEIGHT, tabs: [], activeKey: null, outbox: null });
});

describe('terminalStore', () => {
    it('is unavailable in a browser, which has no desktop bridge', () => {
        expect(useTerminalStore.getState().available).toBe(false);
    });

    it('makes a new tab the one that shows', () => {
        const { addTab } = useTerminalStore.getState();
        addTab(tab('a'));
        addTab(tab('b'));
        expect(useTerminalStore.getState().activeKey).toBe('b');
    });

    it('falls back to the last tab when the showing one closes, and hides when none are left', () => {
        const s = useTerminalStore.getState();
        s.addTab(tab('a'));
        s.addTab(tab('b'));
        s.setOpen(true);
        s.removeTab('b');
        expect(useTerminalStore.getState()).toMatchObject({ activeKey: 'a', open: true });
        s.removeTab('a');
        expect(useTerminalStore.getState()).toMatchObject({ activeKey: null, open: false, tabs: [] });
    });

    it('keeps the showing tab when another one closes', () => {
        const s = useTerminalStore.getState();
        s.addTab(tab('a'));
        s.addTab(tab('b'));
        s.removeTab('a');
        expect(useTerminalStore.getState().activeKey).toBe('b');
    });

    it('keeps the height within its limits and remembers it', () => {
        const { setHeight } = useTerminalStore.getState();
        setHeight(10);
        expect(useTerminalStore.getState().height).toBe(TERMINAL_MIN_HEIGHT);
        setHeight(5000);
        expect(useTerminalStore.getState().height).toBe(TERMINAL_MAX_HEIGHT);
        setHeight(300.4);
        expect(window.localStorage.getItem('gaia.terminal.height')).toBe('300');
    });

    it('hands a result to the composer once', () => {
        const s = useTerminalStore.getState();
        const file = new File(['x'], 'terminal.txt');
        s.sendToComposer(file, true);
        expect(useTerminalStore.getState().outbox).toEqual({ file, failed: true });
        s.takeOutbox();
        expect(useTerminalStore.getState().outbox).toBeNull();
    });
});
