// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { AccessibilityInfo, Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { GaiaApiError, GaiaAuthError } from '@/api/errors';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider } from '@/data';
import { translator } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { useForgetNoticeStore } from '@/state/forgetNotice';
import { ScreenBannerProvider, UIProvider } from '@/ui';

import { PairedPcsScreen } from './PairedPcsScreen';
import { setPairingService } from './registry';
import type { PairedPc, PairingService } from './service';

jest.mock('expo-constants', () => ({ __esModule: true, default: { expoConfig: { version: 'test' } } }));
jest.mock('expo-router', () => ({
    useIsFocused: () => true,
    useNavigation: () => ({ openDrawer: jest.fn(), goBack: jest.fn(), canGoBack: () => false }),
    useRouter: () => ({ push: jest.fn(), back: jest.fn() }),
}));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const METRICS = { frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } };
const t = translator('en');

// Two PCs with the same name on the same host: only their ids and ports differ.
function pc(id: string, port: number): PairedPc {
    const origin = `https://192.168.1.20:${port}`;
    return { id, name: 'air', connection: { baseUrl: origin, pcId: id, pinned: true, origins: [origin], routes: [{ kind: 'home', origin }] } };
}
const FIRST = pc('a1'.repeat(16), 4243);
const SECOND = pc('b2'.repeat(16), 4245);

describeNative('Your PCs with two PCs of the same name on one host', () => {
    afterEach(() => {
        setPairingService(null);
        useConnectionStore.getState().clearConnection();
    });

    it('lists both after the second is paired, marks the one in use, and switches back to the first', async () => {
        let pcs = [FIRST];
        const use = jest.fn(async (id: string) => {
            useConnectionStore.getState().setConnection(pcs.find((p) => p.id === id)!.connection);
        });
        setPairingService({ list: async () => pcs, use } as unknown as PairingService);
        useConnectionStore.getState().setConnection(FIRST.connection);

        await render(
            <SafeAreaProvider initialMetrics={METRICS}>
                <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
                    <GaiaClientProvider client={createFakeClient()}>
                        <UIProvider>
                            <ScreenBannerProvider banner={null}>
                                <PairedPcsScreen onAdd={() => undefined} />
                            </ScreenBannerProvider>
                        </UIProvider>
                    </GaiaClientProvider>
                </QueryClientProvider>
            </SafeAreaProvider>,
        );
        expect(await screen.findByText(t('mobileApp.pairing.pcs.inUse'))).toBeTruthy();

        // What PairingFlow does once the second PC allows this phone; the screen stays mounted in the drawer.
        pcs = [FIRST, SECOND];
        await act(async () => useConnectionStore.getState().setConnection(SECOND.connection));

        await waitFor(() => expect(screen.getAllByText('air')).toHaveLength(2));
        expect(screen.getAllByText(t('mobileApp.pairing.pcs.inUse'))).toHaveLength(1);
        expect(screen.getByText(t('mobileApp.pairing.route.home'))).toBeTruthy();
        expect(screen.queryByTestId(`pc-row-${SECOND.id}-use`)).toBeNull();

        // The announcement lands after the switch; let it land here, not in the next test.
        const announce = jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockImplementation(() => undefined);
        await act(async () => fireEvent.press(screen.getByTestId(`pc-row-${FIRST.id}-use`)));
        await waitFor(() => expect(announce).toHaveBeenCalledTimes(1));
        announce.mockRestore();
        await waitFor(() => expect(screen.getByTestId(`pc-row-${SECOND.id}-use`)).toBeTruthy());
        expect(use).toHaveBeenCalledWith(FIRST.id);
        expect(useConnectionStore.getState().connection).toMatchObject({ pcId: FIRST.id, baseUrl: FIRST.connection.baseUrl });
        expect(screen.queryByTestId(`pc-row-${FIRST.id}-use`)).toBeNull();
    });
});

describeNative('Your PCs when listing fails', () => {
    afterEach(() => setPairingService(null));

    it("keeps the PC's text out of the sentence and on a left-to-right detail line", async () => {
        setPairingService({ list: async () => Promise.reject(new GaiaApiError(500, 'disk full on the PC')) } as unknown as PairingService);
        await render(
            <SafeAreaProvider initialMetrics={METRICS}>
                <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
                    <GaiaClientProvider client={createFakeClient()}>
                        <UIProvider>
                            <ScreenBannerProvider banner={null}>
                                <PairedPcsScreen onAdd={() => undefined} />
                            </ScreenBannerProvider>
                        </UIProvider>
                    </GaiaClientProvider>
                </QueryClientProvider>
            </SafeAreaProvider>,
        );
        expect(await screen.findByText(t('mobileApp.error.httpNoDetail'))).toBeTruthy();
        const detail = screen.getByText('disk full on the PC') as unknown as { props: { style: { writingDirection?: string } } };
        expect(detail.props.style.writingDirection).toBe('ltr');
    });

    it("keeps the PC's text out of a pairing-refused sentence too", async () => {
        setPairingService({ list: async () => Promise.reject(new GaiaAuthError('token revoked by the PC')) } as unknown as PairingService);
        await render(
            <SafeAreaProvider initialMetrics={METRICS}>
                <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
                    <GaiaClientProvider client={createFakeClient()}>
                        <UIProvider>
                            <ScreenBannerProvider banner={null}>
                                <PairedPcsScreen onAdd={() => undefined} />
                            </ScreenBannerProvider>
                        </UIProvider>
                    </GaiaClientProvider>
                </QueryClientProvider>
            </SafeAreaProvider>,
        );
        expect(await screen.findByText(t('mobileApp.error.authNoDetail'))).toBeTruthy();
        const detail = screen.getByText('token revoked by the PC') as unknown as { props: { style: { writingDirection?: string } } };
        expect(detail.props.style.writingDirection).toBe('ltr');
    });
});

describeNative('Your PCs taps that cannot act', () => {
    const useFn = jest.fn(async (id: string) => {
        useConnectionStore.getState().setConnection([FIRST, SECOND].find((p) => p.id === id)!.connection);
    });
    const forgetFn = jest.fn(async () => undefined);
    const mount = async () => {
        setPairingService({ list: async () => [FIRST, SECOND], use: useFn, forget: forgetFn } as unknown as PairingService);
        useConnectionStore.getState().setConnection(FIRST.connection);
        await render(
            <SafeAreaProvider initialMetrics={METRICS}>
                <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
                    <GaiaClientProvider client={createFakeClient()}>
                        <UIProvider>
                            <ScreenBannerProvider banner={null}>
                                <PairedPcsScreen onAdd={() => undefined} />
                            </ScreenBannerProvider>
                        </UIProvider>
                    </GaiaClientProvider>
                </QueryClientProvider>
            </SafeAreaProvider>,
        );
    };
    afterEach(() => {
        setPairingService(null);
        useConnectionStore.getState().clearConnection();
        useForgetNoticeStore.getState().dismiss();
    });

    it('a row tap opens the details sheet and does not switch', async () => {
        useFn.mockClear();
        await mount();
        await screen.findByText(t('mobileApp.pairing.pcs.inUse'));
        await fireEvent.press(screen.getByTestId(`pc-row-${SECOND.id}`));
        expect(await screen.findByTestId('pc-sheet-forget')).toBeTruthy();
        expect(screen.getAllByText(t('mobileApp.pairing.pcs.use')).length).toBeGreaterThan(0);
        expect(useFn).not.toHaveBeenCalled();
    });

    it('the Use button switches and announces once', async () => {
        useFn.mockClear();
        const announce = jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockImplementation(() => undefined);
        await mount();
        await screen.findByText(t('mobileApp.pairing.pcs.inUse'));
        await act(async () => fireEvent.press(screen.getByTestId(`pc-row-${SECOND.id}-use`)));
        const said = t('mobileApp.pairing.pcs.nowUsing', { name: 'air' });
        await waitFor(() => expect(announce).toHaveBeenCalledWith(said));
        expect(announce.mock.calls.filter(([text]) => text === said)).toHaveLength(1);
        expect(useFn).toHaveBeenCalledWith(SECOND.id);
        announce.mockRestore();
    });

    it('the PC in use has no Use action in its sheet', async () => {
        await mount();
        await screen.findByText(t('mobileApp.pairing.pcs.inUse'));
        await fireEvent.press(screen.getByTestId(`pc-row-${FIRST.id}`));
        expect(await screen.findByTestId('pc-sheet-forget')).toBeTruthy();
        expect(screen.queryByLabelText(t('mobileApp.pairing.pcs.use'))).toBeNull();
    });

    it('Forget from the sheet still asks first', async () => {
        forgetFn.mockClear();
        await mount();
        await screen.findByText(t('mobileApp.pairing.pcs.inUse'));
        await fireEvent.press(screen.getByTestId(`pc-row-${SECOND.id}`));
        await fireEvent.press(await screen.findByTestId('pc-sheet-forget'));
        const confirm = await screen.findByTestId('pc-forget-confirm');
        expect(forgetFn).not.toHaveBeenCalled();
        await act(async () => fireEvent.press(confirm));
        await waitFor(() => expect(forgetFn).toHaveBeenCalledWith(SECOND.id));
    });

    it('a forget that could not finish says the PC still lists this phone', async () => {
        await mount();
        await screen.findByText(t('mobileApp.pairing.pcs.inUse'));
        await act(async () => useForgetNoticeStore.getState().show('air', 'retry'));
        expect(await screen.findByTestId('pc-forget-lingers')).toBeTruthy();
    });
});
