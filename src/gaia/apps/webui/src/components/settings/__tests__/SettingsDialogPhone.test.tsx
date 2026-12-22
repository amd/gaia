// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** On a phone the Settings list and a section take turns, instead of the list filling a third of every section (#11260). */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';

vi.mock('../../../services/api');
vi.mock('../GeneralSettings', () => ({ GeneralSettings: () => <p>general pane</p> }));
vi.mock('../ModelSettings', () => ({ ModelSettings: () => <p>model pane</p> }));
vi.mock('../PrivacySettings', () => ({ PrivacySettings: () => <p>privacy pane</p> }));

const sectionList = () => screen.queryByRole('navigation', { name: 'Settings sections' });
const allSettings = () => screen.queryByRole('button', { name: 'All settings' });

function asPhone(phone: boolean) {
    vi.stubGlobal('matchMedia', (query: string) => ({
        matches: phone && query === '(max-width: 768px)',
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
    }));
}

beforeEach(() => {
    asPhone(true);
    useChatStore.setState({ settingsSection: null, settingsJump: null, settingsList: false, lastSettingsSection: 'model' });
});

afterEach(() => {
    vi.unstubAllGlobals();
    act(() => useChatStore.getState().closeSettings());
});

describe('Settings on a phone', () => {
    it('opens on the full list, with search and a close button, and no section under it', () => {
        act(() => useChatStore.getState().openSettings());
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        expect(sectionList()).toBeInTheDocument();
        expect(screen.getByRole('searchbox', { name: 'Search settings' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Close settings' })).toBeInTheDocument();
        expect(screen.queryByText('model pane')).toBeNull();
        expect(allSettings()).toBeNull();
    });

    it('shows only the picked section, with a way back to the list', () => {
        act(() => useChatStore.getState().openSettings());
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        fireEvent.click(screen.getByRole('button', { name: 'Privacy' }));
        expect(screen.getByText('privacy pane')).toBeInTheDocument();
        expect(sectionList()).toBeNull();
        expect(allSettings()).toHaveFocus();
        expect(screen.getByRole('button', { name: 'Close settings' })).toBeInTheDocument();

        fireEvent.click(allSettings()!);
        expect(sectionList()).toBeInTheDocument();
        expect(screen.queryByText('privacy pane')).toBeNull();
        expect(screen.getByRole('button', { name: 'Privacy' })).toHaveFocus();
    });

    it('lands a link to one section on that section, not on the list', () => {
        act(() => useChatStore.getState().openSettings('privacy'));
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        expect(screen.getByText('privacy pane')).toBeInTheDocument();
        expect(sectionList()).toBeNull();
        expect(allSettings()).toBeInTheDocument();
    });

    it('opens a search result on its section', () => {
        act(() => useChatStore.getState().openSettings());
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        fireEvent.change(screen.getByRole('searchbox', { name: 'Search settings' }), { target: { value: 'local only' } });
        fireEvent.click(screen.getByRole('button', { name: /^Local only/ }));
        expect(screen.getByText('privacy pane')).toBeInTheDocument();
        expect(sectionList()).toBeNull();
    });

    it('moves through the list with the arrow keys without leaving it', () => {
        act(() => useChatStore.getState().openSettings());
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        const general = screen.getByRole('button', { name: 'General' });
        general.focus();

        fireEvent.keyDown(general, { key: 'ArrowDown' });
        expect(screen.getByRole('button', { name: 'Setup' })).toHaveFocus();
        fireEvent.keyDown(screen.getByRole('button', { name: 'Setup' }), { key: 'ArrowDown' });
        expect(screen.getByRole('button', { name: 'Agent' })).toHaveFocus();
        expect(sectionList()).toBeInTheDocument();
    });

    it('keeps the list beside the section on a wider screen', () => {
        asPhone(false);
        act(() => useChatStore.getState().openSettings());
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        expect(sectionList()).toBeInTheDocument();
        expect(screen.getByText('model pane')).toBeInTheDocument();
        expect(allSettings()).toBeNull();
    });
});
