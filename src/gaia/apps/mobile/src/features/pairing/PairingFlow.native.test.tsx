// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import AsyncStorage from '@react-native-async-storage/async-storage';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { BackHandler, Platform, StyleSheet } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { GaiaPinMismatchError } from '@/api/errors';
import { translator } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { UIProvider } from '@/ui';
import { contentWidth } from '@/ui/tokens/space';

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

const INVITE = JSON.stringify({
    v: 1,
    name: 'Office PC',
    pc_id: 'a1'.repeat(16),
    origins: ['https://192.168.1.20:4243'],
    pin: 'ab'.repeat(32),
    invite: 'abc123_-xyz',
    exp: Math.floor(Date.now() / 1000) + 600,
});

let backHandlers: (() => boolean)[] = [];

async function pressBack(): Promise<boolean> {
    let handled = false;
    await act(async () => {
        handled = [...backHandlers].reverse().some((handler) => handler());
    });
    return handled;
}

describeNative('PairingFlow', () => {
    beforeEach(async () => {
        await AsyncStorage.clear();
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

    it('shows a platform-labeled up control at step 1 only when opened from another screen, and it returns there', async () => {
        setPairingService(createFakePairingService());
        const onExit = jest.fn();
        const label = t(Platform.OS === 'ios' ? 'mobileApp.nav.back' : 'mobileApp.nav.up');
        await render(<PairingFlow initialStep="how" onExit={onExit} />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(screen.queryByText(t('mobileApp.pairing.manual.back'))).toBeNull();
        await fireEvent.press(screen.getByLabelText(label));
        expect(onExit).toHaveBeenCalledTimes(1);
    });

    it('has a way back from How to pair when it opened from the welcome: the up control and Android back', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow />, { wrapper: wrap });
        await fireEvent.press(await screen.findByTestId('pairing-start'));
        await screen.findByText(t('mobileApp.pairing.how.title'));
        await fireEvent.press(screen.getByTestId('pairing-up'));
        expect(await screen.findByTestId('pairing-start')).toBeTruthy();

        await fireEvent.press(screen.getByTestId('pairing-start'));
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(await pressBack()).toBe(true);
        expect(await screen.findByTestId('pairing-start')).toBeTruthy();
    });

    it('has a way back from the paste step', async () => {
        setPairingService(createFakePairingService());
        // Paste step: its Back button returns to How to pair.
        const manual = await render(<PairingFlow initialStep="manual" />, { wrapper: wrap });
        await fireEvent.press(await screen.findByText(t('mobileApp.pairing.manual.back')));
        expect(await screen.findByText(t('mobileApp.pairing.how.title'))).toBeTruthy();
        manual.unmount();
    });

    it('stretches the how-to-pair page to the gutter in English, not to its text', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.step4'));
        expect(StyleSheet.flatten(screen.getByTestId('pairing-page').props.style)).toMatchObject({ width: '100%' });
        expect(screen.getByTestId('screen-content').props.dataSet).toEqual({ contentWidth: String(contentWidth.flow) });
    });

    it('has no up control on first run', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(screen.queryByTestId('pairing-up')).toBeNull();
    });

    it('leaves back unhandled while another drawer route is in front, even with an exit set', async () => {
        setPairingService(createFakePairingService());
        const onExit = jest.fn();
        await render(<PairingFlow initialStep="how" onExit={onExit} backActive={false} />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(await pressBack()).toBe(false);
        expect(onExit).not.toHaveBeenCalled();
    });

    it('leaves back to the system when nothing opened it', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        expect(await pressBack()).toBe(false);
    });

    it('leaves the waiting screen when nothing waits for Allow any more', async () => {
        const service = createFakePairingService();
        let calls = 0;
        // Waiting when it opens; then the request is gone, as when it was canceled elsewhere.
        service.status = async () => (++calls === 1 ? { state: 'pending', pcName: 'Office PC' } : { state: 'none' });
        setPairingService(service);
        await render(<PairingFlow initialStep="how" />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.waiting.title'));
        expect(screen.getByText(t('mobileApp.pairing.waiting.cancel'))).toBeTruthy();
        expect(await screen.findByText(t('mobileApp.pairing.refused.title'), {}, { timeout: 6000 })).toBeTruthy();
        expect(screen.getByText(t('mobileApp.pairing.refused.retry'))).toBeTruthy();
        expect(calls).toBe(2);
    });

    it('says a first pairing with a wrong pin did not pair, not that the phone stopped connecting', async () => {
        const service = createFakePairingService();
        service.list = async () => [];
        service.redeem = async () => {
            throw new GaiaPinMismatchError();
        };
        setPairingService(service);
        await render(<PairingFlow initialStep="manual" />, { wrapper: wrap });
        await fireEvent.changeText(await screen.findByTestId('pairing-input'), INVITE);
        await fireEvent.press(screen.getByText(t('mobileApp.pairing.manual.submit')));
        await fireEvent.press(await screen.findByTestId('pairing-confirm'));
        // iOS explains its local network prompt before the first connection.
        if (Platform.OS === 'ios') await fireEvent.press(await screen.findByTestId('local-network-continue'));
        expect(await screen.findByText(t('mobileApp.pairing.pinMismatch.first'))).toBeTruthy();
        expect(screen.queryByText(t('mobileApp.pairing.pinMismatch'))).toBeNull();
    });

    it('keeps the pasted code out of autocorrect, spellcheck and keyboard learning', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="manual" />, { wrapper: wrap });
        const input = await screen.findByTestId('pairing-input');
        expect(input.props.autoCorrect).toBe(false);
        expect(input.props.spellCheck).toBe(false);
        expect(input.props.autoCapitalize).toBe('none');
        expect(input.props.autoComplete).toBe('off');
        expect(input.props.importantForAutofill).toBe('no');
        expect(input.props.textContentType).toBe('none');
        expect(input.props.secureTextEntry).toBeFalsy();
    });

    it('forgets the pasted code when the person backs out of the confirm step', async () => {
        setPairingService(createFakePairingService());
        await render(<PairingFlow initialStep="manual" />, { wrapper: wrap });
        await fireEvent.changeText(await screen.findByTestId('pairing-input'), INVITE);
        await fireEvent.press(screen.getByText(t('mobileApp.pairing.manual.submit')));
        await fireEvent.press(await screen.findByText(t('mobileApp.pairing.confirm.cancel')));
        expect((await screen.findByTestId('pairing-input')).props.value).toBe('');
    });

    it('forgets the pasted code once pairing succeeds', async () => {
        const service = createFakePairingService();
        service.redeem = async () => ({ state: 'paired', pc: { id: 'a', name: 'Office PC', connection: { baseUrl: 'https://192.168.1.20:4243', pcId: 'a' } } });
        setPairingService(service);
        await render(<PairingFlow initialStep="manual" />, { wrapper: wrap });
        await fireEvent.changeText(await screen.findByTestId('pairing-input'), INVITE);
        await fireEvent.press(screen.getByText(t('mobileApp.pairing.manual.submit')));
        await fireEvent.press(await screen.findByTestId('pairing-confirm'));
        if (Platform.OS === 'ios') await fireEvent.press(await screen.findByTestId('local-network-continue'));
        await waitFor(() => expect(useConnectionStore.getState().connection?.pcId).toBe('a'));
        expect((await screen.findByTestId('pairing-input')).props.value).toBe('');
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
