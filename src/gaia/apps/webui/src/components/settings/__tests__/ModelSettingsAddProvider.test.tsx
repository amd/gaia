// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelSettings } from '../ModelSettings';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import { LostModelActions } from '../../LostModelActions';
import * as api from '../../../services/api';
import * as thinkingApi from '../../../services/thinkingApi';
import * as providersApi from '../../../services/providersApi';
import { mockSetupApis } from '../../../test/setupApiMocks';
import type { ActiveModel, LostModel, ProviderInfo } from '../../../types';

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    const mocked = Object.fromEntries(Object.entries(real).map(([k, v]) => [k, typeof v === 'function' ? vi.fn() : v]));
    // The error class stays real, so a 409 reads as one.
    return { ...mocked, ApiError: real.ApiError };
});
vi.mock('../../../services/thinkingApi');
vi.mock('../../../services/providersApi');

const mockedApi = vi.mocked(api);
const mockedThinking = vi.mocked(thinkingApi);
const mockedProviders = vi.mocked(providersApi);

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
    useChatStore.setState({ systemStatus: null, settingsProvider: null, settingsJump: null });
    mockedApi.getSpending.mockResolvedValue({
        month: '2026-12', total_usd: 0, turns: 0, unpriced_turns: 0, unreported_turns: 0, limit_usd: null, state: 'no_limit', by_model: [], price_source: 'list price', may_raise: true,
    });
    mockedApi.listProviderModels.mockResolvedValue({ provider: 'local', models: [] });
    mockedApi.getActiveModel.mockResolvedValue(LOCAL_ACTIVE);
    mockedApi.getContextCap.mockResolvedValue({ max_context_tokens: null, min: 8192, max: 16777216, options: [32768, 65536, 131072, 262144, 524288, 1048576], note: null });
    mockedThinking.getThinkingChoice.mockResolvedValue({ model: 'm', display_name: 'm', chosen: null, options: [] });
    mockedApi.getContextChoice.mockResolvedValue({
        model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B', chosen: null, automatic: 65536,
        min: 65536, max_fit: 65536, options: [65536], loaded_ctx: null, memory_source: 'AMD iGPU', note: null,
    });
    withProviders();
});

describe('the form a lost model opens', () => {
    const lost = (provider_name: string | null): LostModel => ({
        reason_code: provider_name ? 'provider_gone' : 'not_found', message: 'gone', name: 'some-model', provider_name,
    });
    async function openFrom(provider: string | null) {
        render(<><LostModelActions lost={lost(provider)} className="link-btn" onPick={() => {}} /><ModelSettings /></>);
        await screen.findByRole('radio', { name: /Add provider/ });
        fireEvent.click(screen.getByRole('button', { name: provider ? /^Reconnect/ : 'Connect a provider' }));
        return screen.findByRole('region', { name: 'Add a cloud provider' });
    }

    it('selects the lost provider when the form lists it, whatever was open before', async () => {
        render(<><LostModelActions lost={lost('Venice')} className="link-btn" onPick={() => {}} /><ModelSettings /></>);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        fireEvent.change(await screen.findByLabelText('Provider'), { target: { value: 'other' } });
        fireEvent.click(screen.getByRole('button', { name: /^Reconnect/ }));
        expect(screen.getByLabelText('Provider')).toHaveValue('venice');
        expect(screen.getByLabelText('API key')).toHaveValue('');
    });

    it('opens the custom option with the name filled in when the form does not list it', async () => {
        const card = await openFrom('Nimbus');
        expect(within(card).getByLabelText('Provider')).toHaveValue('other');
        expect(within(card).getByLabelText('Name')).toHaveValue('Nimbus');
        expect(within(card).getByLabelText('API address')).toHaveValue('');
        expect(within(card).getByLabelText('API key')).toHaveValue('');
        expect(within(card).getByRole('button', { name: /Add and connect/ })).toBeDisabled();
    });

    it('reopens after another tab, and Add provider itself starts blank', async () => {
        await openFrom('Nimbus');
        fireEvent.click(screen.getByRole('radio', { name: /Local/ }));
        fireEvent.click(screen.getByRole('button', { name: /^Reconnect/ }));
        expect(await screen.findByLabelText('Name')).toHaveValue('Nimbus');
        fireEvent.click(screen.getByRole('radio', { name: /Local/ }));
        fireEvent.click(screen.getByRole('radio', { name: /Add provider/ }));
        expect(await screen.findByLabelText('Provider')).toHaveValue('venice');
    });

    it('opens on the first provider when none is on record', async () => {
        const card = await openFrom(null);
        expect(within(card).getByLabelText('Provider')).toHaveValue('venice');
        expect(within(card).getByLabelText('API key')).toHaveValue('');
    });
});

describe('ModelSettings add provider', () => {
    it('adds Venice from the dropdown with only its key', async () => {
        mockedProviders.addProvider.mockResolvedValue({ ...VENICE, remembered: true, remember_error: null });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        expect(within(card).getByLabelText('Provider')).toHaveValue('venice');
        expect(within(card).queryByLabelText('Name')).toBeNull();
        expect(within(card).getByText('https://api.venice.ai/api/v1')).toBeVisible();
        const add = within(card).getByRole('button', { name: /Add and connect/ });

        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'vk_test_000' } });
        withProviders(VENICE);
        fireEvent.click(add);

        await waitFor(() => expect(mockedProviders.addProvider).toHaveBeenCalledWith({
            name: 'Venice', base_url: 'https://api.venice.ai/api/v1', api_key: 'vk_test_000',
        }));
        const venice = await screen.findByRole('region', { name: 'Venice' });
        expect(await within(venice).findByText('Added Venice. Pick one of its models below.')).toBeVisible();
        expect(screen.getByRole('radio', { name: /Venice/ })).toHaveAttribute('aria-checked', 'true');
    });

    it('sends a blank key, so Lemonade can use the one it has', async () => {
        const noKey = 'Lemonade has no key for Mistral yet.';
        mockedProviders.addProvider.mockRejectedValueOnce(new Error(noKey))
            .mockResolvedValue({ ...VENICE, id: 'mistral', name: 'Mistral', remembered: false, remember_error: null });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        fireEvent.change(within(card).getByLabelText('Provider'), { target: { value: 'other' } });
        const add = within(card).getByRole('button', { name: /Add and connect/ });
        fireEvent.change(within(card).getByLabelText('Name'), { target: { value: 'Mistral' } });
        expect(add).toBeDisabled();
        fireEvent.change(within(card).getByLabelText('API address'), { target: { value: 'https://api.mistral.ai/v1' } });
        expect(within(card).getByLabelText('API key')).toHaveValue('');
        expect(within(card).getByLabelText('API key')).toHaveAccessibleDescription('Leave it blank if Lemonade already has a key for this provider.');
        expect(add).toBeEnabled();

        fireEvent.click(add);
        expect(await within(card).findByText(noKey)).toBeVisible();
        withProviders({ ...VENICE, id: 'mistral', name: 'Mistral' });
        fireEvent.click(add);
        expect(await screen.findByRole('region', { name: 'Mistral' })).toBeInTheDocument();
        expect(mockedProviders.addProvider).toHaveBeenCalledTimes(2);
        expect(mockedProviders.addProvider).toHaveBeenLastCalledWith({
            name: 'Mistral', base_url: 'https://api.mistral.ai/v1', api_key: '',
        });
    });

    it('shows an error from the server and keeps the form filled', async () => {
        mockedProviders.addProvider.mockRejectedValue(new Error('Venice did not accept that key (no models were discovered). Check the key and try again.'));
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        fireEvent.change(within(card).getByLabelText('Provider'), { target: { value: 'other' } });
        fireEvent.change(within(card).getByLabelText('Name'), { target: { value: 'Venice' } });
        fireEvent.change(within(card).getByLabelText('API address'), { target: { value: 'https://api.venice.ai/api/v1' } });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'bad' } });
        fireEvent.click(within(card).getByRole('button', { name: /Add and connect/ }));
        expect(await within(card).findByText(/did not accept that key/)).toBeVisible();
        expect(within(card).getByLabelText('Name')).toHaveValue('Venice');
    });

    it('adds another API by name and address, and leaves Venice out once it is added', async () => {
        withProviders(VENICE);
        mockedProviders.addProvider.mockResolvedValue({ ...VENICE, id: 'acme', name: 'Acme', remembered: true, remember_error: null });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        const choice = within(card).getByLabelText('Provider');
        expect(choice).toHaveValue('other');
        expect(within(choice).queryByRole('option', { name: 'Venice' })).toBeNull();
        fireEvent.change(within(card).getByLabelText('Name'), { target: { value: 'Acme' } });
        fireEvent.change(within(card).getByLabelText('API address'), { target: { value: 'https://api.acme.test/v1' } });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'k' } });
        fireEvent.click(within(card).getByRole('button', { name: /Add and connect/ }));
        await waitFor(() => expect(mockedProviders.addProvider).toHaveBeenCalledWith({
            name: 'Acme', base_url: 'https://api.acme.test/v1', api_key: 'k',
        }));
    });

    it("asks before adding to the user's own Lemonade Server, then adds with the yes", async () => {
        const ask = "Your Lemonade Server at http://localhost:13305/api/v1 doesn't have Venice set up.";
        const refusal = new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask });
        mockedProviders.addProvider.mockRejectedValueOnce(refusal).mockResolvedValue({ ...VENICE, remembered: true, remember_error: null });
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'vk_test_000' } });
        fireEvent.click(within(card).getByRole('button', { name: /Add and connect/ }));
        const sheet = await screen.findByRole('alertdialog', { name: 'Add Venice to your Lemonade Server?' });
        expect(sheet).toHaveTextContent(ask);
        expect(mockedProviders.addProvider).toHaveBeenCalledTimes(1);
        expect(mockedProviders.addProvider.mock.calls[0][0]).not.toHaveProperty('allow_server_change', true);
        withProviders(VENICE);
        fireEvent.click(within(sheet).getByRole('button', { name: 'Add it' }));
        await waitFor(() => expect(mockedProviders.addProvider).toHaveBeenLastCalledWith({
            name: 'Venice', base_url: 'https://api.venice.ai/api/v1', api_key: 'vk_test_000', allow_server_change: true,
        }));
        expect(await screen.findByRole('region', { name: 'Venice' })).toBeInTheDocument();
    });

    it("adds nothing when the user says no to changing their server", async () => {
        const ask = "Your Lemonade Server doesn't have Venice set up.";
        mockedProviders.addProvider.mockRejectedValueOnce(new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask }));
        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Add provider/ }));
        const card = await screen.findByRole('region', { name: 'Add a cloud provider' });
        fireEvent.change(within(card).getByLabelText('API key'), { target: { value: 'vk_test_000' } });
        fireEvent.click(within(card).getByRole('button', { name: /Add and connect/ }));
        const sheet = await screen.findByRole('alertdialog', { name: 'Add Venice to your Lemonade Server?' });
        fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
        expect(mockedProviders.addProvider).toHaveBeenCalledTimes(1);
        expect(within(card).getByLabelText('API key')).toHaveValue('vk_test_000');
    });

    it('shows an added provider with its address and removes it after confirming', async () => {
        withProviders(VENICE);
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'venice', models: [] });
        mockedProviders.removeProvider.mockResolvedValue({ removed: 'venice', cleared: [] });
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
        await waitFor(() => expect(mockedProviders.removeProvider).toHaveBeenCalledWith('venice'));
        await waitFor(() => expect(screen.queryByRole('radio', { name: /Venice/ })).toBeNull());
        expect(await screen.findByText('Removed Venice.')).toBeVisible();
    });
});
