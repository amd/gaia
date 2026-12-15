// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { useMemo, type ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { SystemStatus } from '@/api/client.types';
import { STATUS_IDLE_POLL_MS } from '@/api/constants';
import { GaiaNetworkError, GaiaPinMismatchError } from '@/api/errors';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { shouldRetryQuery } from '@/data/queryRetry';
import { translator } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { Text, UIProvider } from '@/ui';

import { PairingGate } from './PairingGate';
import { setPairingService } from './registry';
import type { PairedPc, PairingService } from './service';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const healthy = { lemonade_running: true, context_size_sufficient: true, init_state: 'ready', download_progress: null } as unknown as SystemStatus;
const office: PairedPc = { id: 'office', name: 'Office PC', connection: { baseUrl: 'https://192.168.1.20:4243', pcId: 'office', pinned: true } };
const home: PairedPc = { id: 'home', name: 'Home PC', connection: { baseUrl: 'https://192.168.1.30:4243', pcId: 'home', pinned: true } };

type Answer = 'ok' | 'changed' | 'off';
let answer: Answer;
let pcs: PairedPc[];
const forget = jest.fn(async (id: string) => {
    pcs = pcs.filter((p) => p.id !== id);
    if (pcs[0]) useConnectionStore.getState().setConnection(pcs[0].connection);
    else useConnectionStore.getState().clearConnection();
});

async function advance(ms: number) {
    for (let spent = 0; spent < ms; spent += 1_000) await act(async () => void (await jest.advanceTimersByTimeAsync(1_000)));
}

/** As the app does: a client for each connection. */
function Client({ children }: { children: ReactNode }) {
    const connection = useConnectionStore((s) => s.connection);
    const client = useMemo(() => {
        if (!connection) return null;
        const fake = createFakeClient({ status: healthy });
        fake.getSystemStatus = async () => {
            if (answer === 'ok') return healthy;
            throw answer === 'changed' ? new GaiaPinMismatchError() : new GaiaNetworkError('https://pc', new Error('Connection refused'));
        };
        return fake;
    }, [connection]);
    return <GaiaClientProvider client={client}>{children}</GaiaClientProvider>;
}

async function open(first: Answer) {
    answer = first;
    setPairingService({ list: async () => pcs, status: async () => ({ state: 'none' }), forget } as unknown as PairingService);
    useConnectionStore.setState({ connection: office.connection, restored: true });
    await render(
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: shouldRetryQuery } } })}>
            <Client>
                <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                    <UIProvider>
                        <PairingGate>
                            <Text>The app</Text>
                        </PairingGate>
                    </UIProvider>
                </SafeAreaProvider>
            </Client>
        </QueryClientProvider>,
    );
    await advance(1_000);
}

const appShown = () => screen.queryByText('The app') !== null;
const changedShown = () => screen.queryByText(t('mobileApp.pairing.pinMismatch')) !== null;

describeNative('PairingGate with a PC connected', () => {
    // For the whole file: React keeps the timers it first saw.
    beforeAll(() => jest.useFakeTimers());
    afterAll(() => jest.useRealTimers());
    beforeEach(() => {
        pcs = [office];
        forget.mockClear();
    });
    afterEach(async () => {
        await act(async () => useConnectionStore.setState({ connection: null }));
        setPairingService(null);
    });

    it('asks to pair again when the certificate changed, and stays there through later checks', async () => {
        await open('changed');
        for (let check = 0; check < 5; check++) {
            expect({ app: appShown(), changed: changedShown() }).toEqual({ app: false, changed: true });
            await advance(3_000);
        }
        expect(forget).not.toHaveBeenCalled();
    });

    it('asks when the certificate changes while the app is in use', async () => {
        await open('ok');
        expect(appShown()).toBe(true);
        answer = 'changed';
        await advance(STATUS_IDLE_POLL_MS + 5_000);
        expect({ app: appShown(), changed: changedShown() }).toEqual({ app: false, changed: true });
    });

    it('never asks for a PC that is only unreachable', async () => {
        await open('off');
        await advance(20_000);
        expect({ app: appShown(), changed: changedShown() }).toEqual({ app: true, changed: false });
    });

    it('forgets the PC and starts pairing when the person taps Pair again', async () => {
        await open('changed');
        await act(async () => void fireEvent.press(screen.getByRole('button', { name: t('mobileApp.pairing.pinMismatch.action') })));
        await advance(1_000);
        expect(forget).toHaveBeenCalledWith('office');
        expect(useConnectionStore.getState().connection).toBeNull();
        expect({ app: appShown(), changed: changedShown() }).toEqual({ app: false, changed: false });
    });

    it("doesn't blame the next PC for the last one's certificate while it is still being reached", async () => {
        pcs = [office, home];
        await open('changed');
        answer = 'off';
        await act(async () => void fireEvent.press(screen.getByRole('button', { name: t('mobileApp.pairing.pinMismatch.action') })));
        expect(useConnectionStore.getState().connection?.pcId).toBe('home');
        expect({ app: appShown(), changed: changedShown() }).toEqual({ app: true, changed: false });
    });

    it('says why when the PC could not be forgotten', async () => {
        await open('changed');
        forget.mockRejectedValueOnce(new Error('The Keychain is locked.'));
        await act(async () => void fireEvent.press(screen.getByRole('button', { name: t('mobileApp.pairing.pinMismatch.action') })));
        await advance(1_000);
        expect(screen.getByText(/Keychain is locked/)).toBeTruthy();
    });
});
