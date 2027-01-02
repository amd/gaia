// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { TextField, ThemeProvider } from '@/ui';
import { NumberPadDoneBar, setNumberPadFocused } from './NumberPadDoneBar';

jest.mock('react-native-keyboard-controller', () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { View } = require('react-native');
    return {
        ...jest.requireActual('react-native-keyboard-controller/jest'),
        KeyboardToolbar: (props: object) => <View testID="number-pad-done-bar" {...props} />,
    };
});

const describeIos = Platform.OS === 'ios' ? describe : describe.skip;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

afterEach(() => act(() => setNumberPadFocused(false)));

describeIos('the iOS number pad Done bar', () => {
    const field = (keyboardType?: 'number-pad' | 'decimal-pad' | 'default') => (
        <>
            <TextField value="" onChangeText={() => undefined} label="Days" keyboardType={keyboardType} testID="days" />
            <NumberPadDoneBar />
        </>
    );

    it.each(['number-pad', 'decimal-pad'] as const)('shows the bar with the Done text and label while a %s field has focus', async (kind) => {
        await render(field(kind), { wrapper: wrap });
        expect(screen.queryByTestId('number-pad-done-bar')).toBeNull();
        await fireEvent(screen.getByTestId('days'), 'focus');
        const bar = screen.getByTestId('number-pad-done-bar');
        expect(bar.props.doneText).toBe('Done');
        expect(bar.props.showArrows).toBe(false);
        const Button = bar.props.button;
        await fireEvent(screen.getByTestId('days'), 'blur');
        expect(screen.queryByTestId('number-pad-done-bar')).toBeNull();
        await render(<Button testID="b" onPress={() => undefined}>{null}</Button>, { wrapper: wrap });
        expect(screen.getByTestId('b').props.accessibilityLabel).toBe('Done');
        const slop = screen.getByTestId('b').props.hitSlop;
        expect(42 + slop.top + slop.bottom).toBeGreaterThanOrEqual(44);
    });

    it('shows no bar for a text field', async () => {
        await render(field('default'), { wrapper: wrap });
        await fireEvent(screen.getByTestId('days'), 'focus');
        expect(screen.queryByTestId('number-pad-done-bar')).toBeNull();
    });
});
