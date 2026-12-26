// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import Pair from '@/app/pair';
import { translator } from '@/i18n/useT';
import { UIProvider } from '@/ui';

import { createFakePairingService } from './fakePairingService';
import { setPairingService } from './registry';

const mockBack = jest.fn();
const mockReplace = jest.fn();
let mockCanGoBack = true;
jest.mock('expo-router', () => ({
    useIsFocused: () => true,
    useLocalSearchParams: () => ({}),
    useRouter: () => ({ back: mockBack, replace: mockReplace, canGoBack: () => mockCanGoBack, push: jest.fn() }),
}));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <UIProvider>{children}</UIProvider>
    </SafeAreaProvider>
);

describeNative('the pair route opened from the drawer', () => {
    beforeEach(() => {
        mockBack.mockClear();
        mockReplace.mockClear();
        mockCanGoBack = true;
        setPairingService(createFakePairingService());
    });
    afterEach(() => setPairingService(null));

    it('has an up control on How to pair that goes back to the screen it came from', async () => {
        await render(<Pair />, { wrapper: wrap });
        await screen.findByText(t('mobileApp.pairing.how.title'));
        await fireEvent.press(screen.getByTestId('pairing-up'));
        expect(mockBack).toHaveBeenCalledTimes(1);
    });

    it('goes home when there is nothing to go back to', async () => {
        mockCanGoBack = false;
        await render(<Pair />, { wrapper: wrap });
        await fireEvent.press(await screen.findByTestId('pairing-up'));
        expect(mockReplace).toHaveBeenCalledWith('/');
    });
});
