// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Settings nav marks one section: focus follows the tab you pick (#5260). */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';

vi.mock('../../../services/api');
vi.mock('../GeneralSettings', () => ({ GeneralSettings: () => <p>general pane</p> }));
vi.mock('../FeatureSettings', () => ({ FeatureSettings: () => <p>features pane</p> }));
vi.mock('../BrowserSettings', () => ({ BrowserSettings: () => <h2 className="settings-pane-title">Browser</h2> }));
vi.mock('../AgentSettings', () => ({ AgentSettings: () => <p>agent pane</p> }));
vi.mock('../AboutSettings', () => ({ AboutSettings: () => <p>about pane</p> }));
vi.mock('../PermissionsSettings', () => ({ PermissionsSettings: () => <p>permissions pane</p> }));
vi.mock('../ModelSettings', () => ({ ModelSettings: () => <p>model pane</p> }));
vi.mock('../PrivacySettings', () => ({ PrivacySettings: () => <p>privacy pane</p> }));

beforeEach(() => {
    useChatStore.setState({ settingsSection: 'general', settingsJump: null });
});

describe('SettingsDialog nav', () => {
    it('moves focus to the tab you pick, so only one looks selected', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        const general = screen.getByRole('button', { name: 'General' });
        expect(general).toHaveFocus();

        const models = screen.getByRole('button', { name: 'Models' });
        fireEvent.click(models);

        expect(models).toHaveFocus();
        expect(models).toHaveAttribute('aria-current', 'page');
        expect(general).not.toHaveAttribute('aria-current');
        expect(screen.getByText('agent pane')).toBeInTheDocument();
    });

    it('opens every tab at its top, not where the last tab was scrolled to', () => {
        const { container } = render(<SettingsDialog onUseSkill={vi.fn()} />);
        const pane = container.ownerDocument.querySelector('.settings-scroll') as HTMLElement;
        pane.scrollTop = 900;

        fireEvent.click(screen.getByRole('button', { name: 'Models' }));

        expect(pane.scrollTop).toBe(0);
    });

    it('is one Tab stop, and the arrow keys move through it', () => {
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        const general = screen.getByRole('button', { name: 'General' });
        const models = screen.getByRole('button', { name: 'Models' });
        expect(general).toHaveAttribute('tabindex', '0');
        expect(models).toHaveAttribute('tabindex', '-1');

        fireEvent.keyDown(general, { key: 'ArrowDown' });
        expect(models).toHaveFocus();
        expect(models).toHaveAttribute('aria-current', 'page');
        expect(models).toHaveAttribute('tabindex', '0');

        fireEvent.keyDown(models, { key: 'End' });
        expect(screen.getByRole('button', { name: 'Advanced' })).toHaveFocus();
        fireEvent.keyDown(screen.getByRole('button', { name: 'Advanced' }), { key: 'ArrowDown' });
        expect(general).toHaveFocus();
    });

    it('keeps the menu entry of a page one step down marked, and offers the way back to the row', () => {
        useChatStore.setState({ settingsSection: 'agent', settingsJump: null });
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: /^Model provider/ }));

        expect(screen.getByText('model pane')).toBeInTheDocument();
        expect(screen.queryByText('agent pane')).toBeNull();
        expect(screen.getByRole('button', { name: 'Models' })).toHaveAttribute('aria-current', 'page');

        fireEvent.click(screen.getByRole('button', { name: 'Back to Models' }));
        expect(screen.getByText('agent pane')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Model provider/ })).toHaveFocus();
    });

    it('shows a group\'s sections together, and an old link to the second one still opens it', () => {
        useChatStore.getState().openSettings('about');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.getByText('general pane')).toBeInTheDocument();
        expect(screen.getByText('about pane')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'General' })).toHaveAttribute('aria-current', 'page');
        expect(useChatStore.getState().settingsSection).toBe('about');
    });
});

describe('Browser settings', () => {
    afterEach(() => { vi.unstubAllGlobals(); });

    it('leaves the Browser row out of Abilities without a browser pane', () => {
        useChatStore.getState().openSettings('features');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.getByText('features pane')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Browser/ })).toBeNull();
    });

    it('opens Abilities for an old Browser link without a browser pane', () => {
        useChatStore.getState().jumpToSetting({ section: 'browser', target: '.settings-pane-title' });
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Abilities' })).toHaveAttribute('aria-current', 'page');
        expect(screen.getByText('features pane')).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: 'Browser' })).toBeNull();
        expect(screen.queryByRole('button', { name: 'Back to Abilities' })).toBeNull();
    });

    it('keeps the desktop Browser row and its way back to Abilities', () => {
        vi.stubGlobal('gaiaBrowserPane', {});
        useChatStore.getState().openSettings('features');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: /^Browser/ }));
        expect(screen.getByRole('heading', { name: 'Browser' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Back to Abilities' }));
        expect(screen.getByRole('button', { name: /^Browser/ })).toHaveFocus();
    });
});

describe('Quit GAIA', () => {
    const quit = vi.fn(async () => {});
    const inApp = (titleBar: 'mac' | 'overlay' | 'native') => {
        window.gaiaWindow = { titleBar, setColors: vi.fn(async () => true), quit };
    };
    afterEach(() => {
        delete window.gaiaWindow;
        quit.mockClear();
    });

    it.each(['native', 'overlay'] as const)('quits the desktop app from the foot of the list (%s)', (titleBar) => {
        inApp(titleBar);
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Quit GAIA' }));
        expect(quit).toHaveBeenCalledOnce();
    });

    it('is not a page: the arrow keys leave it and the open page alone', () => {
        inApp('native');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        const button = screen.getByRole('button', { name: 'Quit GAIA' });
        button.focus();
        const page = document.querySelector('.settings-pane-title')?.textContent;
        fireEvent.keyDown(button, { key: 'ArrowDown' });
        expect(button).toHaveFocus();
        expect(document.querySelector('.settings-pane-title')?.textContent).toBe(page);
    });

    it('is left out in a browser, and on macOS, whose menu bar has it', () => {
        const { unmount } = render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.queryByRole('button', { name: 'Quit GAIA' })).toBeNull();
        unmount();
        inApp('mac');
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        expect(screen.queryByRole('button', { name: 'Quit GAIA' })).toBeNull();
    });
});
