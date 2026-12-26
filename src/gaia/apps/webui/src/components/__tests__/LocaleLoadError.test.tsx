// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { LocaleLoadError } from '../LocaleLoadError';

afterEach(() => act(() => useChatStore.getState().setFailedLocale(null)));

describe('a language that could not be loaded', () => {
    it('is named in a notice that stays until dismissed', async () => {
        render(<LocaleLoadError />);
        expect(screen.queryByRole('alert')).toBeNull();

        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load Deutsch");

        await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(screen.queryByRole('alert')).toBeNull();
    });
});
