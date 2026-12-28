// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import * as api from '../../../services/api';
import { useChatStore } from '../../../stores/chatStore';
import { SETTINGS } from '../../../test/setupApiMocks';
import type { Settings } from '../../../types';
import { DeveloperSettings } from '../DeveloperSettings';

vi.mock('../../../services/api');
const mockedApi = vi.mocked(api);

const settings = (over: Partial<Settings> = {}): Settings => ({ ...SETTINGS, ...over });
const RUNNING = { developer_mode: true, developer_mode_blocked_by: '' as const, developer_mode_chat_model: 'fireworks.deepseek-v4p1-flash' };

describe('DeveloperSettings', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockedApi.getSettings.mockResolvedValue(settings());
        mockedApi.getMCPRuntimeStatus.mockResolvedValue({ servers: [] } as never);
    });

    it('shows developer mode off, with what it does one hover away', async () => {
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Developer mode' });
        await waitFor(() => expect(toggle).toBeEnabled());
        expect(toggle).not.toBeChecked();

        fireEvent.mouseEnter(screen.getByRole('button', { name: 'About developer mode' }));
        const bubble = await screen.findByRole('tooltip');
        expect(bubble).toHaveTextContent('Lets GAIA work on its own code');
        expect(bubble).toHaveTextContent('DeepSeek on Fireworks');
    });

    it('opening the bubble does not flip the switch', async () => {
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Developer mode' });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'About developer mode' }));
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        expect(toggle).not.toBeChecked();
    });

    it('saves the switch and says it is running on a developer model', async () => {
        mockedApi.updateSettings.mockResolvedValue(settings(RUNNING));
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Developer mode' });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);

        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ developer_mode: true }));
        expect(await screen.findByText("On. New chats can work on GAIA's code.")).toBeInTheDocument();
        expect(toggle).toBeChecked();
    });

    it('lets Claude Code be chosen as the coder and hides the model GAIA would use', async () => {
        mockedApi.updateSettings.mockResolvedValue(settings({ developer_coder: 'claude-code' }));
        render(<DeveloperSettings />);
        const coder = await screen.findByRole('radiogroup', { name: 'Fixes are done by' });
        expect(within(coder).getByRole('radio', { name: 'GAIA' })).toBeChecked();
        const models = screen.getByRole('radiogroup', { name: 'Model GAIA fixes with' });
        expect(within(models).getByRole('radio', { name: 'deepseek-v4p1-flash' })).toBeChecked();

        fireEvent.click(within(coder).getByRole('radio', { name: 'Claude Code' }));
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ developer_coder: 'claude-code' }));
        await waitFor(() => expect(screen.queryByRole('radiogroup', { name: 'Model GAIA fixes with' })).not.toBeInTheDocument());
        expect(within(coder).getByRole('radio', { name: 'Claude Code' })).toBeChecked();
        expect(screen.getByText('Claude Code uses its own sign-in and its own usage.')).toBeInTheDocument();
    });

    it('keeps GAIA as the coder where Claude Code is not installed, and says why', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_coder_claude_code_installed: false }));
        render(<DeveloperSettings />);
        await screen.findByRole('radiogroup', { name: 'Fixes are done by' });
        expect(screen.getByRole('radio', { name: 'Claude Code' })).toBeDisabled();
        expect(screen.getByText("Claude Code isn't installed on this PC, so GAIA does the fixes.")).toBeInTheDocument();
    });

    it('puts the coder back and shows the reason when saving it fails', async () => {
        mockedApi.updateSettings.mockRejectedValue(new Error('The Claude Code CLI is not on PATH'));
        render(<DeveloperSettings />);
        await screen.findByRole('radiogroup', { name: 'Fixes are done by' });
        fireEvent.click(screen.getByRole('radio', { name: 'Claude Code' }));
        expect(await screen.findByText(/The Claude Code CLI is not on PATH/)).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: 'GAIA' })).toBeChecked();
    });

    it('says a fix cannot start when Claude Code is chosen but not installed', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_coder: 'claude-code', developer_coder_claude_code_installed: false }));
        render(<DeveloperSettings />);
        expect(await screen.findByText(/Claude Code is chosen but isn't installed/)).toBeInTheDocument();
    });

    it('shows why a saved developer setting cannot be used', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_settings_error: "developer_coder must be one of gaia, claude-code, got 'cursor'." }));
        render(<DeveloperSettings />);
        expect(await screen.findByText(/must be one of gaia, claude-code/)).toBeInTheDocument();
    });

    describe('developer tools', () => {
        afterEach(() => act(() => useChatStore.getState().setLocale('en')));

        it.each([
            ['en', 'Fixes are done by', 'Tools for small models'],
            ['de', 'Korrekturen erledigt', 'Tools für kleine Modelle'],
            ['es-419', 'Las correcciones las hace', 'Herramientas para modelos pequeños'],
            ['pt-BR', 'As correções são feitas por', 'Ferramentas para modelos pequenos'],
            // Arabic labels include direction marks and an English gloss.
            ['ar', /من ينفّذ الإصلاحات/, /الأدوات للنماذج الصغيرة/],
        ] as const)('omits the retired tool set and skill store in %s', async (locale, coder, retired) => {
            mockedApi.getSettings.mockResolvedValue(settings(RUNNING));
            act(() => useChatStore.getState().setLocale(locale));
            const { container } = render(<DeveloperSettings />);
            expect(await screen.findByRole('radiogroup', { name: coder })).toBeVisible();
            expect(screen.queryByRole('radiogroup', { name: retired })).not.toBeInTheDocument();
            expect(container).not.toHaveTextContent(/\bhub\b|central de skills|متجر مهارات/i);
        });
    });

    it('names the chat model that holds it back and leads to the model choice', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_mode: true, developer_mode_blocked_by: 'model', developer_mode_chat_model: 'Gemma-4-E4B-it-GGUF' }));
        render(<DeveloperSettings />);

        expect(await screen.findByText(/On, but not running: the chat model is .*Developer mode needs DeepSeek on Fireworks\./)).toBeInTheDocument();
        expect(screen.queryByText("On. New chats can work on GAIA's code.")).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Choose a chat model' }));
        expect(useChatStore.getState().settingsSection).toBe('model');
    });

    it('explains how to supply the engineering service', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_mode: true, developer_mode_blocked_by: 'harness' }));
        render(<DeveloperSettings />);
        expect(await screen.findByText(/GAIA_ENGINEERING_PYTHON/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Choose an agent' })).toBeNull();
    });

    it('locks the switch when the environment decided it', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ ...RUNNING, developer_mode_locked: true }));
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Developer mode' });
        await screen.findByText(/Controlled by GAIA_DEVELOPER_MODE/);
        expect(toggle).toBeDisabled();
        expect(toggle).toBeChecked();
    });

    it('puts the switch back and shows the reason when saving fails', async () => {
        mockedApi.updateSettings.mockRejectedValue(new Error('the agent could not be stopped'));
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Developer mode' });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);

        expect(await screen.findByRole('alert')).toHaveTextContent('the agent could not be stopped');
        expect(toggle).not.toBeChecked();
    });

    it('says so when the settings cannot be read', async () => {
        mockedApi.getSettings.mockRejectedValue(new Error('backend is down'));
        render(<DeveloperSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load the developer settings: backend is down");
        expect(screen.getByRole('switch', { name: 'Developer mode' })).toBeDisabled();
    });

    it('holds the dynamic tools switch that used to sit under Advanced', async () => {
        mockedApi.updateSettings.mockResolvedValue(settings({ dynamic_tools: true }));
        render(<DeveloperSettings />);
        const toggle = await screen.findByRole('switch', { name: 'Dynamic tools' });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ dynamic_tools: true }));
    });

    it('lists MCP servers with what each one offers', async () => {
        mockedApi.getMCPRuntimeStatus.mockResolvedValue({ servers: [
            { name: 'github', connected: true, tool_count: 3, error: null },
            { name: 'jira', connected: false, tool_count: 0, error: 'no token' },
        ] } as never);
        render(<DeveloperSettings />);
        expect(await screen.findByText('jira')).toBeVisible();
        expect(screen.getByText('3 tools')).toBeInTheDocument();
    });
});
