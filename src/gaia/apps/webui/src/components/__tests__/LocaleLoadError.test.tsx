// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { useAppOverlayOpen } from '../../hooks/useAppOverlayOpen';
import { useChatStore } from '../../stores/chatStore';
import { LocaleLoadError } from '../LocaleLoadError';

afterEach(() => act(() => useChatStore.getState().setFailedLocale(null)));

describe('a language that could not be loaded', () => {
    it('keeps the native browser page out of the way until Escape dismisses the error', async () => {
        const { result } = renderHook(() => useAppOverlayOpen());
        render(<LocaleLoadError />);
        expect(result.current).toBe(false);
        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(result.current).toBe(true);
        await userEvent.keyboard('{Escape}');
        expect(screen.queryByRole('alert')).toBeNull();
        expect(result.current).toBe(false);
    });

    it('is named in a notice that stays until dismissed', async () => {
        render(<LocaleLoadError />);
        expect(screen.queryByRole('alert')).toBeNull();

        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load Deutsch");

        await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(screen.queryByRole('alert')).toBeNull();
    });
});
