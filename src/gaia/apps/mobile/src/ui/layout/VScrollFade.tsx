// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, type ReactNode } from 'react';
import { ScrollView, View, type LayoutChangeEvent, type NativeScrollEvent, type NativeSyntheticEvent, type ViewStyle } from 'react-native';
import { useTheme } from '../theme/ThemeProvider';
import { SCROLL_FADE_WIDTH } from './ScrollFade';

const SLICES = 12;
const SLICE_HEIGHT = SCROLL_FADE_WIDTH / SLICES;
// Same ramp as ScrollFade, from the content side to the edge.
const RAMP = Array.from({ length: SLICES }, (_, i) => ((i + 1) / SLICES) ** 1.4);

export interface VScrollFadeProps {
    /** Height in points at which the box stops growing and its content scrolls inside. */
    maxHeight: number;
    children?: ReactNode;
    /** Color the fades start from: the surface the box sits on. Defaults to the primary background. */
    background?: string;
    /** Outer box's testID; the scroller is `<testID>-scroll`, the fades `<testID>-fade-start` and `<testID>-fade`. */
    testID?: string;
    keyboardShouldPersistTaps?: 'never' | 'always' | 'handled';
    style?: ViewStyle;
}

function Fade({ side, color, testID }: { side: 'top' | 'bottom'; color: string; testID?: string }) {
    const slices = side === 'bottom' ? RAMP : [...RAMP].reverse();
    return (
        <View pointerEvents="none" testID={testID} style={{ position: 'absolute', start: 0, end: 0, height: SCROLL_FADE_WIDTH, [side]: 0 }}>
            {slices.map((o, i) => (
                <View key={i} style={{ height: SLICE_HEIGHT, backgroundColor: color, opacity: o }} />
            ))}
        </View>
    );
}

/**
 * A vertically capped scroll region with a 24 pt fade at each edge while more content is hidden that way. It draws no
 * frame: what scrolls inside keeps its own borders and fades out at the cut.
 */
export function VScrollFade({ maxHeight, children, background, testID, keyboardShouldPersistTaps, style }: VScrollFadeProps) {
    const { colors } = useTheme();
    const [box, setBox] = useState({ view: 0, content: 0 });
    const [offset, setOffset] = useState(0);
    const color = background ?? colors.bgPrimary;
    const overflowing = box.content > box.view + 1;
    const awayFromTop = overflowing && offset > 1;
    const more = overflowing && offset < box.content - box.view - 1;
    return (
        <View
            testID={testID}
            style={[{ flexGrow: 0, flexShrink: 0, maxHeight, overflow: 'hidden' }, style]}
        >
            <ScrollView
                style={{ flexGrow: 0, flexShrink: 1 }}
                keyboardShouldPersistTaps={keyboardShouldPersistTaps}
                nestedScrollEnabled
                showsVerticalScrollIndicator={false}
                scrollEventThrottle={64}
                testID={testID ? `${testID}-scroll` : undefined}
                onLayout={(e: LayoutChangeEvent) => setBox((b) => ({ ...b, view: e.nativeEvent.layout.height }))}
                onContentSizeChange={(_w, h) => setBox((b) => ({ ...b, content: h }))}
                onScroll={(e: NativeSyntheticEvent<NativeScrollEvent>) => setOffset(e.nativeEvent.contentOffset.y)}
            >
                {children}
            </ScrollView>
            {awayFromTop ? <Fade side="top" color={color} testID={testID ? `${testID}-fade-start` : undefined} /> : null}
            {more ? <Fade side="bottom" color={color} testID={testID ? `${testID}-fade` : undefined} /> : null}
        </View>
    );
}
