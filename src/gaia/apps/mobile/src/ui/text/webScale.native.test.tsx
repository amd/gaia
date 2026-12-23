// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import type { ReactNode } from 'react';
import { Platform, StyleSheet } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { atFontScale } from '@/test-support/fontScale';
import { Text, ThemeProvider } from '@/ui';
import { lineHeightOf } from '@/ui/text/Text';
import { typeScale } from '@/ui/tokens/type';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

const sizes = (testID: string) => {
    const style = StyleSheet.flatten(screen.getByTestId(testID).props.style);
    return { fontSize: style.fontSize, lineHeight: style.lineHeight };
};
const body = (scale: number) => ({ fontSize: typeScale.body * scale, lineHeight: lineHeightOf(typeScale.body, 'body', false) * scale });

async function renderAt(os: 'web' | 'ios', scale: number) {
    jest.replaceProperty(Platform, 'OS', os);
    atFontScale(scale);
    await render(
        <>
            <Text testID="body">Body</Text>
            <Text testID="capped" maxScale={1.5}>Capped</Text>
            <Text testID="compact" compact>Chip</Text>
        </>,
        { wrapper: wrap },
    );
}

// The web project can't mount react-native-web here, so the web branch is checked with Platform.OS set to 'web'.
describeNative('web stand-in for the phone text size', () => {
    afterEach(() => jest.restoreAllMocks());

    it('scales a text on web by the reported size, up to its own cap', async () => {
        await renderAt('web', 2);
        expect(sizes('body')).toEqual(body(2));
        expect(sizes('capped')).toEqual(body(1.5));
        expect(sizes('compact')).toEqual(body(1.3));
    });

    it('leaves web text alone at the browser default size', async () => {
        await renderAt('web', 1);
        expect(sizes('body')).toEqual(body(1));
        expect(sizes('capped')).toEqual(body(1));
    });

    it('leaves native text to the system, whatever its size', async () => {
        await renderAt('ios', 2);
        expect(sizes('body')).toEqual(body(1));
        expect(sizes('compact')).toEqual(body(1));
    });
});
