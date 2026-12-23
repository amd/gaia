// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import Svg, { Circle, Path, Rect } from 'react-native-svg';
import { useTheme } from '../theme/ThemeProvider';
import { Text } from '../text/Text';
import type { Tone } from '../theme/tone';
import { Pulse } from './Pulse';

/** How a chat stands. Each has its own shape as well as its color, so the ring reads the same in grey. */
export type RingStatus = 'working' | 'queued' | 'needs' | 'ready' | 'failed' | 'stopped';

const DOTS = { strokeDasharray: '0.01 4.189', strokeWidth: 1.9 } as const;

export function ringColor(colors: ReturnType<typeof useTheme>['colors'], status: RingStatus): string {
    switch (status) {
        case 'working':
            return colors.accentBlue;
        case 'needs':
            return colors.accentYellow;
        case 'ready':
            return colors.accentGreen;
        case 'failed':
            return colors.danger;
        default:
            return colors.textMuted;
    }
}

export function ringTone(status: RingStatus): Tone {
    return status === 'working' ? 'info' : status === 'needs' ? 'warning' : status === 'ready' ? 'success' : status === 'failed' ? 'danger' : 'muted';
}

/** A status as a ring, the web's StatusRing. Decoration: the word beside it or the row's label says it. */
export function StatusRing({ status, size = 16 }: { status: RingStatus; size?: number }) {
    const { colors } = useTheme();
    const c = ringColor(colors, status);
    const ring = { stroke: c, strokeWidth: 1.6, fill: 'none', strokeLinecap: 'round', strokeLinejoin: 'round' } as const;
    let shape;
    switch (status) {
        case 'working':
        case 'queued':
            shape = <Circle cx={10} cy={10} r={8} {...ring} {...DOTS} />;
            break;
        case 'needs':
            shape = (
                <>
                    <Circle cx={10} cy={10} r={8} {...ring} opacity={0.35} />
                    <Path d="M10 2a8 8 0 1 1-8 8" {...ring} />
                    <Circle cx={10} cy={10} r={1.6} fill={c} />
                </>
            );
            break;
        case 'ready':
            shape = (
                <>
                    <Circle cx={10} cy={10} r={8} {...ring} />
                    <Path d="m6.9 10.3 2.2 2.2 4-4.6" {...ring} />
                </>
            );
            break;
        case 'failed':
            shape = (
                <>
                    <Circle cx={10} cy={10} r={8} {...ring} />
                    <Path d="M10 6.2v4.3M10 13.7v.01" {...ring} />
                </>
            );
            break;
        case 'stopped':
            shape = (
                <>
                    <Circle cx={10} cy={10} r={8} {...ring} />
                    <Rect x={7.6} y={7.6} width={4.8} height={4.8} rx={0.8} fill={c} />
                </>
            );
            break;
    }
    const svg = (
        <Svg width={size} height={size} viewBox="0 0 20 20" testID={`status-ring-${status}`}>
            {shape}
        </Svg>
    );
    return status === 'working' ? <Pulse>{svg}</Pulse> : svg;
}

/** A status word in its color, e.g. "Working". */
export function StatusWord({ status, word }: { status: RingStatus; word: string }) {
    return (
        <Text role="caption" tone={ringTone(status)} numberOfLines={1}>
            {word}
        </Text>
    );
}
