// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, type ReactNode } from 'react';
import { View, type LayoutChangeEvent, type StyleProp, type ViewProps, type ViewStyle } from 'react-native';
import Animated, { cancelAnimation, Easing, useAnimatedStyle, useSharedValue, withTiming, type SharedValue } from 'react-native-reanimated';
import { ENTERING_ENABLED, enteringFrom, exitingFrom } from './layoutAnimations';
import type { MotionSpec, PresenceKind } from './spec';
import { useMotion } from './useMotion';

/** Where the Android fade starts: above 0, so Android keeps the view in the accessibility tree while it fades. */
export const ENTER_FROM_OPACITY = 0.01;
/** How long after the fade's duration the Android enter is forced to its end state, whatever the animation did. */
export const ENTER_SETTLE_MARGIN_MS = 150;
/** The height limit once a height enter has finished: far above any row, so the content sizes itself again. */
export const OPEN_HEIGHT = 100000;

export interface EnterFrame {
    opacity: number;
    transform?: { translateY: number }[];
    maxHeight?: number;
}

/** The Android enter's style at progress `p` (0 to 1), for content measured at `measured` points tall. */
export function enterFrame(spec: Pick<MotionSpec, 'offset' | 'height'>, p: number, measured: number): EnterFrame {
    'worklet';
    const done = p >= 1;
    const style: EnterFrame = { opacity: done ? 1 : ENTER_FROM_OPACITY + (1 - ENTER_FROM_OPACITY) * p };
    if (spec.offset !== 0) style.transform = [{ translateY: done ? 0 : spec.offset * (1 - p) }];
    if (spec.height) style.maxHeight = done ? OPEN_HEIGHT : measured * p;
    return style;
}

/**
 * Android's enter: an ordinary animated style driven from 0 to 1 on mount, then forced to 1 after the duration plus a
 * margin. It never goes through reanimated's layout-animation `entering`, whose opacity restore can skip the view.
 */
export function useEnterStyle(spec: MotionSpec): { style: ReturnType<typeof useAnimatedStyle>; progress: SharedValue<number>; measured: SharedValue<number> } {
    const progress = useSharedValue(0);
    const measured = useSharedValue(0);
    const { offset, height, duration, easing } = spec;
    useEffect(() => {
        progress.value = withTiming(1, { duration, easing: Easing.bezier(easing[0], easing[1], easing[2], easing[3]) });
        const settle = setTimeout(() => {
            cancelAnimation(progress);
            progress.value = 1;
        }, duration + ENTER_SETTLE_MARGIN_MS);
        return () => clearTimeout(settle);
    }, [progress, duration, easing]);
    const style = useAnimatedStyle(() => enterFrame({ offset, height }, progress.value, measured.value));
    return { style, progress, measured };
}

export interface EnterViewProps {
    kind?: PresenceKind;
    /** A reanimated `layout` transition, for rows that slide aside. */
    layout?: unknown;
    style?: StyleProp<ViewStyle>;
    children?: ReactNode;
    [rest: string]: unknown;
}

/** iOS and web: reanimated's layout-animation `entering` and `exiting`. */
function LayoutEnterView({ kind = 'fade', style, children, ...rest }: EnterViewProps) {
    const { enter, exit } = useMotion();
    const entering = useMemo(() => enteringFrom(enter(kind)), [enter, kind]);
    const exiting = useMemo(() => exitingFrom(exit(kind)), [exit, kind]);
    // A collapsing height needs the overflow clipped; reanimated keeps the unmounted view on screen until its exit finishes.
    const clip = enter(kind).height ? CLIP : null;
    return (
        <Animated.View {...(rest as ViewProps)} entering={entering} exiting={exiting} style={[clip, style]}>
            {children}
        </Animated.View>
    );
}

/** Android: the animated-style enter, and the same layout-animation `exiting` as iOS. */
function StyleEnterView({ kind = 'fade', style, children, ...rest }: EnterViewProps) {
    const { enter, exit } = useMotion();
    const spec = useMemo(() => enter(kind), [enter, kind]);
    const exiting = useMemo(() => exitingFrom(exit(kind)), [exit, kind]);
    const { style: enterStyle, measured } = useEnterStyle(spec);
    const onLayout = (e: LayoutChangeEvent) => {
        measured.set(e.nativeEvent.layout.height);
    };
    return (
        <Animated.View {...(rest as ViewProps)} exiting={exiting} style={[spec.height ? CLIP : null, style, enterStyle]}>
            {spec.height ? <View onLayout={onLayout}>{children}</View> : children}
        </Animated.View>
    );
}

const CLIP = { overflow: 'hidden' as const };

/** An `Animated.View` that fades in on mount and out on unmount, never instantly; Reduce Motion makes both a short fade. */
export const EnterView = ENTERING_ENABLED ? LayoutEnterView : StyleEnterView;
