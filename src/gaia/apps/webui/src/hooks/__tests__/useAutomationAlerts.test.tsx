// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What an automation delivers alerts the user once, the way Settings > Notifications says.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';

vi.mock('../../services/automationsApi', () => ({ listDeliveries: vi.fn(), markDelivery: vi.fn() }));

import { listDeliveries, markDelivery, type AutomationDelivery } from '../../services/automationsApi';
import { useAutomationAlerts } from '../useAutomationAlerts';
import { useChatStore } from '../../stores/chatStore';
import { DEFAULT_ALERT_SETTINGS, selectUnreadCount, useAlertSettings, useNotificationStore } from '../../stores/notificationStore';

const show = vi.fn(async () => true);
const flash = vi.fn(async () => true);
let news: unknown;
let focused = false;

function Harness() {
    news = useAutomationAlerts();
    return null;
}

const row = (id: string, extra: Partial<AutomationDelivery> = {}): AutomationDelivery => ({
    id, name: 'Stretch', kind: 'reminder', text: 'Stretch your **legs**', due_at: 1, delivered_at: 2,
    late: false, failed: false, session_id: null, announced: false, read: false, ...extra,
});

const passes = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    focused = false;
    vi.spyOn(document, 'hasFocus').mockImplementation(() => focused);
    vi.mocked(markDelivery).mockResolvedValue(true);
    window.gaiaAPI = { notification: { show, flash } } as unknown as typeof window.gaiaAPI;
    useAlertSettings.setState({ ...DEFAULT_ALERT_SETTINGS });
    useNotificationStore.setState({ notifications: [], showPanel: false });
    useChatStore.setState({ currentSessionId: 'a' });
});

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete window.gaiaAPI;
});

describe('useAutomationAlerts', () => {
    it('shows one banner for a reminder, and lists it in the notifications', async () => {
        vi.mocked(listDeliveries).mockResolvedValue([row('r1')]);
        render(<Harness />);
        await passes(0);
        expect(markDelivery).toHaveBeenCalledWith('r1', 'announce');
        expect(show).toHaveBeenCalledWith({ title: 'Reminder', body: 'Stretch your legs' });
        expect(selectUnreadCount(useNotificationStore.getState())).toBe(1);
        expect(news).toEqual({ chats: [], notifications: 1 });

        vi.mocked(listDeliveries).mockResolvedValue([row('r1', { announced: true })]);
        await passes(5_000);
        expect(show).toHaveBeenCalledTimes(1);
        expect(useNotificationStore.getState().notifications).toHaveLength(1);
    });

    it('opens the chat its message is in, and stays quiet while you look at that chat', async () => {
        vi.mocked(listDeliveries).mockResolvedValue([row('r1', { session_id: 'b' })]);
        render(<Harness />);
        await passes(0);
        expect(show).toHaveBeenCalledWith(expect.objectContaining({ sessionId: 'b' }));
        expect(useNotificationStore.getState().notifications).toEqual([]);
        expect(news).toEqual({ chats: ['b'], notifications: 0 });

        focused = true;
        vi.mocked(listDeliveries).mockResolvedValue([row('r2', { session_id: 'a' })]);
        await passes(5_000);
        expect(markDelivery).toHaveBeenCalledWith('r2', 'announce');
        expect(show).toHaveBeenCalledTimes(1);
    });

    it.each(['badge', 'off'] as const)('shows no banner when set to %s', async (mode) => {
        useAlertSettings.getState().setMode('automation', mode);
        vi.mocked(listDeliveries).mockResolvedValue([row('r1')]);
        render(<Harness />);
        await passes(0);
        expect(show).not.toHaveBeenCalled();
        expect(flash).toHaveBeenCalledTimes(mode === 'badge' ? 1 : 0);
        expect(markDelivery).toHaveBeenCalledWith('r1', 'announce');
    });

    it('says nothing another window already said', async () => {
        vi.mocked(markDelivery).mockResolvedValue(false);
        vi.mocked(listDeliveries).mockResolvedValue([row('r1')]);
        render(<Harness />);
        await passes(0);
        expect(show).not.toHaveBeenCalled();
    });

    it('gathers what waited while the app was closed into one banner', async () => {
        vi.mocked(listDeliveries).mockResolvedValue([row('r1'), row('r2', { name: 'Call Sam', session_id: 'b' })]);
        render(<Harness />);
        await passes(0);
        expect(show).toHaveBeenCalledTimes(1);
        expect(show).toHaveBeenCalledWith({ title: '2 updates from your automations', body: 'Stretch, Call Sam' });
    });

    it('keeps the alert of one when another cannot be claimed', async () => {
        vi.mocked(markDelivery).mockImplementation(async (id) => { if (id === 'r2') throw new Error('busy'); return true; });
        vi.mocked(listDeliveries).mockResolvedValue([row('r1'), row('r2')]);
        render(<Harness />);
        await passes(0);
        expect(show).toHaveBeenCalledTimes(1);
    });

    it('lets the desktop app alert first when it runs in a browser tab', async () => {
        delete window.gaiaAPI;
        vi.mocked(listDeliveries).mockResolvedValue([row('r1')]);
        render(<Harness />);
        await passes(0);
        expect(markDelivery).not.toHaveBeenCalled();
        await passes(5_000);
        expect(markDelivery).toHaveBeenCalledWith('r1', 'announce');
    });
});

describe('automation entries in the notification store', () => {
    it('records what the user read and dismissed on the server', async () => {
        const store = useNotificationStore.getState();
        store.syncAutomations([row('r1'), row('r2')]);
        store.markRead('automation-r1');
        expect(markDelivery).toHaveBeenCalledWith('r1', 'read');
        store.dismiss('automation-r1');
        expect(markDelivery).toHaveBeenCalledWith('r1', 'dismiss');
        store.clearAll();
        expect(markDelivery).toHaveBeenCalledWith('r2', 'dismiss');
        expect(useNotificationStore.getState().notifications).toEqual([]);
    });

    it('drops an entry another window dismissed, and keeps other kinds', () => {
        const store = useNotificationStore.getState();
        store.addNotification({ id: 'e1', type: 'error', timestamp: 1 } as never);
        store.syncAutomations([row('r1')]);
        store.syncAutomations([]);
        expect(useNotificationStore.getState().notifications.map((n) => n.id)).toEqual(['e1']);
    });
});
