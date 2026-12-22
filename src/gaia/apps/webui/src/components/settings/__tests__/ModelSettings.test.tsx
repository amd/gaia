// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { StrictMode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentSettings } from '../AgentSettings';
import { ModelSettings } from '../ModelSettings';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import * as providersApi from '../../../services/providersApi';
import * as thinkingApi from '../../../services/thinkingApi';
import { mockSetupApis, NO_AGENT_DOWNLOAD, SETTINGS } from '../../../test/setupApiMocks';
import { runModesView } from '../../../test/runModes';
import type { ActiveModel, ProviderInfo, ProviderModel } from '../../../types';

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    const mocked = Object.fromEntries(Object.entries(real).map(([k, v]) => [k, typeof v === 'function' ? vi.fn() : v]));
    // The error class stays real, so a tagged 409 reads as one.
    return { ...mocked, ApiError: real.ApiError };
});
vi.mock('../../../services/providersApi');
vi.mock('../../../services/thinkingApi');

const mockedApi = vi.mocked(api);
const mockedProvidersApi = vi.mocked(providersApi);
const mockedThinking = vi.mocked(thinkingApi);

const LOCAL_ACTIVE: ActiveModel = {
    provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
};
const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };

function fireworks(over: Partial<ProviderInfo> = {}): ProviderInfo {
    return {
        id: 'fireworks', name: 'Fireworks AI', remote: true, models_discovered: false, key_source: null,
        env_var: 'FIREWORKS_API_KEY', privacy_notice: 'Chat history is sent to Fireworks AI.', ...over,
    };
}

function withProviders(fw: ProviderInfo) {
    mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, fw], active: LOCAL_ACTIVE, lemonade_error: null });
}

async function openFireworks() {
    render(<ModelSettings />);
    fireEvent.click(await screen.findByRole('radio', { name: /Fireworks AI/ }));
    return screen.findByRole('region', { name: 'Fireworks AI' });
}

beforeEach(() => {
    vi.clearAllMocks();
    mockSetupApis(mockedApi);
    useModelStore.setState({ active: LOCAL_ACTIVE, error: null, restoreNotice: null });
    mockedApi.getCloudPrices.mockResolvedValue({ provider: 'fireworks', models: [], source: null, note: 'Prices are set by the organization that runs the gateway.' });
    mockedApi.getSpending.mockResolvedValue({
        month: '2026-10', total_usd: 0, turns: 0, unpriced_turns: 0, unreported_turns: 0, limit_usd: null, state: 'no_limit', by_model: [], price_source: 'list price', may_raise: true,
    });
    useChatStore.setState({ systemStatus: null, settingsProvider: null });
    withProviders(fireworks());
    mockedApi.listProviderModels.mockResolvedValue({ provider: 'local', models: [] });
    mockedApi.getActiveModel.mockResolvedValue(LOCAL_ACTIVE);
    mockedApi.getContextCap.mockResolvedValue({ max_context_tokens: null, min: 8192, max: 16777216, options: [32768, 65536, 131072, 262144, 524288, 1048576], note: null });
    mockedThinking.getThinkingChoice.mockResolvedValue({ model: 'm', display_name: 'm', chosen: null, options: [] });
    mockedApi.getContextChoice.mockResolvedValue({
        model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B', chosen: null, automatic: 65536,
        min: 65536, max_fit: 65536, options: [65536], loaded_ctx: null, memory_source: 'AMD iGPU', note: null,
    });
});

describe('AgentSettings', () => {
    it('picks the agent at the top of the page; the comparison says when a switch applies', async () => {
        mockedApi.updateSettings.mockResolvedValue({ ...SETTINGS, flagship_agent: 'gaiacpp' });
        render(<AgentSettings />);
        const card = await screen.findByRole('region', { name: 'Agent' });
        fireEvent.click(await within(card).findByRole('button', { name: 'Compare the two' }));
        expect(within(card).getByText('A switch applies from the next message in every chat.')).toBeVisible();
        fireEvent.click(await within(card).findByRole('radio', { name: /gaiacpp/ }));
        expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' });
        await waitFor(() => expect(within(card).getByRole('radio', { name: /gaiacpp/ })).toHaveAttribute('aria-checked', 'true'));
    });
});

describe('ModelSettings provider keys', () => {
    it('opens on the provider "Add your key" named, not the one in use', async () => {
        useChatStore.getState().openSettings('model', 'fireworks');
        render(<ModelSettings />);
        const card = await screen.findByRole('region', { name: 'Fireworks AI' });
        expect(within(card).getByLabelText('Fireworks AI API key')).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: /Fireworks AI/ })).toHaveAttribute('aria-checked', 'true');
    });

    it('keeps cloud providers visible but blocked under Local only', async () => {
        withProviders(fireworks({ blocked: true, blocked_reason: 'run a command instead' }));
        render(<ModelSettings />);

        const tab = await screen.findByRole('radio', { name: /Fireworks AI/ });
        expect(tab).toBeDisabled();
        expect(tab).toHaveAttribute('title', 'Blocked by Local only. Turn it off in Settings to use cloud models.');
        expect(mockedApi.listProviderModels).toHaveBeenCalledWith('local');
        expect(mockedApi.listProviderModels).not.toHaveBeenCalledWith('fireworks');
    });

    it('says when the models shown are known ones, because the list is down', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored', known_models: true }));
        const card = await openFireworks();
        expect(within(card).getByRole('status')).toHaveTextContent(/can't list its models.*Your key still works.*out of date/);
    });

    it('shows a working key as masked, with its ending and connected', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored', key_hint: 'a1b2' }));
        const card = await openFireworks();
        const saved = within(card).getByLabelText('Saved Fireworks AI API key');
        expect(saved).toHaveAttribute('readonly');
        expect((saved as HTMLInputElement).value).toMatch(/^•+ a1b2$/);
        expect(within(card).getByText('Connected')).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument();
    });

    it('offers Reconnect only when the saved key is not connected', async () => {
        withProviders(fireworks({ models_discovered: false, key_source: 'stored', key_hint: 'a1b2' }));
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({ ...fireworks(), remembered: true, remember_error: null });
        const card = await openFireworks();
        expect(within(card).getByText('Not connected')).toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: 'Reconnect' }));
        await waitFor(() => expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('fireworks', { api_key: undefined }, expect.any(Function), expect.any(Function)));
    });

    it('replaces a saved key only after asking for a new one', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored', key_hint: 'a1b2' }));
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({ ...fireworks(), remembered: true, remember_error: null });
        const card = await openFireworks();
        expect(within(card).queryByLabelText('Fireworks AI API key')).not.toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: 'Replace' }));
        expect(within(card).getByRole('button', { name: 'Save key' })).toBeDisabled();
        fireEvent.change(within(card).getByLabelText('Fireworks AI API key'), { target: { value: 'fw-new' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Save key' }));
        await waitFor(() => expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('fireworks', { api_key: 'fw-new' }, expect.any(Function), expect.any(Function)));
        expect(await within(card).findByLabelText('Saved Fireworks AI API key')).toBeInTheDocument();
    });

    it('cancelling a replacement keeps the saved key and drops what was typed', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored', key_hint: 'a1b2' }));
        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Replace' }));
        fireEvent.change(within(card).getByLabelText('Fireworks AI API key'), { target: { value: 'fw-new' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Cancel' }));
        expect(within(card).getByLabelText('Saved Fireworks AI API key')).toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: 'Replace' }));
        expect(within(card).getByLabelText('Fireworks AI API key')).toHaveValue('');
        expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
    });

    it('an environment key can be neither replaced nor removed here', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'environment' }));
        const card = await openFireworks();
        expect(within(card).getByLabelText('Saved Fireworks AI API key')).toHaveValue('From your environment (FIREWORKS_API_KEY)');
        expect(within(card).queryByRole('button', { name: 'Replace' })).not.toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Remove key' })).not.toBeInTheDocument();
    });

    it('an environment key GAIA handed over can be replaced but not removed', async () => {
        withProviders(fireworks({ key_source: 'environment', key_from_gaia_env: true }));
        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Replace' }));
        expect(within(card).getByLabelText('Fireworks AI API key')).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Remove key' })).not.toBeInTheDocument();
    });

    it('a key that is not connected says why there are no models and offers to connect', async () => {
        withProviders(fireworks({ key_source: 'environment', models_discovered: false }));
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({ ...fireworks({ key_source: 'environment', models_discovered: true }), remembered: false, remember_error: null });
        const card = await openFireworks();
        expect(within(card).getByLabelText('Saved Fireworks AI API key')).toHaveValue('From your environment (FIREWORKS_API_KEY)');
        expect(within(card).getByText('Not connected')).toBeInTheDocument();
        expect(within(card).getByText('Fireworks AI has your key but is not connected yet, so no models are listed.')).toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: 'Reconnect' }));
        await waitFor(() => expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('fireworks', { api_key: undefined }, expect.any(Function), expect.any(Function)));
    });

    it('a connection error replaces the generic not-connected hint', async () => {
        withProviders(fireworks({ key_source: 'environment', error: 'The key in FIREWORKS_API_KEY reached Fireworks AI, but no models were found.' }));
        const card = await openFireworks();
        expect(within(card).getByRole('alert')).toHaveTextContent('no models were found');
        expect(within(card).queryByText(/is not connected yet/)).not.toBeInTheDocument();
    });

    it('finishes connecting under StrictMode, which remounts effects in development', async () => {
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({ ...fireworks(), remembered: true, remember_error: null });
        useChatStore.getState().openSettings('model', 'fireworks');
        render(<StrictMode><ModelSettings /></StrictMode>);
        const card = await screen.findByRole('region', { name: 'Fireworks AI' });
        const field = within(card).getByLabelText('Fireworks AI API key');
        fireEvent.change(field, { target: { value: 'fw-secret' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Connect' }));
        expect(await within(card).findByRole('status')).toHaveTextContent('The key is kept for next time.');
        expect(field).toHaveValue('');
        await waitFor(() => expect(within(card).getByRole('button', { name: 'Connect' }).querySelector('.spin')).toBeNull());
    });

    it('stays quiet about known models on the live list', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        const card = await openFireworks();
        expect(within(card).queryByText(/can't list its models/)).not.toBeInTheDocument();
    });

    it('takes the key in a password field', async () => {
        const card = await openFireworks();
        expect(within(card).getByLabelText('Fireworks AI API key')).toHaveAttribute('type', 'password');
        expect(within(card).getByText('No key yet.')).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Connect' })).toBeDisabled();
        expect(within(card).queryByRole('button', { name: 'Remove key' })).not.toBeInTheDocument();
    });

    it('shows a key the model server already holds, and offers to remove it', async () => {
        withProviders(fireworks({ key_source: 'lemonade' }));
        const card = await openFireworks();
        expect(within(card).getByLabelText('Saved Fireworks AI API key')).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Reconnect' })).toBeEnabled();
        expect(within(card).getByRole('button', { name: 'Remove key' })).toBeInTheDocument();
    });

    it('says the OS is asking for keychain access instead of "No key yet", then updates', async () => {
        const waiting = {
            providers: [LOCAL, fireworks({
                key_state: 'waiting_for_os_permission' as const,
                key_message: 'macOS is asking GAIA for keychain access to read your saved Fireworks AI key.',
            })],
            active: LOCAL_ACTIVE,
            lemonade_error: null,
        };
        // The run-mode cards at the top read the providers first, then the provider tabs.
        mockedApi.listProviders
            .mockResolvedValueOnce(waiting)
            .mockResolvedValueOnce(waiting)
            .mockResolvedValue({ providers: [LOCAL, fireworks({ key_source: 'stored' })], active: LOCAL_ACTIVE, lemonade_error: null });
        const card = await openFireworks();
        expect(within(card).getByText(/asking GAIA for keychain access/)).toBeInTheDocument();
        expect(within(card).queryByText('No key yet.')).not.toBeInTheDocument();
        expect(await within(card).findByText('Not connected', {}, { timeout: 4000 })).toBeInTheDocument();
    });

    it('says the key store is locked and asks the OS again only on Try again', async () => {
        const locked = {
            providers: [LOCAL, fireworks({
                key_state: 'store_locked' as const,
                key_message: 'The OS credential store is locked: its unlock prompt was closed.',
            })],
            active: LOCAL_ACTIVE,
            lemonade_error: null,
        };
        mockedApi.listProviders.mockResolvedValue(locked);
        mockedApi.retryKeyStore.mockResolvedValue({ retrying: true });
        const card = await openFireworks();
        expect(within(card).getByText(/key store is locked/)).toBeInTheDocument();
        expect(within(card).queryByText('No key yet.')).not.toBeInTheDocument();
        const reads = mockedApi.listProviders.mock.calls.length;
        // A locked store is not polled: polling would reopen the prompt the user closed.
        await new Promise((resolve) => setTimeout(resolve, 2500));
        expect(mockedApi.listProviders.mock.calls.length).toBe(reads);

        fireEvent.click(within(card).getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.retryKeyStore).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(mockedApi.listProviders.mock.calls.length).toBe(reads + 1));
    });

    it('connects with the typed key and clears the field', async () => {
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({ ...fireworks(), remembered: true, remember_error: null });
        const card = await openFireworks();
        const field = within(card).getByLabelText('Fireworks AI API key');
        fireEvent.change(field, { target: { value: 'fw-secret' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Connect' }));

        await waitFor(() => expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('fireworks', { api_key: 'fw-secret' }, expect.any(Function), expect.any(Function)));
        expect(await within(card).findByRole('status')).toHaveTextContent('The key is kept for next time.');
        expect(field).toHaveValue('');
    });

    it('stops waiting on the keychain prompt once the user picks another provider', async () => {
        let stopped: (() => boolean) | undefined;
        let answer!: (v: Awaited<ReturnType<typeof api.connectProviderWaitingForOs>>) => void;
        mockedApi.connectProviderWaitingForOs.mockImplementation((_p, _b, onWaiting, stop) => {
            stopped = stop;
            onWaiting('macOS is asking GAIA for keychain access. Look for a system dialog and click Always Allow.');
            return new Promise((r) => { answer = r; });
        });
        withProviders(fireworks({ key_source: 'stored' }));
        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Reconnect' }));
        expect(await within(card).findByText(/Look for a system dialog/)).toBeInTheDocument();

        fireEvent.click(screen.getByRole('radio', { name: /Local/ }));
        expect(stopped?.()).toBe(true);
        answer({ ...fireworks(), models_discovered: true, remembered: false, remember_error: null });
        await waitFor(() => expect(mockedApi.listProviders).toHaveBeenCalled());
        expect(screen.queryByText('Connected.')).not.toBeInTheDocument();
    });

    it('shows why the connection was refused', async () => {
        mockedApi.connectProviderWaitingForOs.mockRejectedValue(new Error('Fireworks rejected the key (401)'));
        const card = await openFireworks();
        fireEvent.change(within(card).getByLabelText('Fireworks AI API key'), { target: { value: 'bad' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Connect' }));
        expect(await within(card).findByRole('alert')).toHaveTextContent('Fireworks rejected the key (401)');
    });

    it("asks before setting a provider up on the user's own Lemonade, then connects with the yes", async () => {
        const ask = "Your Lemonade Server at http://localhost:13305/api/v1 doesn't have Fireworks AI set up.";
        mockedApi.connectProviderWaitingForOs
            .mockRejectedValueOnce(new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask }))
            .mockResolvedValueOnce({ ...fireworks(), models_discovered: true, remembered: true, remember_error: null });
        const card = await openFireworks();
        fireEvent.change(within(card).getByLabelText('Fireworks AI API key'), { target: { value: 'fw-secret' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Connect' }));
        const sheet = await screen.findByRole('alertdialog', { name: /Add Fireworks AI to your Lemonade Server/ });
        expect(within(sheet).getByText(/doesn't have Fireworks AI set up/)).toBeInTheDocument();
        expect(within(card).queryByRole('alert')).not.toBeInTheDocument();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Add it' }));
        await waitFor(() => expect(mockedApi.connectProviderWaitingForOs).toHaveBeenLastCalledWith(
            'fireworks', { api_key: 'fw-secret', allow_server_change: true }, expect.any(Function), expect.any(Function),
        ));
    });

    it("says nothing changed when the user declines setting up their own Lemonade", async () => {
        const ask = "Your Lemonade Server doesn't have Fireworks AI set up.";
        mockedApi.connectProviderWaitingForOs.mockRejectedValueOnce(
            new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask }),
        );
        const card = await openFireworks();
        fireEvent.change(within(card).getByLabelText('Fireworks AI API key'), { target: { value: 'fw-secret' } });
        fireEvent.click(within(card).getByRole('button', { name: 'Connect' }));
        const sheet = await screen.findByRole('alertdialog', { name: /Add Fireworks AI to your Lemonade Server/ });
        fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledTimes(1);
    });

    it('removes a stored key only after confirming', async () => {
        withProviders(fireworks({ key_source: 'stored' }));
        mockedApi.forgetProviderKey.mockResolvedValue({ removed: true });
        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Remove key' }));
        expect(mockedApi.forgetProviderKey).not.toHaveBeenCalled();
        const ask = screen.getByRole('alertdialog', { name: 'Remove this key?' });
        expect(within(ask).getByRole('button', { name: 'Keep' })).toHaveFocus();
        fireEvent.click(within(ask).getByRole('button', { name: 'Remove key' }));
        await waitFor(() => expect(mockedApi.forgetProviderKey).toHaveBeenCalledWith('fireworks'));
        expect(await within(card).findByRole('status')).toHaveTextContent('Key cleared');
    });
});

describe('ModelSettings model list', () => {
    const model = (id: string, rank: number | null = null): ProviderModel => ({
        id, context_length: null, downloaded: true, labels: [], rank, note: null, evidence: null,
    });

    it('tells apart two Fireworks models that share a short name, as the picker does', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        mockedApi.listProviderModels.mockImplementation(async (id) => (id === 'fireworks'
            ? {
                provider: 'fireworks',
                models: [
                    model('fireworks.auto', 1),
                    model('fireworks.firerouter/auto'),
                    model('fireworks.glm-5p3-flash', 2),
                ],
            }
            : { provider: 'local', models: [] }));
        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Show all models' }));
        expect(await screen.findByRole('button', { name: 'Use firerouter/auto' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Use auto' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Use glm-5p3-flash' })).toBeInTheDocument();
    });

    it('shows ranked Fireworks models by default and hides unranked models', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        const models = [model('fireworks.recommended', 1), model('fireworks.other')];
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'fireworks', models });

        const card = await openFireworks();
        expect(await within(card).findByRole('button', { name: 'Use recommended' })).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Use other' })).not.toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Show all models' })).toBeInTheDocument();
    });

    it('reveals the remaining Fireworks models and preserves their selection behavior', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        const models = [model('fireworks.recommended', 1), model('fireworks.other')];
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'fireworks', models });
        mockedApi.selectModel.mockResolvedValue({
            provider: 'fireworks', model: 'fireworks.other', label: 'other', remote: true, is_default: false,
        });
        mockedApi.listSessions.mockResolvedValue({ sessions: [], total: 0 });

        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Show all models' }));

        const recommended = await within(card).findByRole('button', { name: 'Use recommended' });
        const other = within(card).getByRole('button', { name: 'Use other' });
        expect(recommended).toBeInTheDocument();
        expect(other).toBeInTheDocument();
        fireEvent.click(other);
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('fireworks.other'));
        expect(await within(card).findByRole('status')).toHaveTextContent('New messages use other.');
    });

    it('searches unranked Fireworks models while expanded, then restores list controls when cleared', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        const models = [
            model('fireworks.recommended', 1),
            model('fireworks.other-one'),
            model('fireworks.other-two'),
            model('fireworks.other-three'),
            model('fireworks.other-four'),
            model('fireworks.other-five'),
            model('fireworks.searchable'),
        ];
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'fireworks', models });

        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Show all models' }));
        expect(await within(card).findByRole('button', { name: 'Use other-one' })).toBeInTheDocument();

        fireEvent.change(within(card).getByRole('searchbox', { name: 'Search models' }), {
            target: { value: 'searchable' },
        });
        expect(await within(card).findByRole('button', { name: 'Use searchable' })).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Show recommended models' })).not.toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Use recommended' })).not.toBeInTheDocument();

        fireEvent.change(within(card).getByRole('searchbox', { name: 'Search models' }), {
            target: { value: '' },
        });
        expect(await within(card).findByRole('button', { name: 'Use recommended' })).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Use other-one' })).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Show recommended models' })).toBeInTheDocument();

        fireEvent.click(within(card).getByRole('button', { name: 'Show recommended models' }));
        expect(within(card).queryByRole('button', { name: 'Use other-one' })).not.toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Show all models' })).toBeInTheDocument();
    });

    it('resets the Fireworks list to collapsed after switching providers away and back', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'fireworks',
            models: [model('fireworks.recommended', 1), model('fireworks.other')],
        });

        const card = await openFireworks();
        fireEvent.click(within(card).getByRole('button', { name: 'Show all models' }));
        expect(await within(card).findByRole('button', { name: 'Use other' })).toBeInTheDocument();

        fireEvent.click(screen.getByRole('radio', { name: /Local/ }));
        fireEvent.click(screen.getByRole('radio', { name: /Fireworks AI/ }));

        const fireworksCard = await screen.findByRole('region', { name: 'Fireworks AI' });
        expect(await within(fireworksCard).findByRole('button', { name: 'Use recommended' })).toBeInTheDocument();
        expect(within(fireworksCard).queryByRole('button', { name: 'Use other' })).not.toBeInTheDocument();
        expect(within(fireworksCard).getByRole('button', { name: 'Show all models' })).toBeInTheDocument();
    });

    it('keeps the in-use unranked Fireworks model visible while collapsed', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        useModelStore.setState({
            active: { provider: 'fireworks', model: 'fireworks.other', label: 'other', remote: true, is_default: false },
        });
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'fireworks',
            models: [model('fireworks.recommended', 1), model('fireworks.other'), model('fireworks.unused')],
        });

        const card = await openFireworks();
        expect(await within(card).findByRole('button', { name: 'Use recommended' })).toBeInTheDocument();
        expect(within(card).getByText('In use')).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Use unused' })).not.toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Show all models' })).toBeInTheDocument();
    });

    it('lists every Fireworks model when none of them is recommended', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'fireworks',
            models: [model('fireworks.one'), model('fireworks.two')],
        });

        const card = await openFireworks();
        expect(await within(card).findByRole('button', { name: 'Use one' })).toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Use two' })).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Show all models' })).not.toBeInTheDocument();
    });

    it('hides unranked models by default for other providers too, behind Show all models', async () => {
        const amd: ProviderInfo = {
            id: 'amd',
            name: 'AMD LLM Gateway',
            remote: true,
            models_discovered: true,
            key_source: 'stored',
            env_var: 'LEMONADE_AMD_API_KEY', privacy_notice: 'Chat history is sent to your configured AMD gateway.',
        };
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, fireworks(), amd],
            active: LOCAL_ACTIVE,
            lemonade_error: null,
        });
        mockedApi.listProviderModels.mockImplementation(async (id) => id === 'amd'
            ? {
                provider: 'amd',
                models: [model('amd.recommended', 1), model('amd.other')],
            }
            : { provider: 'local', models: [] });

        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /AMD LLM Gateway/ }));
        const card = await screen.findByRole('region', { name: 'AMD LLM Gateway' });
        expect(await within(card).findByRole('button', { name: 'Use recommended' })).toBeInTheDocument();
        expect(within(card).queryByRole('button', { name: 'Use other' })).not.toBeInTheDocument();
        expect(within(card).getByRole('button', { name: 'Show all models' })).toBeInTheDocument();
        fireEvent.click(within(card).getByRole('button', { name: 'Show all models' }));
        expect(await within(card).findByRole('button', { name: 'Use other' })).toBeInTheDocument();
    });
});

describe('ModelSettings: an unreachable AMD gateway (#5604)', () => {
    const NO_NET = "Can't reach llm-api.amd.com. It needs AMD's network or VPN";
    function amd(over: Partial<ProviderInfo> = {}): ProviderInfo {
        return {
            id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: false, key_source: null,
            env_var: 'LEMONADE_AMD_API_KEY', privacy_notice: 'Chat history is sent to your configured AMD gateway.',
            network: { reachable: false, detail: NO_NET }, ...over,
        };
    }

    it('leaves the gateway out off the network, even one that was connected before', async () => {
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, fireworks(), amd({ models_discovered: true, key_source: 'stored' })], active: LOCAL_ACTIVE, lemonade_error: null,
        });
        render(<ModelSettings />);
        expect(await screen.findByRole('radio', { name: /Fireworks AI/ })).toBeEnabled();
        expect(screen.queryByRole('radio', { name: /AMD LLM Gateway/ })).not.toBeInTheDocument();
    });

    it('lists the gateway once the network reaches it', async () => {
        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, fireworks(), amd({ network: { reachable: true, detail: null } })], active: LOCAL_ACTIVE, lemonade_error: null,
        });
        render(<ModelSettings />);
        expect(await screen.findByRole('radio', { name: /AMD LLM Gateway/ })).toBeEnabled();
    });

    it('on the gateway, shows no key form until the network is back, and checks again', async () => {
        const amdActive: ActiveModel = { provider: 'amd', model: 'amd.DeepSeek-V4.1-Flash', label: 'DeepSeek', remote: true, is_default: false };
        useModelStore.setState({ active: amdActive, error: null, restoreNotice: null });
        mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, fireworks(), amd()], active: amdActive, lemonade_error: null });
        render(<ModelSettings />);
        const card = await screen.findByRole('region', { name: 'AMD LLM Gateway' });
        expect(await within(card).findByRole('alert')).toHaveTextContent(NO_NET);
        expect(within(card).queryByLabelText('AMD LLM Gateway API key')).not.toBeInTheDocument();

        mockedApi.listProviders.mockResolvedValue({
            providers: [LOCAL, fireworks(), amd({ network: { reachable: true, detail: null } })], active: amdActive, lemonade_error: null,
        });
        fireEvent.click(within(card).getByRole('button', { name: 'Check again' }));
        expect(await within(card).findByLabelText('AMD LLM Gateway API key')).toBeInTheDocument();
    });
});

describe('ModelSettings in Arabic', () => {
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    it('names Local in Arabic and says in Arabic that chat history leaves the PC', async () => {
        useChatStore.setState({ locale: 'ar' });
        mockedApi.listProviders.mockResolvedValue({
            providers: [
                { ...LOCAL, privacy_notice: 'Runs on this PC. Nothing leaves your machine.' },
                fireworks({ privacy_notice: 'Chat history is sent to Fireworks AI. Usage may incur charges.' }),
            ],
            active: LOCAL_ACTIVE,
            lemonade_error: null,
        });
        render(<ModelSettings />);
        expect(await screen.findByRole('radio', { name: 'محلي' })).toBeInTheDocument();
        expect(screen.queryByRole('radio', { name: 'Local' })).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('radio', { name: /Fireworks AI/ }));
        const card = await screen.findByRole('region', { name: 'Fireworks AI' });
        expect(card).toHaveTextContent('يُرسَل سجل المحادثة إلى Fireworks AI. قد يترتب على الاستخدام رسوم.');
    });
});

describe('ModelSettings refresh cloud models', () => {
    it('refreshes a connected cloud provider list and displays newly discovered models', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        mockedApi.listProviderModels.mockImplementation(async (id) => ({
            provider: id,
            models: id === 'fireworks'
                ? [{ id: 'fireworks.old-model', context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null, display_name: 'old-model' }]
                : [],
        }));
        mockedProvidersApi.refreshProviderModels.mockResolvedValue({
            provider: 'fireworks',
            models: [
                { id: 'fireworks.old-model', context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null, display_name: 'old-model' },
                { id: 'fireworks.deepseek-v4.1-flash-1214', context_length: null, downloaded: true, labels: [], rank: 2, note: null, evidence: null, display_name: 'deepseek-v4.1-flash-1214' },
            ],
        });

        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Fireworks AI/ }));
        const card = await screen.findByRole('region', { name: 'Fireworks AI' });
        expect(await within(card).findByText('old-model')).toBeInTheDocument();

        fireEvent.click(within(card).getByRole('button', { name: 'Refresh' }));
        await waitFor(() => expect(mockedProvidersApi.refreshProviderModels).toHaveBeenCalledWith('fireworks'));
        expect(await within(card).findByText('deepseek-v4.1-flash-1214')).toBeInTheDocument();
    });

    it('says a refresh that found no models may be the key or the provider', async () => {
        withProviders(fireworks({ models_discovered: true, key_source: 'stored' }));
        mockedApi.listProviderModels.mockImplementation(async (id) => ({
            provider: id,
            models: id === 'fireworks'
                ? [{ id: 'fireworks.old-model', context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null, display_name: 'old-model' }]
                : [],
        }));
        mockedProvidersApi.refreshProviderModels.mockRejectedValue(
            new api.ApiError('no models', 502, 'Fireworks AI found no models', 'cloud_no_models'),
        );

        render(<ModelSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /Fireworks AI/ }));
        const card = await screen.findByRole('region', { name: 'Fireworks AI' });
        expect(await within(card).findByText('old-model')).toBeInTheDocument();

        fireEvent.click(within(card).getByRole('button', { name: 'Refresh' }));
        expect(await within(card).findByText(
            "Fireworks AI found no models: the key may be wrong, or Fireworks AI didn't answer. Try again, or check the key.",
        )).toBeInTheDocument();
    });
});

describe('ModelSettings on the AMD LLM Gateway with Lemonade run by the user', () => {
    // The state that crashed the page: chat on the gateway, a server the user runs, and a
    // gaiacpp this build can't download, with a reason code the page names in its own words.
    it('renders, and names why gaiacpp is unavailable', async () => {
        const amdActive: ActiveModel = {
            provider: 'amd', model: 'amd.DeepSeek-V4.1-Flash', label: 'DeepSeek', remote: true, is_default: false,
            provider_name: 'AMD LLM Gateway',
        };
        const gateway: ProviderInfo = {
            id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: true, registered: true,
            key_source: 'lemonade', privacy_notice: 'Chat history is sent to the AMD LLM Gateway.',
            network: { reachable: null, detail: null },
        };
        useModelStore.setState({ active: amdActive, error: null, restoreNotice: null });
        mockedApi.getActiveModel.mockResolvedValue(amdActive);
        mockedApi.listProviders.mockResolvedValue({ providers: [LOCAL, fireworks(), gateway], active: amdActive, lemonade_error: null });
        mockedApi.listProviderModels.mockImplementation(async (id) => ({
            provider: id, models: id === 'amd' ? [{ id: 'amd.DeepSeek-V4.1-Flash', context_length: null, downloaded: true, labels: [], rank: 1, note: 'recommended', evidence: null }] : [],
        }));
        mockedApi.getAgentPrograms.mockResolvedValue({
            current: 'gaiapy',
            programs: [
                { id: 'gaiapy', installed: true, size_bytes: 412_000_000, can_download: false, unavailable_reason: null },
                {
                    id: 'gaiacpp', installed: false, size_bytes: null, can_download: false,
                    unavailable_reason: 'custom build', unavailable_code: 'custom_build',
                },
            ],
            download: NO_AGENT_DOWNLOAD,
        });
        mockedApi.getRunModes.mockResolvedValue(runModesView('gateway'));
        const agent = render(<AgentSettings />);
        const card = await screen.findByRole('region', { name: 'Agent' });
        expect(await within(card).findByText(/this custom build of GAIA has none to download/)).toBeInTheDocument();
        agent.unmount();
        render(<ModelSettings />);
        await waitFor(() => expect(document.getElementById('run-mode-gateway')?.closest('.run-mode-card')).toHaveClass('is-active'));
        expect((await screen.findAllByRole('region', { name: 'AMD LLM Gateway' })).length).toBeGreaterThan(0);
    });
});
