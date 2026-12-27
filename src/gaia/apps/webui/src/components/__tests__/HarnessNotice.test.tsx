// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The one-time notice that GAIA picked a lighter Features mode for this PC by itself. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FeaturesChangedNotice, HarnessNotice } from '../HarnessNotice';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { syncModelAfterSettingChange, useModelStore } from '../../stores/modelStore';
import { log } from '../../utils/logger';
import { harnessParts } from '../../test/harnessModes';
import type { ActiveModel, HarnessModeId, HarnessParts, HarnessView } from '../../types';

vi.mock('../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/api')>();
    return { ...actual, getHarness: vi.fn(), updateHarness: vi.fn(), postHarnessNotice: vi.fn() };
});
vi.mock('../../stores/modelStore', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../stores/modelStore')>()),
    syncModelAfterSettingChange: vi.fn(async () => {}),
}));

const mockedApi = vi.mocked(api);

/** GAIA picked `mode` by itself on the native agent and hasn't said so yet, unless `over` says otherwise. */
function view(mode: HarnessModeId, over: Partial<HarnessView> = {}, overrides: Partial<HarnessParts> = {}): HarnessView {
    return {
        ...harnessParts(mode, overrides),
        auto: true, auto_reason: 'ram', recommended: mode, recommended_reason: 'ram', ram_gb: 16,
        chat_model: 'Qwen3.5 4B', image_reading_available: true,
        saved_mb: 2930,
        mode_saved_mb: { light: 2930, balanced: 1090, full: 0 },
        busy: false,
        notice: true,
        ...over,
    };
}

const FULL_SEEN = view('full', { auto: false, auto_reason: null, notice: false });
const notice = () => document.querySelector('.harness-notice');

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getHarness.mockResolvedValue(view('light'));
    useModelStore.setState({ active: { model: 'Qwen3.5-4B-GGUF' } as ActiveModel, featuresChanged: null });
    useChatStore.setState({ settingsSection: null });
});

afterEach(() => {
    vi.restoreAllMocks();
});

describe('HarnessNotice', () => {
    it('names the mode GAIA picked and the parts it turned off for the agent in use', async () => {
        render(<HarnessNotice ready />);
        expect(await screen.findByText('GAIA is running in Light on this PC to save memory.')).toBeInTheDocument();
        // The server configuration stays out of the notice.
        expect(notice()).toHaveTextContent('Turned off: Memory, Document search, Image reading, Skills, Pictures, Music and speech, Email, Helper agents.');
        expect(screen.getByRole('button', { name: 'Keep Light' })).toBeInTheDocument();
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(1);
    });

    it('gives the chat model as the reason when that is why', async () => {
        mockedApi.getHarness.mockResolvedValue(view('balanced', { auto_reason: 'model', chat_model: 'Gemma 4 E4B', model_off: ['pictures', 'email', 'helpers'] }, { media: true, full_model_server: true }));
        render(<HarnessNotice ready />);
        expect(await screen.findByText('Balanced, because the chat model is Gemma 4 E4B.')).toBeInTheDocument();
        expect(notice()).toHaveTextContent('Turned off: Pictures, Email, Helper agents.');
    });

    it('leaves out the line when nothing that applies is off', async () => {
        mockedApi.getHarness.mockResolvedValue(view('balanced', {}, { pictures: true, media: true, email: true, helpers: true }));
        render(<HarnessNotice ready />);
        expect(await screen.findByText('GAIA is running in Balanced on this PC to save memory.')).toBeInTheDocument();
        expect(notice()?.querySelector('.harness-notice-off')).toBeNull();
    });

    it('Use everything switches to Full with no overrides and goes away', async () => {
        mockedApi.updateHarness.mockResolvedValue(FULL_SEEN);
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Use everything' }));
        await waitFor(() => expect(notice()).toBeNull());
        expect(mockedApi.updateHarness).toHaveBeenCalledWith({ mode: 'full', overrides: {} });
        expect(mockedApi.postHarnessNotice).not.toHaveBeenCalled();
        expect(syncModelAfterSettingChange).not.toHaveBeenCalled();
    });

    it('after Use everything swaps the chat model, the app reads the model again', async () => {
        mockedApi.updateHarness.mockResolvedValue({ ...FULL_SEEN, chat_model_changed: { from: 'Qwen3.5 4B Text', to: 'Qwen3.5 4B' } });
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Use everything' }));
        await waitFor(() => expect(syncModelAfterSettingChange).toHaveBeenCalledWith('Qwen3.5-4B-GGUF'));
        expect(notice()).toBeNull();
    });

    it('Keep marks the notice seen and goes away', async () => {
        mockedApi.postHarnessNotice.mockResolvedValue(view('light', { notice: false }));
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Keep Light' }));
        await waitFor(() => expect(notice()).toBeNull());
        expect(mockedApi.postHarnessNotice).toHaveBeenCalledTimes(1);
        expect(mockedApi.updateHarness).not.toHaveBeenCalled();
    });

    it('a refusal while a chat answers stays open and says so in the UI words', async () => {
        mockedApi.updateHarness.mockRejectedValue(new api.ApiError('Server sentence that must not show.', 409, 'Server sentence that must not show.', 'features_chat_busy'));
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Use everything' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('A chat is answering, so nothing changed. Wait for the chat to finish, then change features.');
        expect(notice()).not.toHaveTextContent('Server sentence');
        expect(screen.getByText('GAIA is running in Light on this PC to save memory.')).toBeInTheDocument();
    });

    it('a failed Keep stays open and says so', async () => {
        mockedApi.postHarnessNotice.mockRejectedValue(new api.ApiError('boom', 500, 'boom', null));
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Keep Light' }));
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't save your choice. Try again.");
        expect(notice()).not.toBeNull();
    });

    it('Settings opens the Features section', async () => {
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Settings' }));
        expect(useChatStore.getState().settingsSection).toBe('features');
    });

    it('reads again when Settings closes, so a change made there clears it', async () => {
        render(<HarnessNotice ready />);
        fireEvent.click(await screen.findByRole('button', { name: 'Settings' }));
        mockedApi.getHarness.mockResolvedValue(view('balanced', { auto: false, auto_reason: null, notice: false }));
        act(() => { useChatStore.setState({ settingsSection: null }); });
        await waitFor(() => expect(notice()).toBeNull());
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(2);
    });

    it('shows nothing when the user has already been told', async () => {
        mockedApi.getHarness.mockResolvedValue(view('light', { notice: false }));
        render(<HarnessNotice ready />);
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalled());
        await act(async () => {});
        expect(notice()).toBeNull();
    });

    it('a failed read says so instead of showing nothing', async () => {
        const warn = vi.spyOn(log.ui, 'warn').mockImplementation(() => {});
        mockedApi.getHarness.mockRejectedValue(new api.ApiError('boom', 500, 'boom', null));
        render(<HarnessNotice ready />);
        expect(await screen.findByRole('alert')).toHaveTextContent("GAIA couldn't check which Features mode this PC can run. Open Settings to see what's on.");
        expect(warn).toHaveBeenCalled();
    });

    it('a failed read that is a network error says so in the UI words', async () => {
        vi.spyOn(log.ui, 'warn').mockImplementation(() => {});
        mockedApi.getHarness.mockRejectedValue(new TypeError('Failed to fetch'));
        render(<HarnessNotice ready />);
        expect(await screen.findByRole('alert')).toBeInTheDocument();
        expect(screen.getByRole('alert')).not.toHaveTextContent('Failed to fetch');
    });

    it('waits for the setup check, then reads once however often it re-runs', async () => {
        const { rerender } = render(<HarnessNotice ready={false} />);
        await act(async () => {});
        expect(mockedApi.getHarness).not.toHaveBeenCalled();
        rerender(<HarnessNotice ready />);
        expect(await screen.findByText('GAIA is running in Light on this PC to save memory.')).toBeInTheDocument();
        rerender(<HarnessNotice ready={false} />);
        rerender(<HarnessNotice ready />);
        await act(async () => {});
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(1);
    });
});

describe('FeaturesChangedNotice', () => {
    it('replaces the old launch message once a model switch changes what runs', async () => {
        render(<><HarnessNotice ready /><FeaturesChangedNotice /></>);
        await screen.findByText('GAIA is running in Light on this PC to save memory.');
        act(() => { useModelStore.setState({
            active: { model: 'Qwen4-35B-A3B-GGUF', display_name: 'Qwen4 35B' } as ActiveModel,
            featuresChanged: { mode: 'full', reason: 'ram', turned_on: ['pictures', 'media', 'email', 'helpers'], turned_off: [] },
        }); });
        expect(screen.queryByRole('button', { name: 'Keep Light' })).toBeNull();
        expect(notice()).toHaveTextContent('Turned on: Pictures, Music and speech, Email, Helper agents.');
        fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(notice()).toBeNull();
        expect(mockedApi.postHarnessNotice).not.toHaveBeenCalled();
    });

    it('says once, in one line, what a model switch changed, and closes', () => {
        useModelStore.setState({
            active: { model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B' } as ActiveModel,
            featuresChanged: { mode: 'balanced', reason: 'model', turned_on: [], turned_off: ['pictures', 'helpers', 'full_model_server'] },
        });
        render(<FeaturesChangedNotice />);
        expect(notice()).toHaveTextContent('With Gemma 4 E4B as the chat model, GAIA now runs in Balanced.');
        expect(notice()).toHaveTextContent('Turned off: Pictures, Helper agents.');
        fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
        expect(notice()).toBeNull();
    });

    it('stays away when a switch changed nothing the user would notice', () => {
        useModelStore.setState({ featuresChanged: null });
        render(<FeaturesChangedNotice />);
        expect(notice()).toBeNull();
    });
});
