// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentChip } from '../AgentChip';
import composerCss from '../Composer.css?raw';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { AGENT_PROGRAMS, SETTINGS } from '../../test/setupApiMocks';
import type { HarnessView } from '../../types';
import { log } from '../../utils/logger';

vi.mock('../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    return { ...real, getAgentPrograms: vi.fn(), updateSettings: vi.fn(), getHarness: vi.fn() };
});
const getAgentPrograms = vi.mocked(api.getAgentPrograms);

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getHarness).mockResolvedValue({ mode: 'balanced' } as HarnessView);
    useActiveAgentStore.setState({ current: null, mode: null });
    useChatStore.setState({ settingsSection: null });
});

describe('AgentChip', () => {
    it('says Fast and light is the agent, and opens a menu, not Settings', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        render(<AgentChip />);
        const chip = await screen.findByRole('button', { name: 'Fast and light' });
        expect(getAgentPrograms).toHaveBeenCalledWith('current');
        expect(chip).toHaveClass('composer-chip');
        expect(chip).not.toHaveClass('is-on');

        await userEvent.click(chip);
        expect(useChatStore.getState().settingsSection).toBeNull();
        const menu = screen.getByRole('radiogroup', { name: 'Choose an agent' });
        expect(within(menu).getByRole('radio', { name: /Fast and light/ })).toBeChecked();
        expect(within(menu).getByText(/Windows desktop control/)).toBeVisible();
        expect(within(menu).getByRole('radio', { name: /Full-featured/ })).not.toBeChecked();
    });

    it('switches to Full-featured from the menu, and the chip says so', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        vi.mocked(api.updateSettings).mockResolvedValue({ ...SETTINGS, flagship_agent: 'gaiapy' });
        render(<AgentChip />);
        await userEvent.click(await screen.findByRole('button', { name: 'Fast and light' }));
        await userEvent.click(screen.getByRole('radio', { name: /Full-featured/ }));

        expect(api.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' });
        expect(await screen.findByRole('button', { name: 'Full-featured' })).toHaveAttribute('aria-expanded', 'false');
        expect(useActiveAgentStore.getState().current).toBe('gaiapy');
    });

    it('keeps the menu open and says why when the switch is refused', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        vi.mocked(api.updateSettings).mockRejectedValue(new Error('a chat is answering'));
        render(<AgentChip />);
        await userEvent.click(await screen.findByRole('button', { name: 'Fast and light' }));
        await userEvent.click(screen.getByRole('radio', { name: /Full-featured/ }));

        expect(await screen.findByRole('alert')).toHaveTextContent('a chat is answering');
        expect(screen.getByRole('radio', { name: /Fast and light/ })).toBeChecked();
        expect(useActiveAgentStore.getState().current).toBe('gaiacpp');
    });

    it('says which chats wait on the user and opens one from the menu', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        const raw = 'GAIA is waiting for your answer in two chats.';
        const chats = [
            { id: 'chat-a', title: 'Alder budget', waiting: true },
            { id: 'chat-b', title: 'Revenue per region', waiting: true },
        ];
        vi.mocked(api.updateSettings).mockRejectedValue(
            new api.ApiError(raw, 409, raw, 'agent_switch_chat_busy', [], { status: 'agent_switch_chat_busy', message: raw, chats }),
        );
        render(<AgentChip />);
        await userEvent.click(await screen.findByRole('button', { name: 'Fast and light' }));
        await userEvent.click(screen.getByRole('radio', { name: /Full-featured/ }));

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('2 chats are waiting for your answer');
        expect(alert).not.toHaveTextContent('is answering in a chat');
        expect(within(alert).getByRole('button', { name: 'Open “Alder budget”' })).toBeInTheDocument();

        await userEvent.click(within(alert).getByRole('button', { name: 'Open “Revenue per region”' }));
        expect(useChatStore.getState().currentSessionId).toBe('chat-b');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('leads to the full agent settings from the menu', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        render(<AgentChip />);
        await userEvent.click(await screen.findByRole('button', { name: 'Fast and light' }));
        await userEvent.click(screen.getByRole('button', { name: 'Agent settings…' }));
        expect(useChatStore.getState().settingsSection).toBe('agent');
    });

    it('names the Full-featured agent too, and switches from it', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiapy' });
        vi.mocked(api.updateSettings).mockResolvedValue({ ...SETTINGS, flagship_agent: 'gaiacpp' });
        render(<AgentChip />);
        const chip = await screen.findByRole('button', { name: 'Full-featured' });
        expect(chip).toHaveAttribute('title', expect.stringMatching(/^Full-featured is your agent/));
        await userEvent.click(chip);
        await userEvent.click(screen.getByRole('radio', { name: /Fast and light/ }));
        expect(api.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' });
        expect(await screen.findByRole('button', { name: 'Fast and light' })).toBeInTheDocument();
    });

    it('says how much of GAIA runs, and leads to where it is changed', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        useActiveAgentStore.setState({ mode: 'balanced' });
        render(<AgentChip />);
        const chip = await screen.findByRole('button', { name: 'Fast and light' });
        await waitFor(() => expect(chip).toHaveTextContent('Fast and lightFeatures: Balanced'));
        await userEvent.click(chip);
        await userEvent.click(screen.getByRole('button', { name: /Features: .*Balanced/ }));
        expect(useChatStore.getState().settingsSection).toBe('features');
    });

    it('reads the size again when Settings closes, and names only the agent when it cannot', async () => {
        const warn = vi.spyOn(log.api, 'warn').mockImplementation(() => {});
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        render(<AgentChip />);
        const chip = await screen.findByRole('button', { name: 'Fast and light' });
        expect(api.getHarness).not.toHaveBeenCalled();
        const reopen = () => {
            act(() => useChatStore.setState({ settingsSection: 'features' }));
            act(() => useChatStore.setState({ settingsSection: null }));
        };
        reopen();
        await waitFor(() => expect(chip).toHaveTextContent('Fast and lightFeatures: Balanced'));
        vi.mocked(api.getHarness).mockRejectedValue(new Error('down'));
        reopen();
        await waitFor(() => expect(chip.textContent).toBe('Fast and light'));
        expect(warn).toHaveBeenCalledWith(expect.stringMatching(/how much of GAIA runs/), expect.any(Error));
    });

    it('shows nothing while the agent is not known yet', () => {
        getAgentPrograms.mockReturnValue(new Promise(() => {}));
        const { container } = render(<AgentChip />);
        expect(container).toBeEmptyDOMElement();
    });

    it('shows nothing, and logs why, when the agent cannot be read', async () => {
        const warn = vi.spyOn(log.api, 'warn').mockImplementation(() => {});
        useActiveAgentStore.setState({ current: 'gaiacpp' });
        getAgentPrograms.mockRejectedValue(new Error('the server is not answering'));
        const { container } = render(<AgentChip />);
        await waitFor(() => expect(warn).toHaveBeenCalledWith('Could not read which agent is in use', expect.any(Error)));
        expect(container).toBeEmptyDOMElement();
    });

    it('reads the agent again when Settings closes', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiapy' });
        useChatStore.setState({ settingsSection: 'model' });
        render(<AgentChip />);
        expect(getAgentPrograms).not.toHaveBeenCalled();

        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        act(() => useChatStore.setState({ settingsSection: null }));
        expect(await screen.findByRole('button', { name: 'Fast and light' })).toBeInTheDocument();
    });

    it('follows this app back to Full-featured at once', async () => {
        getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        render(<AgentChip />);
        await screen.findByRole('button', { name: 'Fast and light' });
        act(() => useActiveAgentStore.getState().setCurrent('gaiapy'));
        expect(screen.getByRole('button', { name: 'Full-featured' })).toBeInTheDocument();
    });

    it('never hides the whole chip in a narrow composer; the icon stays to name the agent', () => {
        expect(composerCss).not.toMatch(/\.composer-chip(\.composer-chip-agent|-agent)\s*\{[^}]*display:\s*none/);
    });

    it('omits English gloss inside compact agent and memory chip labels so RTL clipping never slices their start', () => {
        expect(composerCss).toMatch(/:is\(\.composer-chip-agent,\s*\.composer-chip-memory\)\s+\.composer-chip-label\s+\.i18n-gloss\.i18n-gloss\s*\{[^}]*display:\s*none/);
    });
});
