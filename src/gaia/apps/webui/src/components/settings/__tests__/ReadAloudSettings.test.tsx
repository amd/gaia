// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ReadAloudSettings } from '../ReadAloudSettings';
import * as api from '../../../services/api';
import * as speechApi from '../../../services/speechApi';
import * as cloudApi from '../../../services/cloudMediaApi';
import { useReadAloudStore } from '../../../stores/readAloudStore';

vi.mock('../../../services/cloudMediaApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/cloudMediaApi')>();
    const none = { value: null, voice: null, size: null, choices: [], problem: null };
    return {
        ...actual,
        getCloudMediaSettings: vi.fn(async () => ({ blocked: false, image: none, speech: none, transcription: none })),
        updateCloudMediaSettings: vi.fn(),
    };
});

vi.mock('../../../services/speechApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/speechApi')>();
    return { ...actual, getSpeechSettings: vi.fn(), updateSpeechSettings: vi.fn(), speak: vi.fn() };
});

const mockedApi = vi.mocked(speechApi);

const SETTINGS: speechApi.SpeechSettings = {
    voice: 'af_bella',
    speed: 100,
    auto: false,
    min_speed: 50,
    max_speed: 200,
    voices: [
        { id: 'af_bella', name: 'Bella', accent: 'american', gender: 'female', quality: 'A-' },
        { id: 'am_michael', name: 'Michael', accent: 'american', gender: 'male', quality: 'C+' },
        { id: 'bf_emma', name: 'Emma', accent: 'british', gender: 'female', quality: 'B-' },
        { id: 'bm_george', name: 'George', accent: 'british', gender: 'male', quality: 'C' },
    ],
};

beforeEach(() => {
    vi.clearAllMocks();
    useReadAloudStore.setState({ settings: null, messageId: null, status: null, error: null });
    mockedApi.getSpeechSettings.mockResolvedValue(SETTINGS);
    mockedApi.updateSpeechSettings.mockImplementation(async (change) => ({ ...SETTINGS, ...change }));
});

describe('ReadAloudSettings', () => {
    it('hides the local voice while a cloud voice is chosen', async () => {
        const none = { value: null, voice: null, size: null, choices: [], problem: null };
        const xai = {
            value: 'venice:tts-xai-v1', provider: 'venice', provider_name: 'Venice', model: 'tts-xai-v1',
            label: 'xAI voice', price: '$0.019 per 1,000 characters', sizes: [], voices: ['eve'],
            default_voice: 'eve', has_key: true,
        };
        vi.mocked(cloudApi.getCloudMediaSettings).mockResolvedValueOnce({
            blocked: false, image: none, transcription: none,
            speech: { ...none, value: xai.value, choices: [xai] },
        });
        render(<ReadAloudSettings />);
        expect(await screen.findByLabelText('Cloud voice')).toBeTruthy();
        await waitFor(() => expect(screen.queryByLabelText('Voice')).toBeNull());
        expect(screen.getByLabelText('Speed')).toBeTruthy();
    });

    it('groups the voices by accent and gender', async () => {
        render(<ReadAloudSettings />);
        const voice = await screen.findByLabelText('Voice');
        const groups = within(voice).getAllByRole('group');
        expect(groups.map((g) => g.getAttribute('label'))).toEqual([
            'American English, female',
            'American English, male',
            'British English, female',
            'British English, male',
        ]);
        expect(within(groups[3]).getByRole('option', { name: 'George' })).toBeTruthy();
        expect((voice as HTMLSelectElement).value).toBe('af_bella');
    });

    it('changing a setting stops a preview but not a reply being read in the chat', async () => {
        const stop = vi.fn();
        useReadAloudStore.setState({ messageId: 's1:7', status: 'playing', stop });
        render(<ReadAloudSettings />);
        fireEvent.change(await screen.findByLabelText('Speed'), { target: { value: '150' } });
        await waitFor(() => expect(mockedApi.updateSpeechSettings).toHaveBeenCalledWith({ speed: 150 }));
        expect(stop).not.toHaveBeenCalled();
        useReadAloudStore.setState({ messageId: 'settings:preview' });
        fireEvent.change(screen.getByLabelText('Speed'), { target: { value: '75' } });
        expect(stop).toHaveBeenCalled();
    });

    it('saves a new voice, speed and auto-read to the server', async () => {
        render(<ReadAloudSettings />);
        fireEvent.change(await screen.findByLabelText('Voice'), { target: { value: 'bm_george' } });
        await waitFor(() => expect(mockedApi.updateSpeechSettings).toHaveBeenCalledWith({ voice: 'bm_george' }));
        await waitFor(() => expect((screen.getByLabelText('Voice') as HTMLSelectElement).value).toBe('bm_george'));

        fireEvent.change(screen.getByLabelText('Speed'), { target: { value: '150' } });
        await waitFor(() => expect(mockedApi.updateSpeechSettings).toHaveBeenCalledWith({ speed: 150 }));

        fireEvent.click(screen.getByRole('checkbox', { name: 'Read each reply aloud when it finishes' }));
        await waitFor(() => expect(mockedApi.updateSpeechSettings).toHaveBeenCalledWith({ auto: true }));
        await waitFor(() => expect(useReadAloudStore.getState().settings?.auto).toBe(true));
    });

    it('says why it could not save, in the pane', async () => {
        mockedApi.updateSpeechSettings.mockRejectedValue(
            new api.ApiError('friendly', 500, 'config.json is not valid JSON', null),
        );
        render(<ReadAloudSettings />);
        fireEvent.change(await screen.findByLabelText('Speed'), { target: { value: '75' } });
        expect(await screen.findByRole('alert')).toHaveProperty(
            'textContent',
            "Couldn't save the read-aloud settings: config.json is not valid JSON",
        );
    });

    it('says reading aloud is not offered here instead of showing its controls', async () => {
        mockedApi.getSpeechSettings.mockResolvedValue({
            ...SETTINGS, available: false, unavailable_reason: "Reading aloud and dictation aren't offered on macOS yet",
        });
        render(<ReadAloudSettings />);
        expect((await screen.findByRole('status')).textContent).toContain("Reading aloud isn't offered on this computer yet");
        expect(screen.queryByLabelText('Voice')).toBeNull();
        expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
        expect(screen.queryByRole('checkbox')).toBeNull();
    });

    it('says why it could not load instead of showing empty controls', async () => {
        mockedApi.getSpeechSettings.mockRejectedValue(new api.ApiError('friendly', 503, 'server down', null));
        render(<ReadAloudSettings />);
        expect((await screen.findByRole('alert')).textContent).toContain('server down');
        expect(screen.queryByLabelText('Voice')).toBeNull();
    });
});
