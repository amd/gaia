// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import { useThemeStore } from '../../../stores/themeStore';
import type { CustomTheme } from '../../../types';
import { CustomThemesSection } from '../CustomThemesSection';

vi.mock('../../../services/api', async (importOriginal) => {
    const mod = await importOriginal<typeof import('../../../services/api')>();
    return {
        ...mod,
        listThemes: vi.fn(),
        removeTheme: vi.fn(),
        previewThemeLink: vi.fn(),
        addThemesFromLink: vi.fn(),
        exportThemeZip: vi.fn(),
    };
});

const mocked = vi.mocked(api);

const OREGON_DARK: CustomTheme = {
    id: 'oregon-dark',
    label: 'Oregon',
    mode: 'dark',
    seeds: { background: '#102018', foreground: '#ECF3EE', primary: '#58B37C' },
    swatch: ['#102018', '#58B37C', '#ECF3EE'],
    wallpapers: { home: { src: 'assets/pine.svg', opacity: 0.6, rendering: 'auto' } },
    warnings: [],
};

beforeEach(() => {
    useThemeStore.getState().reset();
    useChatStore.getState().setPalette('default');
    useChatStore.getState().setThemePreference('light');
    mocked.listThemes.mockResolvedValue({
        themes: [OREGON_DARK],
        invalid: { broken: 'Could not parse theme JSON' },
        themes_dir: '/mock/themes',
    });
    mocked.removeTheme.mockResolvedValue({ removed: 'oregon-dark' });
    mocked.previewThemeLink.mockResolvedValue({
        link: 'https://example.com/states.zip',
        source: 'https://example.com/states.zip',
        pin: 'sha256:' + 'a'.repeat(64),
        themes: [
            {
                id: 'maine',
                label: 'Maine',
                mode: 'dark',
                swatch: ['#101920', '#6AA9D8', '#E6EEF5'],
                has_wallpapers: true,
                installed: false,
            },
        ],
    });
    mocked.addThemesFromLink.mockResolvedValue({
        added: [{ id: 'maine', label: 'Maine', updated: false, path: '/mock/themes/maine' }],
        failed: {},
    });
});

afterEach(() => {
    vi.clearAllMocks();
    useThemeStore.getState().reset();
    useChatStore.getState().setPalette('default');
    localStorage.clear();
});

describe('CustomThemesSection', () => {
    it('lists installed themes, applies tokens, switches mode when unpaired, and shows invalid folders', async () => {
        const onUseSkill = vi.fn();
        render(<CustomThemesSection onUseSkill={onUseSkill} />);

        const pick = await screen.findByRole('radio', { name: /Oregon/ });
        expect(screen.getByText(/broken: Could not parse theme JSON/)).toBeInTheDocument();

        fireEvent.click(pick);
        expect(useChatStore.getState().palette).toBe('theme:oregon-dark');
        expect(useChatStore.getState().theme).toBe('dark');
        expect(document.documentElement.dataset.palette).toBe('theme:oregon-dark');

        fireEvent.click(screen.getByRole('button', { name: /Create a theme/ }));
        expect(onUseSkill).toHaveBeenCalledWith('themes');
    });

    it('removes an active custom theme after confirmation and resets palette to default', async () => {
        render(<CustomThemesSection />);
        const pick = await screen.findByRole('radio', { name: /Oregon/ });
        fireEvent.click(pick);
        expect(useChatStore.getState().palette).toBe('theme:oregon-dark');

        mocked.listThemes.mockResolvedValueOnce({ themes: [], invalid: {}, themes_dir: '/mock/themes' });
        fireEvent.click(screen.getByRole('button', { name: 'Remove Oregon' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));

        await waitFor(() => {
            expect(mocked.removeTheme).toHaveBeenCalledWith('oregon-dark');
            expect(useChatStore.getState().palette).toBe('default');
        });
    });

    it('previews and installs a theme from a pasted link using the returned pin', async () => {
        render(<CustomThemesSection />);
        await screen.findByRole('radio', { name: /Oregon/ });

        fireEvent.change(screen.getByLabelText('Install from a link'), {
            target: { value: 'https://example.com/states.zip' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Preview' }));

        const checkbox = await screen.findByRole('checkbox', { name: /Maine/ });
        expect(checkbox).toBeChecked();

        fireEvent.click(screen.getByRole('button', { name: 'Add 1' }));
        await waitFor(() => {
            expect(mocked.addThemesFromLink).toHaveBeenCalledWith(
                'https://example.com/states.zip',
                ['maine'],
                'sha256:' + 'a'.repeat(64),
                true,
            );
        });
    });
});
