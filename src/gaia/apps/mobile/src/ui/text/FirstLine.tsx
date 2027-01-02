// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';
import { useWindowDimensions, View } from 'react-native';
import { useDirection } from '@/i18n/useT';
import { useTheme } from '../theme/ThemeProvider';
import type { TypeRole } from '../tokens/type';
import { lineHeightOf, maxScaleFor } from './Text';

export interface FirstLineProps {
    /** The role of the text the icon sits beside. */
    role?: TypeRole;
    /** Space above that text inside its own box (its column's top padding), so the icon drops by the same amount. */
    inset?: number;
    /** The cap the text beside the icon scales to (its `maxScale`), so the icon follows that text's real first line. */
    maxScale?: number;
    /** The text beside the icon is `compact`, so it stops at the compact cap. */
    compact?: boolean;
    /** The mark's height when it can be taller than the line, so it overflows the line evenly instead of pushing the text down. */
    markHeight?: number;
    children: ReactNode;
}

/**
 * Holds an icon, radio, chevron or status dot beside text that may wrap, centered on the text's
 * first line at every text size. It works on either side of the text, so it serves leading and
 * trailing marks alike. The row around it aligns to `start`; never center a mark on the whole block.
 */
export function FirstLine({ role = 'body', inset = 0, maxScale, compact, markHeight, children }: FirstLineProps) {
    const { fontScale } = useWindowDimensions();
    const { type } = useTheme();
    const rtl = useDirection() === 'rtl';
    const scale = Math.min(fontScale, maxScale ?? maxScaleFor(role, compact) ?? fontScale);
    const line = lineHeightOf(type[role], role, rtl) * scale;
    const overflow = markHeight !== undefined && markHeight > line ? (markHeight - line) / 2 : 0;
    return (
        <View testID="first-line" style={{ minHeight: line, marginTop: inset, justifyContent: 'center', alignItems: 'center' }}>
            {overflow ? <View style={{ marginVertical: -overflow }}>{children}</View> : children}
        </View>
    );
}
