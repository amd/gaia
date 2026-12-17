// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CloudMediaChoice } from '../CloudMediaChoice';
import * as cloudApi from '../../../services/cloudMediaApi';

vi.mock('../../../services/cloudMediaApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/cloudMediaApi')>();
    return { ...actual, getCloudMediaSettings: vi.fn(), updateCloudMediaSettings: vi.fn() };
});

const mocked = vi.mocked(cloudApi);

const XAI: cloudApi.CloudModelChoice = {
    value: 'venice:tts-xai-v1',
    provider: 'venice',
    provider_name: 'Venice',
    model: 'tts-xai-v1',
    label: 'xAI voice',
    price: '$0.019 per 1,000 characters',
    sizes: [],
    voices: ['eve', 'rex'],
    default_voice: 'eve',
    has_key: true,
};

const IMAGE: cloudApi.CloudModelChoice = {
    value: 'venice:z-image-turbo',
    provider: 'venice',
    provider_name: 'Venice',
    model: 'z-image-turbo',
    label: 'Z-Image Turbo',
    price: '$0.01 per image',
    sizes: ['1024x1024', '1536x1024'],
    voices: [],
    default_voice: null,
    has_key: true,
};

function settings(over: Partial<cloudApi.CloudMediaSettings> = {}): cloudApi.CloudMediaSettings {
    return {
        blocked: false,
        image: { value: null, voice: null, size: null, choices: [IMAGE], problem: null },
        speech: { value: null, voice: null, size: null, choices: [XAI], problem: null },
        transcription: { value: null, voice: null, size: null, choices: [], problem: null },
        ...over,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
});

describe('CloudMediaChoice', () => {
    it('shows nothing when no tested cloud model is on an added provider', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings());
        const { container } = render(<CloudMediaChoice feature="transcription" />);
        await waitFor(() => expect(mocked.getCloudMediaSettings).toHaveBeenCalled());
        expect(container.textContent).toBe('');
    });

    it('offers This PC and each tested model with its price', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings());
        render(<CloudMediaChoice feature="speech" />);
        const select = await screen.findByLabelText('Where the voice runs');
        const options = within(select).getAllByRole('option').map((o) => o.textContent);
        expect(options[0]).toBe('This PC');
        expect(options[1]).toContain('Venice · xAI voice');
        expect(options[1]).toContain('$0.019 per 1,000 characters');
        expect((select as HTMLSelectElement).value).toBe('');
    });

    it('saves a cloud pick, then shows its voices and what is sent', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings());
        mocked.updateCloudMediaSettings.mockResolvedValue(settings({
            speech: { value: 'venice:tts-xai-v1', voice: null, size: null, choices: [XAI], problem: null },
        }));
        const onCloud = vi.fn();
        render(<CloudMediaChoice feature="speech" onCloudChange={onCloud} />);
        fireEvent.change(await screen.findByLabelText('Where the voice runs'), { target: { value: 'venice:tts-xai-v1' } });
        await waitFor(() => expect(mocked.updateCloudMediaSettings).toHaveBeenCalledWith({ feature: 'speech', value: 'venice:tts-xai-v1' }));
        const voice = await screen.findByLabelText('Cloud voice');
        expect((voice as HTMLSelectElement).value).toBe('eve');
        expect(screen.getByText(/Text read aloud goes to Venice/)).toBeTruthy();
        expect(onCloud).toHaveBeenLastCalledWith(true);
    });

    it('offers the cloud image sizes', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings({
            image: { value: 'venice:z-image-turbo', voice: null, size: '1536x1024', choices: [IMAGE], problem: null },
        }));
        render(<CloudMediaChoice feature="image" />);
        const size = await screen.findByLabelText('Cloud image size');
        expect((size as HTMLSelectElement).value).toBe('1536x1024');
    });

    it('asks for a key when the provider has none', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings({
            image: { value: 'venice:z-image-turbo', voice: null, size: null, choices: [{ ...IMAGE, has_key: false }], problem: null },
        }));
        render(<CloudMediaChoice feature="image" />);
        expect(await screen.findByText(/no API key for Venice/)).toBeTruthy();
        expect(screen.getByRole('button', { name: 'Add the key' })).toBeTruthy();
    });

    it('keeps a saved pick under Local only and says it is not used', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings({
            blocked: true,
            image: { value: 'venice:z-image-turbo', voice: null, size: null, choices: [], problem: 'Local only is on' },
        }));
        render(<CloudMediaChoice feature="image" />);
        const select = await screen.findByLabelText('Where images are made');
        expect((select as HTMLSelectElement).value).toBe('venice:z-image-turbo');
        expect(screen.getByRole('alert').textContent).toMatch(/Local only is on, so GAIA won't use this cloud choice/);
    });

    it('shows why a save was refused', async () => {
        mocked.getCloudMediaSettings.mockResolvedValue(settings());
        mocked.updateCloudMediaSettings.mockRejectedValue(new Error('provider gone'));
        render(<CloudMediaChoice feature="image" />);
        fireEvent.change(await screen.findByLabelText('Where images are made'), { target: { value: 'venice:z-image-turbo' } });
        expect(await screen.findByText(/Couldn't save where this runs: Error: provider gone/)).toBeTruthy();
    });
});
