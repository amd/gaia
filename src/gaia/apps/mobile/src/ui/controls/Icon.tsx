// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { LucideIcon } from 'lucide-react-native';
import { useDirection } from '@/i18n/useT';
import { useTheme } from '../theme/ThemeProvider';
import { a11yVisibility } from '../theme/a11y';
import { toneColor, type Tone } from '../theme/tone';

const SIZES = { sm: 16, md: 20, lg: 24, xl: 40 } as const;

// Icons that point along the reading direction mirror in right-to-left text (as in index.css).
const DIRECTIONAL = new Set([
    'ChevronRight',
    'ChevronLeft',
    'ArrowRight',
    'ArrowLeft',
    'CornerDownRight',
    'PanelLeftClose',
    'PanelLeftOpen',
]);

export interface IconProps {
    icon: LucideIcon;
    size?: keyof typeof SIZES;
    tone?: Tone;
    /** A color that replaces the tone's, e.g. a place hue. */
    color?: string;
    label?: string;
    /** Points the way it is drawn, in every language (a left-to-right path). */
    fixed?: boolean;
}

export function Icon({ icon: Glyph, size = 'md', tone = 'secondary', color, label, fixed }: IconProps) {
    const { colors } = useTheme();
    const rtl = useDirection() === 'rtl';
    const mirror = rtl && !fixed && DIRECTIONAL.has(Glyph.displayName ?? '');
    const px = SIZES[size];
    return (
        <Glyph
            size={px}
            color={color ?? toneColor(colors, tone)}
            accessibilityLabel={label}
            {...a11yVisibility({ accessible: !!label, importantForAccessibility: label ? 'yes' : 'no-hide-descendants' })}
            style={mirror ? { transform: [{ scaleX: -1 }] } : undefined}
        />
    );
}
