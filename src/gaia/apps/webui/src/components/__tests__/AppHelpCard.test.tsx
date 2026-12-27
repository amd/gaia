// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The card the app_help tool sends: controls and ways into the app, drawn from ids alone.

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as memoryApi from '../../services/memoryApi';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import { useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import { RenderCard } from '../render/RenderCard';
import { useMemorySwitch } from '../render/AppHelpCard';

vi.mock('../../services/memoryApi');

const mocked = vi.mocked(memoryApi);
const initial = useChatStore.getState();
const memoryInitial = useMemorySwitch.getState();

const SETTINGS = { memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false };

const show = (...items: Array<Record<string, string>>) =>
    render(<RenderCard render="app_help" data={{ kind: 'app_help', items, success: true, status: 'ok' }} />);

const button = (name: string) =>
    screen.getAllByRole('button').find((b) => stripIsolates(b.textContent ?? '').trim() === name);

beforeEach(() => {
    vi.clearAllMocks();
    useMemorySwitch.setState(memoryInitial, true);
    mocked.getMemorySettings.mockResolvedValue(SETTINGS);
});

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    act(() => useChatStore.setState(initial, true));
});

describe('the memory switch', () => {
    it('shows the value the server has and saves the opposite on click', async () => {
        mocked.updateMemorySettings.mockResolvedValue({ ...SETTINGS, memory_enabled: false });
        show({ setting: 'memory' });
        const toggle = screen.getByRole('switch', { name: 'Remember across chats' });
        expect(toggle).toBeDisabled();
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(mocked.getMemorySettings).toHaveBeenCalledTimes(1);
        expect(toggle).toBeChecked();

        fireEvent.click(toggle);
        await waitFor(() => expect(toggle).not.toBeChecked());
        expect(mocked.updateMemorySettings).toHaveBeenCalledWith({ memory_enabled: false });
        expect(Object.keys(mocked.updateMemorySettings.mock.calls[0][0])).toEqual(['memory_enabled']);
    });

    it('stays at the confirmed value and says why when saving fails', async () => {
        mocked.updateMemorySettings.mockRejectedValue(new Error('Memory store is locked'));
        show({ setting: 'memory' });
        const toggle = screen.getByRole('switch', { name: 'Remember across chats' });
        await waitFor(() => expect(toggle).toBeEnabled());

        fireEvent.click(toggle);
        expect(await screen.findByRole('alert')).toHaveTextContent("The setting wasn't changed: Memory store is locked");
        expect(toggle).toBeChecked();
        expect(toggle).toBeEnabled();
    });

    it('stays off and says why when the setting cannot be read', async () => {
        mocked.getMemorySettings.mockRejectedValue(new Error('Server not reachable'));
        show({ setting: 'memory' });
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't read this setting: Server not reachable");
        const toggle = screen.getByRole('switch', { name: 'Remember across chats' });
        expect(toggle).toBeDisabled();
        expect(toggle).not.toBeChecked();
    });

    it('reads the setting again when Retry is pressed', async () => {
        mocked.getMemorySettings.mockRejectedValueOnce(new Error('Server not reachable'));
        show({ setting: 'memory' });
        await screen.findByRole('alert');
        fireEvent.click(button('Retry')!);
        const toggle = screen.getByRole('switch', { name: 'Remember across chats' });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).toBeChecked();
        expect(screen.queryByRole('alert')).toBeNull();
        expect(mocked.getMemorySettings).toHaveBeenCalledTimes(2);
    });

    it('shows the same value on every card in the chat', async () => {
        mocked.updateMemorySettings.mockResolvedValue({ ...SETTINGS, memory_enabled: false });
        render(
            <>
                <RenderCard render="app_help" data={{ kind: 'app_help', items: [{ setting: 'memory' }] }} />
                <RenderCard render="app_help" data={{ kind: 'app_help', items: [{ setting: 'memory' }] }} />
            </>,
        );
        const [first, second] = screen.getAllByRole('switch', { name: 'Remember across chats' });
        await waitFor(() => expect(second).toBeEnabled());
        fireEvent.click(first);
        await waitFor(() => expect(second).not.toBeChecked());
        expect(first).not.toBeChecked();
    });

    it('reads the setting again once Settings closes', async () => {
        show({ setting: 'memory' });
        const toggle = screen.getByRole('switch', { name: 'Remember across chats' });
        await waitFor(() => expect(toggle).toBeChecked());
        act(() => useChatStore.getState().openSettings('memory'));
        mocked.getMemorySettings.mockResolvedValue({ ...SETTINGS, memory_enabled: false });
        act(() => useChatStore.getState().closeSettings());
        await waitFor(() => expect(toggle).not.toBeChecked());
    });

    it('links to the Memory tab, unless the card already opens it', async () => {
        const { unmount } = show({ setting: 'memory' });
        await waitFor(() => expect(screen.getByRole('switch')).toBeEnabled());
        expect(button('Open Settings › Memory')).toBeDefined();
        unmount();

        show({ setting: 'memory' }, { open: 'settings.memory' });
        await waitFor(() => expect(screen.getByRole('switch')).toBeEnabled());
        expect(screen.getAllByRole('button').filter((b) => stripIsolates(b.textContent ?? '').includes('Memory'))).toHaveLength(1);
    });
});

describe('settings the chat may not switch', () => {
    it('draw no control at all', async () => {
        show({ setting: 'permission_mode' }, { setting: 'local_only' }, { open: 'settings.permissions' });
        expect(screen.queryByRole('switch')).toBeNull();
        expect(screen.queryByRole('checkbox')).toBeNull();
        expect(screen.queryByRole('radio')).toBeNull();
        expect(button('Open Settings › Safety and privacy')).toBeDefined();
    });

    it('alone, show the invalid-payload card', () => {
        const { container } = show({ setting: 'permission_mode' });
        expect(screen.getByText('Invalid app_help payload')).toBeInTheDocument();
        expect(container.querySelector('input')).toBeNull();
    });

    it('draw nothing for an id inherited from Object', () => {
        show({ setting: 'toString' }, { open: 'constructor' });
        expect(screen.getByText('Invalid app_help payload')).toBeInTheDocument();
    });
});

describe('open buttons', () => {
    it('jump to a single setting', () => {
        show({ open: 'settings.permissions.full_access' });
        fireEvent.click(button('Open Settings › Safety and privacy')!);
        expect(useChatStore.getState().settingsJump).toEqual({
            section: 'permissions',
            target: '[data-settings-target="full-access-default"]',
        });
        expect(useChatStore.getState().settingsSection).toBe('permissions');
    });

    it('jump to a setting on the provider view that holds it', () => {
        show({ open: 'settings.model.cloud_keys' });
        fireEvent.click(button('Open Settings › Model provider')!);
        expect(useChatStore.getState().settingsJump?.target).toBe('[data-settings-target="cloud-key"]');
        expect(useChatStore.getState().settingsProvider).toBe('fireworks');
    });

    it('open a Settings tab', () => {
        show({ open: 'settings.memory' });
        fireEvent.click(button('Open Settings › Memory')!);
        expect(useChatStore.getState().settingsSection).toBe('memory');
        expect(useChatStore.getState().settingsJump).toBeNull();
    });

    it('omits a desktop-only Browser link without treating the card as malformed', () => {
        const { container } = show({ open: 'settings.browser' });
        expect(container.querySelector('.render-card')).toBeEmptyDOMElement();
    });

    it('keeps other help links when Browser is unavailable', () => {
        show({ open: 'settings.browser' }, { open: 'settings.memory' });
        expect(screen.getAllByRole('button')).toHaveLength(1);
        expect(button('Open Settings › Memory')).toBeInTheDocument();
    });

    it('opens Browser settings from the help card on desktop', () => {
        vi.stubGlobal('gaiaBrowserPane', {});
        show({ open: 'settings.browser' });
        fireEvent.click(button('Open Settings › Browser')!);
        expect(useChatStore.getState().settingsSection).toBe('browser');
        expect(useChatStore.getState().settingsJump).toBeNull();
    });

    it('open the Memory dashboard', () => {
        show({ open: 'page.memory' });
        fireEvent.click(button('Open Memory')!);
        expect(useChatStore.getState().showMemoryDashboard).toBe(true);
    });

    it('open the document library and scheduled tasks', () => {
        show({ open: 'page.documents' }, { open: 'page.schedules' });
        fireEvent.click(button('Open Document library')!);
        expect(useChatStore.getState().showDocLibrary).toBe(true);
        fireEvent.click(button('Open Scheduled')!);
        expect(useChatStore.getState().showSchedules).toBe(true);
    });

    it('skip a place the app does not have', () => {
        show({ open: 'settings.nowhere' }, { open: 'settings.voice' });
        expect(screen.getAllByRole('button')).toHaveLength(1);
    });
});

describe('device settings', () => {
    it('appearance picks a theme', () => {
        const setThemePreference = vi.fn();
        act(() => useChatStore.setState({ themePreference: 'light', setThemePreference }));
        show({ setting: 'appearance' });
        expect(screen.getByRole('radiogroup', { name: 'Appearance' })).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: 'Light' })).toHaveAttribute('aria-checked', 'true');
        fireEvent.click(screen.getByRole('radio', { name: 'Dark' }));
        expect(setThemePreference).toHaveBeenCalledWith('dark');
    });

    it('can arrow back to English before the selected language arrives', async () => {
        const registry = await import('../../i18n/registry');
        let finish!: () => void;
        const loading = new Promise<void>((resolve) => { finish = resolve; });
        vi.spyOn(registry, 'isLocaleLoaded').mockReturnValueOnce(false);
        vi.spyOn(registry, 'loadLocale').mockReturnValueOnce(loading);
        show({ setting: 'language' });
        const [english, arabic] = screen.getAllByRole('radio');
        english.focus();
        fireEvent.keyDown(english, { key: 'ArrowDown' });
        expect(arabic).toHaveFocus();
        expect(arabic).toHaveAttribute('aria-checked', 'true');
        expect(useChatStore.getState().locale).toBe('en');
        fireEvent.keyDown(arabic, { key: 'ArrowUp' });
        await act(async () => { finish(); });
        expect(english).toHaveFocus();
        expect(english).toHaveAttribute('aria-checked', 'true');
        expect(useChatStore.getState()).toMatchObject({ locale: 'en', pendingLocale: null });
    });

    it('language lists every locale and picks one', () => {
        const setLocale = vi.fn();
        act(() => useChatStore.setState({ setLocale }));
        show({ setting: 'language' });
        const radios = screen.getAllByRole('radio');
        expect(radios).toHaveLength(5);
        expect(radios[0]).toHaveAttribute('aria-checked', 'true');
        fireEvent.click(radios[1]);
        expect(setLocale).toHaveBeenCalledWith('ar');
        fireEvent.click(radios[2]);
        expect(setLocale).toHaveBeenCalledWith('pt-BR');
        fireEvent.click(radios[3]);
        expect(setLocale).toHaveBeenCalledWith('es-419');
        fireEvent.click(radios[4]);
        expect(setLocale).toHaveBeenCalledWith('de');
    });

    it('resource usage follows the resource monitor store', () => {
        act(() => useResourceMonitorStore.getState().setVisible(false));
        show({ setting: 'resource_usage' });
        const toggle = screen.getByRole('switch', { name: 'Show resource usage in chats' });
        expect(toggle).not.toBeChecked();
        fireEvent.click(toggle);
        expect(useResourceMonitorStore.getState().visible).toBe(true);
        expect(toggle).toBeChecked();
    });

    it('share one link to General', () => {
        show({ setting: 'appearance' }, { setting: 'language' });
        expect(screen.getAllByRole('button').filter((b) => stripIsolates(b.textContent ?? '').trim() === 'Open Settings › General')).toHaveLength(1);
    });
});
