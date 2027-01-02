// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react-native';
import { Platform } from 'react-native';
import * as Reanimated from 'react-native-reanimated';

import { ThemeProvider } from '../theme/ThemeProvider';
import { motion } from '../tokens/generated';
import { ActionButton } from './ActionButton';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
// Other parts of the tree time their own values; the width's is the one over the fast duration.
const widthTimings = (timing: jest.SpyInstance) => timing.mock.calls.filter((c) => c[0] > 1 && c[1]?.duration === motion.duration.Fast);
const layout = (width: number) => ({ nativeEvent: { layout: { x: 0, y: 0, width, height: 20 } } });
const Icon = (() => null) as never;

afterEach(() => jest.restoreAllMocks());

describeNative('ActionButton width', () => {
    it('eases to the new word\'s width over the fast duration, after taking the first width at once', async () => {
        jest.spyOn(Reanimated, 'useReducedMotion').mockReturnValue(false);
        const timing = jest.spyOn(Reanimated, 'withTiming');
        const view = <ThemeProvider><ActionButton icon={Icon} label="Send" testID="a" /></ThemeProvider>;
        const { rerender } = await render(view);
        await fireEvent(screen.getByTestId('a-content'), 'layout', layout(50));
        expect(widthTimings(timing)).toHaveLength(0);
        await rerender(<ThemeProvider><ActionButton icon={Icon} label="Queue" testID="a" /></ThemeProvider>);
        await fireEvent(screen.getByTestId('a-content'), 'layout', layout(66));
        const calls = widthTimings(timing);
        expect(calls).toHaveLength(1);
        expect(calls[0]![0]).toBe(66 + 28);
    });

    it('takes the width at once under Reduce Motion, leaving the word its short fade', async () => {
        jest.spyOn(Reanimated, 'useReducedMotion').mockReturnValue(true);
        const timing = jest.spyOn(Reanimated, 'withTiming');
        const { rerender } = await render(<ThemeProvider><ActionButton icon={Icon} label="Send" testID="a" /></ThemeProvider>);
        await fireEvent(screen.getByTestId('a-content'), 'layout', layout(50));
        await rerender(<ThemeProvider><ActionButton icon={Icon} label="Stop" testID="a" /></ThemeProvider>);
        await fireEvent(screen.getByTestId('a-content'), 'layout', layout(44));
        expect(widthTimings(timing)).toHaveLength(0);
    });
});
