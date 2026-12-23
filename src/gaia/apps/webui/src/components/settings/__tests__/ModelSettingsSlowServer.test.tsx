// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Customize and the model menu while the model server takes its time: the controls are there, and claim nothing. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ModelSettings } from '../ModelSettings';
import { PrivacySettings } from '../PrivacySettings';
import { RunModeChip } from '../../RunModeChip';
import { useModelStore } from '../../../stores/modelStore';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import { rememberConnectedModes } from '../../../services/modelReads';
import { mockSetupApis } from '../../../test/setupApiMocks';
import { runModesView } from '../../../test/runModes';
import type { ActiveModel, ProviderInfo, ProviderModel, ProviderModelsResponse, ProvidersResponse } from '../../../types';

vi.mock('../../../services/api');
vi.mock('../../../services/thinkingApi');
vi.mock('../UndoHistorySettings', () => ({ UndoHistorySettings: () => null }));
vi.mock('../ChatRetentionSettings', () => ({ ChatRetentionSettings: () => null }));

const mockedApi = vi.mocked(api);

const GEMMA = 'Gemma-4-E4B-it-GGUF';
const GLM = 'fireworks.glm-5p3-flash';
const ACTIVE: ActiveModel = { provider: 'local', model: GEMMA, label: 'Gemma', remote: false, is_default: true, downloaded: true };
const LOCAL: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' };
const FIREWORKS: ProviderInfo = { id: 'fireworks', name: 'Fireworks AI', remote: true, models_discovered: true, privacy_notice: 'Sent to Fireworks AI.' };
const model = (id: string): ProviderModel => ({ id, context_length: null, downloaded: true, labels: [], rank: null, note: null, evidence: null });
const PROVIDERS: ProvidersResponse = { providers: [LOCAL, FIREWORKS], active: ACTIVE, lemonade_error: null };
const LISTS: Record<string, ProviderModelsResponse> = {
    local: { provider: 'local', models: [model(GEMMA)] },
    fireworks: { provider: 'fireworks', models: [model(GLM)] },
};

/** Requests that need the model server hang until `answer()`. */
function slowServer() {
    const waiting: Array<() => void> = [];
    const held = <T,>(value: T) => new Promise<T>((resolve) => { waiting.push(() => resolve(value)); });
    let slow = true;
    mockedApi.listProviders.mockImplementation(() => (slow ? held(PROVIDERS) : Promise.resolve(PROVIDERS)));
    mockedApi.listProviderModels.mockImplementation((id) => (slow ? held(LISTS[id]) : Promise.resolve(LISTS[id])));
    return async () => {
        slow = false;
        await act(async () => { waiting.splice(0).forEach((go) => go()); });
    };
}

function quickServer() {
    mockedApi.listProviders.mockResolvedValue(PROVIDERS);
    mockedApi.listProviderModels.mockImplementation(async (id) => LISTS[id]);
}

beforeEach(() => {
    vi.clearAllMocks();
    rememberConnectedModes([]);
    mockSetupApis(mockedApi);
    mockedApi.getRunModes.mockResolvedValue(runModesView('local', { local: GEMMA, cloud: GLM }));
    mockedApi.getActiveModel.mockResolvedValue(ACTIVE);
    useModelStore.setState({ active: ACTIVE, error: null, restoreNotice: null, queued: null, names: {} });
    useChatStore.setState({ systemStatus: null, settingsProvider: null, settingsJump: null, settingsSection: 'model', sessions: [], currentSessionId: null, isStreaming: false });
});

const card = (name: RegExp) => screen.findByRole('region', { name });
const chat = (region: HTMLElement) => within(region).getByLabelText('Chat') as HTMLSelectElement;

describe('Customize while the model server is slow', () => {
    it('shows every control at once, and lets nothing be picked before it is known', async () => {
        const answer = slowServer();
        // Cloud was connected on an earlier launch, so its card opens at full size.
        rememberConnectedModes(['cloud']);
        render(<ModelSettings />);

        const cloud = await card(/^Cloud/);
        const local = await card(/^Local In use/);
        for (const region of [local, cloud]) {
            expect(chat(region)).toBeDisabled();
            expect(within(region).getByRole('button', { name: 'Reset to defaults' })).toBeInTheDocument();
            expect(within(region).getByText('Reading images')).toBeInTheDocument();
        }
        expect(chat(cloud).selectedOptions[0].textContent).toBe(GLM);
        expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeDisabled();
        // Nothing read yet says a key is missing or a model isn't downloaded.
        expect(within(cloud).queryByText('Not connected')).not.toBeInTheDocument();
        expect(within(local).queryByRole('status')).not.toBeInTheDocument();
        for (const tab of ['Local', 'Fireworks AI', 'Add provider']) {
            expect(screen.getByRole('radio', { name: tab })).toBeInTheDocument();
        }

        await answer();
        await waitFor(() => expect(within(cloud).getByRole('button', { name: 'Use Cloud' })).toBeEnabled());
        expect(chat(local)).toBeEnabled();
        expect(chat(local).value).toBe(GEMMA);
    });

    it('keeps the Cloud card small until it is known when it has never been connected', async () => {
        const answer = slowServer();
        render(<ModelSettings />);
        const cloud = await card(/^Cloud/);
        expect(within(cloud).getByRole('status')).toHaveTextContent('Loading…');
        expect(within(cloud).getByRole('button', { name: 'Connect a provider' })).toBeDisabled();
        expect(within(cloud).queryByText('Not connected')).not.toBeInTheDocument();
        await answer();
        await waitFor(() => expect(chat(cloud)).toBeEnabled());
    });

    it('reads the providers and each model list once for the whole page', async () => {
        quickServer();
        render(<ModelSettings />);
        const cloud = await card(/^Cloud/);
        await waitFor(() => expect(chat(cloud)).toBeEnabled());
        expect(mockedApi.listProviders).toHaveBeenCalledTimes(1);
        expect(mockedApi.listProviderModels.mock.calls.map(([id]) => id).sort()).toEqual(['fireworks', 'local']);
    });

    it('opens on the values it last read, then replaces them with a failure instead of hiding it', async () => {
        quickServer();
        const first = render(<ModelSettings />);
        await waitFor(async () => expect(chat(await card(/^Cloud/))).toBeEnabled());
        first.unmount();

        let fail!: (err: Error) => void;
        mockedApi.listProviders.mockImplementation(() => new Promise((_, reject) => { fail = reject; }));
        render(<ModelSettings />);
        // No await: these are in the first paint.
        expect(chat(screen.getByRole('region', { name: /^Cloud/ })).value).toBe(GLM);
        expect(screen.getByRole('radio', { name: /Fireworks AI/ })).toBeInTheDocument();
        await act(async () => { fail(new Error('GAIA stopped')); });
        expect((await screen.findAllByRole('alert')).some((a) => /GAIA stopped/.test(a.textContent ?? ''))).toBe(true);
        expect(screen.queryByRole('region', { name: /^Cloud/ })).not.toBeInTheDocument();
    });

    it('does not mark the old mode in use after the model changed elsewhere', async () => {
        quickServer();
        const first = render(<ModelSettings />);
        await card(/^Local In use/);
        first.unmount();
        useModelStore.setState({ active: { ...ACTIVE, provider: 'fireworks', model: GLM, remote: true } });
        mockedApi.getRunModes.mockResolvedValue(runModesView('cloud', { local: GEMMA, cloud: GLM }));
        render(<ModelSettings />);
        expect(screen.queryByRole('region', { name: /^Local In use/ })).not.toBeInTheDocument();
        expect(await card(/^Cloud In use/)).toBeInTheDocument();
    });
});

describe('the composer model menu while the model server is slow', () => {
    it('lists the modes at once, keeps Cloud unpickable until it is known, and then fills in', async () => {
        const answer = slowServer();
        render(<RunModeChip />);
        await act(async () => {});
        fireEvent.click(screen.getByRole('button', { name: /^(Local|Mode)\b/ }));
        const menu = await screen.findByRole('dialog', { name: 'Choose where GAIA runs' });
        expect(within(menu).getByRole('option', { name: /^Local/ })).toBeEnabled();
        const cloud = within(menu).getByRole('option', { name: /^Cloud/ });
        expect(cloud).toBeDisabled();
        expect(cloud).toHaveTextContent('glm-5p3-flash');
        expect(within(menu).queryByText('Not connected')).not.toBeInTheDocument();

        await answer();
        await waitFor(() => expect(cloud).toBeEnabled());
    });

    it('offers no cloud model it read before Local only was turned on', async () => {
        quickServer();
        const before = render(<RunModeChip />);
        fireEvent.click(await screen.findByRole('button', { name: /^(Local|Mode)\b/ }));
        await waitFor(() => expect(screen.getByRole('option', { name: /^Cloud/ })).toBeEnabled());
        before.unmount();

        mockedApi.getSettings.mockResolvedValue({ network_policy: 'cloud_allowed' } as never);
        mockedApi.updateSettings.mockResolvedValue({ network_policy: 'local_ai_only', policy_notices: [] } as never);
        const privacy = render(<PrivacySettings />);
        const localOnly = await screen.findByRole('switch', { name: 'Local only' });
        await waitFor(() => expect(localOnly).toBeEnabled());
        fireEvent.click(localOnly);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalled());
        await act(async () => {});
        privacy.unmount();

        slowServer();
        render(<RunModeChip />);
        fireEvent.click(await screen.findByRole('button', { name: /^(Local|Mode)\b/ }));
        expect(await screen.findByRole('option', { name: /^Cloud/ })).toBeDisabled();
        expect(screen.queryByRole('option', { name: /^glm/ })).not.toBeInTheDocument();
    });
});
