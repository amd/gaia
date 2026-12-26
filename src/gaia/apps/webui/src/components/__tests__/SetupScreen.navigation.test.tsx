// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SetupScreen } from '../SetupScreen';
import { useModelStore } from '../../stores/modelStore';
import * as api from '../../services/api';
import type { SetupRunStatus, SetupStep, StartScreen, LemonadeTarget } from '../../types';
import { COLD_BIG, COMPONENTS, EMBED, QWEN, progress, runStatus } from '../setup/__tests__/fixtures';
import { AGENT_PROGRAMS, NO_BACKENDS, NO_GPU_SPLIT, SETTINGS } from '../../test/setupApiMocks';

vi.mock('../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    const mocked = Object.fromEntries(Object.entries(real).map(([k, v]) => [k, typeof v === 'function' ? vi.fn() : v]));
    return { ...mocked, ApiError: real.ApiError, setupConfirmFrom: real.setupConfirmFrom };
});
const mockedApi = vi.mocked(api);

function steps(server: SetupStep['status'], models: SetupStep['status']): SetupStep[] {
    return [
        { key: 'server', label: 'Install the model server', detail: '', status: server },
        { key: 'models', label: 'Download models', detail: '4 GB', status: models },
    ];
}
const READY: SetupRunStatus = { state: 'ready', steps: steps('done', 'done'), models: [], chat_model: QWEN.id };
const TARGET = { mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null, api_key_stored: false, gaia_installed: false, offer: false, what_gaia_does: '' } as LemonadeTarget;
const START: StartScreen = { cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } };

beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    vi.clearAllMocks();
    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    mockedApi.getOnboardingPreflight.mockRejectedValue(new Error('no probe'));
    mockedApi.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mockedApi.getCloudPrices.mockResolvedValue({ provider: 'fireworks', models: [], source: null, note: '' });
    mockedApi.startSetup.mockResolvedValue(READY);
    mockedApi.getLemonadeTarget.mockResolvedValue(TARGET);
    mockedApi.getSetupPlan.mockResolvedValue(COLD_BIG());
    mockedApi.getGpuMemory.mockResolvedValue(NO_GPU_SPLIT);
    mockedApi.getModelServer.mockResolvedValue(NO_BACKENDS);
    mockedApi.getSettings.mockResolvedValue(SETTINGS);
    mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mockedApi.getStartScreen.mockResolvedValue(START);
    mockedApi.listProviders.mockResolvedValue({ providers: [], active: null, lemonade_error: null } as never);
    mockedApi.getActiveModel.mockResolvedValue({ provider: 'local', model: QWEN.id, label: 'Qwen', remote: false, is_default: true });
    mockedApi.connectProviderWaitingForOs.mockResolvedValue({} as never);
    mockedApi.listProviderModels.mockResolvedValue({ provider: 'fireworks', models: [{ id: 'fireworks.m1', context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null }] });
    mockedApi.selectModel.mockResolvedValue({ provider: 'fireworks', model: 'fireworks.m1', label: 'm1', remote: true, is_default: false });
    mockedApi.listSessions.mockResolvedValue({ sessions: [], total: 0 });
});

const rail = () => within(screen.getByRole('navigation', { name: 'Setup steps' }));
const stepNav = () => within(screen.getByRole('navigation', { name: 'Move between setup steps' }));
/** The checks stop on what they found; Continue goes on to the plan. */
async function toPlan() {
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }));
    await screen.findByRole('region', { name: 'Recommended setup' });
}
/** Test and connect, then Continue: only Continue starts setup's run. */
async function connectAndContinue() {
    fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
    await screen.findByText(/Connected to Fireworks AI/);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
}
const RUNNING = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);

async function cloudRunGoing() {
    mockedApi.startSetup.mockResolvedValue(RUNNING);
    mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(RUNNING);
    render(<SetupScreen onReady={vi.fn()} />);
    await toPlan();
    fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await screen.findByRole('heading', { name: 'Connect a cloud provider' });
    fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
    await connectAndContinue();
    await screen.findByRole('button', { name: 'Cancel' });
    expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
}

describe('moving between steps during a run', () => {
    it('a reopened key step cannot start a second run while one is going', async () => {
        await cloudRunGoing();
        // Your setup reopens on the screen chosen there: the cloud key.
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        expect(screen.getByText(/Connected to Fireworks AI/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
    });

    it('Back on a reopened key step keeps the running cloud run cloud', async () => {
        await cloudRunGoing();
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        fireEvent.click(rail().getByRole('button', { name: /Download/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        expect(await screen.findByRole('heading', { name: 'Connect a cloud provider' })).toBeInTheDocument();
    });

    it('Customize and the cloud choice wait while a run is going', async () => {
        await cloudRunGoing();
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        // The cloud is picked, so Customize (local models) isn't offered at all.
        expect(screen.queryByRole('button', { name: 'Customize' })).toBeNull();
        expect(screen.getByRole('radio', { name: 'Use a cloud model' })).toBeDisabled();
        expect(screen.getByRole('radio', { name: /^Run .* on this PC$/ })).toBeDisabled();
    });

    it('going back from the plan before any download stays on the checks', async () => {
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(stepNav().getByRole('button', { name: 'Previous step' }));
        await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
        expect(screen.getByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
    });

    it('during a second run, the old Ready screen cannot be reopened', async () => {
        const onReady = vi.fn();
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(READY);
        render(<SetupScreen onReady={onReady} />);
        await toPlan();
        fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
        await screen.findByRole('button', { name: 'Start chatting' });
        mockedApi.startSetup.mockResolvedValue(RUNNING);
        mockedApi.getSetupStatus.mockResolvedValue(RUNNING);
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        expect(rail().queryByRole('button', { name: /Ready/ })).toBeNull();
        expect(screen.queryByRole('button', { name: 'Start chatting' })).toBeNull();
        expect(onReady).not.toHaveBeenCalled();
    });

    it('opening a step from the rail moves focus to its title', async () => {
        mockedApi.startSetup.mockResolvedValue(RUNNING);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(RUNNING);
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        const b = rail().getByRole('button', { name: /Your setup/ });
        b.focus();
        fireEvent.click(b);
        const title = await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        await waitFor(() => expect(document.activeElement).toBe(title));
    });
});

describe('a screen opened from a step', () => {
    it('names itself beside the step number, so Back and Continue visibly move', async () => {
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        const counter = () => stepNav().getByText('Step 2 of 5').parentElement;
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        expect(counter()).toHaveTextContent('Step 2 of 5 · Connect a cloud provider');
        fireEvent.click(stepNav().getByRole('button', { name: 'Previous step' }));
        await screen.findByRole('region', { name: 'Recommended setup' });
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
    });
});

describe('Back from the Download step', () => {
    const counter = () => stepNav().getByText(/^Step \d of 5$/).parentElement;
    const back = () => fireEvent.click(stepNav().getByRole('button', { name: 'Previous step' }));
    function runGoes() {
        mockedApi.startSetup.mockResolvedValue(RUNNING);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(RUNNING);
    }
    const startLocal = async () => {
        fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        expect(counter()).toHaveTextContent(/^Step 3 of 5$/);
    };

    it('returns to Your setup after Customize was opened and left', async () => {
        runGoes();
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('button', { name: 'Customize' }));
        await screen.findByRole('heading', { name: 'Choose what runs each job' });
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await screen.findByRole('region', { name: 'Recommended setup' });
        await startLocal();
        back();
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: 'Choose what runs each job' })).toBeNull();
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
        // The rail's Your setup opens the same screen.
        fireEvent.click(rail().getByRole('button', { name: /Download/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
    });

    it('returns to Customize when the download started there', async () => {
        runGoes();
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('button', { name: 'Customize' }));
        await screen.findByRole('heading', { name: 'Choose what runs each job' });
        fireEvent.click(screen.getByRole('button', { name: /^ ?Continue$/ }));
        await screen.findByRole('button', { name: 'Cancel' });
        expect(counter()).toHaveTextContent(/^Step 3 of 5$/);
        back();
        expect(await screen.findByRole('heading', { name: 'Choose what runs each job' })).toBeInTheDocument();
        expect(counter()).toHaveTextContent('Step 2 of 5 · Choose what runs each job');
        back();
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
    });

    it('returns to Your setup after the cloud was tried and the user went back to this PC', async () => {
        runGoes();
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await screen.findByRole('region', { name: 'Recommended setup' });
        fireEvent.click(screen.getByRole('radio', { name: /^Run .* on this PC$/ }));
        await startLocal();
        back();
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
    });

    it('on a cloud setup, walks back through the key, Your setup and the checks', async () => {
        await cloudRunGoing();
        expect(counter()).toHaveTextContent(/^Step 3 of 5$/);
        back();
        expect(await screen.findByRole('heading', { name: 'Connect a cloud provider' })).toBeInTheDocument();
        expect(counter()).toHaveTextContent('Step 2 of 5 · Connect a cloud provider');
        back();
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
        back();
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        expect(counter()).toHaveTextContent(/^Step 1 of 5$/);
    });

    it('names the cloud agent picker as part of Your setup', async () => {
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        const cloudCard = screen.getByRole('region', { name: 'Cloud model' });
        fireEvent.click(cloudCard);
        fireEvent.click(within(cloudCard).getByRole('button', { name: 'Change the agent' }));
        await screen.findByRole('heading', { name: 'Choose your agent' });
        expect(counter()).toHaveTextContent('Step 2 of 5 · Choose your agent');
        back();
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(counter()).toHaveTextContent(/^Step 2 of 5$/);
    });
});

describe('the pieces on this PC failing', () => {
    const PLAN = () => ({ ...COLD_BIG(), components: COMPONENTS });
    const BACKEND_FAILED = runStatus([], {
        state: 'failed',
        skip_chat_model: true,
        error: `Model '${EMBED.id}' is not downloaded`,
        components: { server: 'done', backend: 'failed' },
        component_kinds: { backend: 'transient' },
        tests: [{ job: 'server', subject: null, state: 'passed', error: null, kind: null, seconds: 1 }],
    });
    // Setup stops at the failed piece when it can't go on, before any test runs.
    const STOPPED = { ...BACKEND_FAILED, error: 'Setup stopped (exit 1)', tests: [] };
    const LOCAL_STOPPED = { ...STOPPED, skip_chat_model: false };
    const finishWithout = () => screen.queryByRole('button', { name: 'Finish without it' });

    async function connectCloud() {
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
        await connectAndContinue();
    }

    it('lets a cloud setup finish without them, and says what is off until they are installed', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(PLAN());
        mockedApi.startSetup.mockResolvedValue(BACKEND_FAILED);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(BACKEND_FAILED);
        mockedApi.skipSetupModel.mockResolvedValue(PLAN());
        await connectCloud();

        // The failed row and its Retry stay; the way past it sits with them, on the Download step.
        expect(await screen.findByRole('button', { name: 'Retry Graphics support' })).toBeInTheDocument();
        expect(screen.getByText(/Optional\. Memory and document search need it/)).toBeInTheDocument();
        expect(screen.getByText(/add it later in Settings › Models › Model provider/)).toBeInTheDocument();

        const ready: SetupRunStatus = { state: 'ready', skip_chat_model: true, steps: steps('done', 'done'), models: [], components: { server: 'done', backend: 'failed' } };
        mockedApi.startSetup.mockResolvedValue(ready);
        mockedApi.getSetupStatus.mockResolvedValue(ready);
        fireEvent.click(finishWithout()!);
        // The search model joins the skip list, so the next run and later checks stop waiting for it.
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(mockedApi.startSetup.mock.calls[1][0]).toBe(true);
        await screen.findByRole('button', { name: 'Start chatting' });
        expect(screen.getByText('Memory and document search are off. Turn them on in Settings › Models › Model provider.')).toBeInTheDocument();
        // One line says where to add it; the extras' line would send the user to another pane.
        expect(screen.queryByText(/Not downloaded:/)).toBeNull();
    });

    it('still blocks a setup whose chat model runs on this PC', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(PLAN());
        mockedApi.startSetup.mockResolvedValue(LOCAL_STOPPED);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(LOCAL_STOPPED);
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        await screen.findByRole('button', { name: 'Retry Graphics support' });
        expect(finishWithout()).toBeNull();
        expect(screen.queryByText(/Memory and document search need it/)).toBeNull();
        expect(screen.queryByRole('button', { name: 'Start chatting' })).toBeNull();

        // Picking the cloud afterwards doesn't make the failed local run a cloud one.
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('region', { name: 'Recommended setup' });
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.click(rail().getByRole('button', { name: /Download/ }));
        await screen.findByRole('button', { name: 'Retry Graphics support' });
        expect(finishWithout()).toBeNull();
        expect(screen.queryByText(/Memory and document search need it/)).toBeNull();
    });

    it('lets a cloud setup finish when only the search model failed to download', async () => {
        const embedderFailed = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'failed', bytes_done: 0, bytes_total: 0.3e9, error_kind: 'network', error: 'Connection reset' }),
        ], {
            state: 'failed',
            skip_chat_model: true,
            error: `Model '${EMBED.id}' is not downloaded`,
            components: { server: 'done', backend: 'done' },
            tests: [{ job: 'server', subject: null, state: 'passed', error: null, kind: null, seconds: 1 }],
        });
        mockedApi.getSetupPlan.mockResolvedValue(PLAN());
        mockedApi.startSetup.mockResolvedValue(embedderFailed);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(embedderFailed);
        mockedApi.skipSetupModel.mockResolvedValue(PLAN());
        await connectCloud();
        expect(await screen.findByText(/Memory and document search need it/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Retry Graphics support' })).toBeNull();
        fireEvent.click(finishWithout()!);
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
    });

    it('still blocks a cloud setup when another piece failed too', async () => {
        const both = { ...STOPPED, components: { server: 'done', backend: 'failed', agent: 'failed' } } as SetupRunStatus;
        mockedApi.getSetupPlan.mockResolvedValue(PLAN());
        mockedApi.startSetup.mockResolvedValue(both);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(both);
        await connectCloud();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        await waitFor(() => expect(screen.queryAllByRole('button', { name: /Retry|Try again/ }).length).toBeGreaterThan(0));
        expect(finishWithout()).toBeNull();
    });
});

describe('a cloud setup without memory and document search', () => {
    const PLAN = () => ({ ...COLD_BIG(), components: COMPONENTS });
    const memoryBox = () => screen.getByRole('checkbox', { name: /Also set up memory and document search on this PC/ });

    async function toKey() {
        mockedApi.getSetupPlan.mockResolvedValue(PLAN());
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
    }

    it('is a choice on the key screen, on by default, and downloads it when left on', async () => {
        await toKey();
        expect(memoryBox()).toBeChecked();
        expect(screen.getByText('Downloads a small model for memory and document search.')).toBeInTheDocument();
        await connectAndContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
        expect(mockedApi.startSetup.mock.calls[0][0]).toBe(true);
        expect(mockedApi.skipSetupModel).not.toHaveBeenCalled();
    });

    it('turned off, finishes without graphics support and says what stays off', async () => {
        const skipped = { ...PLAN(), catalog: PLAN().catalog!.map((e) => (e.id === EMBED.id ? { ...e, skipped: true, selected: false } : e)) };
        // The server keeps the skip, so a plan read after it shows the model skipped.
        mockedApi.skipSetupModel.mockImplementation(async () => {
            mockedApi.getSetupPlan.mockResolvedValue(skipped);
            return skipped;
        });
        const ready: SetupRunStatus = { state: 'ready', skip_chat_model: true, steps: steps('done', 'done'), models: [], components: { server: 'done', agent: 'done' } };
        mockedApi.startSetup.mockResolvedValue(ready);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(ready);
        await toKey();
        fireEvent.click(memoryBox());
        expect(memoryBox()).not.toBeChecked();
        expect(screen.getByText('Off: memory and document search stay off.')).toBeInTheDocument();
        await connectAndContinue();

        // Saved as a skip before the run starts, so the run leaves out the model and its backend.
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
        expect(mockedApi.skipSetupModel.mock.invocationCallOrder[0]).toBeLessThan(mockedApi.startSetup.mock.invocationCallOrder[0]);
        expect(mockedApi.startSetup.mock.calls[0][0]).toBe(true);
        await screen.findByRole('button', { name: 'Start chatting' });
        expect(screen.getByText('Memory and document search are off. Turn them on in Settings › Models › Model provider.')).toBeInTheDocument();
        expect(screen.queryByText('Graphics support')).toBeNull();
    });

    it('a reopened key screen remembers it was turned off, and turning it back on downloads it again', async () => {
        const skipped = { ...PLAN(), catalog: PLAN().catalog!.map((e) => (e.id === EMBED.id ? { ...e, skipped: true, selected: false } : e)) };
        mockedApi.getSetupPlan.mockResolvedValue(skipped);
        mockedApi.skipSetupModel.mockResolvedValue(PLAN());
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        expect(memoryBox()).not.toBeChecked();
        fireEvent.click(memoryBox());
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
        await connectAndContinue();
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, false, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });
});

describe('the connect screens', () => {
    const GATEWAY_UP = { id: 'amd', name: 'AMD LLM Gateway', remote: true, privacy_notice: '', network: { reachable: true, detail: null } };
    const stepCounter = () => stepNav().getByText(/^Step \d of 5/).parentElement;

    async function toConnect(card: string, heading: string) {
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(await screen.findByRole('radio', { name: card }));
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        await screen.findByRole('heading', { name: heading });
    }

    it('Change the agent from the gateway card comes back to the gateway', async () => {
        mockedApi.listProviders.mockResolvedValue({ providers: [GATEWAY_UP], active: null, lemonade_error: null } as never);
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        fireEvent.click(await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' }));
        const card = screen.getByRole('radio', { name: 'Use the AMD LLM Gateway' }).closest('section') as HTMLElement;
        fireEvent.click(within(card).getByRole('button', { name: 'Change the agent' }));
        await screen.findByRole('heading', { name: 'Choose your agent' });
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        expect(await screen.findByRole('heading', { name: 'Connect the AMD LLM Gateway' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        expect(screen.getByRole('radio', { name: 'Use the AMD LLM Gateway' })).toBeChecked();
    });

    it.each([
        ['Back', () => fireEvent.click(screen.getByRole('button', { name: 'Back' }))],
        ['the top arrow', () => fireEvent.click(stepNav().getByRole('button', { name: 'Previous step' }))],
        ['Alt+Left', () => fireEvent.keyDown(document.body, { key: 'ArrowLeft', altKey: true })],
    ])('%s on the cloud screen goes to Your setup with the cloud card still picked', async (_how, goBack) => {
        await toConnect('Use a cloud model', 'Connect a cloud provider');
        goBack();
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        expect(screen.getByRole('radio', { name: 'Use a cloud model' })).toBeChecked();
        expect(stepCounter()).toHaveTextContent(/^Step 2 of 5$/);
    });

    it.each([
        ['Back', () => fireEvent.click(screen.getByRole('button', { name: 'Back' }))],
        ['the top arrow', () => fireEvent.click(stepNav().getByRole('button', { name: 'Previous step' }))],
        ['Alt+Left', () => fireEvent.keyDown(document.body, { key: 'ArrowLeft', altKey: true })],
    ])('%s on the gateway screen goes to Your setup with the gateway card still picked', async (_how, goBack) => {
        mockedApi.listProviders.mockResolvedValue({ providers: [GATEWAY_UP], active: null, lemonade_error: null } as never);
        await toConnect('Use the AMD LLM Gateway', 'Connect the AMD LLM Gateway');
        goBack();
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        expect(screen.getByRole('radio', { name: 'Use the AMD LLM Gateway' })).toBeChecked();
    });

    it('names an agent built from this checkout on the plan', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...AGENT_PROGRAMS,
            programs: AGENT_PROGRAMS.programs.map((p) => (p.id === 'gaiapy' ? { ...p, from_checkout: true } : p)),
        } as never);
        render(<SetupScreen onReady={vi.fn()} />);
        await toPlan();
        await waitFor(() => expect(document.querySelector('.setup-agent-line')).toHaveTextContent('Built from this checkout'));
    });

    it('never sits greyed on the connect screen once Continue is pressed: the Download step shows at once', async () => {
        mockedApi.startSetup.mockImplementation(() => new Promise(() => {}));
        await toConnect('Use a cloud model', 'Connect a cloud provider');
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
        await connectAndContinue();
        expect(await screen.findByRole('heading', { name: 'Bringing GAIA to your PC' })).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: 'Connect a cloud provider' })).toBeNull();
    });

    it('a failed start after Continue says why, with Try again and Back', async () => {
        mockedApi.startSetup.mockRejectedValue(new Error('The model server refused the run.'));
        await toConnect('Use a cloud model', 'Connect a cloud provider');
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'k' } });
        await connectAndContinue();
        expect(await screen.findByText(/The model server refused the run\./)).toBeInTheDocument();
        mockedApi.startSetup.mockResolvedValue(READY);
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
    });
});
