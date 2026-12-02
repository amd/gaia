// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelSettings } from '../ModelSettings';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import { mockSetupApis } from '../../../test/setupApiMocks';
import type { ActiveModel, ProviderInfo } from '../../../types';

vi.mock('../../../services/api');

const mockedApi = vi.mocked(api);

const LOCAL_ACTIVE: ActiveModel = {
    provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
};
const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };
const VENICE: ProviderInfo = {
    id: 'venice', name: 'Venice', remote: true, custom: true, registered: true, models_discovered: true,
    key_source: 'lemonade', key_hint: 'mbC0', env_var: 'LEMONADE_VENICE_API_KEY',
    base_url: 'https://api.venice.ai/api/v1',
    privacy_notice: 'Chat history is sent to Venice (api.venice.ai). Usage may incur charges.',
};

function withProviders(...extra: ProviderInfo[]) {
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, ...extra], active: LOCAL_ACTIVE, lemonade_error: null });
}

beforeEach(() => {
    vi.clearAllMocks();
    mockSetupApis(mockedApi);
    useModelStore.setState({ active: LOCAL_ACTIVE, error: null, restoreNotice: null });
    useChatStore.setState({ systemStatus: null, settingsProvider: null });
    mockedApi.getSpending.mockResolvedValue({
        month: '2026-12', total_usd: 0, turns: 0, unpriced_turns: 0, unreported_turns: 0, limit_usd: null, state: 'no_limit', by_model: [], price_source: 'list price',
    });
    mockedApi.listProviderModels.mockResolvedValue({ provider: 'local', models: [] });
    mockedApi.getActiveModel.mockResolvedValue(LOCAL_ACTIVE);
    mockedApi.getContextChoice.mockResolvedValue({
        model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B', chosen: null, automatic: 65536,
        min: 65536, max_fit: 65536, options: [65536], loaded_ctx: null, memory_source: 'AMD iGPU', note: null,
    });
    withProviders();
});

describe('ModelSettings add provider', () => {
    it('adds a provider from the Add provider tab and opens it', async () => {
        mockedApi.addProvider.mockResolvedValue({ ...VENICE, remembered: true, remember_error: null });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        const add = within(card).getByRole('button', { name: /Add and connect/ });
        expect(add).toBeDisabled();

        fireEvent.change(within(card).getByLabelText('Name'), { target: { value: 'Venice' } });
        fireEvent.change(within(card).getByLabelText('API address'), { target: { value: 'https://api.venice.ai/api/v1' } });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'vk_test_000' } });
        withProviders(VENICE);
        fireEvent.click(add);

        await waitFor(() => expect(mockedApi.addProvider).toHaveBeenCalledWith({
            name: 'Venice', base_url: 'https://api.venice.ai/api/v1', api_key: 'vk_test_000',
        }));
        const venice = await screen.findByRole('region', { name: 'Venice' });
        expect(await within(venice).findByText('Added Venice. Pick one of its models below.')).toBeVisible();
        expect(screen.getByRole('radio', { name: /Venice/ })).toHaveAttribute('aria-checked', 'true');
    });

    it('shows an error from the server and keeps the form filled', async () => {
        mockedApi.addProvider.mockRejectedValue(new Error('Venice did not accept that key (no models were discovered). Check the key and try again.'));
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        fireEvent.change(within(card).getByLabelText('Name'), { target: { value: 'Venice' } });
        fireEvent.change(within(card).getByLabelText('API address'), { target: { value: 'https://api.venice.ai/api/v1' } });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'bad' } });
        fireEvent.click(within(card).getByRole('button', { name: /Add and connect/ }));
        expect(await within(card).findByText(/did not accept that key/)).toBeVisible();
        expect(within(card).getByLabelText('Name')).toHaveValue('Venice');
    });

    it('shows an added provider with its address and removes it after confirming', async () => {
        withProviders(VENICE);
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'venice', models: [] });
        mockedApi.removeProvider.mockResolvedValue({ removed: 'venice', cleared: [] });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Venice/ }));
        const card = await screen.findByRole('region', { name: 'Venice' });
        expect(within(card).getByText('https://api.venice.ai/api/v1')).toBeVisible();
        expect(within(card).getByText(/hasn't tested this provider/)).toBeVisible();
        expect(mockedApi.getCloudPrices).not.toHaveBeenCalled();

        fireEvent.click(within(card).getByRole('button', { name: /Remove provider/ }));
        const dialog = await screen.findByRole('alertdialog', { name: 'Remove Venice?' });
        withProviders();
        fireEvent.click(within(dialog).getByRole('button', { name: 'Remove provider' }));
        await waitFor(() => expect(mockedApi.removeProvider).toHaveBeenCalledWith('venice'));
        await waitFor(() => expect(screen.queryByRole('radio', { name: /Venice/ })).toBeNull());
        expect(await screen.findByText('Removed Venice.')).toBeVisible();
    });
});
