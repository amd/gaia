// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { AppState, Platform } from 'react-native';

import { DEFAULT_ALERT_SETTINGS } from '@webui/utils/alertSettings.core';

import type { ActiveRuns, Session } from '@/api/client.types';
import { APP_POLL_MS, RUNNING_CHATS_POLL_MS } from '@/api/constants';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { liveRunsOf } from '@/features/nav/navigation';
import { AppPolls } from '@/features/notifications/AppPolls';
import { useAlertSettings } from '@/state/alertSettings';
import { useChatAlertBannerStore } from '@/state/chatAlertBanner';
import { resetChatRuns, useChatRunsStore } from '@/state/chatRuns';
import { IDLE_TURN, useChatStreamStore, type ChatTurn, type PermissionRequest } from '@/state/chatStreams';

import { ChatAlertFeed, FINISHED_ALERT_MS } from './ChatAlertFeed';

let mockPathname = '/chat/b';
const mockSound = jest.fn();
jest.mock('expo-router', () => ({ useIsFocused: () => true, usePathname: () => mockPathname }));
jest.mock('@/platform/alertSound', () => ({ playAlertSound: () => mockSound() }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const running: ChatTurn = { ...IDLE_TURN, status: 'streaming' };
const asking: ChatTurn = { ...running, pendingPermission: { type: 'permission_request', tool: 'run_python', confirm_id: 'c1' } as PermissionRequest };

const chat = (id: string, title: string, over: Partial<Session> = {}) => ({ id, title, ...over }) as Session;
const on = (ids: string[], awaiting: ActiveRuns['awaiting_user'] = {}): ActiveRuns => ({ session_ids: ids, queued: [], awaiting_user: awaiting });

describeNative('ChatAlertFeed', () => {
    let pcRuns: ActiveRuns;
    let sessions: Record<string, Session>;
    const shown = () => useChatAlertBannerStore.getState().alert;
    const show = jest.fn();
    const pass = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));
    const turns = (next: Record<string, ChatTurn>) => act(async () => {
        useChatStreamStore.setState({ turns: next });
        await jest.advanceTimersByTimeAsync(10);
    });

    /** The app's feeds against a PC that runs `pcRuns`, once its first list is in. */
    async function open() {
        const client = createFakeClient({ sessions: Object.values(sessions) });
        client.getActiveRuns = async () => pcRuns;
        client.getSession = async (id) => sessions[id];
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const wrapper = ({ children }: { children: ReactNode }) => (
            <QueryClientProvider client={queryClient}>
                <GaiaClientProvider client={client}>{children}</GaiaClientProvider>
            </QueryClientProvider>
        );
        await render(<><AppPolls /><ChatAlertFeed /></>, { wrapper });
        await pass(10);
    }

    beforeEach(() => {
        jest.useFakeTimers();
        Object.defineProperty(AppState, 'currentState', { value: 'active', configurable: true });
        mockPathname = '/chat/b';
        mockSound.mockClear();
        show.mockClear();
        sessions = { a: chat('a', 'Quarterly report'), b: chat('b', 'Trip'), c: chat('c', 'Recipes') };
        pcRuns = on([]);
        useChatAlertBannerStore.setState({ alert: null });
        useAlertSettings.setState({ ...DEFAULT_ALERT_SETTINGS, hydrated: false, sound: true });
        useChatStreamStore.setState({ turns: {} });
        resetChatRuns();
        const { show: real } = useChatAlertBannerStore.getInitialState();
        useChatAlertBannerStore.setState({ show: (alert) => { show(alert); real(alert); } });
    });
    afterEach(() => jest.useRealTimers());

    it('tells of a chat the phone has not opened: running, waiting for an approval, then finished', async () => {
        await open();
        pcRuns = on(['a']);
        await pass(APP_POLL_MS);
        expect(liveRunsOf(useChatRunsStore.getState().phases, []).running).toEqual(['a']);
        expect(shown()).toBeNull();

        pcRuns = on(['a'], { a: 'permission' });
        await pass(RUNNING_CHATS_POLL_MS);
        expect(shown()).toMatchObject({ sessionId: 'a', event: 'needs_approval', title: 'GAIA needs your approval', message: 'Quarterly report' });
        expect(Object.keys(liveRunsOf(useChatRunsStore.getState().phases, []).awaiting)).toEqual(['a']);

        // Answered on the PC.
        pcRuns = on(['a']);
        await pass(RUNNING_CHATS_POLL_MS);
        expect(shown()).toBeNull();

        sessions.a = { ...sessions.a, last_run_status: 'failed' };
        pcRuns = on([]);
        await pass(RUNNING_CHATS_POLL_MS);
        expect(shown()).toMatchObject({ sessionId: 'a', event: 'finished', tone: 'danger', message: 'Quarterly report' });
        expect(show).toHaveBeenCalledTimes(2);
        expect(mockSound).toHaveBeenCalledTimes(2);
        expect(useChatRunsStore.getState().phases).toEqual({});
    });

    it('raises nothing for what was already going on at launch', async () => {
        pcRuns = on(['a', 'c'], { a: 'permission', c: 'question' });
        await open();
        await pass(RUNNING_CHATS_POLL_MS * 2);
        expect(show).not.toHaveBeenCalled();
        expect(mockSound).not.toHaveBeenCalled();
        expect(useChatRunsStore.getState().phases).toEqual({ a: 'permission', c: 'question' });
    });

    it('raises one alert for a chat the phone follows and the PC lists too', async () => {
        pcRuns = on(['a']);
        useChatStreamStore.setState({ turns: { a: running } });
        await open();
        await turns({ a: asking });
        expect(shown()).toMatchObject({ sessionId: 'a', event: 'needs_approval' });
        pcRuns = on(['a'], { a: 'permission' });
        await pass(RUNNING_CHATS_POLL_MS);
        // Answered here; the next list still has it waiting.
        await turns({ a: running });
        expect(shown()).toBeNull();
        await pass(RUNNING_CHATS_POLL_MS);
        expect(show).toHaveBeenCalledTimes(1);

        sessions.a = { ...sessions.a, last_run_status: 'done' };
        pcRuns = on([]);
        await turns({});
        expect(shown()).toMatchObject({ sessionId: 'a', event: 'finished', tone: 'success' });
        await pass(APP_POLL_MS);
        expect(show).toHaveBeenCalledTimes(2);
    });

    it('does not call a chat finished because the person left it while it runs', async () => {
        pcRuns = on(['a']);
        useChatStreamStore.setState({ turns: { a: running } });
        await open();
        await turns({});
        await pass(RUNNING_CHATS_POLL_MS);
        expect(show).not.toHaveBeenCalled();
        expect(useChatRunsStore.getState().phases).toEqual({ a: 'running' });
    });

    it('stays quiet for the chat in view, an automated run, and an event set to Off', async () => {
        sessions.night = chat('night', 'Nightly', { kind: 'scheduled' });
        pcRuns = on(['a', 'b', 'night']);
        await open();
        pcRuns = on(['a', 'b', 'night'], { b: 'permission', night: 'permission' });
        await pass(RUNNING_CHATS_POLL_MS);
        useAlertSettings.getState().setMode('finished', 'off');
        pcRuns = on(['b', 'night'], { b: 'permission', night: 'permission' });
        await pass(RUNNING_CHATS_POLL_MS);
        expect(show).not.toHaveBeenCalled();
        expect(mockSound).not.toHaveBeenCalled();
    });

    it('lets a finished banner go on its own but keeps an approval until it is answered', async () => {
        pcRuns = on(['a'], { a: 'permission' });
        await open();
        await act(async () => useChatAlertBannerStore.getState().show({ sessionId: 'a', event: 'finished', tone: 'success', title: 'Done', message: 'Trip' }));
        await pass(FINISHED_ALERT_MS);
        expect(shown()).toBeNull();

        await act(async () => useChatAlertBannerStore.getState().show({ sessionId: 'a', event: 'needs_approval', tone: 'warning', title: 'Approve', message: 'Trip' }));
        await pass(FINISHED_ALERT_MS * 5);
        expect(shown()).not.toBeNull();
    });
});
