// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Settings search finds a setting by name and opens the section it lives in. */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';

vi.mock('../../../services/api');
vi.mock('../GeneralSettings', () => ({ GeneralSettings: () => <p>general pane</p> }));
vi.mock('../PrivacySettings', () => ({ PrivacySettings: () => <p>privacy pane</p> }));
vi.mock('../PermissionsSettings', () => ({ PermissionsSettings: () => <p>permissions pane</p> }));

const box = () => screen.getByRole('searchbox', { name: 'Search settings' });
const type = (text: string) => fireEvent.change(box(), { target: { value: text } });

beforeEach(() => {
    useChatStore.setState({ settingsSection: 'general', settingsJump: null });
});

describe('Settings search', () => {
    it('finds a setting by name and opens its section on that setting', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        type('local only');

        expect(screen.queryByRole('button', { name: 'General' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: /^Local only/ }));

        const state = useChatStore.getState();
        expect(state.settingsSection).toBe('privacy');
        expect(state.settingsJump?.target).toBe('[data-settings-target="local-only"]');
        expect(state.settingsJump?.from).toBeUndefined();
        expect(screen.getByText('privacy pane')).toBeInTheDocument();
        expect(box()).toHaveValue('');
        expect(screen.getByRole('button', { name: 'Safety and privacy' })).toHaveAttribute('aria-current', 'page');
    });

    it('matches a section by name, in any letter case, with extra spaces', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        type('  PERMISS  ');

        const names = screen.getAllByRole('button').map((b) => b.textContent);
        expect(names).toContain('PermissionsSafety and privacy');
        expect(names).toContain('Start new chats in full accessSafety and privacy · Permissions');
        fireEvent.click(screen.getByRole('button', { name: /^Permissions/ }));
        expect(screen.getByText('permissions pane')).toBeInTheDocument();
    });

    it('says so when nothing matches, and treats the text as text', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        for (const text of ['zzzz', '.*', '[', '<zz>qq</zz>', '\\', 'a'.repeat(5000)]) {
            type(text);
            expect(screen.getByRole('status').textContent).toContain(text);
            expect(screen.queryByRole('button', { name: 'General' })).toBeNull();
        }
    });

    it('shows every section again for an empty or blank search', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        type('zzzz');
        type('   ');
        expect(screen.getByRole('button', { name: 'General' })).toBeInTheDocument();
        expect(screen.queryByRole('status')).toBeNull();
    });

    it('Escape clears the search first and leaves Settings open', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        type('local');
        const notCancelled = fireEvent.keyDown(box(), { key: 'Escape' });

        expect(notCancelled).toBe(false);
        expect(box()).toHaveValue('');
        expect(useChatStore.getState().settingsSection).toBe('general');
    });

    it('typing keys do not change the section', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        for (const key of ['ArrowDown', 'ArrowUp', 'Home', 'End']) fireEvent.keyDown(box(), { key });
        expect(useChatStore.getState().settingsSection).toBe('general');

        type('local');
        fireEvent.keyDown(screen.getByRole('button', { name: /^Local only/ }), { key: 'ArrowDown' });
        expect(useChatStore.getState().settingsSection).toBe('general');
    });

    it('starts empty the next time Settings opens', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        type('local');
        fireEvent.click(screen.getByRole('button', { name: 'Close settings' }));
        fireEvent.click(document.body);
        useChatStore.getState().openSettings('general');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.getAllByRole('searchbox').every((el) => (el as HTMLInputElement).value === '')).toBe(true);
    });
});
