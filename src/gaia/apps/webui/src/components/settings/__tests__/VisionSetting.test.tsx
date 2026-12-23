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

    it('says a chat model Lemonade labels vision is untested, and offers no untested reader with untested backends off', async () => {
        const labelled = entry({ id: 'my-vision', name: 'My vision model', roles: ['chat'], planned: true, downloaded: true, vision_label: true, gaia_model: false });
        mockedApi.getSetupPlan.mockResolvedValue(plan([labelled, GEMMA_ON_DISK, { ...GPT_OSS, downloaded: true }]));
        render(<VisionSetting />);
        await screen.findByLabelText('Reading images');
        expect(screen.getByText(/hasn't been tested for reading images/)).toBeInTheDocument();
        expect(screen.queryByRole('option', { name: /My vision model/ })).not.toBeInTheDocument();
        expect(screen.queryByRole('option', { name: /gpt-oss 20B/ })).not.toBeInTheDocument();
    });

    it('lets the user pick a chat model Lemonade labels vision, tagged untested, with untested backends on', async () => {
        const labelled = entry({ id: 'my-vision', name: 'My vision model', roles: ['chat'], planned: true, downloaded: true, vision_label: true, gaia_model: false });
        const initial = plan([labelled, GEMMA_ON_DISK, { ...GPT_OSS, downloaded: true }], { experimental_backends: true });
        mockedApi.getSetupPlan.mockResolvedValue(initial);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...initial, vision_model: labelled.id });
        render(<VisionSetting />);
        const select = await screen.findByLabelText('Reading images');
        expect(screen.getByText(/hasn't been tested for reading images/)).toBeInTheDocument();
        expect(select).toHaveValue('');
        expect(screen.getByRole('option', { name: 'Chosen by GAIA' })).toBeInTheDocument();
        expect(screen.getByRole('option', { name: 'My vision model (Untested)' })).toBeInTheDocument();
        expect(screen.queryByRole('option', { name: /gpt-oss 20B/ })).not.toBeInTheDocument();

        fireEvent.change(select, { target: { value: labelled.id } });
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledWith(labelled.id));
        await waitFor(() => expect(select).toHaveValue(labelled.id));
    });

    it('offers another downloaded vision-labeled model as untested, with untested backends on', async () => {
        const other = entry({ id: 'custom-vl', name: 'Custom VL', roles: ['chat'], downloaded: true, vision_label: true, gaia_model: false });
        const p = plan([QWEN_CHAT, GEMMA_ON_DISK, other], { experimental_backends: true });
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...p, vision_model: other.id });
        render(<VisionSetting />);
        const select = await screen.findByLabelText('Reading images');
        expect(screen.getByRole('option', { name: 'Custom VL (Untested)' })).toBeInTheDocument();
        fireEvent.change(select, { target: { value: other.id } });
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledWith(other.id));
        await waitFor(() => expect(select).toHaveValue(other.id));
    });

    it('hides non-chat GPU vision models when chat runs on NPU, while keeping a vision-labeled NPU chat model pickable', async () => {
        const npuChat = entry({ id: 'custom-npu-vlm-FLM', name: 'Custom NPU VLM', recipe: 'flm', roles: ['chat'], planned: true, downloaded: true, vision_label: true, gaia_model: false });
        const p = plan([npuChat, GEMMA_ON_DISK], { experimental_backends: true });
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...p, vision_model: npuChat.id });
        render(<VisionSetting />);
        const select = await screen.findByLabelText('Reading images');
        expect(screen.getByRole('option', { name: 'Custom NPU VLM (Untested)' })).toBeInTheDocument();
        expect(screen.queryByRole('option', { name: /Gemma 4 E4B/ })).not.toBeInTheDocument();
        fireEvent.change(select, { target: { value: npuChat.id } });
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledWith(npuChat.id));
    });

    it('shows why saving failed', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN_CHAT, GEMMA_ON_DISK]));
        mockedApi.chooseSetupVisionModel.mockRejectedValue(new Error('Gemma-4-E4B-it-GGUF can\'t read images.'));
        render(<VisionSetting />);
        fireEvent.change(await screen.findByLabelText('Reading images'), { target: { value: GEMMA.id } });
        expect(await screen.findByRole('alert')).toHaveTextContent("can't read images");
    });
});
