// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react-native';
import { Platform } from 'react-native';

import { ThemeProvider, useTheme } from '../theme/ThemeProvider';
import { ChatIcon, hueColor } from './ChatIcon';
import { StatusRing, StatusWord, ringTone } from './StatusRing';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

describeNative('StatusRing and ChatIcon', () => {
    it('gives each status its own shape and tone', async () => {
        await render(
            <ThemeProvider>
                {(['working', 'queued', 'needs', 'ready', 'failed', 'stopped'] as const).map((s) => (
                    <StatusRing key={s} status={s} />
                ))}
                <StatusWord status="needs" word="Has a question" />
            </ThemeProvider>,
        );
        for (const s of ['working', 'queued', 'needs', 'ready', 'failed', 'stopped']) expect(screen.getByTestId(`status-ring-${s}`)).toBeTruthy();
        expect(screen.getByText('Has a question')).toBeTruthy();
        expect([ringTone('working'), ringTone('needs'), ringTone('ready'), ringTone('failed'), ringTone('queued')]).toEqual(['info', 'warning', 'success', 'danger', 'muted']);
    });

    it('draws a known icon, and the neutral one for no name, without throwing', async () => {
        await render(
            <ThemeProvider>
                <ChatIcon name="code" hue="violet" />
                <ChatIcon />
            </ThemeProvider>,
        );
    });

    it('colors each hue from the theme tokens and the neutral one as muted text', async () => {
        let colors!: ReturnType<typeof useTheme>['colors'];
        function Probe() {
            colors = useTheme().colors;
            return null;
        }
        await render(<ThemeProvider><Probe /></ThemeProvider>);
        expect(hueColor(colors, 'teal')).toBe(colors.hueTeal);
        expect(hueColor(colors, 'neutral')).toBe(colors.textMuted);
    });
});
