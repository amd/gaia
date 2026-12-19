// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useThemeStore } from '../../stores/themeStore';
import { ThemeWallpaper } from '../ThemeWallpaper';

vi.mock('../../services/api', async (importOriginal) => {
    const mod = await importOriginal<typeof import('../../services/api')>();
    return {
        ...mod,
        fetchThemeAssetBlob: vi.fn(),
    };
});

const mocked = vi.mocked(api);

beforeEach(() => {
    URL.createObjectURL = vi.fn(() => 'blob:wallpaper-1');
    URL.revokeObjectURL = vi.fn();
    useThemeStore.setState({
        themes: [
            {
                id: 'forest-pack',
                label: 'Forest Pack',
                mode: 'dark',
                seeds: { background: '#102018', primary: '#58B37C' },
                swatch: ['#102018', '#58B37C', '#ECF3EE'],
                wallpapers: {
                    home: { src: 'assets/home.svg', opacity: 0.7, rendering: 'pixelated' },
                    chat: { src: 'assets/chat.png', opacity: 0.25, rendering: 'auto' },
                },
                warnings: [],
            },
        ],
        invalid: {},
        themesDir: '/mock/themes',
        loaded: true,
        loading: false,
        error: null,
        revision: 1,
    });
    useChatStore.getState().setThemePreference('dark');
    useChatStore.getState().setPalette('theme:forest-pack');
    mocked.fetchThemeAssetBlob.mockResolvedValue(new Blob(['<svg/>'], { type: 'image/svg+xml' }));
});

afterEach(() => {
    vi.clearAllMocks();
    useThemeStore.getState().reset();
    useChatStore.getState().setPalette('default');
});

describe('ThemeWallpaper', () => {
    it('loads an authenticated blob URL, reports loaded, and revokes on unmount', async () => {
        const onLoadedChange = vi.fn();
        const { container, unmount } = render(<ThemeWallpaper surface="home" onLoadedChange={onLoadedChange} />);

        await waitFor(() => {
            expect(container.querySelector('img')).toHaveAttribute('src', 'blob:wallpaper-1');
        });
        const img = container.querySelector('img') as HTMLImageElement;
        expect(img.style.opacity).toBe('0.7');
        expect(img.style.imageRendering).toBe('pixelated');

        fireEvent.load(img);
        expect(onLoadedChange).toHaveBeenCalledWith(true);

        unmount();
        expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:wallpaper-1');
    });

    it('renders nothing and reports false when fetching the wallpaper fails', async () => {
        mocked.fetchThemeAssetBlob.mockRejectedValueOnce(new Error('404'));
        const onLoadedChange = vi.fn();
        const { container } = render(<ThemeWallpaper surface="chat" onLoadedChange={onLoadedChange} />);

        await waitFor(() => {
            expect(onLoadedChange).toHaveBeenCalledWith(false);
        });
        expect(container.querySelector('img')).toBeNull();
    });
});
