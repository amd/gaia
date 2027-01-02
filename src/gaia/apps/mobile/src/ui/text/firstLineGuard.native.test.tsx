// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react-native';
import type { ReactElement, ReactNode } from 'react';
import { Platform, StyleSheet, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { useLocaleStore } from '@/state/locale';
import { AX_FONT_SCALE, atFontScale } from '@/test-support/fontScale';
import { Disclosure, Notice, Switch, ThemeProvider } from '@/ui';
import { Check, ChevronRight } from '@/ui/icons';
import { Icon } from '@/ui/controls/Icon';
import { ChoiceList } from '@/ui/feedback/ChoiceList';
import { ListRow } from '@/ui/lists/ListRow';
import { space } from '@/ui/tokens/space';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactNode }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>{children}</ThemeProvider>
    </SafeAreaProvider>
);

const labelOf = (lines: number) => Array.from({ length: lines }, (_, i) => `line${i + 1} ${'word '.repeat(6)}`).join('').trim();

type Node = { parent: Node | null; props: Record<string, unknown> };

// The row that holds a mark must align to its start, so a mark is never centered on the whole text block.
function rowAlignOf(box: Node): unknown {
    for (let n = box.parent; n; n = n.parent) {
        const align = StyleSheet.flatten(n.props.style as never)?.alignItems;
        if (align !== undefined) return align;
    }
    return undefined;
}

// Each case builds one primitive with a leading mark and, where it has one, a trailing mark; `inset` is the text column's top padding.
const CASES: { name: string; inset: number; marks: number; build: (label: string) => ReactElement }[] = [
    {
        name: 'ListRow (leading and trailing)',
        inset: 0,
        marks: 2,
        build: (label) => <ListRow title={label} titleLines={9} leading={<Icon icon={Check} size="md" />} trailing={<Icon icon={ChevronRight} size="sm" />} />,
    },
    { name: 'ListRow (check)', inset: 0, marks: 1, build: (label) => <ListRow title={label} titleLines={9} checked /> },
    {
        name: 'Disclosure (chevron and leading)',
        inset: 0,
        marks: 2,
        build: (label) => (
            <Disclosure title={label} open={false} onToggle={() => {}} leading={<Icon icon={Check} size="sm" />}>
                <View />
            </Disclosure>
        ),
    },
    { name: 'ChoiceList', inset: space.sm, marks: 1, build: (label) => <ChoiceList value="a" options={[{ value: 'a', label }]} onChange={() => {}} /> },
    { name: 'Switch (description)', inset: space.sm, marks: 1, build: (label) => <Switch value label="Label" description={label} onValueChange={() => {}} /> },
    { name: 'Switch (long label)', inset: space.sm, marks: 1, build: (label) => <Switch value={false} label={label} onValueChange={() => {}} /> },
    { name: 'Notice', inset: 0, marks: 1, build: (label) => <Notice tone="info" message={label} /> },
];

describeNative('a mark beside text that may wrap is centered on the first line', () => {
    afterEach(async () => {
        await act(async () => useLocaleStore.getState().setLocale(null));
        jest.restoreAllMocks();
    });

    describe.each(CASES)('$name', ({ inset, marks, build }) => {
        it.each([
            ['default text', 1, false, 1],
            ['default text', 1, false, 2],
            ['default text', 1, false, 3],
            ['large text', AX_FONT_SCALE, false, 1],
            ['large text', AX_FONT_SCALE, false, 2],
            ['large text', AX_FONT_SCALE, false, 3],
            ['Arabic layout', 1, true, 1],
            ['Arabic layout', 1, true, 2],
            ['Arabic layout', 1, true, 3],
            ['Arabic layout at large text', AX_FONT_SCALE, true, 2],
        ])('at %s, %s lines', async (_name, scale, rtl, lines) => {
            if (scale !== 1) atFontScale(scale);
            if (rtl) await act(async () => useLocaleStore.getState().setLocale('ar'));
            await render(build(labelOf(lines)), { wrapper: wrap });
            const boxes = screen.getAllByTestId('first-line');
            expect(boxes).toHaveLength(marks);
            boxes.forEach((box, i) => {
                const style = StyleSheet.flatten(box.props.style);
                if (i === 0) expect(style.marginTop).toBe(inset);
                expect(style.minHeight).toBeGreaterThan(0);
                expect(style.justifyContent).toBe('center');
                expect(rowAlignOf(box as unknown as Node)).toBe('flex-start');
            });
        });
    });
});
