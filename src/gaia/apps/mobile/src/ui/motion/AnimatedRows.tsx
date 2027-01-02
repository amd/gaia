// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo, type ReactNode } from 'react';
import type { StyleProp, ViewStyle } from 'react-native';
import Animated from 'react-native-reanimated';
import { EnterView } from './EnterView';
import { enteringFrom, exitingFrom, movingFrom } from './layoutAnimations';
import type { PresenceKind } from './spec';
import { useMotion } from './useMotion';

/** The `entering`, `exiting` and `layout` props for one list row; `entering` is undefined on Android, so prefer `AnimatedRow`, which fades in there too. */
export function useRowMotion() {
    const { enter, exit, move } = useMotion();
    return useMemo(
        () => ({ entering: enteringFrom(enter('fade')), exiting: exitingFrom(exit('fade')), layout: movingFrom(move) }),
        [enter, exit, move],
    );
}

/** The layout transition for `Animated.FlatList`'s `itemLayoutAnimation`; undefined under Reduce Motion. */
export function useListLayout() {
    const { move } = useMotion();
    return useMemo(() => movingFrom(move), [move]);
}

/** A row that fades in when added (`kind="slideUp"` also rises a few points), fades out when removed and slides when the rows around it change. */
export function AnimatedRow({ kind, style, children }: { kind?: PresenceKind; style?: StyleProp<ViewStyle>; children?: ReactNode }) {
    const layout = useListLayout();
    return (
        <EnterView kind={kind} layout={layout} style={style}>
            {children}
        </EnterView>
    );
}

/** A plain list container whose `AnimatedRow` children animate their own enter and exit while the remaining rows slide. */
export function AnimatedRows({ style, children }: { style?: StyleProp<ViewStyle>; children?: ReactNode }) {
    const { layout } = useRowMotion();
    return (
        <Animated.View layout={layout} style={style}>
            {children}
        </Animated.View>
    );
}

/** A FlatList `CellRendererComponent` that gives each cell the row enter and exit animations. */
export function AnimatedCell({ style, children, ...rest }: { style?: StyleProp<ViewStyle>; children?: ReactNode } & Record<string, unknown>) {
    const layout = useListLayout();
    return (
        <EnterView {...rest} layout={layout} style={style}>
            {children}
        </EnterView>
    );
}
