// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react-native';
import { Platform, StyleSheet } from 'react-native';

import { TextField, ThemeProvider } from '@/ui';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

async function minHeightOf(value: string) {
    await render(
        <ThemeProvider>
            <TextField testID="f" value={value} onChangeText={jest.fn()} multiline bare maxLines={9} />
        </ThemeProvider>,
    );
    return StyleSheet.flatten(screen.getByTestId('f').props.style).minHeight as number;
}

// A draft the app sets (a restored queue, a skill prompt) fires no typing event, so the box must still show every line.
describeNative('Multiline field height for a value set by the app', () => {
    it('grows with the line breaks, up to the maximum', async () => {
        const one = await minHeightOf('one');
        const two = await minHeightOf('one\n\ntwo');
        const many = await minHeightOf(Array(30).fill('x').join('\n'));
        expect(two).toBeGreaterThan(one);
        expect(many).toBeGreaterThan(two);
        expect(many).toBeLessThanOrEqual(await minHeightOf(Array(9).fill('x').join('\n')));
    });
});

describeNative('Multiline field height after the text is cleared', () => {
    it('returns to the one-line minimum once the value is empty', async () => {
        const field = (value: string) => (
            <ThemeProvider>
                <TextField testID="f" value={value} onChangeText={jest.fn()} multiline bare maxLines={9} />
            </ThemeProvider>
        );
        const { rerender } = await render(field('x'));
        const minHeight = () => StyleSheet.flatten(screen.getByTestId('f').props.style).minHeight as number;
        const one = minHeight();
        await fireEvent(screen.getByTestId('f'), 'contentSizeChange', { nativeEvent: { contentSize: { width: 200, height: 290 } } });
        expect(minHeight()).toBeGreaterThan(one);
        await rerender(field(''));
        expect(minHeight()).toBe(one);
    });
});

describeNative('Multiline field height for text set after a clear', () => {
    it('grows again when a draft is restored into an emptied field', async () => {
        const field = (value: string) => (
            <ThemeProvider>
                <TextField testID="f" value={value} onChangeText={jest.fn()} multiline bare maxLines={9} />
            </ThemeProvider>
        );
        const { rerender } = await render(field(''));
        const minHeight = () => StyleSheet.flatten(screen.getByTestId('f').props.style).minHeight as number;
        const one = minHeight();
        await rerender(field('a\nb\nc\nd'));
        expect(minHeight()).toBeGreaterThan(one);
    });
});

describeNative('Multiline field with nothing typed', () => {
    it('reserves one line, not the two a web textarea starts with', async () => {
        await render(
            <ThemeProvider>
                <TextField testID="f" value="" onChangeText={jest.fn()} multiline bare maxLines={9} />
            </ThemeProvider>,
        );
        expect(screen.getByTestId('f').props.rows).toBe(1);
    });
});
