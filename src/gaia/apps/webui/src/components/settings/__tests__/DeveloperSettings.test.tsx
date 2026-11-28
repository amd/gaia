// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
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

    it('names the chat model that holds it back and leads to the model choice', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_mode: true, developer_mode_blocked_by: 'model', developer_mode_chat_model: 'Gemma-4-E4B-it-GGUF' }));
        render(<DeveloperSettings />);

        expect(await screen.findByText(/On, but not running: the chat model is .*Developer mode needs DeepSeek on Fireworks\./)).toBeInTheDocument();
        expect(screen.queryByText("On. New chats can work on GAIA's code.")).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Choose a chat model' }));
        expect(useChatStore.getState().settingsSection).toBe('model');
    });

    it('says the Fast and light agent holds it back', async () => {
        mockedApi.getSettings.mockResolvedValue(settings({ developer_mode: true, developer_mode_blocked_by: 'harness' }));
        render(<DeveloperSettings />);
        expect(await screen.findByText(/Fast and light can't work on GAIA's code/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Choose an agent' })).toBeInTheDocument();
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
        fireEvent.click(await screen.findByText('Dynamic tools'));
        const toggle = screen.getByRole('checkbox', { name: 'Enable dynamic tools' });
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ dynamic_tools: true }));
    });

    it('lists MCP servers and opens the list when one failed', async () => {
        mockedApi.getMCPRuntimeStatus.mockResolvedValue({ servers: [
            { name: 'github', connected: true, tool_count: 3, error: null },
            { name: 'jira', connected: false, tool_count: 0, error: 'no token' },
        ] } as never);
        render(<DeveloperSettings />);
        expect(await screen.findByText('jira')).toBeVisible();
        expect(screen.getByText('3 tools')).toBeInTheDocument();
    });
});
