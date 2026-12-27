// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCloseNote } from '../closeNote';

const withTray = (getConfig: () => Promise<unknown>) => {
    window.gaiaAPI = { tray: { getConfig } } as never;
};
const config = (minimizeToTray: boolean) => () => Promise.resolve({ tray: { minimizeToTray }, host: { available: true, reason: null } });

afterEach(() => {
    delete window.gaiaAPI;
});

describe('what closing GAIA does to a download', () => {
    it('is a tab to close in a browser', () => {
        expect(renderHook(() => useCloseNote()).result.current).toBe('setup.download.closeTab');
    });

    it.each([[true, 'setup.download.closeHides'], [false, 'setup.download.closeQuits']] as const)('follows the desktop setting (keep running: %s)', async (keeps, note) => {
        withTray(config(keeps));
        const { result } = renderHook(() => useCloseNote());
        await waitFor(() => expect(result.current).toBe(note));
    });

    it('promises nothing about the window when the setting cannot be read', async () => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        withTray(() => Promise.reject(new Error('no tray')));
        const { result } = renderHook(() => useCloseNote());
        await waitFor(() => expect(warn).toHaveBeenCalled());
        expect(result.current).toBe('setup.download.closeUnknown');
        warn.mockRestore();
    });
});
