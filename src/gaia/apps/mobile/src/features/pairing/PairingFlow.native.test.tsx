// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, cleanup, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { BackHandler, Platform, StyleSheet } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { GaiaPinMismatchError } from '@/api/errors';
import { translator } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { UIProvider } from '@/ui';

import { createFakePairingService } from './fakePairingService';
import { PairingFlow } from './PairingFlow';
import { setPairingService } from './registry';
import type { PairingStatus } from './service';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <UIProvider>{children}</UIProvider>
    </SafeAreaProvider>
);

let backHandlers: (() => boolean)[] = [];

async function pressBack(): Promise<boolean> {
    let handled = false;
    await act(async () => {
        handled = [...backHandlers].reverse().some((handler) => handler());
    });
    return handled;
}

describeNative('PairingFlow', () => {
    beforeEach(() => {
        backHandlers = [];
        jest.spyOn(BackHandler, 'addEventListener').mockImplementation((_event, handler) => {
            backHandlers.push(handler as () => boolean);
            return { remove: () => (backHandlers = backHandlers.filter((h) => h !== handler)) };
        });
        useConnectionStore.setState({ connection: null, restored: true });
    });

    afterEach(() => {
        jest.restoreAllMocks();
        setPairingService(null);
    });

    it('goes back to the screen it was opened from at its first step, one step per press (Android back)', async () => {
        setPairingService(createFakePairingService());
        const onExit = jest.fn();
        await render(<PairingFlow initialStep="how" onExit={onExit} />, { wrapper: wrap });
        await fireEvent.press(await screen.findByText(t('mobileApp.pairing.how.paste')));
        await screen.findByTestId('pairing-input');

        expect(await pressBack()).toBe(true);
        expect(onExit).not.toHaveBeenCalled();
        expect(await pressBack()).toBe(true);
        expect(onExit).toHaveBeenCalledTimes(1);
    });

    it('leaves back unhandled while another drawer route is in front, even with an exit set', async () => {
        setPairingService(createFakePairingService());
        const onExit = jest.fn();
        await render(<PairingFlow initialStep="how" onExit={onExit} backActive={false} />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(await pressBack()).toBe(false);
        expect(onExit).not.toHaveBeenCalled();
    });

    it('walks back one step per press, then leaves back to the system (Android back)', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow />, { wrapper: wrap });
        await fireEvent.press(await screen.findByText(t('mobileApp.pairing.welcome.start')));
        await fireEvent.press(await screen.findByText(t('mobileApp.pairing.how.paste')));
        await screen.findByTestId('pairing-input');

        expect(await pressBack()).toBe(true);
        expect(await screen.findByText(t('mobileApp.pairing.how.title'))).toBeTruthy();
        expect(await pressBack()).toBe(true);
        expect(await screen.findByText(t('mobileApp.pairing.welcome.title'))).toBeTruthy();
        expect(await pressBack()).toBe(false);
    });

    it('leaves back to the system at the first step when nothing opened it', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(await pressBack()).toBe(false);
    });

    it('leaves back unhandled while another drawer route is in front', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="manual" backActive={false} />, { wrapper: wrap });
        await screen.findByTestId('pairing-input');
        expect(await pressBack()).toBe(false);
        expect(screen.getByTestId('pairing-input')).toBeTruthy();
    });

    it('stretches the how-to-pair page to the gutter, not to its text', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.step4'));
        expect(StyleSheet.flatten(screen.getByTestId('pairing-page').props.style)).toMatchObject({ width: '100%', maxWidth: 560, alignSelf: 'center' });
    });

    it('leaves the waiting screen when nothing waits for Allow any more', async () => {
        const service = createFakePairingService();
        let calls = 0;
        // Waiting when it opens; then the request is gone, as when it was canceled elsewhere.
        service.status = async () => (++calls === 1 ? { state: 'pending', pcName: 'Office PC' } : { state: 'none' });
        setPairingService(service);
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.waiting.title'));
        expect(await screen.findByText(t('mobileApp.pairing.refused.title'), {}, { timeout: 6000 })).toBeTruthy();
        expect(calls).toBe(2);
    });

    describe('while it waits for Allow', () => {
        const missed = (expiresInS: number): PairingStatus => ({ state: 'unreachable', pcName: 'Office PC', expiresAt: Date.now() / 1000 + expiresInS });

        /** Opens on the waiting screen, then answers each check with `next`. */
        async function waitingOn(next: () => Promise<PairingStatus>) {
            const service = createFakePairingService();
            const status = jest.fn(next);
            let opened = false;
            service.status = () => {
                if (opened) return status();
                opened = true;
                return Promise.resolve({ state: 'pending', pcName: 'Office PC' });
            };
            service.cancel = jest.fn(async () => {});
            setPairingService(service);
            const onPaired = jest.fn();
            await render(<PairingFlow initialStep="how" onPaired={onPaired} />, { wrapper: wrap });
            await screen.findByText(t('mobileApp.pairing.waiting.title'));
            return { service, status, onPaired };
        }
        const pass = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));

        beforeEach(() => jest.useFakeTimers());
        afterEach(async () => {
            // Unmounting after the clock changes back hangs on iOS.
            await cleanup();
            jest.useRealTimers();
        });

        it('checks again after a missed check, says so, and finishes once the PC allows it', async () => {
            let answer: PairingStatus = missed(600);
            const { onPaired } = await waitingOn(async () => answer);
            await pass(6_000);
            expect(screen.getByText(t('mobileApp.pairing.waiting.title'))).toBeTruthy();
            expect(screen.getByTestId('pairing-missed')).toBeTruthy();

            answer = { state: 'paired', pc: { id: 'a', name: 'Office PC', connection: { baseUrl: 'https://192.168.1.20:4243', pcId: 'a' } } };
            await pass(2_000);
            expect(onPaired).toHaveBeenCalledTimes(1);
            expect(useConnectionStore.getState().connection?.pcId).toBe('a');
            // The drawer keeps the screen mounted, ready for another PC.
            expect(screen.getByText(t('mobileApp.pairing.how.title'))).toBeTruthy();
        });

        it("gives up once the code has expired and the PC still can't be reached", async () => {
            const expiresAt = Date.now() / 1000 + 5;
            const { status } = await waitingOn(async () => ({ state: 'unreachable', pcName: 'Office PC', expiresAt }));
            await pass(4_000);
            expect(screen.getByText(t('mobileApp.pairing.waiting.title'))).toBeTruthy();
            await pass(4_000);
            expect(screen.getByText(t('mobileApp.pairing.off.title'))).toBeTruthy();
            const checks = status.mock.calls.length;
            await pass(10_000);
            expect(status).toHaveBeenCalledTimes(checks);
        });

        it('stops on Cancel, even with a check still out', async () => {
            let answer!: (result: PairingStatus) => void;
            const { service, status } = await waitingOn(() => new Promise((resolve) => (answer = resolve)));
            await pass(2_000);
            await fireEvent.press(screen.getByText(t('mobileApp.pairing.waiting.cancel')));
            expect(service.cancel).toHaveBeenCalledTimes(1);
            await act(async () => answer(missed(600)));
            await pass(10_000);
            expect(screen.getByText(t('mobileApp.pairing.how.title'))).toBeTruthy();
            expect(status).toHaveBeenCalledTimes(1);
        });

        it("shows an error the network isn't to blame for, and offers another try or Cancel", async () => {
            let answer: () => Promise<PairingStatus> = () => Promise.reject(new GaiaPinMismatchError());
            const { service, status } = await waitingOn(() => answer());
            await pass(2_000);
            expect(screen.getByText(t('mobileApp.pairing.pinMismatch'))).toBeTruthy();
            expect(screen.queryByText(t('mobileApp.pairing.waiting.title'))).toBeNull();
            await pass(10_000);
            expect(status).toHaveBeenCalledTimes(1);

            await fireEvent.press(screen.getByText(t('mobileApp.pairing.refused.retry')));
            expect(screen.getByText(t('mobileApp.pairing.waiting.title'))).toBeTruthy();
            await pass(2_000);
            expect(status).toHaveBeenCalledTimes(2);

            answer = async () => missed(600);
            await fireEvent.press(screen.getByText(t('mobileApp.pairing.waiting.cancel')));
            expect(service.cancel).toHaveBeenCalledTimes(1);
            expect(screen.getByText(t('mobileApp.pairing.how.title'))).toBeTruthy();
        });
    });
});
