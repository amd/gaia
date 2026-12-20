// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import AsyncStorage from '@react-native-async-storage/async-storage';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { GaiaNotification } from '@webui/types/agent';

import { IDLE_TURN, useChatStreamStore } from '@/state/chatStreams';
import { useConnectionStore } from '@/state/connection';
import { addNotification, useNotificationStore } from '@/state/notifications';
import { UIProvider } from '@/ui';

import { isCurrentPc, useForgetPc, usePairAgain, usePairedPcs, useUsePc } from './pairedPcs';
import { PairingFlow } from './PairingFlow';
import { PairingGate } from './PairingGate';
import { createPinnedPairingService } from './pinnedPairingService';
import { getPairingService, setPairingService } from './registry';
import type { PairedPc, PairingService } from './service';

const mockAnswer = { ok: true, status: 200, text: async () => '{}' };
/** Holds the PCs' answers back until it resolves. */
let mockHeld: Promise<void> = Promise.resolve();
jest.mock('expo-device', () => ({ deviceName: 'Test phone', modelName: 'iPhone' }));
jest.mock('@/platform/pinnedFetch', () => ({ onDeviceGone: () => undefined, transportError: (err: unknown) => err, pinnedFetch: async () => (await mockHeld, mockAnswer) }));
jest.mock('../../../modules/gaia-transport', () => ({
    transportAvailable: true,
    GaiaTransport: { drop: async () => undefined, promote: async () => undefined, isPaired: () => true },
}));

const pc = (id: string, baseUrl: string): PairedPc => ({ id, name: id, connection: { baseUrl } });

describe('isCurrentPc', () => {
    const office = pc('office', 'https://192.168.1.20:4243');
    const home = pc('home', 'https://192.168.1.20:4243');

    it('goes by the PC, not the address, when two PCs have had the same one', () => {
        const connection = { baseUrl: 'https://192.168.1.20:4243', pcId: 'home', pinned: true as const };
        expect([office, home].map((p) => isCurrentPc(p, connection))).toEqual([false, true]);
    });

    it('is the same PC when it was paired again at a new address', () => {
        expect(isCurrentPc(office, { baseUrl: 'https://192.168.1.99:4243', pcId: 'office' })).toBe(true);
    });

    it('goes by the address for a connection that names no PC, and is none without a connection', () => {
        expect(isCurrentPc(office, { baseUrl: 'https://192.168.1.20:4243/' })).toBe(true);
        expect(isCurrentPc(office, { baseUrl: 'https://192.168.1.30:4243' })).toBe(false);
        expect(isCurrentPc(office, null)).toBe(false);
    });
});

describe('useForgetPc', () => {
    afterEach(() => setPairingService(null));

    it('leaves no connection only when the PC in use is the one forgotten', async () => {
        const forget = jest.fn(async () => {});
        setPairingService({ forget } as unknown as PairingService);
        const wrapper = ({ children }: { children: ReactNode }) => (
            <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
        );
        const { result } = await renderHook(() => useForgetPc(), { wrapper });

        useConnectionStore.getState().setConnection({ baseUrl: 'https://192.168.1.20:4243' });
        await act(async () => { await result.current.mutateAsync(pc('other', 'https://192.168.1.30:4243')); });
        expect(useConnectionStore.getState().connection).not.toBeNull();

        await act(async () => { await result.current.mutateAsync(pc('mine', 'https://192.168.1.20:4243')); });
        expect(forget).toHaveBeenCalledTimes(2);
        expect(useConnectionStore.getState().connection).toBeNull();
    });
});

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

describeNative("what one PC sent, once the phone talks to another", () => {
    const OFFICE = { id: 'office', name: 'Office PC', origin: 'https://192.168.1.20:4243', deviceId: 'd1' };
    const HOME = { id: 'home', name: 'Home PC', origin: 'https://192.168.1.30:4243', deviceId: 'd2' };
    let queryClient: QueryClient;

    /** The app inside its gate, in use with the office PC and holding its chats. */
    async function connected(saved: { pcs: (typeof OFFICE)[]; pending?: typeof OFFICE }, screen: ReactNode = null) {
        await AsyncStorage.setItem('gaia:install-marker', 'x');
        await AsyncStorage.setItem('gaia:paired-pcs', JSON.stringify({ pending: null, ...saved, currentId: 'office' }));
        const service = createPinnedPairingService();
        setPairingService(service);
        useConnectionStore.setState({ connection: await service.restore(), restored: true });
        queryClient = new QueryClient();
        const wrapper = ({ children }: { children: ReactNode }) => (
            <QueryClientProvider client={queryClient}>
                <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                    <UIProvider>
                        <PairingGate>
                            {screen}
                            {children}
                        </PairingGate>
                    </UIProvider>
                </SafeAreaProvider>
            </QueryClientProvider>
        );
        const hooks = await renderHook(() => ({ forget: useForgetPc(), use: useUsePc(), pairAgain: usePairAgain(), pcs: usePairedPcs() }), { wrapper });
        queryClient.setQueryData(['sessions'], { sessions: [{ id: 'c1', title: 'Office payroll' }], total: 1 });
        queryClient.setQueryData(['messages', 'c1'], { messages: [], total: 0 });
        useChatStreamStore.setState({ turns: { c1: { ...IDLE_TURN, liveText: 'Salaries' } } });
        addNotification({ id: 'n1', type: 'permission_request', title: 'Read payroll.xlsx?', read: false, dismissed: false } as GaiaNotification);
        return hooks.result;
    }

    const kept = () => ({
        pc: useConnectionStore.getState().connection?.pcId,
        chats: queryClient.getQueriesData({}).filter(([key, data]) => key[0] !== 'pairing' && data !== undefined).length,
        turns: Object.keys(useChatStreamStore.getState().turns).length,
        notifications: useNotificationStore.getState().items.length,
    });

    afterEach(async () => {
        await act(async () => useConnectionStore.setState({ connection: null }));
        setPairingService(null);
        useNotificationStore.setState({ items: [] });
        useChatStreamStore.setState({ turns: {} });
    });

    it('is dropped when the PC in use is forgotten and the phone moves to the other', async () => {
        const hooks = await connected({ pcs: [OFFICE, HOME] });
        const [office] = await getPairingService().list();
        await act(async () => { await hooks.current.forget.mutateAsync(office); });
        expect(kept()).toEqual({ pc: 'home', chats: 0, turns: 0, notifications: 0 });
    });

    it('is dropped when the PC in use is paired again after its certificate changed', async () => {
        const hooks = await connected({ pcs: [OFFICE, HOME] });
        await act(async () => { await hooks.current.pairAgain.mutateAsync(); });
        expect(kept()).toEqual({ pc: 'home', chats: 0, turns: 0, notifications: 0 });
    });

    it('keeps the other PC in use when both had the same address, whichever one is forgotten', async () => {
        const hooks = await connected({ pcs: [OFFICE, { ...HOME, origin: OFFICE.origin }] });
        const [, home] = await getPairingService().list();
        await act(async () => { await hooks.current.forget.mutateAsync(home); });
        expect(kept()).toMatchObject({ pc: 'office', chats: 2 });
    });

    it.each(['forget', 'pairAgain'] as const)('moves to the other PC at the same address: %s', async (how) => {
        const hooks = await connected({ pcs: [{ ...HOME, origin: OFFICE.origin }, OFFICE] });
        const office = (await getPairingService().list()).find((p) => p.id === 'office')!;
        await act(async () => { await (how === 'forget' ? hooks.current.forget.mutateAsync(office) : hooks.current.pairAgain.mutateAsync()); });
        expect(kept()).toMatchObject({ pc: 'home', chats: 0 });
        expect((await getPairingService().list()).map((p) => p.id)).toEqual(['home']);
    });

    it('lists a PC paired at the address of the one before it', async () => {
        const hooks = await connected({ pcs: [OFFICE] });
        const listed = () => hooks.current.pcs.data?.map((p) => p.id);
        await waitFor(() => expect(listed()).toEqual(['office']));
        const list = getPairingService().list;
        getPairingService().list = async () => [...(await list()), pc('cabin', OFFICE.origin)];
        await act(async () => useConnectionStore.getState().setConnection({ baseUrl: OFFICE.origin, pcId: 'cabin', pinned: true }));
        await waitFor(() => expect(listed()).toEqual(['office', 'cabin']));
    });

    it('is kept when another PC is forgotten, and dropped when the person switches', async () => {
        const CABIN = { ...HOME, id: 'cabin', origin: 'https://192.168.1.40:4243' };
        const hooks = await connected({ pcs: [OFFICE, HOME, CABIN] });
        const [, home, cabin] = await getPairingService().list();
        await act(async () => { await hooks.current.forget.mutateAsync(cabin); });
        expect(kept()).toEqual({ pc: 'office', chats: 2, turns: 1, notifications: 1 });
        await act(async () => { await hooks.current.use.mutateAsync(home); });
        expect(kept()).toEqual({ pc: 'home', chats: 0, turns: 0, notifications: 0 });
    });

    it('is dropped when a second PC is paired', async () => {
        let allow!: () => void;
        mockHeld = new Promise((resolve) => (allow = resolve));
        await connected({ pcs: [OFFICE], pending: HOME }, <PairingFlow initialStep="how" />);
        expect(kept()).toMatchObject({ pc: 'office', chats: 2, turns: 1, notifications: 1 });
        await act(async () => allow());
        expect(kept()).toEqual({ pc: 'home', chats: 0, turns: 0, notifications: 0 });
    });
});
