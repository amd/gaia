// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings is modal: Tab must not reach the page behind it, such as the sidebar resize handle. */

import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LocaleNotices } from '../../LocaleLoadError';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';

vi.mock('../../../services/api');
vi.mock('../GeneralSettings', () => ({
    GeneralSettings: () => <button type="button">Last in pane</button>,
}));

vi.mock('../AboutSettings', () => ({ AboutSettings: () => null }));

beforeEach(() => {
    useChatStore.setState({ settingsSection: 'general', failedLocale: null });
});

describe('SettingsDialog focus', () => {
    it('keeps the language error reachable with Tab until it is dismissed', async () => {
        const user = userEvent.setup();
        render(
            <LocaleNotices>
                <SettingsDialog onUseSkill={vi.fn()} />
            </LocaleNotices>,
        );
        const last = screen.getByRole('button', { name: 'Last in pane' });
        last.focus();
        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load Deutsch");
        await user.tab();
        expect(screen.getByRole('button', { name: 'Dismiss' })).toHaveFocus();
        await user.keyboard('{Enter}');
        expect(screen.queryByRole('alert')).toBeNull();
        await user.tab();
        expect(screen.getByRole('searchbox', { name: 'Search settings' })).toHaveFocus();
    });

    it('dismisses the language error before closing Settings on Escape', async () => {
        const user = userEvent.setup();
        render(
            <LocaleNotices>
                <SettingsDialog onUseSkill={vi.fn()} />
            </LocaleNotices>,
        );
        act(() => useChatStore.getState().setFailedLocale('de'));
        await user.keyboard('{Escape}');
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.getByRole('dialog')).toBeInTheDocument();
        await user.keyboard('{Escape}');
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('keeps one notice when Settings closes before dismissal', async () => {
        render(
            <LocaleNotices>
                <SettingsDialog onUseSkill={vi.fn()} />
            </LocaleNotices>,
        );
        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(screen.getByRole('dialog')).toContainElement(screen.getByRole('alert'));
        act(() => useChatStore.getState().closeSettings());
        expect(screen.queryByRole('dialog')).toBeNull();
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load Deutsch");
        await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('shows a failure during setup even if a shortcut requested Settings', async () => {
        // Setup does not mount the dialog until it returns to the chat.
        render(<LocaleNotices><main /></LocaleNotices>);
        act(() => useChatStore.getState().setFailedLocale('de'));
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load Deutsch");
        await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('wraps Tab from the last control back to the first, never to the page behind', async () => {
        const user = userEvent.setup();
        render(
            <>
                <SettingsDialog onUseSkill={vi.fn()} />
                <div role="separator" tabIndex={0} aria-label="Resize sidebar" />
            </>,
        );
        const first = screen.getByRole('searchbox', { name: 'Search settings' });
        const last = screen.getByRole('button', { name: 'Last in pane' });
        last.focus();

        await user.tab();
        expect(first).toHaveFocus();

        await user.tab({ shift: true });
        expect(last).toHaveFocus();
    });
});
