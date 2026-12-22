// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** At phone width the section list and a section take turns, so the menu never sits above the settings (#11260). */

import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';
import { stubWindowWidth } from '../../session-panel/__tests__/testUtils';

vi.mock('../../../services/api');
vi.mock('../GeneralSettings', () => ({ GeneralSettings: () => <p>general pane</p> }));
vi.mock('../AgentSettings', () => ({ AgentSettings: () => <p>agent pane</p> }));
vi.mock('../AboutSettings', () => ({ AboutSettings: () => <p>about pane</p> }));
vi.mock('../PermissionsSettings', () => ({ PermissionsSettings: () => <p>permissions pane</p> }));
vi.mock('../AdvancedSettings', () => ({ AdvancedSettings: () => <p>advanced pane</p> }));
vi.mock('../DeveloperSettings', () => ({ DeveloperSettings: () => <p>developer pane</p> }));
vi.mock('../SetupSettings', () => ({ SetupSettings: () => <p>setup pane</p> }));
vi.mock('../ImageSettings', () => ({
    ImageSettings: () => (
        <button type="button" onClick={() => useChatStore.getState().openSettings('model')}>Choose a chat model</button>
    ),
}));
vi.mock('../ModelSettings', () => ({ ModelSettings: () => <><p>model pane</p><button id="ctx" type="button">Context</button></> }));
vi.mock('../PrivacySettings', () => ({
    PrivacySettings: () => <><p>privacy pane</p><input data-settings-target="local-only" aria-label="Local only" /></>,
}));

const store = () => useChatStore.getState();
const list = () => screen.queryByRole('navigation', { name: 'Settings sections' });
const row = (name: string) => screen.getByRole('button', { name });
const back = (to = 'Settings') => screen.getByRole('button', { name: `Back to ${to}` });
const show = () => render(<SettingsDialog onUseSkill={vi.fn()} />);

beforeEach(() => {
    stubWindowWidth(true);
    useChatStore.setState({ settingsSection: null, settingsJump: null, lastSettingsSection: 'general' });
});
afterEach(() => { Reflect.deleteProperty(window, 'matchMedia'); });

describe('Settings at phone width', () => {
    it('opens on the list alone, without opening the keyboard for the search box', () => {
        store().openSettings();
        show();
        expect(list()).toBeInTheDocument();
        expect(screen.queryByText('general pane')).toBeNull();
        expect(screen.getByRole('heading', { name: 'Settings' })).toHaveFocus();
        expect(row('Close settings')).toBeInTheDocument();
        // Nothing is open yet, so no row is marked as the current page.
        expect(row('General')).not.toHaveAttribute('aria-current');
    });

    it('shows a picked section alone, and Back returns to the row it came from', async () => {
        const user = userEvent.setup();
        store().openSettings();
        show();
        await user.click(row('Safety and privacy'));

        expect(list()).toBeNull();
        expect(screen.getByRole('region', { name: 'Safety and privacy' })).toContainElement(screen.getByText('privacy pane'));
        expect(back()).toHaveFocus();
        expect(row('Close settings')).toBeInTheDocument();

        await user.click(back());
        expect(screen.queryByText('privacy pane')).toBeNull();
        expect(row('Safety and privacy')).toHaveFocus();
    });

    it('lands a link straight on its section, with its group and then the list on the way back', () => {
        store().openSettings('model');
        show();
        expect(screen.getByText('model pane')).toBeInTheDocument();
        expect(list()).toBeNull();
        expect(back('Models')).toHaveFocus();
        fireEvent.click(back('Models'));
        expect(screen.getByText('agent pane')).toBeInTheDocument();
        fireEvent.click(back());
        expect(row('Models')).toHaveFocus();
    });

    it('lands a jump on its setting; Back retraces it, then its group, then the list', () => {
        store().openSettings('setup');
        show();
        act(() => store().jumpToSetting({ section: 'model', target: '#ctx', from: 'setup' }));
        expect(row('Context')).toHaveFocus();

        fireEvent.click(back('Setup'));
        expect(screen.getByText('setup pane')).toBeInTheDocument();
        fireEvent.click(back('Models'));
        expect(row('What setup chose What GAIA found on this PC, and setup again')).toHaveFocus();
        fireEvent.click(back());
        expect(row('Models')).toHaveFocus();
    });

    it('finds a setting from the list and lands on it', () => {
        store().openSettings();
        show();
        fireEvent.change(screen.getByRole('searchbox', { name: 'Search settings' }), { target: { value: 'local only' } });
        fireEvent.click(screen.getByRole('button', { name: /^Local only/ }));

        expect(screen.getByLabelText('Local only')).toHaveFocus();
        expect(list()).toBeNull();
        fireEvent.click(back());
        expect(screen.getByRole('searchbox')).toHaveValue('');
        expect(row('Safety and privacy')).toHaveFocus();
    });

    it('moves through the list with the arrow keys without opening each section', () => {
        store().openSettings();
        show();
        act(() => row('General').focus());
        fireEvent.keyDown(row('General'), { key: 'ArrowDown' });
        expect(row('Models')).toHaveFocus();
        fireEvent.keyDown(row('Models'), { key: 'End' });
        expect(row('Advanced')).toHaveFocus();
        fireEvent.keyDown(row('Advanced'), { key: 'ArrowDown' });
        expect(row('General')).toHaveFocus();
        expect(list()).toBeInTheDocument();
        fireEvent.keyDown(row('General'), { key: 'ArrowDown' });
        expect(store().settingsSection).toBe('general');
    });

    it('keeps focus inside when one section opens another', async () => {
        const user = userEvent.setup();
        store().openSettings('images');
        show();
        await user.click(row('Choose a chat model'));
        expect(screen.getByText('model pane')).toBeInTheDocument();
        expect(back('Models')).toHaveFocus();
    });
});

describe('Settings at desktop width', () => {
    it('keeps the list beside the section', () => {
        stubWindowWidth(false);
        store().openSettings();
        show();
        expect(list()).toBeInTheDocument();
        expect(screen.getByText('general pane')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Back to/ })).toBeNull();
        expect(row('General')).toHaveFocus();
    });
});
