// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react-native';
import { Platform, StyleSheet, Text } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import type { ReactNode } from 'react';

import { ThemeProvider, VScrollFade } from '@/ui';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

async function setup(view: number, content: number) {
    await render(<VScrollFade maxHeight={200} testID="box"><Text>x</Text></VScrollFade>, { wrapper: wrap });
    const scroller = screen.getByTestId('box-scroll');
    await fireEvent(scroller, 'layout', { nativeEvent: { layout: { width: 300, height: view, x: 0, y: 0 } } });
    await fireEvent(scroller, 'contentSizeChange', 300, content);
    return scroller;
}

describeNative('VScrollFade', () => {
    it('holds the cap on the outer box, draws no frame, and fades the bottom until the end', async () => {
        const scroller = await setup(198, 500);
        const outer = StyleSheet.flatten(screen.getByTestId('box').props.style);
        expect(outer).toMatchObject({ maxHeight: 200 });
        expect(outer.borderWidth).toBeUndefined();
        expect(outer.marginHorizontal).toBeUndefined();
        expect(screen.queryByTestId('box-fade-start')).toBeNull();
        expect(screen.getByTestId('box-fade')).toBeOnTheScreen();
        await fireEvent.scroll(scroller, { nativeEvent: { contentOffset: { x: 0, y: 60 } } });
        expect(screen.getByTestId('box-fade-start')).toBeOnTheScreen();
        expect(screen.getByTestId('box-fade')).toBeOnTheScreen();
        await fireEvent.scroll(scroller, { nativeEvent: { contentOffset: { x: 0, y: 302 } } });
        expect(screen.getByTestId('box-fade-start')).toBeOnTheScreen();
        expect(screen.queryByTestId('box-fade')).toBeNull();
    }, 20_000);

    it('shows no fade while the content fits under the cap', async () => {
        await setup(120, 120);
        expect(screen.queryByTestId('box-fade')).toBeNull();
        expect(screen.queryByTestId('box-fade-start')).toBeNull();
    });
});
