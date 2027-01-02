// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { useMemo, type ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { SystemStatus } from '@/api/client.types';
import { STATUS_IDLE_POLL_MS } from '@/api/constants';
import { GaiaApiError, GaiaNetworkError, GaiaPinMismatchError } from '@/api/errors';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { shouldRetryQuery } from '@/data/queryRetry';
import { translator } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { Text, UIProvider } from '@/ui';

import { PairingGate } from './PairingGate';
import { setPairingService } from './registry';
import type { PairedPc, PairingService, PcRecheck } from './service';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const healthy = { lemonade_running: true, context_size_sufficient: true, init_state: 'ready', download_progress: null } as unknown as SystemStatus;
const office: PairedPc = { id: 'office', name: 'Office PC', connection: { baseUrl: 'https://192.168.1.20:4243', pcId: 'office', pinned: true } };

type Answer = 'ok' | 'changed' | 'off' | 'erroring';
let answer: Answer;
let pcs: PairedPc[];
let recheckAnswer: PcRecheck;
let failedReads = 0;
const recheck = jest.fn(async () => recheckAnswer);
const forget = jest.fn(async (id: string) => {
    pcs = pcs.filter((p) => p.id !== id);
    // As the app's service: no other PC is picked for the person.
    if (useConnectionStore.getState().connection?.pcId === id) useConnectionStore.getState().clearConnection();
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
            if (answer === 'off') failedReads += 1;
            if (answer === 'erroring') throw new GaiaApiError(503, 'Starting up');
            throw answer === 'changed' ? new GaiaPinMismatchError() : new GaiaNetworkError('https://pc', new Error('Connection refused'));
        };
        return fake;
    }, [connection]);
    return <GaiaClientProvider client={client}>{children}</GaiaClientProvider>;
}

async function open(first: Answer) {
    answer = first;
    setPairingService({ list: async () => pcs, status: async () => ({ state: 'none' }), forget, recheck } as unknown as PairingService);
    useConnectionStore.setState({ connection: office.connection, restored: true, removedFrom: null, forgottenPc: null });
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
        recheckAnswer = { state: 'unreachable' };
        forget.mockClear();
        recheck.mockClear();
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

    const pairAgain = async () => {
        await act(async () => void fireEvent.press(screen.getByRole('button', { name: t('mobileApp.pairing.pinMismatch.action') })));
        await advance(1_000);
    };

    it('asks the PC first, and starts pairing when it no longer knows this phone', async () => {
        await open('changed');
        recheckAnswer = { state: 'unknown' };
        await pairAgain();
        expect(recheck).toHaveBeenCalledWith('office', expect.anything());
        // Forgotten here only once the pairing screen says the PC no longer knows this phone.
        await waitFor(() => expect(forget).toHaveBeenCalledWith('office'));
        expect(useConnectionStore.getState().connection).toBeNull();
        expect({ app: appShown(), changed: changedShown() }).toEqual({ app: false, changed: false });
    });

    it('changes nothing and says so when the PC gives no answer', async () => {
        await open('changed');
        await pairAgain();
        expect(screen.getByText(t('mobileApp.pairing.again.unreachable', { pc: office.name }))).toBeTruthy();
        expect(useConnectionStore.getState().connection?.pcId).toBe('office');
        expect(forget).not.toHaveBeenCalled();
    });

    it('says when a different device answered at the PC\'s address, and forgets nothing', async () => {
        await open('changed');
        recheckAnswer = { state: 'otherDevice' };
        await pairAgain();
        expect(screen.getByText(t('mobileApp.pairing.again.otherDevice.title', { pc: office.name }))).toBeTruthy();
        expect(useConnectionStore.getState().connection?.pcId).toBe('office');
        expect(forget).not.toHaveBeenCalled();
    });

    const den: PairedPc = { id: 'den', name: 'Den PC', connection: { baseUrl: 'https://192.168.1.30:4243', pcId: 'den', pinned: true } };
    const press = async (testID: string) => {
        // A sheet that is closing still hides the screen behind it from the accessibility tree.
        await act(async () => void fireEvent.press(screen.getByTestId(testID, { includeHiddenElements: true })));
        await advance(1_000);
    };
    const reset = async () => {
        pcs = [office, den];
        await open('changed');
        recheckAnswer = { state: 'otherDevice' };
        await pairAgain();
    };
    const welcomeShown = () => screen.queryByText(t('mobileApp.pairing.welcome.title')) !== null;

    it('goes from a reset PC to the pairing screen once Forget is confirmed, leaving other PCs', async () => {
        await reset();
        await press('pair-again-forget');
        expect(screen.getByText(t('mobileApp.pairing.again.forgetConfirmTitle', { pc: office.name }))).toBeTruthy();
        expect(forget).not.toHaveBeenCalled();
        await press('pair-again-forget-confirm');
        expect(forget.mock.calls).toEqual([['office']]);
        expect(useConnectionStore.getState().connection).toBeNull();
        expect(welcomeShown()).toBe(true);
        expect(pcs).toEqual([den]);
    });

    it('keeps everything when the confirmation is canceled', async () => {
        await reset();
        await press('pair-again-forget');
        await press('pair-again-forget-cancel');
        expect(forget).not.toHaveBeenCalled();
        expect(useConnectionStore.getState().connection?.pcId).toBe('office');
        expect(pcs).toEqual([office, den]);
    });

    it('says why forgetting failed, and can try again', async () => {
        forget.mockRejectedValueOnce(new Error('The phone could not save the change.'));
        await reset();
        await press('pair-again-forget');
        await press('pair-again-forget-confirm');
        expect(screen.getByText(/The phone could not save the change\./)).toBeTruthy();
        expect(useConnectionStore.getState().connection?.pcId).toBe('office');
        await press('pair-again-forget');
        await press('pair-again-forget-confirm');
        expect(welcomeShown()).toBe(true);
    });

    it('asks over the old pin again on Try again, and forgets nothing when the PC still knows this phone', async () => {
        await reset();
        recheckAnswer = { state: 'known' };
        answer = 'ok';
        await press('pair-again');
        expect(recheck).toHaveBeenCalledTimes(2);
        expect(appShown()).toBe(true);
        expect(forget).not.toHaveBeenCalled();
    });

    it('offers no Forget for a PC that can\'t be reached', async () => {
        await open('changed');
        await pairAgain();
        expect(screen.queryByTestId('pair-again-forget')).toBeNull();
    });

    const forgetOffered = () => screen.queryByTestId('pair-again-forget', { includeHiddenElements: true }) !== null;
    const poll = async (next: Answer) => {
        answer = next;
        await advance(STATUS_IDLE_POLL_MS + 5_000);
    };

    it('starts over when the same PC changes its certificate again after the app returned', async () => {
        await reset();
        await poll('ok');
        expect(appShown()).toBe(true);
        await poll('changed');
        expect({ changed: changedShown(), forget: forgetOffered() }).toEqual({ changed: true, forget: false });
    });

    it('never offers to forget one PC for another PC\'s changed certificate', async () => {
        await reset();
        await poll('ok');
        await act(async () => useConnectionStore.getState().setConnection(den.connection));
        await poll('changed');
        expect({ changed: changedShown(), forget: forgetOffered() }).toEqual({ changed: true, forget: false });
    });

    it('keeps a running check while the status is read again, however it fails', async () => {
        let reply: (value: PcRecheck) => void = () => undefined;
        recheck.mockImplementationOnce(() => new Promise<PcRecheck>((resolve) => (reply = resolve)));
        await open('changed');
        await pairAgain();
        await act(async () => useConnectionStore.getState().setConnection({ ...office.connection }));
        failedReads = 0;
        answer = 'off';
        // Long enough for the read and both retries to fail, inside the check's deadline.
        await advance(8_000);
        expect(failedReads).toBeGreaterThanOrEqual(3);
        expect(screen.getByText(t('mobileApp.pairing.again.busy'))).toBeTruthy();
        await act(async () => reply({ state: 'otherDevice' }));
        await advance(1_000);
        expect(forgetOffered()).toBe(true);
    });

    it('keeps an open confirmation while the status is read again, however it fails', async () => {
        await reset();
        await press('pair-again-forget');
        failedReads = 0;
        for (const next of ['changed', 'off'] as const) {
            await poll(next);
            expect(screen.getByTestId('pair-again-forget-confirm')).toBeTruthy();
        }
        expect(failedReads).toBeGreaterThanOrEqual(3);
        await press('pair-again-forget-confirm');
        expect(forget.mock.calls).toEqual([['office']]);
    });

    it('closes the screen once the PC answers over HTTP, even with an error', async () => {
        await reset();
        await poll('erroring');
        expect({ app: appShown(), forget: forgetOffered() }).toEqual({ app: true, forget: false });
    });
});
