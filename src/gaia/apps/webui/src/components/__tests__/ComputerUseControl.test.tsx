// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Computer use in Settings and setup: who may turn it on, and every state it shows. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { COMPUTER_USE_POLL_MS, ComputerUseControl } from '../ComputerUseControl';
import { ComputerUseStep, offeredInSetup } from '../setup/ComputerUseStep';
import * as api from '../../services/api';
import type { ComputerUseLevel, ComputerUseRaiseResult, ComputerUseView } from '../../types';

vi.mock('../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/api')>();
    return { ...actual, getComputerUse: vi.fn(), lowerComputerUse: vi.fn(), syncComputerUse: vi.fn() };
});

const mockedApi = vi.mocked(api);

function view(level: ComputerUseLevel = 'off', over: Partial<ComputerUseView> = {}): ComputerUseView {
    return { level, in_chat: level !== 'off', unavailable: null, chat_model: 'Qwen3.6 35B A3B', busy: false, restart_pending: false, ...over };
}

let raise: ReturnType<typeof vi.fn<(level: 'system' | 'apps') => Promise<ComputerUseRaiseResult>>>;

/** The desktop app's bridge; without it the page is a browser tab. */
function inDesktopApp() {
    raise = vi.fn();
    (window as { gaiaAPI?: unknown }).gaiaAPI = { computerUse: { raise } };
}

const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) });

async function shown(first: ComputerUseView) {
    mockedApi.getComputerUse.mockResolvedValue(first);
    render(<><h3 id="cu">Computer use</h3><ComputerUseControl labelledBy="cu" /></>);
    await screen.findByRole('radiogroup', { name: 'Computer use' });
}

beforeEach(() => {
    vi.clearAllMocks();
    inDesktopApp();
});

afterEach(() => {
    delete (window as { gaiaAPI?: unknown }).gaiaAPI;
    vi.useRealTimers();
});

describe('what it shows', () => {
    it('is off by default, with one line for what each level allows', async () => {
        await shown(view());
        expect(radio('Off')).toHaveAttribute('aria-checked', 'true');
        expect(radio('System settings')).toHaveTextContent('Settings, windows, devices and media');
        expect(radio('Apps too')).toHaveTextContent('inside apps you allow');
        expect(radio('System settings')).toBeEnabled();
        expect(radio('Apps too')).toBeEnabled();
    });

    it.each(['system', 'apps'] as const)('marks %s when that is saved', async (level) => {
        await shown(view(level));
        expect(radio(level === 'system' ? 'System settings' : 'Apps too')).toHaveAttribute('aria-checked', 'true');
    });

    it('keeps the longer explanation behind a closed disclosure', async () => {
        await shown(view());
        const more = screen.getByText(/Only you can turn this on/).closest('details');
        expect(more).not.toHaveAttribute('open');
    });

    it('says why it failed to load, and offers another try', async () => {
        mockedApi.getComputerUse.mockRejectedValueOnce(new Error('boom'));
        render(<ComputerUseControl labelledBy="cu" />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load computer use");
        mockedApi.getComputerUse.mockResolvedValue(view());
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('radiogroup')).toBeInTheDocument();
    });
});

describe('where it cannot be turned on', () => {
    it.each([
        ['unsupported', 'Computer use works on Windows only for now.'],
        ['locked', 'Locked off on this PC by GAIA_COMPUTER_USE.'],
        ['agent', 'Computer use needs the Fast and light agent. Choose it under Settings › Models.'],
        ['compact_model', 'Gemma 4 E4B is too small for computer use. Choose a larger chat model to use it.'],
    ] as const)('%s: says so and offers no level', async (unavailable, text) => {
        await shown(view('off', { unavailable, chat_model: 'Gemma 4 E4B' }));
        expect(screen.getByText((_, el) => el?.tagName === 'P' && el.textContent === text)).toBeInTheDocument();
        expect(radio('System settings')).toBeDisabled();
        expect(radio('Apps too')).toBeDisabled();
        fireEvent.click(radio('System settings'));
        expect(raise).not.toHaveBeenCalled();
    });

    it('can still be turned off there', async () => {
        await shown(view('apps', { unavailable: 'compact_model' }));
        mockedApi.lowerComputerUse.mockResolvedValue(view('off', { unavailable: 'compact_model' }));
        expect(radio('Off')).toBeEnabled();
        fireEvent.click(radio('Off'));
        await waitFor(() => expect(mockedApi.lowerComputerUse).toHaveBeenCalledWith('off'));
    });

    it('a browser tab shows the state and sends the user to the desktop app', async () => {
        delete (window as { gaiaAPI?: unknown }).gaiaAPI;
        await shown(view('system'));
        expect(screen.getByText(/use the GAIA desktop app/)).toBeInTheDocument();
        expect(radio('Apps too')).toBeDisabled();
        expect(radio('Off')).toBeEnabled();
        fireEvent.click(radio('Apps too'));
        expect(mockedApi.lowerComputerUse).not.toHaveBeenCalled();
        expect(mockedApi.syncComputerUse).not.toHaveBeenCalled();
    });

    it('ignores a busy poll that finishes after the person turns access off', async () => {
        vi.useFakeTimers();
        mockedApi.getComputerUse.mockResolvedValue(view('system', { busy: true }));
        render(<ComputerUseControl labelledBy="cu" />);
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        let resolve!: (value: ComputerUseView) => void;
        mockedApi.getComputerUse.mockReturnValueOnce(new Promise(done => { resolve = done; }));
        await act(async () => { await vi.advanceTimersByTimeAsync(COMPUTER_USE_POLL_MS); });
        mockedApi.lowerComputerUse.mockResolvedValue(view('off'));
        await act(async () => { radio('Off').click(); });
        expect(radio('Off')).toHaveAttribute('aria-checked', 'true');
        await act(async () => { resolve(view('system', { busy: true })); });
        expect(radio('Off')).toHaveAttribute('aria-checked', 'true');
    });

    it('waits while a chat is answering, then offers it again', async () => {
        vi.useFakeTimers();
        mockedApi.getComputerUse.mockResolvedValue(view('off', { busy: true }));
        render(<><h3 id="cu">Computer use</h3><ComputerUseControl labelledBy="cu" /></>);
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(screen.getByText('A chat is answering. You can turn it on or raise it once it finishes.')).toBeInTheDocument();
        expect(radio('System settings')).toBeDisabled();
        mockedApi.getComputerUse.mockResolvedValue(view());
        await act(async () => { await vi.advanceTimersByTimeAsync(COMPUTER_USE_POLL_MS); });
        expect(radio('System settings')).toBeEnabled();
    });
});

describe('turning it on', () => {
    it('asks the desktop app, and only then puts it in chat', async () => {
        await shown(view());
        raise.mockResolvedValue({ saved: true });
        mockedApi.syncComputerUse.mockResolvedValue(view('system'));
        fireEvent.click(radio('System settings'));
        await waitFor(() => expect(radio('System settings')).toHaveAttribute('aria-checked', 'true'));
        expect(raise).toHaveBeenCalledWith('system');
        expect(mockedApi.syncComputerUse).toHaveBeenCalledTimes(1);
        // The backend has no route that raises it, and the UI never asks for one.
        expect(mockedApi.lowerComputerUse).not.toHaveBeenCalled();
    });

    it('a declined dialog changes nothing and shows no error', async () => {
        await shown(view());
        raise.mockResolvedValue({ saved: false });
        fireEvent.click(radio('Apps too'));
        await waitFor(() => expect(raise).toHaveBeenCalledWith('apps'));
        await waitFor(() => expect(radio('Apps too')).not.toHaveAttribute('aria-busy', 'true'));
        expect(mockedApi.syncComputerUse).not.toHaveBeenCalled();
        expect(radio('Off')).toHaveAttribute('aria-checked', 'true');
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('a refusal from the desktop app is said in the UI\'s own words', async () => {
        await shown(view());
        raise.mockResolvedValue({ saved: false, refused: 'save_failed', message: 'Windows could not save …' });
        fireEvent.click(radio('System settings'));
        expect(await screen.findByRole('alert')).toHaveTextContent("Your PC couldn't save the setting. Nothing changed.");
        expect(mockedApi.syncComputerUse).not.toHaveBeenCalled();
    });

    it('explains a refusal from the desktop app when there is no translated message', async () => {
        await shown(view());
        const message = 'GAIA is already asking about computer use.';
        raise.mockResolvedValue({ saved: false, refused: 'already_asking', message });
        fireEvent.click(radio('System settings'));
        expect(await screen.findByRole('alert')).toHaveTextContent(message);
        expect(mockedApi.syncComputerUse).not.toHaveBeenCalled();
    });

    it('shows how to repair an unreadable setting after a refused change', async () => {
        await shown(view('apps'));
        const message = 'The saved computer-use level is invalid. Run gaia computer-use disable to replace it.';
        mockedApi.lowerComputerUse.mockRejectedValueOnce(new api.ApiError(message, 500, message, 'computer_use_unreadable'));
        fireEvent.click(radio('Off'));
        expect(await screen.findByRole('alert')).toHaveTextContent(message);
        expect(radio('Apps too')).toHaveAttribute('aria-checked', 'true');
    });

    it('saved, but a chat started answering: says chat is not using it yet', async () => {
        await shown(view());
        raise.mockResolvedValue({ saved: true });
        mockedApi.syncComputerUse.mockRejectedValue(new api.ApiError('busy', 409, 'busy', 'computer_use_chat_busy'));
        mockedApi.getComputerUse.mockResolvedValue(view('system', { in_chat: false }));
        fireEvent.click(radio('System settings'));
        expect(await screen.findByRole('alert')).toHaveTextContent("so chat isn't using it yet");
        expect(screen.getByText("On for this PC, but chat isn't using it yet.")).toBeInTheDocument();
    });

    it('a level saved outside the app can be put in chat with one button', async () => {
        await shown(view('system', { in_chat: false }));
        mockedApi.syncComputerUse.mockResolvedValue(view('system'));
        fireEvent.click(screen.getByRole('button', { name: 'Use in chat' }));
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Use in chat' })).toBeNull());
        expect(raise).not.toHaveBeenCalled();
    });

    it('raising from system to apps asks again', async () => {
        await shown(view('system'));
        raise.mockResolvedValue({ saved: true });
        mockedApi.syncComputerUse.mockResolvedValue(view('apps'));
        fireEvent.click(radio('Apps too'));
        await waitFor(() => expect(radio('Apps too')).toHaveAttribute('aria-checked', 'true'));
        expect(raise).toHaveBeenCalledWith('apps');
    });
});

describe('turning it off or down', () => {
    it.each([
        ['apps', 'Off', 'off'],
        ['apps', 'System settings', 'system'],
        ['system', 'Off', 'off'],
    ] as const)('%s to %s is one click, with no dialog', async (from, name, to) => {
        await shown(view(from));
        mockedApi.lowerComputerUse.mockResolvedValue(view(to));
        fireEvent.click(radio(name));
        await waitFor(() => expect(radio(name)).toHaveAttribute('aria-checked', 'true'));
        expect(mockedApi.lowerComputerUse).toHaveBeenCalledWith(to);
        expect(raise).not.toHaveBeenCalled();
    });

    it('works while a chat is answering, and says when it applies in full', async () => {
        await shown(view('system', { busy: true }));
        mockedApi.lowerComputerUse.mockResolvedValue(view('off', { busy: true, restart_pending: true }));
        fireEvent.click(radio('Off'));
        expect(await screen.findByText('Saved. It applies in full once the current answer finishes.')).toBeInTheDocument();
    });

    it('clicking the level already chosen does nothing', async () => {
        await shown(view('system'));
        fireEvent.click(radio('System settings'));
        expect(raise).not.toHaveBeenCalled();
        expect(mockedApi.lowerComputerUse).not.toHaveBeenCalled();
    });
});

describe('the setup step', () => {
    it('is offered only where a person can turn it on, or where it is already on', () => {
        expect(offeredInSetup(view(), true)).toBe(true);
        expect(offeredInSetup(view(), false)).toBe(false);
        expect(offeredInSetup(view('off', { unavailable: 'unsupported' }), true)).toBe(false);
        expect(offeredInSetup(view('off', { unavailable: 'compact_model' }), true)).toBe(false);
        expect(offeredInSetup(view('system'), false)).toBe(true);
    });

    it('is closed and off, and leaving it alone changes nothing', async () => {
        mockedApi.getComputerUse.mockResolvedValue(view());
        render(<ComputerUseStep />);
        const step = await screen.findByTestId('setup-computer-use');
        await waitFor(() => expect(step).not.toHaveAttribute('hidden'));
        expect(step).not.toHaveAttribute('open');
        expect(step.querySelector('summary')).toHaveTextContent('Optional: computer use');
        expect(step.querySelector('.setup-optional-state')).toHaveTextContent('Off');
        expect(raise).not.toHaveBeenCalled();
        expect(mockedApi.syncComputerUse).not.toHaveBeenCalled();
        expect(mockedApi.lowerComputerUse).not.toHaveBeenCalled();
    });

    it('stays out of setup where it cannot be turned on', async () => {
        mockedApi.getComputerUse.mockResolvedValue(view('off', { unavailable: 'unsupported' }));
        render(<ComputerUseStep />);
        await waitFor(() => expect(mockedApi.getComputerUse).toHaveBeenCalled());
        await act(async () => {});
        expect(screen.getByTestId('setup-computer-use')).toHaveAttribute('hidden');
    });

    it('shows a failure to read it rather than hiding the step', async () => {
        mockedApi.getComputerUse.mockRejectedValue(new Error('boom'));
        render(<ComputerUseStep />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load computer use");
        expect(screen.getByTestId('setup-computer-use')).not.toHaveAttribute('hidden');
    });
});
