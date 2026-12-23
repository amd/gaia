// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform, StyleSheet } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { atFontScale } from '@/test-support/fontScale';
import { LabelValueRow, Text, ThemeProvider } from '@/ui';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

const row = <LabelValueRow testID="row" valueTestID="value" label={<Text>Context window</Text>} value={<Text>64K tokens</Text>} />;
const styleOf = (id: string) => StyleSheet.flatten(screen.getByTestId(id).props.style) ?? {};

afterEach(() => jest.restoreAllMocks());

describeNative('LabelValueRow', () => {
    it.each([1, 1.35])('keeps the wrapping row, value at the end, at text scale %s', async (scale) => {
        atFontScale(scale);
        await render(row, { wrapper: wrap });
        expect(styleOf('row')).toMatchObject({ flexDirection: 'row', flexWrap: 'wrap' });
        expect(styleOf('value')).toMatchObject({ flexShrink: 0, maxWidth: '100%', marginStart: 'auto' });
    });

    it('stacks the value under its label, leading-aligned, at accessibility sizes', async () => {
        atFontScale(1.65);
        await render(row, { wrapper: wrap });
        expect(styleOf('row').flexDirection).not.toBe('row');
        expect(styleOf('row').flexWrap).toBeUndefined();
        expect(styleOf('value').marginStart).toBeUndefined();
    });
});
