// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Platform } from 'react-native';
import {
    Easing,
    LinearTransition,
    withTiming,
    type EntryExitAnimationFunction,
} from 'react-native-reanimated';
import type { MotionSpec } from './spec';

type Values = { targetHeight?: number; currentHeight?: number };

/** Android: reanimated 4.7.1 inserts every `entering` view at opacity 0 and restores it in a later commit that can skip the view, leaving it invisible. Android fades in with an animated style instead (EnterView). */
export const ENTERING_ENABLED = Platform.OS !== 'android';

/** A reanimated `entering` animation for a spec: opacity 0 to 1, plus the spec's slide or height growth. None on Android (see ENTERING_ENABLED). */
export function enteringFrom(spec: MotionSpec): EntryExitAnimationFunction | undefined {
    if (!ENTERING_ENABLED) return undefined;
    const { offset, height, duration, easing } = spec;
    return ((values: Values) => {
        'worklet';
        const config = { duration, easing: Easing.bezier(easing[0], easing[1], easing[2], easing[3]) };
        const initialValues: Record<string, unknown> = { opacity: 0 };
        const animations: Record<string, unknown> = { opacity: withTiming(1, config) };
        if (offset !== 0) {
            initialValues.transform = [{ translateY: offset }];
            animations.transform = [{ translateY: withTiming(0, config) }];
        }
        if (height) {
            initialValues.height = 0;
            animations.height = withTiming(values.targetHeight ?? 0, config);
        }
        return { initialValues, animations };
    }) as unknown as EntryExitAnimationFunction;
}

/** A reanimated `exiting` animation for a spec: opacity 1 to 0, plus the spec's slide or height collapse. */
export function exitingFrom(spec: MotionSpec): EntryExitAnimationFunction {
    const { offset, height, duration, easing } = spec;
    return ((values: Values) => {
        'worklet';
        const config = { duration, easing: Easing.bezier(easing[0], easing[1], easing[2], easing[3]) };
        const initialValues: Record<string, unknown> = { opacity: 1 };
        const animations: Record<string, unknown> = { opacity: withTiming(0, config) };
        if (offset !== 0) {
            initialValues.transform = [{ translateY: 0 }];
            animations.transform = [{ translateY: withTiming(offset, config) }];
        }
        if (height) {
            initialValues.height = values.currentHeight ?? 0;
            animations.height = withTiming(0, config);
        }
        return { initialValues, animations };
    }) as unknown as EntryExitAnimationFunction;
}

/** A reanimated `layout` transition that slides a row to its new place; undefined when the spec is null (Reduce Motion). */
export function movingFrom(spec: MotionSpec | null): InstanceType<typeof LinearTransition> | undefined {
    if (!spec) return undefined;
    return LinearTransition.duration(spec.duration).easing(Easing.bezier(spec.easing[0], spec.easing[1], spec.easing[2], spec.easing[3]));
}
