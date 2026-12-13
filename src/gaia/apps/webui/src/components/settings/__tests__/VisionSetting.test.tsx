// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { VisionSetting } from '../VisionSetting';
import { GEMMA, GPT_OSS, QWEN_READS, entry, plan } from '../../setup/__tests__/fixtures';

vi.mock('../../../services/api');
const mockedApi = vi.mocked(api);

const QWEN_CHAT = { ...QWEN_READS, planned: true, downloaded: true };
const GEMMA_ON_DISK = { ...GEMMA, planned: false, downloaded: true };

beforeEach(() => vi.clearAllMocks());

describe('Reading images in Settings', () => {
    it('lets the user clear a saved vision model once the chat model reads images (#10222)', async () => {
        const saved = plan([QWEN_CHAT, GEMMA_ON_DISK], { vision_model: GEMMA.id });
        mockedApi.getSetupPlan.mockResolvedValue(saved);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...saved, vision_model: null });
        render(<VisionSetting />);
        const select = await screen.findByLabelText('Reading images');
        expect(select).toHaveValue(GEMMA.id);
        fireEvent.change(select, { target: { value: '' } });
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledWith(null));
        await waitFor(() => expect(select).toHaveValue(''));
        expect(screen.getByRole('option', { name: 'Use the chat model' })).toBeInTheDocument();
    });

    it('can pick another tested model to read images', async () => {
        const p = plan([QWEN_CHAT, GEMMA_ON_DISK]);
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...p, vision_model: GEMMA.id });
        render(<VisionSetting />);
        fireEvent.change(await screen.findByLabelText('Reading images'), { target: { value: GEMMA.id } });
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledWith(GEMMA.id));
    });

    it('says a chat model Lemonade labels vision is untested for it, and offers no untested reader', async () => {
        const labelled = entry({ id: 'my-vision', name: 'My vision model', roles: ['chat'], planned: true, downloaded: true, vision_label: true, gaia_model: false });
        mockedApi.getSetupPlan.mockResolvedValue(plan([labelled, GEMMA_ON_DISK, { ...GPT_OSS, downloaded: true }]));
        render(<VisionSetting />);
        await screen.findByLabelText('Reading images');
        expect(screen.getByText(/hasn't been tested for reading images/)).toBeInTheDocument();
        expect(screen.getByRole('option', { name: 'Chosen by GAIA' })).toBeInTheDocument();
        expect(screen.queryByRole('option', { name: 'My vision model' })).not.toBeInTheDocument();
        expect(screen.queryByRole('option', { name: 'gpt-oss 20B' })).not.toBeInTheDocument();
    });

    it('shows why saving failed', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN_CHAT, GEMMA_ON_DISK]));
        mockedApi.chooseSetupVisionModel.mockRejectedValue(new Error('Gemma-4-E4B-it-GGUF can\'t read images.'));
        render(<VisionSetting />);
        fireEvent.change(await screen.findByLabelText('Reading images'), { target: { value: GEMMA.id } });
        expect(await screen.findByRole('alert')).toHaveTextContent("can't read images");
    });
});
