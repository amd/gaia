// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { AX_FONT_SCALE, atFontScale } from '@/test-support/fontScale';
import { ThemeProvider } from '@/ui';
import { useTheme } from '../theme/ThemeProvider';

import { FirstLine } from './FirstLine';
import { lineHeightOf } from './Text';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

function ReadSize() {
    return <Text testID="ui-size">{String(useTheme().type.ui)}</Text>;
}

describeNative('FirstLine', () => {
    afterEach(() => jest.restoreAllMocks());

    it('at the default text size boxes the child to the first line and drops it by the inset', async () => {
        await render(
            <>
                <ReadSize />
                <FirstLine role="ui" inset={8}>
                    <View />
                </FirstLine>
            </>,
            { wrapper: wrap },
        );
        const style = StyleSheet.flatten(screen.getByTestId('first-line').props.style);
        expect(style.marginTop).toBe(8);
        expect(style.minHeight).toBe(lineHeightOf(Number(screen.getByTestId('ui-size').props.children), 'ui', false));
        expect(style.justifyContent).toBe('center');
        expect(style.alignItems).toBe('center');
    });

    it('at large text scales the first line with the text', async () => {
        atFontScale(AX_FONT_SCALE);
        await render(
            <>
                <ReadSize />
                <FirstLine role="ui" inset={8}>
                    <View />
                </FirstLine>
            </>,
            { wrapper: wrap },
        );
        const style = StyleSheet.flatten(screen.getByTestId('first-line').props.style);
        expect(style.marginTop).toBe(8);
        expect(style.minHeight).toBe(lineHeightOf(Number(screen.getByTestId('ui-size').props.children), 'ui', false) * AX_FONT_SCALE);
    });
});
