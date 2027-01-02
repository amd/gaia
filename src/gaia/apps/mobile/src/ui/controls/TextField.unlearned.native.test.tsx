// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { TextField, ThemeProvider } from '@/ui';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

describeNative('TextField unlearned', () => {
    const original = Platform.OS;
    const setOS = (os: 'ios' | 'android') => Object.defineProperty(Platform, 'OS', { configurable: true, get: () => os });
    afterEach(() => Object.defineProperty(Platform, 'OS', { configurable: true, get: () => original }));

    it.each(['ios', 'android'] as const)('keeps a code out of learning and autofill, unmasked, on %s', async (os) => {
        setOS(os);
        await render(<TextField value="abc" onChangeText={jest.fn()} label="Code" multiline literal unlearned testID="f" />, { wrapper: wrap });
        const input = screen.getByTestId('f');
        expect(input.props.autoCorrect).toBe(false);
        expect(input.props.spellCheck).toBe(false);
        expect(input.props.autoCapitalize).toBe('none');
        expect(input.props.textContentType).toBe('none');
        expect(input.props.autoComplete).toBe('off');
        expect(input.props.importantForAutofill).toBe('no');
        expect(input.props.secureTextEntry).toBeFalsy();
        expect(input.props.multiline).toBe(true);
        expect(input.props.keyboardType).toBe(os === 'android' ? 'visible-password' : undefined);
    });

    it('is on for a secret, which also masks', async () => {
        await render(<TextField value="abc" onChangeText={jest.fn()} label="Key" secret testID="f" />, { wrapper: wrap });
        const input = screen.getByTestId('f');
        expect(input.props.secureTextEntry).toBe(true);
        expect(input.props.autoComplete).toBe('off');
        expect(input.props.importantForAutofill).toBe('no');
        expect(input.props.textContentType).toBe('none');
    });
});
