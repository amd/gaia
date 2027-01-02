// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useTheme, type Theme } from '../theme/ThemeProvider';
import { CHAT_ICONS, chatHue, chatIconName, type ChatHue } from './chatIcons';

const HUE_COLOR: Record<Exclude<ChatHue, 'neutral'>, 'hueSky' | 'hueViolet' | 'hueTeal' | 'hueMoss' | 'hueCoral' | 'hueRose'> = {
    sky: 'hueSky',
    violet: 'hueViolet',
    teal: 'hueTeal',
    moss: 'hueMoss',
    coral: 'hueCoral',
    rose: 'hueRose',
};

export function hueColor(colors: Theme['colors'], hue: ChatHue): string {
    return hue === 'neutral' ? colors.textMuted : colors[HUE_COLOR[hue]];
}

/** A chat's icon: outline in its hue over a faint fill of the same hue. Decoration; the title names the chat. */
export function ChatIcon({ name, hue, size = 16 }: { name?: string; hue?: string; size?: number }) {
    const { colors } = useTheme();
    const icon = chatIconName(name);
    const Glyph = CHAT_ICONS[icon].icon;
    const color = hueColor(colors, chatHue(hue, icon));
    return <Glyph size={size} color={color} fill={`${color}1F`} accessible={false} importantForAccessibility="no-hide-descendants" />;
}
