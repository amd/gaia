// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { INITIAL_STATE as INITIAL_UPDATE_STATE } from '../../hooks/useUpdateStatus';
import { SetupScreen } from '../SetupScreen';
import { useModelStore } from '../../stores/modelStore';
import * as api from '../../services/api';
import * as providersApi from '../../services/providersApi';
import type { LemonadeFound, LemonadeTarget, PreflightReport, SetupPlan, SetupRunStatus, SetupStep, SetupTest, StartScreen } from '../../types';
import {
    COLD_BIG, COMPONENTS, EMBED, FLM, GEMMA, GEMMA_CHAT, QWEN, QWEN_READS, WHISPER, entry, gpuStatus, plan, progress, runStatus,
} from '../setup/__tests__/fixtures';
import { AGENT_PROGRAMS, NO_BACKENDS, NO_GPU_SPLIT, SETTINGS, withoutGaiacpp } from '../../test/setupApiMocks';

vi.mock('../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    const mocked = Object.fromEntries(Object.entries(real).map(([k, v]) => [k, typeof v === 'function' ? vi.fn() : v]));
    // The error class and its reader stay real, so a 409 reads as one.
    return { ...mocked, ApiError: real.ApiError, setupConfirmFrom: real.setupConfirmFrom };
});

vi.mock('../../services/providersApi', () => ({ addProvider: vi.fn(), removeProvider: vi.fn() }));

const mockedApi = vi.mocked(api);
const addProvider = vi.mocked(providersApi.addProvider);

function steps(server: SetupStep['status'], models: SetupStep['status']): SetupStep[] {
    return [
        { key: 'server', label: 'Install the model server', detail: '', status: server },
        { key: 'models', label: 'Download models', detail: '4 GB', status: models },
    ];
}

const READY: SetupRunStatus = { state: 'ready', steps: steps('done', 'done'), models: [], chat_model: QWEN.id };
const FAILED: SetupRunStatus = {
    state: 'failed',
    steps: steps('done', 'failed'),
    error: 'Not enough disk space for Gemma-4-E4B-it-GGUF',
    command: 'gaia init --profile gaia',
    models: [],
};

const TARGET: LemonadeTarget = {
    mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
    api_key_stored: false, gaia_installed: false, offer: true,
    what_gaia_does: 'GAIA registers its embedding model on your server.',
};
const FOUND: LemonadeFound = {
    url: 'http://localhost:13305/api/v1', status: 'ok', version: '10.3.0', minimum: '10.0.0',
    message: 'Lemonade Server v10.3.0 is running at http://localhost:13305/api/v1.',
};

const COLD_SERVER: SetupPlan = {
    ...COLD_BIG(),
    lemonade: { mode: 'gaia', url: null, reachable: false },
    decided_after_server: true,
    catalog: COLD_BIG().catalog!.map((e) => ({ ...e, downloaded: null, fits: null, need_gb: null, capacity_gb: null })),
};

const HARDWARE = {
    compatible: true, blockers: [], warnings: [], ram_gb: 96, gpu_name: 'AMD Radeon 8060S',
    npu_detected: true, disk_free_gb: 400, lemonade_running: true,
} as unknown as PreflightReport;

const START: StartScreen = {
    cards: [
        { skill: 'research-report', title: 'Research a topic', note: 'A cited report from the web', prompt: 'Research: ', needs_input: true },
        { skill: 'check-in', title: 'Check in', note: 'Pick up where you left off', prompt: 'Good morning.', needs_input: false },
    ],
    working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true },
};

beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    vi.clearAllMocks();
    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    mockedApi.getOnboardingPreflight.mockRejectedValue(new Error('no probe'));
    mockedApi.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mockedApi.getCloudPrices.mockResolvedValue({ provider: 'fireworks', models: [], source: null, note: 'Prices are set by the organization that runs the gateway.' });
    mockedApi.getSpending.mockResolvedValue({
        month: '2026-10', total_usd: 0, turns: 0, unpriced_turns: 0, unreported_turns: 0, limit_usd: null, state: 'no_limit', by_model: [], price_source: 'list price', may_raise: true,
    });
    mockedApi.startSetup.mockResolvedValue(READY);
    mockedApi.getLemonadeTarget.mockResolvedValue({ ...TARGET, offer: false });
    mockedApi.getSetupPlan.mockResolvedValue(COLD_BIG());
    mockedApi.getGpuMemory.mockResolvedValue(NO_GPU_SPLIT);
    mockedApi.getModelServer.mockResolvedValue(NO_BACKENDS);
    mockedApi.getSettings.mockResolvedValue(SETTINGS);
    mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mockedApi.getStartScreen.mockResolvedValue(START);
    mockedApi.listProviders.mockResolvedValue({ providers: [], active: null, lemonade_error: null } as unknown as Awaited<ReturnType<typeof api.listProviders>>);
    mockedApi.getActiveModel.mockResolvedValue({ provider: 'local', model: QWEN.id, label: 'Qwen', remote: false, is_default: true });
    mockedApi.selectModel.mockResolvedValue({ provider: 'local', model: QWEN.id, label: 'Qwen', remote: false, is_default: true });
    mockedApi.getWarmUp.mockResolvedValue({ state: 'ready', elapsed_seconds: 1 });
});

/** Render, and return the callback the screen reports ready through. */
function renderSetup(props: { onClose?: () => void } = {}) {
    const onReady = vi.fn();
    render(<SetupScreen onReady={onReady} {...props} />);
    return onReady;
}

/** The checks stop on what they found; Continue goes on to the recommendation. */
const planScreen = () => waitFor(() => {
    const plan = screen.queryByRole('region', { name: /^(Recommended setup|Your setup)$/ });
    if (plan) return plan;
    if (screen.queryByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })) {
        const go = screen.queryByRole('button', { name: 'Continue' });
        if (go) fireEvent.click(go);
    }
    throw new Error('not on the recommendation yet: ' + (document.querySelector('#setup-title')?.textContent ?? 'no title') + ' | ' + [...document.querySelectorAll('button')].map((b) => b.textContent).join(','));
}, { timeout: 4000 });

/** Render and let the checks finish, which lands on the recommendation. */
async function open(props: { onClose?: () => void } = {}) {
    const onReady = renderSetup(props);
    await planScreen();
    return onReady;
}

const clickStart = () => fireEvent.click(screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ }));
const clickContinue = () => fireEvent.click(screen.getByRole('button', { name: /^ ?Continue$/ }));

/** The recommendation's one button: the download starts. */
async function startLocal() {
    const onReady = await open();
    clickStart();
    return onReady;
}

async function toModels() {
    fireEvent.click(screen.getByRole('button', { name: 'Customize' }));
    await screen.findByRole('heading', { name: 'Choose what runs each job' });
}

async function toKey() {
    fireEvent.click(screen.getByRole('radio', { name: 'Use a cloud model' }));
    clickContinue();
    await screen.findByRole('heading', { name: 'Connect a cloud provider' });
}

const rail = () => within(screen.getByRole('navigation', { name: 'Setup steps' }));
const railLabels = () => [...document.querySelectorAll('.setup-rail-step > span:last-child')].map((l) => l.textContent);
const railStep = (name: string) => rail().getByText(name).closest('.setup-rail-step');
const job = (name: string) => within(screen.getByRole('region', { name }));
const chatRadio = (name: RegExp) => job('Chat').getByRole('radio', { name });
const visionRadio = (name: RegExp) => job('Reading images').getByRole('radio', { name });
const startChatting = (timeout = 1000) => screen.findByRole('button', { name: 'Start chatting' }, { timeout });

describe('SetupScreen: checking this PC', () => {
    it('stops on what it found, and Continue goes on to the recommendation', async () => {
        let answer!: (r: PreflightReport) => void;
        mockedApi.getOnboardingPreflight.mockImplementation(() => new Promise((r) => { answer = r; }));
        renderSetup();
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        await waitFor(() => expect(mockedApi.getSetupPlan).toHaveBeenCalled());
        // While it checks, only "Logs and report" can be pressed; the logs and report wait behind it.
        const enabled = () => screen.queryAllByRole('button').filter((b) => !(b as HTMLButtonElement).disabled).map((b) => b.textContent?.trim());
        expect(enabled()).toEqual(['Logs and report']);
        expect(railStep('Check this PC')).toHaveAttribute('aria-current', 'step');
        expect(railStep('Check this PC')).toHaveClass('is-shown', 'is-current');
        answer(HARDWARE);
        expect(await screen.findByRole('region', { name: 'What setup found' })).toBeInTheDocument();
        expect(screen.getByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        await planScreen();
        expect(railStep('Check this PC')).toHaveClass('is-done');
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('the top Next arrow does what Continue does once the checks are done', async () => {
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        const next = screen.getByRole('button', { name: 'Next step' });
        expect(next).toBeEnabled();
        fireEvent.click(next);
        expect(await screen.findByRole('region', { name: 'Recommended setup' })).toBeInTheDocument();
        // From the plan, moving on starts a download: the arrow leaves that to the button.
        expect(screen.getByRole('button', { name: 'Next step' })).toBeDisabled();
    });

    it('opening Check this PC again stays there', async () => {
        await open();
        fireEvent.click(rail().getByRole('button', { name: /Check this PC/ }));
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
        expect(screen.getByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        expect(screen.getByRole('region', { name: 'What setup found' })).toBeInTheDocument();
    });

    it('keeps going when the hardware could not be read, and says why on Check this PC', async () => {
        mockedApi.getOnboardingPreflight.mockRejectedValue(new Error('timed out'));
        renderSetup();
        const device = (await screen.findByText('Processor, GPU and NPU')).closest('li') as HTMLElement;
        await waitFor(() => expect(device).toHaveTextContent("couldn't be read. Setup still checks it as it goes. timed out"));
        await planScreen();
    });

    it("lists the PC's warnings on Check this PC, but not the NPU one before a model server can be asked", async () => {
        const npu = 'GAIA could not query Lemonade for NPU availability; the NPU result for the recommended model is unknown.';
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, lemonade_running: false, warnings: [npu, 'Low memory.'] });
        renderSetup();
        const found = await screen.findByRole('region', { name: 'What setup found' });
        expect(found).toHaveTextContent('Low memory.');
        expect(found).not.toHaveTextContent('NPU availability');
    });

    // Product bug: blockers and warnings only render behind Customize, so "Download and start" never shows them.
    it('shows a real blocker before the user can start a download', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, compatible: false, blockers: ['Needs 30 GB of disk; 4 GB free.'] });
        await open();
        expect(screen.getByText(/Needs 30 GB of disk/)).toBeInTheDocument();
    });

    it('says how much space is short and where, and reads it again once freed', async () => {
        const disk_short = { need_gb: 39.1, free_gb: 14, free_up_gb: 25.1, path: 'D:\\models', model: null };
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, compatible: false, blockers: ['Not enough disk space.'], disk_short });
        await open();
        // The title says it too, in place of the recommendation it can't start.
        expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Not enough free disk space');
        const alert = screen.getByText(/Setup needs 39.1 GB/).closest('[role="alert"]') as HTMLElement;
        expect(alert).toHaveTextContent('Setup needs 39.1 GB on D:\\models, and only 14.0 GB is free. Free up 25.1 GB there, then check again.');
        expect(alert).not.toHaveTextContent("can't run GAIA's models");
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        fireEvent.click(within(alert).getByRole('button', { name: 'Check again' }));
        await waitFor(() => expect(screen.queryByText(/Not enough free disk space/)).not.toBeInTheDocument());
        clickStart();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });

    it("says the model list couldn't be read and reads it again on Try again", async () => {
        mockedApi.getSetupPlan.mockRejectedValueOnce(new Error('Lemonade answered but could not list its models: 500'));
        renderSetup();
        expect(await screen.findByRole('alert')).toHaveTextContent('Lemonade answered but could not list its models: 500');
        mockedApi.getSetupPlan.mockResolvedValue(COLD_BIG());
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await planScreen();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    // Product bug: the models screen holds this choice, but it can't open without a plan.
    it("offers setup's own set when the model list can't be read", async () => {
        mockedApi.getSetupPlan.mockRejectedValue(new Error('500'));
        renderSetup();
        await screen.findByRole('alert');
        expect(screen.getByRole('button', { name: 'Use the recommended set' })).toBeInTheDocument();
    });
});

describe('SetupScreen: a cold PC (no model server yet)', () => {
    const SERVER_RUNNING: SetupRunStatus = { state: 'running', server_only: true, text: 'Starting the local model server', steps: [] };
    const SERVER_READY: SetupRunStatus = { state: 'ready', server_only: true, steps: [] };

    it("waits for the user when looking for their Lemonade failed, instead of installing GAIA's own", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.getLemonadeTarget.mockResolvedValue({ ...TARGET, offer: true });
        mockedApi.detectLemonade.mockRejectedValue(new Error('timed out'));
        mockedApi.startSetup.mockResolvedValue(SERVER_RUNNING);
        renderSetup();
        await screen.findByRole('button', { name: 'Check again' });
        await new Promise((r) => setTimeout(r, 50));
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: "Install GAIA's own" }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledExactlyOnceWith(false, false, { serverOnly: true }));
    });

    // Product bug: the app's own server came up without a setup run, and the first read stuck.
    it('reads the GPU and NPU again once the model server answers', async () => {
        mockedApi.getOnboardingPreflight
            .mockResolvedValueOnce({ ...HARDWARE, lemonade_running: false, lemonade_error: 'connection refused' })
            .mockResolvedValue(HARDWARE);
        let answer: (p: SetupPlan) => void = () => {};
        mockedApi.getSetupPlan.mockReturnValueOnce(new Promise((r) => { answer = r; })).mockResolvedValue(COLD_BIG());
        renderSetup();
        await waitFor(() => expect(mockedApi.getOnboardingPreflight).toHaveBeenCalledTimes(1));
        await act(async () => { answer(COLD_BIG()); });
        // All five pass, so the list folds into one line; open it to see what was found.
        fireEvent.click(await screen.findByRole('button', { name: 'All 5 checks passed' }));
        const device = screen.getByText('Processor, GPU and NPU').closest('li') as HTMLElement;
        expect(device).toHaveTextContent('AMD Radeon 8060S');
        expect(device).not.toHaveTextContent("didn't report them");
        expect(mockedApi.getOnboardingPreflight).toHaveBeenCalledTimes(2);
    });

    it("doesn't offer to install GAIA's own once it is already running", async () => {
        mockedApi.getLemonadeTarget.mockResolvedValue({ ...TARGET, offer: true });
        mockedApi.detectLemonade.mockRejectedValue(new Error('timed out'));
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        renderSetup();
        await screen.findByRole('button', { name: 'Check again' });
        expect(screen.queryByRole('button', { name: "Install GAIA's own" })).not.toBeInTheDocument();
    });

    it('offers Try again when starting the model server is refused', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockRejectedValueOnce(new Error('connection reset')).mockResolvedValue(SERVER_RUNNING);
        renderSetup();
        fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, false, { serverOnly: true });
    });

    it('starts only the model server by itself, then recommends from what it reads', async () => {
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_SERVER).mockResolvedValue(COLD_BIG());
        mockedApi.startSetup.mockResolvedValueOnce(SERVER_RUNNING);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(SERVER_READY);
        renderSetup();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledExactlyOnceWith(false, false, { serverOnly: true }));
        expect(screen.getByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        expect(screen.queryByRole('region', { name: 'Recommended setup' })).not.toBeInTheDocument();
        await planScreen();
        expect(screen.getByRole('button', { name: /Download and start/ })).toBeInTheDocument();
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
    });

    it("says it is getting GAIA's model server ready, with Cancel in the bottom bar that stops it", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue({ ...SERVER_RUNNING, percent: 40 });
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' })
            .mockResolvedValue({ state: 'cancelled', server_only: true, steps: [] });
        mockedApi.cancelSetup.mockResolvedValue({ cancelled: true });
        renderSetup();
        expect(await screen.findByText("Getting GAIA's model server ready…")).toBeInTheDocument();
        // One bar on the screen, the checks' own; the server's progress is a number on its line (#7711).
        expect(screen.getByText('40%')).toBeInTheDocument();
        expect(screen.queryByRole('progressbar', { name: "Getting GAIA's model server ready…" })).toBeNull();
        expect(screen.getAllByRole('progressbar')).toHaveLength(1);
        const bar = document.querySelector('.setup-footer') as HTMLElement;
        fireEvent.click(within(bar).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(mockedApi.cancelSetup).toHaveBeenCalledWith());
        expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });

    // Product bug: the auto-start reads "no run yet" before the status read answers, and starts a second one.
    it('waits for the status read before starting the server, so a reopen attaches to the run under way', async () => {
        let answer!: (s: SetupRunStatus) => void;
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.getSetupStatus.mockImplementation(() => new Promise((r) => { answer = r; }));
        renderSetup();
        await waitFor(() => expect(mockedApi.getSetupPlan).toHaveBeenCalled());
        await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
        answer(SERVER_RUNNING);
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('reads the device again once the model server is up', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false });
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_SERVER).mockResolvedValue(COLD_BIG());
        mockedApi.startSetup.mockResolvedValue(SERVER_READY);
        await open();
        expect(mockedApi.getOnboardingPreflight).toHaveBeenCalledTimes(2);
    });

    it('says why the server would not start, with Try again', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValueOnce({ state: 'failed', server_only: true, error: 'Lemonade did not start within 20 seconds.', command: 'gaia init --profile gaia', steps: [] })
            .mockResolvedValueOnce(SERVER_RUNNING);
        renderSetup();
        expect(await screen.findByRole('alert')).toHaveTextContent('Lemonade did not start within 20 seconds.');
        expect(railStep('Check this PC')).toHaveClass('is-failed');
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, false, { serverOnly: true });
    });

    const connectOther = async (url: string) => {
        fireEvent.click(await screen.findByRole('button', { name: /Use a model server on another PC/ }));
        fireEvent.change(screen.getByLabelText('Lemonade Server address'), { target: { value: url } });
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    };

    // rc5: with no Lemonade on this PC, the address form waited for GAIA's own server to start first.
    it("offers a server on another PC while GAIA's own is still getting ready, and stops that", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue(SERVER_RUNNING);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(SERVER_RUNNING);
        mockedApi.cancelSetup.mockResolvedValue({ cancelled: true });
        mockedApi.setLemonadeTarget.mockResolvedValue({ ...TARGET, mode: 'external', daemon: null });
        renderSetup();
        await screen.findByText("Getting GAIA's model server ready…");
        await connectOther('http://192.168.1.50:8000');
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith(
            { mode: 'external', base_url: 'http://192.168.1.50:8000', api_key: undefined },
        ));
        await waitFor(() => expect(mockedApi.cancelSetup).toHaveBeenCalledWith());
    });

    it("offers a server on another PC when GAIA's own won't start, and drops that error once connected", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue({ state: 'failed', server_only: true, error: 'Lemonade did not start within 20 seconds.', steps: [] });
        mockedApi.setLemonadeTarget.mockResolvedValue({ ...TARGET, mode: 'external', daemon: null });
        renderSetup();
        expect(await screen.findByRole('alert')).toHaveTextContent('Lemonade did not start within 20 seconds.');
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_BIG(), lemonade: { mode: 'external', url: 'http://192.168.1.50:8000/api/v1', reachable: true, remote: true } });
        await connectOther('http://192.168.1.50:8000');
        await waitFor(() => expect(screen.queryByText('Lemonade did not start within 20 seconds.')).toBeNull());
        expect(mockedApi.cancelSetup).not.toHaveBeenCalled();
    });

    // Product bug #9584: the log read a dead server as a PC with no GPU.
    it('logs the GPU and NPU as not read, not missing, when no model server answered', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, gpu_name: null, npu_detected: null, lemonade_running: false });
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue({ state: 'failed', server_only: true, error: 'Lemonade did not start within 20 seconds.', steps: [] });
        renderSetup();
        await screen.findByRole('alert');
        // "Logs and report" opens a render after the alert, and the PC line waits on the preflight.
        fireEvent.click(await screen.findByRole('button', { name: 'Checks log' }));
        const log = () => document.querySelector('.setup-log-pre')?.textContent ?? '';
        await waitFor(() => expect(log()).toMatch(/^This PC: GPU and NPU not read \(no model server answered\)/));
        expect(log()).not.toMatch(/no GPU reported/);
    });

    describe("when GAIA's own engine won't start (a broken build)", () => {
        const ENGINE_FAILED: SetupRunStatus = {
            state: 'failed', server_only: true, steps: [], components: { server: 'failed' },
            error: 'lemond: /tmp/_MEI/libstdc++.so.6: version `GLIBCXX_3.4.32` not found',
        };
        const updater = (lastWorking: { version: string; at: string } | null) => {
            const state = { ...INITIAL_UPDATE_STATE, currentVersion: '0.26.0-rc.13', lastWorking };
            return {
                getStatus: vi.fn(async () => state),
                onStatusChange: vi.fn(() => () => {}),
                revertToLastWorking: vi.fn(async () => state),
            };
        };
        afterEach(() => { vi.unstubAllGlobals(); });

        it.each([
            ['fedora_openssl3', 'dnf'],
            ['fedora_openssl3_ostree', 'rpm-ostree'],
        ] as const)('shows the %s fix before Details and keeps Try again', async (kind, tool) => {
            mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
            mockedApi.startSetup.mockResolvedValue({
                ...ENGINE_FAILED, component_kinds: { server: kind }, error: 'libssl.so.3 missing',
            });
            renderSetup();
            const command = await screen.findByText(`sudo ${tool} install openssl3-libs`);
            expect(command.closest('details')).toBeNull();
            expect(command).toHaveAttribute('dir', 'ltr');
            expect(screen.queryByText(/restart your (PC|computer)/i) !== null).toBe(tool === 'rpm-ostree');
            expect(screen.getAllByText(/sudo .*install openssl3-libs/)).toHaveLength(1);
            expect(screen.getByText('libssl.so.3 missing').closest('details')).toBeInTheDocument();
            expect(screen.queryByText(/Check your internet connection/)).toBeNull();
            expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
        });

        it('offers the version setup last finished on, beside Try again', async () => {
            const bridge = updater({ version: '0.26.0-rc.12', at: '2026-11-02T09:30:00.000Z' });
            vi.stubGlobal('gaiaUpdater', bridge);
            mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
            mockedApi.startSetup.mockResolvedValue(ENGINE_FAILED);
            renderSetup();
            expect(await screen.findByText("GAIA couldn't download or start its AI engine. Check your internet connection, then try again.")).toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
            const goBack = await screen.findByRole('button', { name: 'Go back to GAIA 0.26.0-rc.12' });
            expect(bridge.revertToLastWorking).not.toHaveBeenCalled();
            fireEvent.click(goBack);
            await waitFor(() => expect(bridge.revertToLastWorking).toHaveBeenCalledTimes(1));
        });

        it('offers only Try again when no older version finished setup here', async () => {
            const bridge = updater(null);
            vi.stubGlobal('gaiaUpdater', bridge);
            mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
            mockedApi.startSetup.mockResolvedValue(ENGINE_FAILED);
            renderSetup();
            await screen.findByRole('button', { name: 'Try again' });
            await waitFor(() => expect(bridge.getStatus).toHaveBeenCalled());
            expect(screen.queryByRole('button', { name: /Go back/ })).toBeNull();
        });
    });

    it("gives the user's server its own remedy, and can switch to GAIA's own", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValueOnce({
            state: 'failed', server_only: true, steps: [], error: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
            problem: { kind: 'server_unreachable', message: "Your Lemonade Server at 127.0.0.1:9 isn't answering.", start: "The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.", use_gaia: true },
        }).mockResolvedValueOnce(SERVER_RUNNING);
        renderSetup();
        expect(await screen.findByText("The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.")).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Use GAIA.s own instead/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, true, { serverOnly: true }));
    });

    // The setup journey caught this: the user's own server, not GAIA's, is the one that won't start.
    it("keeps the error and Try again when the user's own server won't start", async () => {
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_SERVER, lemonade: { mode: 'external', url: 'http://127.0.0.1:9/api/v1', reachable: false } });
        mockedApi.startSetup.mockResolvedValueOnce({
            state: 'failed', server_only: true, steps: [], error: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
        }).mockResolvedValueOnce(SERVER_RUNNING);
        renderSetup();
        expect(await screen.findByRole('alert')).toHaveTextContent("Your Lemonade Server at 127.0.0.1:9 isn't answering.");
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, false, { serverOnly: true }));
    });
});

describe('SetupScreen: the recommendation', () => {
    it('offers this PC and the cloud as two equal choices, this PC recommended and picked', async () => {
        await open();
        const local = screen.getByRole('radio', { name: /^Run .* on this PC$/ });
        const cloud = screen.getByRole('radio', { name: 'Use a cloud model' });
        expect(local).toBeChecked();
        expect(cloud).not.toBeChecked();
        expect(screen.getByRole('region', { name: 'Recommended setup' })).toHaveTextContent('Recommended for this PC');
        const cloudCard = screen.getByRole('region', { name: 'Cloud model' });
        expect(cloudCard).toHaveTextContent("Runs on a provider's computers. Needs their API key; they charge per use.");
        expect(cloudCard).toHaveTextContent('GAIA still sets up a small model on this PC for file search and memory. You can turn that off next.');
        expect(cloudCard).not.toHaveTextContent('Nothing to download');
        expect(cloudCard).toHaveTextContent('Your messages and chat history go to the provider.');
        // The details sit folded under one short line.
        expect(within(cloudCard).getByText('More about this').closest('details')).not.toHaveAttribute('open');
        expect(cloudCard).not.toHaveTextContent('Recommended');
        // Customize is its own button in the bottom bar, not a link beside the cloud choice.
        const bar = within(document.querySelector('.setup-footer') as HTMLElement);
        expect(bar.getByRole('button', { name: 'Customize' })).toHaveClass('btn-secondary');
        expect(bar.getByRole('button', { name: /Download and start/ })).toHaveClass('btn-primary');
        // Picking the cloud card makes the main action go there, and starts nothing.
        fireEvent.click(cloudCard);
        expect(cloud).toBeChecked();
        expect(bar.queryByRole('button', { name: /Download and start/ })).toBeNull();
        // Nothing local is chosen or downloaded on the cloud path, so neither control is offered (#7711).
        expect(bar.queryByRole('button', { name: 'Customize' })).toBeNull();
        expect(screen.queryByText('See everything that will be downloaded')).toBeNull();
        clickContinue();
        await screen.findByRole('heading', { name: 'Connect a cloud provider' });
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('shows what it will do before anything starts, with no stale error', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        await open();
        const hero = within(await planScreen());
        expect(hero.getByText('Recommended for this PC')).toBeInTheDocument();
        expect(hero.getByText('Run Qwen3.6-35B-A3B on this PC')).toBeInTheDocument();
        expect(hero.getByText('29.6 GB')).toBeInTheDocument();
        expect(hero.getByText('AMD Radeon 8060S')).toBeInTheDocument();
        expect(hero.getByText('382.7 GB')).toBeInTheDocument();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        expect(mockedApi.downloadSetupModel).not.toHaveBeenCalled();
    });

    it('gives its reasons, with real numbers when the model fits', async () => {
        await open();
        const hero = await planScreen();
        expect(hero).toHaveTextContent("GAIA's tested pick for this PC.");
        expect(hero).toHaveTextContent('Needs 25.2 GB of memory; this PC has 89.4 GB for models.');
        expect(hero).toHaveTextContent('Works offline. Your chats stay on this PC.');
    });

    it('says an NPU pick runs on the NPU, not the graphics chip', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED, FLM], { chat_model: { id: FLM.id, user_set: true, size_gb: 9.1, downloaded: false } }));
        await open();
        const hero = within(await planScreen());
        expect(hero.getByText('Ryzen AI NPU')).toBeInTheDocument();
        expect(hero.queryByText('AMD Radeon 8060S')).not.toBeInTheDocument();
        expect(hero.getByText("Reading images is off: this NPU model doesn't read images.")).toBeInTheDocument();
    });

    it('calls a saved pick the user\'s choice, not a recommendation', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED], { chat_model: { id: QWEN.id, user_set: true, size_gb: 23.3, downloaded: false } }));
        await open();
        const hero = await planScreen();
        expect(hero).toHaveTextContent('Your choice for this PC');
        expect(hero).not.toHaveTextContent('The model we evaluated');
    });

    it('names the verified model that would not fit, and why', async () => {
        const big = { ...QWEN, fits: false as const, fit_code: 'memory' as const, need_gb: 27.1, capacity_gb: 16, planned: false, selected: false, recommended: false };
        const small = { ...GEMMA_CHAT, chat_choice: true };
        mockedApi.getSetupPlan.mockResolvedValue(plan([small, big, EMBED], { chat_model: { id: GEMMA.id, user_set: false, size_gb: 5.97, downloaded: false } }));
        await open();
        expect(await planScreen()).toHaveTextContent(`${QWEN.name} is a bigger model that answers better, but it needs about 25.2 GB of memory and this PC has 14.9 GB.`);
    });

    it('uses the same memory budget for the selected model and its larger alternative', async () => {
        const big = { ...QWEN, fits: false as const, fit_code: 'memory' as const, need_gb: 27.1, capacity_gb: 16, planned: false, selected: false, recommended: false };
        const small = { ...GEMMA_CHAT, chat_choice: true, capacity_gb: 16, need_gb: 5.9 };
        mockedApi.getSetupPlan.mockResolvedValue(plan([small, big, EMBED], {
            capacity_gb: 6.4, chat_model: { id: GEMMA.id, user_set: false, size_gb: 5.97, downloaded: false },
        }));
        await open();
        const card = await planScreen();
        expect(card).toHaveTextContent('needs about 25.2 GB of memory and this PC has 6.0 GB');
        expect(card).not.toHaveTextContent('this PC has 14.9 GB');
    });

    it('says how much memory the pick leaves for other apps', async () => {
        const small = { ...GEMMA_CHAT, chat_choice: true };
        mockedApi.getSetupPlan.mockResolvedValue(plan([small, EMBED], { left_for_apps_gb: 13.1, chat_model: { id: GEMMA.id, user_set: false, size_gb: 5.97, downloaded: false } }));
        await open();
        expect(await planScreen()).toHaveTextContent('Leaves 12.2 GB of memory for your other apps.');
    });

    it('gives no headroom reason on a discrete GPU or for a pick the user made', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED], { left_for_apps_gb: null }));
        await open();
        expect(await planScreen()).not.toHaveTextContent('for your other apps');
        cleanup();
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED], { left_for_apps_gb: 13.1, chat_model: { id: QWEN.id, user_set: true, size_gb: 23.3, downloaded: false } }));
        await open();
        expect(await planScreen()).not.toHaveTextContent('for your other apps');
    });

    it('offers cloud and asks before running the smallest model on a low-memory PC', async () => {
        const tiny = { ...GEMMA_CHAT, id: 'Qwen3.5-2B-GGUF', name: 'Qwen3.5 2B', tight: true, need_gb: 4.2, capacity_gb: 7.5 };
        mockedApi.getOnboardingPreflight.mockResolvedValue({ ...HARDWARE, ram_gb: 12 });
        mockedApi.getSetupPlan.mockResolvedValue(plan([tiny, EMBED], { capacity_gb: 2.1, left_for_apps_gb: 8.5 }));
        renderSetup();
        await screen.findByRole('heading', { name: 'This PC is checked' });
        expect(await screen.findByRole('region', { name: 'What setup found' })).toHaveTextContent('2.0 GB');
        clickContinue();
        await screen.findByRole('heading', { name: 'Your setup' });
        expect(screen.queryByText('Recommended for this PC')).toBeNull();
        expect(screen.queryByText(/Picked to fit this PC/)).toBeNull();
        expect(screen.queryByText(/of memory for your other apps/)).toBeNull();
        expect(screen.getByText(/Leaves your other apps little memory/)).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: /Run Qwen3.5 2B/ })).toBeChecked();
        clickStart();
        expect(await screen.findByRole('button', { name: 'Use it anyway' })).toBeEnabled();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Change models' }));
        await toModels();
        const row = chatRadio(/Qwen3\.5 2B/).closest('li');
        expect(row).toHaveTextContent('Leaves your other apps little memory');
        expect(row).not.toHaveTextContent('Recommended for this PC');
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await toKey();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('warns about a kept model that leaves other apps little memory, instead of calling it a fit', async () => {
        const big = { ...QWEN, fits: false as const, fit_code: 'memory' as const, need_gb: 27.1, capacity_gb: 9.7, planned: false, selected: false, recommended: false };
        const tight = { ...GEMMA_CHAT, chat_choice: true, fits: true as const, tight: true, need_gb: 8.5, capacity_gb: 9.7 };
        mockedApi.getSetupPlan.mockResolvedValue(plan([tight, big, EMBED], { chat_model: { id: GEMMA.id, user_set: true, size_gb: 0, downloaded: true } }));
        await open();
        const card = await planScreen();
        expect(card).toHaveTextContent('Leaves your other apps little memory, so your PC may slow down while it runs.');
        expect(card).not.toHaveTextContent('Fits this PC');
        expect(card).not.toHaveTextContent('is a bigger model');
    });

    it("says a chosen model that doesn't fit may fail to load", async () => {
        const noFit = { ...GEMMA_CHAT, chat_choice: true, fits: false as const, fit_code: 'memory' as const, need_gb: 8.5, capacity_gb: 4.3 };
        mockedApi.getSetupPlan.mockResolvedValue(plan([noFit, EMBED], { chat_model: { id: GEMMA.id, user_set: true, size_gb: 0, downloaded: true } }));
        await open();
        expect(await planScreen()).toHaveTextContent('Needs about 7.9 GB; this PC has 4.0 GB. It may be very slow or fail to load.');
    });

    it('uses memory left for models in the plan and the confirmation', async () => {
        const noFit = { ...GEMMA_CHAT, chat_choice: true, fits: false as const, fit_code: 'memory' as const, need_gb: 8.5, capacity_gb: 7.5 };
        mockedApi.getSetupPlan.mockResolvedValue(plan([noFit, EMBED], { capacity_gb: 2.1, chat_model: { id: GEMMA.id, user_set: true, size_gb: 0, downloaded: true } }));
        await open();
        const warning = 'Needs about 7.9 GB; this PC has 2.0 GB.';
        expect(await planScreen()).toHaveTextContent(warning);
        await clickStart();
        expect(await screen.findByRole('alertdialog')).toHaveTextContent(warning);
    });

    it("calls no model this PC can't run a bigger model", async () => {
        const npu = { ...QWEN, fits: false as const, fit_code: 'npu' as const, need_gb: 27.1, capacity_gb: 16, planned: false, selected: false, recommended: false };
        const small = { ...GEMMA_CHAT, chat_choice: true };
        mockedApi.getSetupPlan.mockResolvedValue(plan([small, npu, EMBED], { chat_model: { id: GEMMA.id, user_set: false, size_gb: 5.97, downloaded: false } }));
        await open();
        expect(await planScreen()).not.toHaveTextContent('is a bigger model');
    });

    it('opens everything that will download, components and models', async () => {
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_BIG(), components: COMPONENTS });
        await open();
        const list = screen.getByText('See everything that will be downloaded').closest('details') as HTMLElement;
        expect(within(list).getByText('Graphics support')).toBeInTheDocument();
        expect(within(list).getByText(QWEN.name)).toBeInTheDocument();
    });

    it('says the models are already on this PC when they are, not that none downloaded', async () => {
        const on = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
        mockedApi.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED)]));
        renderSetup();
        expect(await screen.findByText(/Your models are already on this PC\./)).toBeInTheDocument();
        expect(screen.queryByText('No models have been downloaded yet.')).not.toBeInTheDocument();
    });

    it('says some models are on this PC when only part of the plan is downloaded', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([{ ...QWEN, downloaded: true, size_gb: 0 }, GEMMA, EMBED]));
        renderSetup();
        expect(await screen.findByText(/Some of your models are already on this PC\./)).toBeInTheDocument();
    });

    it('says models are on this PC when the only ones downloaded are outside the plan', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED, FLM]));
        renderSetup();
        expect(await screen.findByText(/Some models are on this PC, but none are in your plan yet\./)).toBeInTheDocument();
        expect(screen.queryByText('No models have been downloaded yet.')).not.toBeInTheDocument();
    });

    it('says no models have been downloaded when the model folder is empty', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED]));
        renderSetup();
        expect(await screen.findByText('No models have been downloaded yet.')).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Use models already on this PC, or keep them on another drive' })).toBeInTheDocument();
    });

    it('says when the chosen models folder is gone', async () => {
        const gone = plan([QWEN, GEMMA, EMBED]);
        mockedApi.getSetupPlan.mockResolvedValue({ ...gone, lemonade: { ...gone.lemonade, models_folder: 'E:\\models', models_folder_missing: true } });
        renderSetup();
        expect(await screen.findByText(/can't find this folder/)).toBeInTheDocument();
    });

    it('offers Test and start when there is nothing to download', async () => {
        const on = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
        mockedApi.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED)]));
        await open();
        fireEvent.click(screen.getByRole('button', { name: /Test and start/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(await startChatting()).toBeInTheDocument();
    });

    it('offers Not now only when setup was reopened from Settings', async () => {
        const onClose = vi.fn();
        await open({ onClose });
        fireEvent.click(screen.getByRole('button', { name: 'Back to GAIA' }));
        expect(onClose).toHaveBeenCalledTimes(1);
        cleanup();
        await open();
        expect(screen.queryByRole('button', { name: 'Back to GAIA' })).not.toBeInTheDocument();
    });
});

describe('SetupScreen: first run, local', () => {
    it('downloads the recommended set asking to keep trying through a dropped connection, then says it is ready', async () => {
        await startLocal();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledExactlyOnceWith(false, false, {
            acknowledgeLowDisk: false, keepTrying: true, extraModels: [],
        }));
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
        expect(mockedApi.chooseSetupVisionModel).not.toHaveBeenCalled();
        expect(mockedApi.skipSetupModel).not.toHaveBeenCalled();
        expect(await startChatting()).toBeInTheDocument();
        expect(screen.getByRole('heading', { name: "Hello, I'm GAIA" })).toBeInTheDocument();
    });

    it('joins a run another window already started instead of showing an error', async () => {
        const live = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);
        mockedApi.startSetup.mockRejectedValueOnce(new api.ApiError('busy', 409, 'busy', null));
        await open();
        mockedApi.getSetupStatus.mockResolvedValue(live);
        clickStart();
        expect(await screen.findByRole('heading', { name: 'Bringing GAIA to your PC' })).toBeInTheDocument();
        expect(screen.queryByText(/Something went wrong|already running/)).not.toBeInTheDocument();
    });

    it('shows the models before any byte downloads; nothing starts until Continue', async () => {
        await open();
        await toModels();
        expect(chatRadio(/Qwen3\.6-35B-A3B.*Recommended/)).toBeChecked();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });

    it('checks a newly selected search download before saving or starting setup', async () => {
        const tiny = { ...GEMMA_CHAT, id: 'Qwen3.5-2B-GGUF', name: 'Qwen3.5 2B', need_gb: 5.9, capacity_gb: 9.7 };
        const skipped = plan([tiny, { ...EMBED, selected: false, skipped: true }], { capacity_gb: 6.4 });
        const enabled = plan([{ ...tiny, tight: true, need_gb: 6.8 }, EMBED], { capacity_gb: 6.4 });
        mockedApi.getSetupPlan.mockImplementation(async (_, skipSearch) => skipSearch === false ? enabled : skipped);
        mockedApi.skipSetupModel.mockResolvedValue(enabled);
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('checkbox', { name: /embeddinggemma/ }));
        clickContinue();
        const ask = await screen.findByRole('alertdialog');
        expect(ask).toHaveTextContent('leaves your other apps little memory');
        expect(mockedApi.getSetupPlan).toHaveBeenCalledWith(false, false);
        expect(mockedApi.skipSetupModel).not.toHaveBeenCalled();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(within(ask).getByRole('button', { name: 'Use it anyway' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
        expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, false, false);
    });

    it('uses the smaller plan when search is unticked and absent', async () => {
        const tiny = { ...GEMMA_CHAT, id: 'Qwen3.5-2B-GGUF', name: 'Qwen3.5 2B', need_gb: 5.9, capacity_gb: 9.7 };
        const skipped = plan([tiny, { ...EMBED, selected: false, skipped: true }], { capacity_gb: 6.4 });
        const enabled = plan([{ ...tiny, tight: true, need_gb: 6.8 }, EMBED], { capacity_gb: 6.4 });
        mockedApi.getSetupPlan.mockImplementation(async (_, skipSearch) => skipSearch ? skipped : enabled);
        mockedApi.skipSetupModel.mockResolvedValue(skipped);
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('checkbox', { name: /embeddinggemma/ }));
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
        expect(mockedApi.getSetupPlan).toHaveBeenCalledWith(false, true);
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('starts with keep-trying ticked and sends it off once the user unticks it', async () => {
        await open();
        await toModels();
        const box = screen.getByRole('checkbox', { name: /Keep trying if the connection drops/ });
        expect(box).toBeChecked();
        fireEvent.click(box);
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ keepTrying: false })));
    });

    it('saves a skipped model and an extra one before downloading', async () => {
        const p = plan([QWEN, GEMMA, EMBED, WHISPER]);
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.skipSetupModel.mockImplementation(async (id, skipped) => ({ ...p, catalog: p.catalog!.map((e) => (e.id === id ? { ...e, skipped, selected: !skipped } : e)) }));
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('checkbox', { name: /embeddinggemma/ }));
        fireEvent.click(screen.getByRole('checkbox', { name: /Speech to text/ }));
        clickContinue();
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledExactlyOnceWith(EMBED.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ extraModels: [WHISPER.id] })));
    });

    it('saves another chat model, and the vision model beside it, before downloading', async () => {
        const p = plan([QWEN_READS, { ...GEMMA_CHAT, planned: false, selected: false }, EMBED]);
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.chooseSetupVisionModel.mockResolvedValue({ ...p, vision_model: GEMMA.id });
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('button', { name: 'Choose a different model for images' }));
        fireEvent.click(visionRadio(/Gemma-4-E4B-it/));
        clickContinue();
        await waitFor(() => expect(mockedApi.chooseSetupVisionModel).toHaveBeenCalledExactlyOnceWith(GEMMA.id, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ extraModels: [GEMMA.id] })));
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
    });

    it('goes Back through the Customize screens with the selection kept, by button and Alt+Left', async () => {
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('checkbox', { name: /embeddinggemma/ }));
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        expect(await planScreen()).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Customize' }));
        expect(await screen.findByRole('checkbox', { name: /embeddinggemma/ })).not.toBeChecked();
        fireEvent.keyDown(document, { key: 'ArrowLeft', altKey: true });
        expect(await planScreen()).toBeInTheDocument();
    });

    it('calls onReady from Start chatting', async () => {
        const onReady = await startLocal();
        fireEvent.click(await startChatting());
        await waitFor(() => expect(onReady).toHaveBeenCalledExactlyOnceWith(undefined));
    });

    it('offers a tour without picking or sending a task', async () => {
        const onReady = await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Quick tour' }));
        await waitFor(() => expect(onReady).toHaveBeenCalledExactlyOnceWith(undefined, true));
    });

    // Setup tested a chat on this model; an older pick must not be what chat opens on (#6632).
    it('opens chat on the model setup set up and tested, on the first run too', async () => {
        mockedApi.selectModel.mockResolvedValue({ provider: 'local', model: QWEN.id, label: QWEN.name, remote: false, is_default: false });
        const onReady = await startLocal();
        fireEvent.click(await startChatting());
        await waitFor(() => expect(onReady).toHaveBeenCalled());
        expect(mockedApi.selectModel).toHaveBeenCalledExactlyOnceWith(QWEN.id);
    });

    it.each([
        ['full', 'gaiapy', true],
        ['compact', 'gaiapy', false],
        ['full', 'gaiacpp', true],
        ['compact', 'gaiacpp', false],
    ] as const)('offers the inbox by model tier (%s), including with a saved %s setting', async (tier, agent, offered) => {
        mockedApi.getStartScreen.mockResolvedValue({ ...START, cards: [{ ...START.cards[0], skill: 'inbox-triage', title: 'Triage my inbox' }, START.cards[0]] });
        mockedApi.getAgentPrograms.mockResolvedValue({ current: agent, programs: [] } as never);
        const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0, feature_tier: tier });
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_BIG()).mockResolvedValue(plan([done(QWEN), done(EMBED)]));
        await startLocal();
        await screen.findByRole('button', { name: /Research a topic/ });
        if (offered) expect(await screen.findByRole('button', { name: /Triage my inbox/ })).toBeInTheDocument();
        else await waitFor(() => expect(screen.queryByRole('button', { name: /Triage my inbox/ })).toBeNull());
    });

    it('names the model that answers, lists vision and documents, and offers a first task', async () => {
        const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_BIG()).mockResolvedValue(plan([done(QWEN), done(GEMMA), done(EMBED)]));
        const onReady = await startLocal();
        expect(await screen.findByRole('heading', { name: "Hello, I'm GAIA" })).toBeInTheDocument();
        expect(screen.getByText('Answers come from Qwen3.6-35B-A3B, on this PC.')).toBeInTheDocument();
        expect(screen.getAllByText(/GAIA is ready\./)).toHaveLength(1);
        const summary = await screen.findByText('Reading images');
        expect(summary.closest('dl')).toHaveTextContent('ChatQwen3.6-35B-A3BReading imagesGemma-4-E4B-itDocuments and memoryembeddinggemma-300m');
        // Nothing to pick up on a first run.
        expect(screen.queryByRole('button', { name: /Check in/ })).toBeNull();
        fireEvent.click(await screen.findByRole('button', { name: /Research a topic/ }));
        await waitFor(() => expect(onReady).toHaveBeenCalledExactlyOnceWith(START.cards[0]));
    });

    it('says vision is off in the summary when Gemma was skipped', async () => {
        const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_BIG())
            .mockResolvedValue(plan([done(QWEN), { ...GEMMA, skipped: true, selected: false }, done(EMBED)]));
        await startLocal();
        expect(await screen.findByText('Off. Add Gemma-4-E4B-it in Settings to read images.')).toBeInTheDocument();
        expect((await screen.findByText('Not installed (add later in Settings)')).closest('div')).toHaveTextContent('Gemma-4-E4B-it');
    });
});

describe('SetupScreen: the rail', () => {
    it('lists the main steps, with no Customize steps until asked', async () => {
        await open();
        expect(railLabels()).toEqual(['Check this PC', 'Your setup', 'Download', 'Test', 'Ready']);
        expect(railStep('Your setup')).toHaveAttribute('aria-current', 'step');
    });

    it('starts llama.cpp on Vulkan when an untested backend was saved, before anything downloads', async () => {
        mockedApi.getModelServer.mockResolvedValue({ reachable: true, available_backends: [{ name: 'vulkan', state: 'installed' }], default_backend: 'vulkan', preferred_backend: 'rocm' } as never);
        mockedApi.setModelServerBackend.mockResolvedValue({ reachable: true, preferred_backend: 'vulkan' } as never);
        await startLocal();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(mockedApi.setModelServerBackend).toHaveBeenCalledWith('vulkan');
        expect(mockedApi.setModelServerBackend.mock.invocationCallOrder[0]).toBeLessThan(mockedApi.startSetup.mock.invocationCallOrder[0]);
    });

    it('lets a first-time user pick the language on the first screen', async () => {
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        const reads = [mockedApi.getSetupStatus.mock.calls.length, mockedApi.getSetupPlan.mock.calls.length];
        const language = screen.getByRole('combobox', { name: 'Language' });
        fireEvent.change(language, { target: { value: 'ar' } });
        expect(document.documentElement.dir).toBe('rtl');
        const current = screen.getByRole('navigation', { name: /خطوات الإعداد.*Setup steps/ }).querySelector('[aria-current="step"]');
        expect(current).toHaveClass('is-shown', 'is-current');
        expect(current).toHaveTextContent('فحص هذا الجهاز');
        // Changing language changes words only: setup is not read, or restarted, again.
        await new Promise((r) => setTimeout(r, 50));
        expect([mockedApi.getSetupStatus.mock.calls.length, mockedApi.getSetupPlan.mock.calls.length]).toEqual(reads);
        expect(localStorage.getItem('gaia-chat-locale')).toBe('ar');
        act(() => useChatStore.getState().setLocale('en'));
        localStorage.removeItem('gaia-chat-locale');
    });

    it("puts every screen's main action in the bar at the bottom, last in it", async () => {
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        const bar = () => document.querySelector('.setup-footer') as HTMLElement;
        const last = () => { const all = bar().querySelectorAll('button'); return all[all.length - 1]; };
        expect(last()).toHaveTextContent('Continue');
        fireEvent.click(last()!);
        await screen.findByRole('region', { name: 'Recommended setup' });
        expect(last()).toHaveTextContent(/Download and start|Test and start/);
        await toModels();
        expect([...bar().querySelectorAll('button')].map((b) => b.textContent?.trim())).toEqual(['Back', 'Continue']);
    });

    it('keeps the steps flat: Customize is a screen of Your setup, not a step', async () => {
        await open();
        await toModels();
        expect(railLabels()).toEqual(['Check this PC', 'Your setup', 'Download', 'Test', 'Ready']);
        expect(railStep('Your setup')).toHaveAttribute('aria-current', 'step');
        expect(screen.queryByRole('button', { name: 'Change how memory is split' })).toBeNull();
    });

    it('reopens a step already passed, and not one ahead', async () => {
        await open();
        await toModels();
        expect(rail().queryByRole('button', { name: /Download/ })).not.toBeInTheDocument();
        fireEvent.click(rail().getByRole('button', { name: /Check this PC/ }));
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
    });

    it('marks the step that failed', async () => {
        mockedApi.startSetup.mockResolvedValue(FAILED);
        await startLocal();
        await screen.findByRole('alert');
        expect(railStep('Download')).toHaveClass('is-failed');
    });

    it('opens an earlier step during the download without stopping it', async () => {
        const run = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);
        mockedApi.startSetup.mockResolvedValue(run);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(run);
        await startLocal();
        await screen.findByRole('button', { name: 'Cancel' });
        // Not yet reached: nothing to open.
        expect(rail().queryByRole('button', { name: /Test/ })).toBeNull();

        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(railStep('Your setup')).toHaveAttribute('aria-current', 'step');
        expect(railStep('Download')).toHaveClass('is-active');
        // The choices that would start a run wait for this one.
        expect(screen.getByRole('status')).toHaveTextContent('Setup is running');
        expect(screen.getByRole('button', { name: /Download and start/ })).toBeDisabled();

        fireEvent.click(screen.getByRole('button', { name: 'Back to Download' }));
        expect(await screen.findByRole('button', { name: 'Cancel' })).toBeInTheDocument();
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
        expect(mockedApi.cancelSetup).not.toHaveBeenCalled();
    });

    it('after setup finished, models can be changed and downloaded again', async () => {
        mockedApi.startSetup.mockResolvedValue(READY);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(READY);
        await startLocal();
        await startChatting();
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ });
        await toModels();
        expect(railStep('Ready')).toHaveClass('is-done');
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(await startChatting()).toBeInTheDocument();
    });

    it('Your setup on the rail reopens the Customize screen once it was chosen', async () => {
        await open();
        await toModels();
        fireEvent.click(rail().getByRole('button', { name: /Check this PC/ }));
        await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ });
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        expect(await screen.findByRole('heading', { name: 'Choose what runs each job' })).toBeInTheDocument();
    });

    it('Back and Next walk the steps setup has reached', async () => {
        const run = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);
        mockedApi.startSetup.mockResolvedValue(run);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(run);
        await startLocal();
        await screen.findByRole('button', { name: 'Cancel' });
        const steps = () => within(screen.getByRole('navigation', { name: 'Move between setup steps' }));
        fireEvent.click(steps().getByRole('button', { name: 'Previous step' }));
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        fireEvent.click(steps().getByRole('button', { name: 'Previous step' }));
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        fireEvent.click(steps().getByRole('button', { name: 'Next step' }));
        fireEvent.click(steps().getByRole('button', { name: 'Next step' }));
        expect(await screen.findByRole('button', { name: 'Cancel' })).toBeInTheDocument();
    });
});

describe('SetupScreen: warnings and confirmations', () => {
    const BIG = { ...QWEN, fits: false as const, need_gb: 27.1, capacity_gb: 16 };

    it('asks before downloading a model too big for memory, with the safe choice focused', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([BIG, GEMMA, EMBED]));
        await open();
        clickStart();
        const sheet = await screen.findByRole('alertdialog', { name: 'Qwen3.6-35B-A3B may not fit this PC. Download it anyway?' });
        expect(sheet).toHaveTextContent('Needs about 25.2 GB; this PC has 14.9 GB.');
        expect(within(sheet).getByRole('button', { name: 'Pick a smaller one' })).toHaveFocus();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Download anyway' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
    });

    // `gaia init --profile npu` saved an NPU model this PC can't run (#6632): no confirm can make it work.
    it('refuses a saved chat model this PC can\'t run, naming it and why, without asking', async () => {
        const npu = {
            ...FLM, downloaded: false, size_gb: 3.2, planned: true, selected: true, roles: ['chat' as const],
            fits: false as const, need_gb: 3.5, capacity_gb: 16, fit_code: 'npu' as const,
            fit_reason: 'needs an AMD Ryzen AI NPU and its driver',
        };
        const saved = plan([npu, GEMMA, EMBED]);
        mockedApi.getSetupPlan.mockResolvedValue({ ...saved, chat_model: { ...saved.chat_model, id: npu.id, user_set: true } });
        await open();
        clickStart();
        expect(await screen.findByText(
            "Gemma 4 E2B (NPU) can't run on this PC. Runs only on a Ryzen AI NPU, and this PC has none that can run it. Choose another chat model.",
        )).toBeInTheDocument();
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
    });

    it('stays put on Pick a smaller one, with nothing downloading', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([BIG, GEMMA, EMBED]));
        await open();
        clickStart();
        fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Pick a smaller one' }));
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(await planScreen()).toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('asks the same from the models screen', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([BIG, GEMMA, EMBED]));
        await open();
        await toModels();
        clickContinue();
        expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('confirms the server’s own no-fit answer before choosing that chat model', async () => {
        const p = COLD_BIG();
        const chosen: SetupPlan = {
            ...p,
            chat_model: { id: GEMMA.id, user_set: true, size_gb: 5.97, downloaded: false },
            catalog: p.catalog!.map((e) => (e.id === QWEN.id ? { ...e, planned: false, selected: false } : e)),
        };
        mockedApi.chooseSetupChatModel
            .mockRejectedValueOnce(new api.ApiError('x', 409, 'x', null, [], {
                code: 'no_fit', message: 'Gemma-4-E4B-it-GGUF may not run on this PC: too little free memory right now.', acknowledge: 'acknowledge_no_fit',
            }))
            .mockResolvedValueOnce(chosen);
        await open();
        await toModels();
        fireEvent.click(chatRadio(/Gemma-4-E4B-it/));
        clickContinue();
        const sheet = await screen.findByRole('alertdialog', { name: 'This model may not run on this PC' });
        expect(sheet).toHaveTextContent('too little free memory right now');
        fireEvent.click(within(sheet).getByRole('button', { name: 'Use it anyway' }));
        await waitFor(() => expect(mockedApi.chooseSetupChatModel).toHaveBeenLastCalledWith(GEMMA.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
    });

    const SHORT = () => plan([QWEN, GEMMA, EMBED], { disk: { path: 'D:\\hub', free_gb: 11.2, reserve_gb: 10, source: 'lemonade' } });

    it('says the disk is short on the recommendation', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(SHORT());
        await open();
        expect(screen.getByRole('alert')).toHaveTextContent('Needs 29.6 GB; only 11.2 GB free on the model drive. Free 28.4 GB to keep 10.0 GB spare, or pick a smaller model under Customize.');
    });

    // Product bug: the button sends acknowledge_low_disk by itself, so the server's own check never asks.
    it('asks before downloading past a disk shortfall from the recommendation', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(SHORT());
        await open();
        clickStart();
        expect(await screen.findByRole('alertdialog')).toBeInTheDocument();
    });

    it('asks before a download that fits but nearly fills the drive', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED], { disk: { path: 'C:\\hub', free_gb: 29.7, reserve_gb: 10, source: 'lemonade' } }));
        await open();
        expect(screen.getByRole('alert')).toHaveTextContent('This download leaves only 100 MB free on the model drive. Free 9.9 GB to keep 10.0 GB spare, or pick a smaller model under Customize.');
        clickStart();
        const sheet = await screen.findByRole('alertdialog', { name: 'This leaves little free disk space' });
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Download anyway' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ acknowledgeLowDisk: true })));
    });

    it('downloads past a disk shortfall from the models screen only after Continue anyway', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(SHORT());
        await open();
        await toModels();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Continue anyway' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ acknowledgeLowDisk: true })));
    });

    const LOW_DISK = () => new api.ApiError('x', 409, 'x', null, [], {
        code: 'low_disk', message: 'Needs 29.6 GB; only 20.1 GB free on C:\\hub. Free 9.5 GB.', acknowledge: 'acknowledge_low_disk',
        need_gb: 29.6, free_gb: 20.1, free_up_gb: 9.5, path: 'C:\\hub', drop: [],
    });

    it("confirms the server's low-disk answer, then downloads with it acknowledged", async () => {
        mockedApi.startSetup.mockRejectedValueOnce(LOW_DISK()).mockResolvedValueOnce(READY);
        await startLocal();
        const sheet = await screen.findByRole('alertdialog', { name: 'Not enough free disk space' });
        expect(sheet).toHaveTextContent('Free 9.5 GB.');
        fireEvent.click(within(sheet).getByRole('button', { name: 'Download anyway' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, false, expect.objectContaining({ acknowledgeLowDisk: true })));
    });

    it("opens the choices on Change models instead of the server's low-disk answer", async () => {
        mockedApi.startSetup.mockRejectedValueOnce(LOW_DISK());
        await startLocal();
        const sheet = await screen.findByRole('alertdialog', { name: 'Not enough free disk space' });
        fireEvent.click(within(sheet).getByRole('button', { name: 'Change models' }));
        expect(await screen.findByRole('heading', { name: 'Choose what runs each job' })).toBeInTheDocument();
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
    });

    it('shows the fixed agent, then chat and its device, with the testing options together', async () => {
        const mine = entry({ id: 'mine', name: 'My model', downloaded: true, size_gb: 0, gaia_model: false, support: 'untested' });
        const p = plan([QWEN_READS, mine, EMBED, FLM]);
        mockedApi.getSetupPlan.mockResolvedValue(p);
        mockedApi.getGpuMemory.mockResolvedValue(gpuStatus());
        await open();
        await toModels();
        const agent = await screen.findByText(/^Agent: Fast and light/);
        const chat = screen.getByRole('region', { name: 'Chat' });
        const device = screen.getByRole('region', { name: 'Run on' });
        expect(agent).toAppearBefore(chat);
        expect(chat).toAppearBefore(device);
        expect(device).toAppearBefore(screen.getByRole('button', { name: 'Change how memory is split' }));
        const more = within(chat).getByText('Show untested models (1)').closest('details')!;
        expect(more).not.toHaveAttribute('open');
        const toggle = within(chat).getByRole('switch', { name: 'Experimental backends' });
        expect(more.nextElementSibling).toContainElement(toggle);
        fireEvent.click(toggle);
        expect(mockedApi.setExperimentalBackends).not.toHaveBeenCalled();
        mockedApi.setExperimentalBackends.mockResolvedValue({ ...NO_BACKENDS, experimental_backends: true });
        mockedApi.getSetupPlan.mockResolvedValue({ ...p, experimental_backends: true });
        fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Turn on' }));
        await waitFor(() => expect(toggle).toBeChecked());
        expect(mockedApi.setExperimentalBackends).toHaveBeenCalledExactlyOnceWith(true);
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('lets an FLM-only user finish with their NPU model and nothing to download', async () => {
        const p = plan([QWEN, GEMMA, { ...EMBED, downloaded: true, size_gb: 0 }, FLM]);
        mockedApi.getSetupPlan.mockResolvedValue(p);
        const afterChat = { ...p, chat_model: { id: FLM.id, user_set: true, size_gb: 0, downloaded: true }, catalog: p.catalog!.map((e) => (e.id === QWEN.id ? { ...e, planned: false, selected: false } : e.id === FLM.id ? { ...e, planned: true, selected: true } : e)) };
        mockedApi.chooseSetupChatModel.mockResolvedValue(afterChat);
        mockedApi.skipSetupModel.mockImplementation(async (id, skipped) => ({ ...afterChat, catalog: afterChat.catalog.map((e) => (e.id === id ? { ...e, skipped, selected: !skipped } : e)) }));
        await open();
        await toModels();
        // Run on the NPU first: it picks the NPU model the user already has.
        fireEvent.click(screen.getByRole('radio', { name: 'Ryzen AI NPU' }));
        expect(chatRadio(/Gemma 4 E2B \(NPU\)/)).toBeChecked();
        // Reading images is off on the NPU: said plainly, with nothing to pick or download.
        expect(screen.getByText(/runs on the NPU and doesn't read images, so reading images is off/)).toBeInTheDocument();
        expect(screen.queryByRole('radio', { name: /Skip for now/ })).not.toBeInTheDocument();
        clickContinue();
        await waitFor(() => expect(mockedApi.chooseSetupChatModel).toHaveBeenCalledWith(FLM.id, false, false));
        await waitFor(() => expect(mockedApi.skipSetupModel).toHaveBeenCalledWith(GEMMA.id, true, false));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(false, false, expect.objectContaining({ extraModels: [] })));
        // Setup reads its own local plan, even when chat ran on a cloud model before.
        expect(mockedApi.getSetupPlan).toHaveBeenCalled();
        for (const call of mockedApi.getSetupPlan.mock.calls) expect(call).toEqual([false]);
    });

    it('says everything is already here on the models screen, and finishes from there', async () => {
        const on = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
        mockedApi.getSetupPlan.mockResolvedValue(plan([on(QWEN), on(GEMMA), on(EMBED)]));
        await open();
        await toModels();
        expect(await screen.findByText('Everything is already on this PC.')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Finish setup/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(await startChatting()).toBeInTheDocument();
    });
});

describe('SetupScreen: agent', () => {
    const running = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9 })]);

    beforeEach(() => {
        mockedApi.startSetup.mockResolvedValue(running);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(running);
    });

    it('names Fast and light when that is the agent already in use', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        const plan = within(await open().then(planScreen));
        expect(await plan.findByText(/^Agent: Fast and light/)).toBeInTheDocument();
    });

    it('stays out of the plain path, which keeps the default', async () => {
        await startLocal();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(screen.queryByRole('region', { name: 'Agent' })).toBeNull();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    const MODELS_HERE = () => plan([{ ...QWEN, downloaded: true, size_gb: 0 }, { ...GEMMA, downloaded: true, size_gb: 0 }, EMBED]);
    const downloadTotal = () => screen.getByRole('group', { name: 'Download total' }).querySelector('.mc-stat-value')?.textContent;

    it('counts the required native download once and never offers a switch', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(MODELS_HERE());
        mockedApi.getAgentPrograms.mockResolvedValue(withoutGaiacpp());
        await open();
        expect(await screen.findByText(/^Agent: Fast and light/)).toBeVisible();
        expect(screen.queryByRole('button', { name: 'Change the agent' })).toBeNull();
        await toModels();
        await waitFor(() => expect(downloadTotal()).toBe('307 MB'));
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('gaiacpp already here: the download total is the models alone', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(MODELS_HERE());
        await open();
        await toModels();
        expect(screen.queryByRole('radio', { name: /gaiapy|gaiacpp/ })).toBeNull();
        await waitFor(() => expect(downloadTotal()).toBe('300 MB'));
    });

});

describe('SetupScreen: GPU memory', () => {
    it('is an option on Customize, not a step, and goes back to the models', async () => {
        mockedApi.getGpuMemory.mockResolvedValue(gpuStatus());
        await open();
        await toModels();
        expect(railLabels()).toEqual(['Check this PC', 'Your setup', 'Download', 'Test', 'Ready']);
        expect(screen.getByText(/Graphics \(GPU\) memory: 29\.8 GB of this PC's 119\.2 GB/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Change how memory is split' }));
        expect(await screen.findByText('With 59.6 GB for the GPU, Qwen3.6-35B-A3B fits.')).toBeInTheDocument();
        expect(railStep('Your setup')).toHaveAttribute('aria-current', 'step');
        fireEvent.click(screen.getByRole('button', { name: 'Skip for now' }));
        expect(await screen.findByRole('heading', { name: 'Choose what runs each job' })).toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('opens from Check this PC and goes back there', async () => {
        mockedApi.getGpuMemory.mockResolvedValue(gpuStatus());
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        fireEvent.click(await screen.findByRole('button', { name: 'Change how memory is split' }));
        expect(await screen.findByRole('heading', { name: 'GPU memory' })).toBeInTheDocument();
        expect(railStep('Check this PC')).toHaveAttribute('aria-current', 'step');
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
    });

    it('stays out of the plain path, which goes straight to the download', async () => {
        mockedApi.getGpuMemory.mockResolvedValue(gpuStatus());
        await startLocal();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
    });
});

describe('SetupScreen: downloading', () => {
    const running = runStatus([
        progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
        progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9 }),
        progress({ id: GEMMA.id, roles: ['vision'], state: 'queued', bytes_total: 5.97e9 }),
    ]);

    it('shows each model and the overall progress, with Cancel, and Back only looks', async () => {
        mockedApi.startSetup.mockResolvedValue(running);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(running);
        await startLocal();
        expect(await screen.findByRole('progressbar', { name: 'Qwen3.6-35B-A3B, Downloading' })).toBeInTheDocument();
        expect(screen.getByRole('progressbar', { name: 'Overall download' })).toHaveAttribute('aria-valuenow', '26');
        expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
        // Going back only looks at an earlier step; the download keeps going.
        fireEvent.click(screen.getByRole('button', { name: 'Previous step' }));
        expect(mockedApi.cancelSetup).not.toHaveBeenCalled();
    });

    it('names the part being set up before any model row, with its download and Cancel', async () => {
        const run: SetupRunStatus = { state: 'running', steps: [], models: [], components: { server: 'done', backend: 'active' }, percent: 45 };
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_BIG(), components: COMPONENTS });
        mockedApi.startSetup.mockResolvedValue(run);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(run);
        mockedApi.cancelSetup.mockResolvedValue({ cancelled: true });
        await startLocal();
        const line = (await screen.findByText('Now: Graphics support')).closest('p') as HTMLElement;
        expect(line).toHaveTextContent('Now: Graphics support · 45% · 2 of 3 parts ready');
        expect(screen.queryByText('Setting things up…')).toBeNull();
        fireEvent.click(within(document.querySelector('.setup-footer') as HTMLElement).getByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(mockedApi.cancelSetup).toHaveBeenCalledWith());
    });

    it('lists every component coming to this PC, with its state from the run', async () => {
        const run: SetupRunStatus = { ...running, components: { server: 'done', backend: 'active' } };
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_BIG(), components: COMPONENTS });
        mockedApi.startSetup.mockResolvedValue(run);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(run);
        await startLocal();
        const list = within(await screen.findByRole('region', { name: 'Everything being set up' }));
        expect(list.getByText('Graphics support').closest('li')).toHaveTextContent('From github.com/ggml-org/llama.cpp');
        expect(list.getByText('Graphics support').closest('li')).toHaveTextContent('In progress');
        expect(list.getByText("Model server").closest('li')).toHaveTextContent('Ready');
    });

    it('says why a component failed on its row and reruns setup from a Retry there', async () => {
        const error = '`gaia init --profile gaia` failed (exit 1): GAIA 0.25.4rc11 is release candidate v0.25.4-rc11, which installs the GAIA agent built from its own commit. '
            + "Could not read https://github.com/amd/gaia/releases/download/v0.25.4-rc11/gaia-agent-release.json: HTTPSConnectionPool(host='github.com', port=443): Read timed out. (read timeout=10)";
        const stopped = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'ready', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { state: 'failed', error, components: { server: 'done', backend: 'done', agent: 'failed' }, component_kinds: { agent: 'transient' } });
        mockedApi.getSetupPlan.mockResolvedValue({ ...COLD_BIG(), components: COMPONENTS });
        mockedApi.startSetup.mockResolvedValue(stopped);
        await startLocal();
        const list = within(await screen.findByRole('region', { name: 'Everything being set up' }));
        const agent = list.getByText('GAIA assistant').closest('li') as HTMLElement;
        expect(agent).toHaveTextContent('GAIA assistant: the download timed out or the connection dropped. Check your internet, then retry.');
        expect(within(agent).getByText(/Read timed out/).closest('details')).not.toHaveAttribute('open');
        // One clearly named way on, not an unlabelled "Finish setup".
        expect(screen.queryByRole('button', { name: /Finish setup/ })).not.toBeInTheDocument();
        expect(screen.queryByText(/Setup stopped before it could check/)).not.toBeInTheDocument();
        const calls = mockedApi.startSetup.mock.calls.length;
        fireEvent.click(within(agent).getByRole('button', { name: 'Retry GAIA assistant' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(calls + 1));
    });

    it('retries a failed model from where it stopped, and can skip it', async () => {
        const failed = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'failed', bytes_done: 14.2e9, bytes_total: 23.3e9, error_kind: 'network', error: 'Connection reset' }),
        ], { state: 'failed', error: 'A model failed' });
        mockedApi.startSetup.mockResolvedValue(failed);
        mockedApi.downloadSetupModel.mockResolvedValue({ ...failed, state: 'failed', models: [failed.models![0], { ...failed.models![1], state: 'downloading' }] });
        await startLocal();
        const retry = await screen.findByRole('button', { name: 'Retry' });
        expect(retry).toHaveAccessibleDescription(/couldn.t reach the download server for Qwen3\.6-35B-A3B/);
        fireEvent.click(retry);
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(QWEN.id, { keepTrying: true }));
    });

    it('keeps the models that downloaded when a later one fails, and deletes nothing', async () => {
        const failed = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'unchecked', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'unchecked', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', bytes_done: 1e9, bytes_total: 5.97e9, error_kind: 'network', error: 'Connection reset', can_retry: true }),
        ], { state: 'failed', error: 'A model failed' });
        mockedApi.startSetup.mockResolvedValue(failed);
        mockedApi.downloadSetupModel.mockResolvedValue(failed);
        await startLocal();
        const qwen = (await screen.findByText('Qwen3.6-35B-A3B', { selector: '.dl-name bdi' })).closest('li')!;
        expect(within(qwen).getByText('Downloaded', { selector: '.dl-detail bdi' })).toBeInTheDocument();
        expect(within(qwen).queryByRole('button')).not.toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(1);
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(GEMMA.id, { keepTrying: true }));
        expect(mockedApi.removeSetupModel).not.toHaveBeenCalled();
    });

    it('offers Finish setup once the only rows left are kept, unchecked models', async () => {
        const stopped = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'unchecked', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'unchecked', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { state: 'failed', error: 'The model server stopped answering.' });
        mockedApi.startSetup.mockResolvedValue(stopped);
        await startLocal();
        expect(await screen.findByRole('button', { name: /Finish setup/ })).toBeInTheDocument();
        // Why it stopped stays on screen in fixed words; the raw text is behind Details.
        const why = screen.getAllByRole('alert').find((a) => a.textContent?.includes('Setup stopped before it could check'))!;
        expect(why).toHaveTextContent('They are kept; Finish setup checks them now.');
        expect(within(why).getByText('The model server stopped answering.').closest('details')).not.toHaveAttribute('open');
        expect(mockedApi.removeSetupModel).not.toHaveBeenCalled();
    });

    it('shows no error once a failed download was retried and every model is done', async () => {
        // The run exited 1 because Qwen failed; the user retried it and it finished.
        const recovered = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'unchecked', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'ready', bytes_done: 5.97e9, bytes_total: 5.97e9 }),
            progress({ id: QWEN.id, state: 'ready', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { state: 'failed', model_failed: true, error: '`gaia init --profile gaia` failed (exit 1): Failed to download Qwen3.6-35B-A3B-GGUF' });
        mockedApi.startSetup.mockResolvedValue(recovered);
        await startLocal();
        expect(await screen.findByRole('button', { name: /Finish setup/ })).toBeInTheDocument();
        expect(screen.queryAllByRole('alert').filter((a) => a.textContent)).toEqual([]);
        expect(screen.queryByText(/gaia init/)).not.toBeInTheDocument();
    });

    it("keeps the server's remedy beside Finish setup when the server is why it stopped", async () => {
        const stopped = runStatus([
            progress({ id: QWEN.id, state: 'unchecked', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], {
            state: 'failed',
            error: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
            problem: { kind: 'server_unreachable', message: "Your Lemonade Server at 127.0.0.1:9 isn't answering.", start: "The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.", use_gaia: true },
        });
        mockedApi.startSetup.mockResolvedValue(stopped);
        await startLocal();
        expect(await screen.findByRole('button', { name: /Finish setup/ })).toBeInTheDocument();
        expect(screen.getByText("The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.")).toBeInTheDocument();
    });

    it('deletes and re-downloads a model that failed its load check only after the user confirms', async () => {
        const failed = runStatus([
            progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error_kind: 'verify', error: 'would not load', can_retry: true }),
        ], { state: 'failed', error: 'A model would not load' });
        mockedApi.startSetup.mockResolvedValue(failed);
        mockedApi.removeSetupModel.mockResolvedValue({ ...COLD_BIG(), freed_gb: 23.3 });
        mockedApi.downloadSetupModel.mockResolvedValue(failed);
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
        expect(mockedApi.removeSetupModel).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Delete and download again' }));
        await waitFor(() => expect(mockedApi.removeSetupModel).toHaveBeenCalledWith(QWEN.id));
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(QWEN.id, { keepTrying: true }));
    });

    it('tests a model again without deleting it when its test failed for want of memory', async () => {
        const failed = runStatus([
            progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error_kind: 'memory', error: 'not enough memory', can_retry: true }),
        ], { state: 'failed', error: 'A model failed its test' });
        mockedApi.startSetup.mockResolvedValue(failed);
        mockedApi.downloadSetupModel.mockResolvedValue(failed);
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(QWEN.id, { keepTrying: true }));
        expect(mockedApi.removeSetupModel).not.toHaveBeenCalled();
    });

    it('asks before retrying past a disk that is still too full', async () => {
        const failed = runStatus([
            progress({ id: QWEN.id, state: 'failed', bytes_done: 22.6e9, bytes_total: 23.3e9, error_kind: 'disk_full', error: 'No space left on device' }),
        ], { state: 'failed', error: 'A model failed' });
        mockedApi.startSetup.mockResolvedValue(failed);
        mockedApi.downloadSetupModel
            .mockRejectedValueOnce(new api.ApiError('x', 409, 'x', null, [], {
                code: 'low_disk', message: 'Needs 0.7 GB; only 0.1 GB free on C:\\hub. Free 0.6 GB.', acknowledge: 'acknowledge_low_disk',
            }))
            .mockResolvedValueOnce({ ...failed, models: [{ ...failed.models![0], state: 'downloading' }] });
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
        const sheet = await screen.findByRole('alertdialog', { name: 'Not enough free disk space' });
        expect(mockedApi.downloadSetupModel).toHaveBeenCalledTimes(1);
        expect(mockedApi.downloadSetupModel).toHaveBeenLastCalledWith(QWEN.id, { keepTrying: true });
        fireEvent.click(within(sheet).getByRole('button', { name: 'Download anyway' }));
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenLastCalledWith(QWEN.id, { keepTrying: true, acknowledgeLowDisk: true }));
    });

    it('cancels and resumes the whole run with the same choices', async () => {
        const cancelled = runStatus([
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'cancelled', bytes_done: 0.4e9, bytes_total: 23.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'cancelled', bytes_total: 5.97e9 }),
        ], { state: 'cancelled' });
        const small = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 0.4e9, bytes_total: 23.3e9 })]);
        mockedApi.startSetup.mockResolvedValueOnce(small).mockResolvedValueOnce(READY);
        mockedApi.cancelSetup.mockResolvedValue({ cancelled: true });
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(cancelled);
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
        await waitFor(() => expect(mockedApi.cancelSetup).toHaveBeenCalledWith());
        fireEvent.click(await screen.findByRole('button', { name: 'Resume all' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(mockedApi.startSetup.mock.calls[1]).toEqual(mockedApi.startSetup.mock.calls[0]);
    });

    it('attaches to a download already running when reopened, instead of offering to start', async () => {
        mockedApi.getSetupStatus.mockResolvedValue(running);
        renderSetup();
        expect(await screen.findByRole('progressbar', { name: 'Qwen3.6-35B-A3B, Downloading' })).toBeInTheDocument();
        expect(screen.queryByRole('region', { name: 'Recommended setup' })).not.toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    const HALF = () => plan([{ ...QWEN, partial: true, partial_gb: 7.6, size_gb: 15.7 }, GEMMA, EMBED]);

    it("says last time's download didn't finish, never resumes on its own, and the bar's start picks it up", async () => {
        mockedApi.getSetupPlan.mockResolvedValue(HALF());
        renderSetup();
        const banner = await screen.findByText(/Last time’s download didn’t finish/);
        // The banner only says so; its actions are the step's own, in the bar.
        expect(within(banner.closest('.setup-banner') as HTMLElement).queryByRole('button')).toBeNull();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        await planScreen();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: /Download and start/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });

    it('says it lost contact with GAIA, dims the rows, and reconnects', async () => {
        mockedApi.startSetup.mockResolvedValue(running);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockRejectedValueOnce(new Error('Failed to fetch')).mockResolvedValue(running);
        await startLocal();
        expect(await screen.findByText('Lost contact with GAIA: Failed to fetch', {}, { timeout: 4000 })).toBeInTheDocument();
        expect(document.querySelector('.is-stale')).not.toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Reconnect' }));
        await waitFor(() => expect(screen.queryByText(/Lost contact/)).not.toBeInTheDocument());
    });

    it("shows a failed run's error with Try again when no model row explains it, and no CLI command", async () => {
        mockedApi.startSetup.mockResolvedValueOnce(FAILED).mockResolvedValueOnce(READY);
        await startLocal();
        expect(await screen.findByRole('alert')).toHaveTextContent('Not enough disk space');
        expect(screen.queryByText(/gaia init/)).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(await startChatting()).toBeInTheDocument();
    });

    it('shows why setup could not start', async () => {
        mockedApi.startSetup.mockRejectedValue(new Error('Setup is already running in another window'));
        await startLocal();
        expect(await screen.findByRole('alert')).toHaveTextContent('already running in another window');
    });

    it('shows an earlier failed run with its error', async () => {
        mockedApi.getSetupStatus.mockResolvedValue(FAILED);
        renderSetup();
        expect(await screen.findByRole('alert')).toHaveTextContent('Not enough disk space');
    });
});

describe('SetupScreen: optional extras added during the download', () => {
    const first = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);
    const second = runStatus([progress({ id: WHISPER.id, roles: ['speech'], state: 'downloading', bytes_done: 0.1e9, bytes_total: 1.6e9 })]);
    let status: SetupRunStatus;

    beforeEach(() => {
        status = { state: 'idle' };
        mockedApi.getSetupStatus.mockImplementation(async () => status);
        mockedApi.getSetupPlan.mockResolvedValue(plan([QWEN, GEMMA, EMBED, WHISPER]));
        mockedApi.startSetup.mockResolvedValueOnce(first);
    });

    async function downloading() {
        await open();
        status = first;
        clickStart();
        return within(await screen.findByRole('region', { name: 'Optional' }));
    }

    it('downloads a queued extra on its own once the run is ready, without holding up Ready', async () => {
        const optional = await downloading();
        expect(optional.getByText('Turns speech and recordings into text').closest('li')).toHaveTextContent('1.6 GB');
        fireEvent.click(optional.getByRole('button', { name: 'Add' }));
        expect(optional.getByRole('button', { name: 'Added' })).toHaveAttribute('aria-pressed', 'true');
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);

        const pulling: SetupRunStatus = { ...READY, models: [...(READY.models ?? []), ...(second.models ?? [])] };
        mockedApi.downloadSetupModel.mockImplementation(async () => { status = pulling; return pulling; });
        status = READY;
        expect(await startChatting(4000)).toBeInTheDocument();
        expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(WHISPER.id, { keepTrying: true });
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
    });

    it('runs nothing more for an extra taken back before the run ended', async () => {
        const optional = await downloading();
        fireEvent.click(optional.getByRole('button', { name: 'Add' }));
        fireEvent.click(optional.getByRole('button', { name: 'Added' }));
        status = READY;
        expect(await startChatting(4000)).toBeInTheDocument();
        expect(mockedApi.startSetup).toHaveBeenCalledTimes(1);
    });
});

describe('SetupScreen: testing', () => {
    const row = (job: SetupTest['job'], state: SetupTest['state'], over: Partial<SetupTest> = {}): SetupTest => ({
        job, subject: null, state, error: null, kind: null, seconds: null, ...over,
    });
    const models = [progress({ id: QWEN.id, state: 'verifying', bytes_done: 23.3e9, bytes_total: 23.3e9 })];
    const verifying = runStatus(models, {
        state: 'verifying',
        tests: [row('server', 'passed'), row('chat', 'running', { subject: QWEN.id })],
    });
    const failedRun = (kind: SetupTest['kind']) => runStatus(models, {
        state: 'failed',
        error: 'chat test failed',
        tests: [row('server', 'passed'), row('chat', 'failed', { subject: QWEN.id, kind, error: 'would not answer' })],
    });

    it('moves to the Test step once tests start, with the tests still to come listed', async () => {
        mockedApi.startSetup.mockResolvedValue(verifying);
        mockedApi.getSetupStatus.mockResolvedValueOnce({ state: 'idle' }).mockResolvedValue(verifying);
        await startLocal();
        expect(await screen.findByRole('heading', { name: 'Trying everything for real' })).toBeInTheDocument();
        expect(screen.getByText('Chat: loads and answers').closest('li')).toHaveTextContent('Running');
        expect(screen.getByText('Reading images: names a test image\'s colour').closest('li')).toHaveTextContent('Waiting');
        expect(screen.getByText('A real chat with GAIA').closest('li')).toHaveTextContent('Waiting');
        expect(railStep('Test')).toHaveClass('is-active');
        expect(railStep('Download')).toHaveClass('is-done');
    });

    it('is not ready until the tests pass', async () => {
        mockedApi.startSetup.mockResolvedValue(failedRun('stuck'));
        await startLocal();
        await screen.findByRole('heading', { name: "One part didn't work yet" });
        expect(screen.getByText('Everything that has downloaded is kept.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Start chatting' })).not.toBeInTheDocument();
        expect(railStep('Test')).toHaveClass('is-failed');
    });

    it('tests again with the same choices', async () => {
        mockedApi.startSetup.mockResolvedValueOnce(failedRun('stuck')).mockResolvedValueOnce(READY);
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Test again' }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(2));
        expect(mockedApi.startSetup.mock.calls[1]).toEqual(mockedApi.startSetup.mock.calls[0]);
        expect(await startChatting()).toBeInTheDocument();
    });

    it('sends a memory failure back to the choices on Choose another model', async () => {
        mockedApi.startSetup.mockResolvedValue(failedRun('memory'));
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Choose another model' }));
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        await toModels();
    });

    describe('after Choose another model', () => {
        const onDisk = (...ids: string[]) => plan(COLD_BIG().catalog!.map((e) => (ids.includes(e.id) ? { ...e, downloaded: true } : e)));
        async function chooseAnother(after: SetupPlan) {
            mockedApi.startSetup.mockResolvedValue(failedRun('memory'));
            await startLocal();
            const choose = await screen.findByRole('button', { name: 'Choose another model' });
            mockedApi.getSetupPlan.mockResolvedValue(after);
            const reads = mockedApi.getSetupPlan.mock.calls.length;
            fireEvent.click(choose);
            await waitFor(() => expect(mockedApi.getSetupPlan.mock.calls.length).toBeGreaterThan(reads));
            return within(await screen.findByRole('region', { name: 'Recommended setup' }));
        }

        it('shows the models the run downloaded as on this PC, not as a download', async () => {
            const card = await chooseAnother(onDisk(QWEN.id, GEMMA.id, EMBED.id));
            await waitFor(() => expect(card.queryByText('Download', { exact: true })).toBeNull());
            await toModels();
            expect(screen.getByText('Everything is already on this PC.')).toBeInTheDocument();
            fireEvent.click(screen.getByRole('button', { name: 'Change models' }));
            const row = job('Chat').getByText(QWEN.name).closest('li')!;
            expect(row).toHaveTextContent('On this PC');
            expect(row).not.toHaveTextContent('23.3 GB');
        });

        it('says the list may be out of date when reading it again fails, and reads it on Try again', async () => {
            mockedApi.startSetup.mockResolvedValue(failedRun('memory'));
            await startLocal();
            const choose = await screen.findByRole('button', { name: 'Choose another model' });
            mockedApi.getSetupPlan.mockRejectedValueOnce(new Error('Lemonade answered 500'));
            fireEvent.click(choose);
            await screen.findByRole('region', { name: 'Recommended setup' });
            const alert = await screen.findByText("Couldn't refresh the model list, so what shows as downloaded may be out of date.");
            expect(alert.closest('[role="alert"]')).toHaveTextContent('Lemonade answered 500');

            mockedApi.getSetupPlan.mockResolvedValue(onDisk(QWEN.id, GEMMA.id, EMBED.id));
            fireEvent.click(within(alert.closest('[role="alert"]') as HTMLElement).getByRole('button', { name: 'Try again' }));
            await waitFor(() => expect(screen.queryByText(/Couldn't refresh the model list/)).toBeNull());
            const card = within(screen.getByRole('region', { name: 'Recommended setup' }));
            await waitFor(() => expect(card.queryByText('Download', { exact: true })).toBeNull());
        });

        it('still offers a model the run did not download as a download', async () => {
            const card = await chooseAnother(onDisk(GEMMA.id, EMBED.id));
            expect(await card.findByText('Download', { exact: true })).toBeInTheDocument();
            await toModels();
            const row = job('Chat').getByText(QWEN.name).closest('li')!;
            expect(row).toHaveTextContent(/Download.*23\.3 GB/);
            expect(row).not.toHaveTextContent('On this PC');
        });
    });

    // The Customize list holds only local models, so a failed local test left no way to the cloud.
    it('offers the cloud model after a failed local chat test', async () => {
        mockedApi.startSetup.mockResolvedValue(failedRun('stuck'));
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Choose another model' }));
        expect(await screen.findByRole('heading', { name: /^(Your setup|Your best match is .+|You picked .+)$/ })).toBeInTheDocument();
        expect(screen.getByRole('radio', { name: 'Use a cloud model' })).toBeEnabled();
        await toKey();
    });

    it('deletes a broken model and downloads it again', async () => {
        mockedApi.startSetup.mockResolvedValue(failedRun('broken'));
        mockedApi.removeSetupModel.mockResolvedValue({ ...COLD_BIG(), freed_gb: 23.3 });
        mockedApi.downloadSetupModel.mockResolvedValue(failedRun('broken'));
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: 'Download it again' }));
        expect(mockedApi.removeSetupModel).not.toHaveBeenCalled();
        fireEvent.click(await screen.findByRole('button', { name: 'Delete and download again' }));
        await waitFor(() => expect(mockedApi.removeSetupModel).toHaveBeenCalledWith(QWEN.id));
        await waitFor(() => expect(mockedApi.downloadSetupModel).toHaveBeenCalledWith(QWEN.id, { keepTrying: true }));
    });

    it('reaches ready when only an optional extra failed', async () => {
        mockedApi.startSetup.mockResolvedValue({
            ...READY, tests: [row('chat', 'passed', { subject: QWEN.id }), row('speech', 'failed', { subject: WHISPER.id, kind: 'broken', error: 'no audio' })],
        });
        await startLocal();
        expect(await startChatting()).toBeInTheDocument();
    });

    // Product bug: the run goes straight to Ready, so the failed row is never on screen.
    it('still says an optional extra failed once setup is ready', async () => {
        mockedApi.startSetup.mockResolvedValue({
            ...READY, tests: [row('chat', 'passed', { subject: QWEN.id }), row('speech', 'failed', { subject: WHISPER.id, kind: 'broken', error: 'no audio' })],
        });
        await startLocal();
        await startChatting();
        expect(screen.getByText(/Speech to text/)).toBeInTheDocument();
    });
});

describe('SetupScreen: cloud', () => {
    function connects(provider: string) {
        mockedApi.connectProviderWaitingForOs.mockResolvedValue({} as Awaited<ReturnType<typeof api.connectProviderWaitingForOs>>);
        mockedApi.listProviderModels.mockResolvedValue({
            provider,
            models: [
                { id: `${provider}.m2`, context_length: null, downloaded: true, labels: [], rank: 2, note: null, evidence: null },
                { id: `${provider}.m1`, context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null },
            ],
        });
        mockedApi.selectModel.mockImplementation(async (model: string) => ({ provider, model, label: model, remote: true, is_default: false }));
        mockedApi.listSessions.mockResolvedValue({ sessions: [], total: 0 });
    }
    const providers = (list: unknown[]) => mockedApi.listProviders.mockResolvedValue({ providers: list, active: null, lemonade_error: null } as never);
    const GATEWAY_UP = { id: 'amd', name: 'AMD LLM Gateway', remote: true, privacy_notice: '', network: { reachable: true, detail: null } };
    const USERS_SERVER = () => mockedApi.getLemonadeTarget.mockResolvedValue({
        ...TARGET, mode: 'external', saved_mode: 'external', source: 'config',
        base_url: FOUND.url, saved_base_url: FOUND.url, offer: false,
    });

    async function toGateway() {
        fireEvent.click(await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' }));
        clickContinue();
        await screen.findByRole('heading', { name: 'Connect the AMD LLM Gateway' });
    }

    it('shows how to get a Fireworks key, with the key hidden as it is typed', async () => {
        await open();
        await toKey();
        expect(screen.getByRole('radio', { name: /Fireworks AI/ })).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByRole('link', { name: /Get a Fireworks AI key/ })).toHaveAttribute('href', 'https://app.fireworks.ai/settings/users/api-keys');
        expect(screen.getByLabelText('Fireworks AI API key')).toHaveAttribute('type', 'password');
    });

    it('lists Fireworks, the providers added before, Venice and any other API, and never the gateway', async () => {
        providers([
            GATEWAY_UP,
            { id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '' },
            { id: 'together', name: 'Together AI', remote: true, privacy_notice: '', custom: true },
        ]);
        await open();
        await toKey();
        const list = within(await screen.findByRole('radiogroup', { name: 'Cloud provider' }));
        await waitFor(() => expect(list.getAllByRole('radio').map((r) => r.textContent)).toEqual(
            ['Fireworks AI', 'Together AI', 'Venice', 'Another OpenAI-compatible API'],
        ));
        expect(list.queryByRole('radio', { name: /AMD LLM Gateway/ })).toBeNull();
    });

    it('labels the key field, mentions a saved key only when there is one, and can show the key', async () => {
        await open();
        await toKey();
        const field = screen.getByLabelText('Fireworks AI API key');
        expect(field).toHaveAttribute('placeholder', 'Paste your API key');
        fireEvent.change(field, { target: { value: 'fw-secret' } });
        const show = screen.getByRole('button', { name: 'Show key' });
        fireEvent.click(show);
        expect(field).toHaveAttribute('type', 'text');
        fireEvent.click(screen.getByRole('button', { name: 'Hide key' }));
        expect(field).toHaveAttribute('type', 'password');
    });

    it('offers to leave the key blank only when one is saved', async () => {
        providers([{ id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '', key_source: 'stored', key_hint: '1234' }]);
        await open();
        await toKey();
        await waitFor(() => expect(screen.getByLabelText('Fireworks AI API key')).toHaveAttribute('placeholder', 'Paste your API key (leave blank to use one you saved before)'));
    });

    it('lists the models as a choice with the default picked, connects the one picked, and waits for Continue', async () => {
        connects('fireworks');
        mockedApi.getCloudPrices.mockResolvedValue({
            provider: 'fireworks', source: 'Fireworks AI list price', note: null,
            models: [
                { model: 'fireworks.m1', name: 'm1', rank: 1, note: 'best overall', price: null },
                { model: 'fireworks.m2', name: 'm2', rank: 2, note: 'cheapest', price: null },
            ],
        });
        mockedApi.startSetup.mockResolvedValue({ state: 'running', skip_chat_model: true, steps: [], models: [] });
        await open();
        await toKey();
        const group = await screen.findByRole('radiogroup', { name: 'The model GAIA uses' });
        const first = within(group).getByRole('radio', { name: /^m1/ });
        expect(first).toBeChecked();
        expect(first.closest('label')).toHaveTextContent('m1 · Default · best overall');
        fireEvent.click(within(group).getByRole('radio', { name: /^m2/ }));
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('fireworks.m2'));
        expect(await screen.findByText('Connected to Fireworks AI · using m2')).toBeInTheDocument();
        // Nothing starts on its own: only Continue starts the run.
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Back' })).toBeEnabled();
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });

    it('switches the model after connecting, from a plain list', async () => {
        connects('fireworks');
        await open();
        await toKey();
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        await screen.findByText('Connected to Fireworks AI · using m1');
        fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'fireworks.m2' } });
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenLastCalledWith('fireworks.m2'));
        expect(await screen.findByText('Connected to Fireworks AI · using m2')).toBeInTheDocument();
    });

    it('fails loudly when the picked model is not offered to the key', async () => {
        connects('fireworks');
        mockedApi.getCloudPrices.mockResolvedValue({
            provider: 'fireworks', source: 'Fireworks AI list price', note: null,
            models: [
                { model: 'fireworks.m1', name: 'm1', rank: 1, note: null, price: null },
                { model: 'fireworks.gone', name: 'gone', rank: 2, note: null, price: null },
            ],
        });
        await open();
        await toKey();
        fireEvent.click(await screen.findByRole('radio', { name: /^gone/ }));
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent("gone isn't offered to this key. Pick another model.");
        expect(mockedApi.selectModel).not.toHaveBeenCalled();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('connects the row shown as Default when nothing is clicked, and fails loudly if the key lacks it', async () => {
        connects('fireworks');
        // The live list ranks another model first and lacks the Default row: setup must not switch to it.
        mockedApi.listProviderModels.mockResolvedValue({
            provider: 'fireworks',
            models: [{ id: 'fireworks.other', context_length: null, downloaded: true, labels: [], rank: 1, note: null, evidence: null }],
        });
        mockedApi.getCloudPrices.mockResolvedValue({
            provider: 'fireworks', source: 'Fireworks AI list price', note: null,
            models: [{ model: 'fireworks.m1', name: 'm1', rank: 1, note: null, price: null }],
        });
        await open();
        await toKey();
        expect(await screen.findByRole('radio', { name: /^m1/ })).toBeChecked();
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent("m1 isn't offered to this key. Pick another model.");
        expect(mockedApi.selectModel).not.toHaveBeenCalled();
    });

    it('connects the Default row by its id, not by the live list order', async () => {
        connects('fireworks');
        mockedApi.getCloudPrices.mockResolvedValue({
            provider: 'fireworks', source: 'Fireworks AI list price', note: null,
            models: [
                { model: 'fireworks.m2', name: 'm2', rank: 1, note: null, price: null },
                { model: 'fireworks.m1', name: 'm1', rank: 2, note: null, price: null },
            ],
        });
        await open();
        await toKey();
        expect(await screen.findByRole('radio', { name: /^m2/ })).toBeChecked();
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('fireworks.m2'));
    });

    it('blocks the cloud choices under Local only without loading their prices', async () => {
        providers([
            { id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '', blocked: true },
            { ...GATEWAY_UP, blocked: true },
            { id: 'together', name: 'Together AI', remote: true, privacy_notice: '', custom: true, blocked: true },
        ]);
        await open();
        await waitFor(() => expect(screen.getByRole('radio', { name: 'Use a cloud model' })).toBeDisabled());
        expect(screen.getByRole('region', { name: 'Cloud model' })).toHaveTextContent('Blocked by Local only. Turn it off in Settings to use cloud models.');
        expect(screen.queryByRole('radio', { name: 'Use the AMD LLM Gateway' })).toBeNull();
        expect(mockedApi.getCloudPrices).not.toHaveBeenCalled();
    });

    it('keeps the cloud card open while one added provider is still allowed', async () => {
        providers([
            { id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '', blocked: true },
            { id: 'together', name: 'Together AI', remote: true, privacy_notice: '', custom: true },
        ]);
        await open();
        await act(async () => {});
        expect(screen.getByRole('radio', { name: 'Use a cloud model' })).toBeEnabled();
    });

    it('says a key was found in the environment, by its last characters only', async () => {
        providers([{
            id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '',
            key_source: 'environment', key_hint: '0000', env_var: 'FIREWORKS_API_KEY',
        }]);
        await open();
        await toKey();
        expect(await screen.findByText(
            'Found a Fireworks AI key in your environment (ends …0000). Test and connect to use it.',
        )).toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw_test_000' } });
        expect(screen.queryByText(/Found a Fireworks AI key/)).not.toBeInTheDocument();
    });

    it('says nothing about the environment when no key is there', async () => {
        await open();
        await toKey();
        expect(screen.queryByText(/in your environment/)).not.toBeInTheDocument();
    });

    it('opens its own screen for the AMD gateway: no provider list, a guide link and its model', async () => {
        providers([GATEWAY_UP]);
        connects('amd');
        await open();
        await toGateway();
        expect(screen.queryByRole('radiogroup', { name: 'Cloud provider' })).toBeNull();
        expect(screen.getByRole('link', { name: 'How to get an AMD LLM Gateway key' })).toHaveAttribute('href', 'https://amd-gaia.ai/docs/guides/llm-gateway');
        expect(screen.queryByText('Get a key in about a minute')).not.toBeInTheDocument();
        expect(screen.queryByText(/[Pp]rice/)).toBeNull();
        fireEvent.change(screen.getByLabelText('AMD LLM Gateway API key'), { target: { value: 'gw' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText('Connected to AMD LLM Gateway · using m1')).toBeInTheDocument();
        expect(mockedApi.selectModel).toHaveBeenCalledWith('amd.m1');
    });

    it('connects the key, then downloads only the embedding model and finishes', async () => {
        connects('fireworks');
        await open();
        await toKey();
        expect(railLabels()).toEqual(['Check this PC', 'Your setup', 'Download', 'Test', 'Ready']);
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('fireworks.m1'));
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('fireworks', { api_key: 'fw-key' }, expect.any(Function), expect.any(Function), expect.any(AbortSignal));
        expect(mockedApi.listProviderModels).toHaveBeenCalledWith('fireworks', expect.any(AbortSignal));
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
        clickContinue();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledWith(true, false, expect.objectContaining({ extraModels: [] })));
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
        expect(mockedApi.skipSetupModel).not.toHaveBeenCalled();
        expect(await startChatting()).toBeInTheDocument();
        expect(screen.getByText(/, in the cloud\./)).toBeInTheDocument();
        expect(localStorage.getItem('gaia-setup-choice')).toBe('fireworks');
    });

    it('shows each stage while connecting, and Cancel puts the form back with no error', async () => {
        let seen: AbortSignal | undefined;
        mockedApi.connectProviderWaitingForOs.mockImplementation((_p, _b, _w, _s, signal) => {
            seen = signal;
            return new Promise(() => {});
        });
        await open();
        await toKey();
        fireEvent.change(screen.getByLabelText('Fireworks AI API key'), { target: { value: 'fw-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText('Testing your key…')).toHaveAttribute('role', 'status');
        expect(screen.queryByRole('button', { name: 'Back' })).toBeNull();
        expect(screen.getByRole('radio', { name: /Venice/ })).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(seen?.aborted).toBe(true);
        expect(await screen.findByRole('button', { name: 'Back' })).toBeEnabled();
        expect(screen.getByRole('button', { name: /Test and connect/ })).toBeEnabled();
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.queryByText('Testing your key…')).toBeNull();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('shows why the key failed and downloads nothing', async () => {
        mockedApi.connectProviderWaitingForOs.mockRejectedValue(new Error('Fireworks rejected this key.'));
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Fireworks rejected this key.');
        expect(screen.getByRole('button', { name: 'Back' })).toBeEnabled();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('fails loudly when the provider lists no chat models', async () => {
        connects('fireworks');
        mockedApi.listProviderModels.mockResolvedValue({ provider: 'fireworks', models: [] });
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Connected, but the provider listed no chat models.');
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('goes back to the recommendation, local again', async () => {
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('button', { name: 'Back' }));
        await planScreen();
        expect(railLabels()).not.toContain('Cloud key');
    });

    it('says when the OS is asking to release the saved key, instead of a silent wait', async () => {
        const asking = 'macOS is asking GAIA for keychain access to read your saved Fireworks AI key. Look for a system dialog and click Always Allow; this updates once you answer.';
        mockedApi.connectProviderWaitingForOs.mockImplementation((_p, _b, onWaiting) => {
            onWaiting(asking);
            return new Promise(() => {});
        });
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText(/Look for a system dialog/)).toHaveAttribute('role', 'status');
        expect(screen.getByRole('button', { name: /Test and connect/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled();
    });

    it('adds Venice from the list with its key, then connects it', async () => {
        connects('venice');
        addProvider.mockResolvedValue({ id: 'venice', name: 'Venice', remote: true, privacy_notice: '', custom: true } as never);
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('radio', { name: /Venice/ }));
        expect(screen.queryByRole('radiogroup', { name: 'The model GAIA uses' })).toBeNull();
        fireEvent.change(screen.getByLabelText('Venice API key'), { target: { value: 'v-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText('Connected to Venice · using venice.m1')).toBeInTheDocument();
        expect(addProvider).toHaveBeenCalledWith(
            expect.objectContaining({ name: 'Venice', base_url: 'https://api.venice.ai/api/v1', api_key: 'v-key' }),
            expect.any(AbortSignal),
        );
        expect(addProvider.mock.calls[0][0]).not.toHaveProperty('allow_server_change', true);
        expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
    });

    it('adds another OpenAI-compatible API by name and address', async () => {
        connects('openrouter');
        addProvider.mockResolvedValue({ id: 'openrouter', name: 'OpenRouter', remote: true, privacy_notice: '', custom: true } as never);
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('radio', { name: 'Another OpenAI-compatible API' }));
        const connect = screen.getByRole('button', { name: /Test and connect/ });
        expect(connect).toBeDisabled();
        fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'OpenRouter' } });
        fireEvent.change(screen.getByLabelText('API address'), { target: { value: 'https://openrouter.ai/api/v1' } });
        // Blank is allowed: Lemonade may already have a key for it.
        expect(connect).toBeEnabled();
        fireEvent.change(screen.getByLabelText('OpenRouter API key'), { target: { value: 'or-key' } });
        fireEvent.click(connect);
        expect(await screen.findByText('Connected to OpenRouter · using openrouter.m1')).toBeInTheDocument();
        expect(addProvider).toHaveBeenCalledWith(
            expect.objectContaining({ name: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1', api_key: 'or-key' }),
            expect.any(AbortSignal),
        );
    });

    it("on the user's own Lemonade, asks before adding a provider there, then adds it with the yes", async () => {
        USERS_SERVER();
        connects('venice');
        const ask = "Your Lemonade Server at http://localhost:13305/api/v1 doesn't have Venice set up.";
        addProvider
            .mockRejectedValueOnce(new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask }))
            .mockResolvedValue({ id: 'venice', name: 'Venice', remote: true, privacy_notice: '', custom: true } as never);
        await open();
        await toKey();
        fireEvent.click(screen.getByRole('radio', { name: /Venice/ }));
        fireEvent.change(screen.getByLabelText('Venice API key'), { target: { value: 'v-key' } });
        fireEvent.click(screen.getByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText("Your Lemonade Server doesn't have Venice yet. Add it there?")).toBeInTheDocument();
        expect(screen.queryByRole('alert')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Add to my server' }));
        expect(await screen.findByText('Connected to Venice · using venice.m1')).toBeInTheDocument();
        expect(addProvider).toHaveBeenLastCalledWith(
            expect.objectContaining({ name: 'Venice', api_key: 'v-key', allow_server_change: true }),
            expect.any(AbortSignal),
        );
    });

    it('explains the saved gateway key and tests it without putting it in the form', async () => {
        providers([{ ...GATEWAY_UP, key_source: 'stored', key_hint: 'x4y5', registered: false }]);
        connects('amd');
        await open();
        await toGateway();
        const field = screen.getByLabelText('AMD LLM Gateway API key');
        expect(field).toHaveAccessibleDescription('GAIA found a saved gateway key. Leave this field blank to test it.');
        expect(field).toHaveValue('');
        expect(document.body).not.toHaveTextContent('x4y5');
        expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Test and connect' }));
        await screen.findByText('Connected to AMD LLM Gateway · using m1');
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith(
            'amd', { api_key: undefined }, expect.any(Function), expect.any(Function), expect.any(AbortSignal),
        );
        expect(mockedApi.listProviderModels).toHaveBeenCalledWith('amd', expect.any(AbortSignal));
        expect(mockedApi.selectModel).toHaveBeenCalledWith('amd.m1');
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('explains how to ask the OS again without entering a key when the store is locked', async () => {
        providers([{ ...GATEWAY_UP, key_state: 'store_locked' }]);
        connects('amd');
        await open();
        await toGateway();
        const field = screen.getByLabelText('AMD LLM Gateway API key');
        expect(field).toHaveAccessibleDescription(
            "The OS key store is locked, so GAIA can't read your saved key. Leave this field blank and choose Test and connect to ask the OS again.",
        );
        expect(field).toHaveValue('');
        expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Test and connect' }));
        await screen.findByText('Connected to AMD LLM Gateway · using m1');
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith(
            'amd', { api_key: undefined }, expect.any(Function), expect.any(Function), expect.any(AbortSignal),
        );
    });

    it('allows a replacement after a saved gateway key fails the test', async () => {
        providers([{ ...GATEWAY_UP, key_source: 'stored' }]);
        connects('amd');
        mockedApi.connectProviderWaitingForOs.mockRejectedValueOnce(new Error('Gateway rejected this key.'));
        await open();
        await toGateway();
        fireEvent.click(screen.getByRole('button', { name: 'Test and connect' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Gateway rejected this key.');
        expect(mockedApi.listProviderModels).not.toHaveBeenCalled();
        expect(mockedApi.selectModel).not.toHaveBeenCalled();
        fireEvent.change(screen.getByLabelText('AMD LLM Gateway API key'), { target: { value: 'replacement' } });
        fireEvent.click(screen.getByRole('button', { name: 'Test and connect' }));
        await screen.findByText('Connected to AMD LLM Gateway · using m1');
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenLastCalledWith(
            'amd', { api_key: 'replacement' }, expect.any(Function), expect.any(Function), expect.any(AbortSignal),
        );
    });

    it('recognizes a gateway key already handed to GAIA’s Lemonade', async () => {
        providers([{ ...GATEWAY_UP, registered: true, models_discovered: true, key_source: 'lemonade' }]);
        await open();
        await toGateway();
        expect(screen.getByLabelText('AMD LLM Gateway API key')).toHaveAccessibleDescription(
            'A gateway key is available. Leave this field blank to test it.',
        );
    });

    it('keeps the environment hint distinct from an OS-saved gateway key', async () => {
        providers([{ ...GATEWAY_UP, key_source: 'environment', key_hint: '1234' }]);
        await open();
        await toGateway();
        expect(screen.getByText(/key in your environment \(ends …1234\)/)).toBeVisible();
        expect(screen.queryByText(/saved gateway key|gateway key is available/)).toBeNull();
    });

    it("on the user's own Lemonade that has the gateway, connects with no key", async () => {
        USERS_SERVER();
        providers([{ ...GATEWAY_UP, registered: true, models_discovered: true, key_source: 'lemonade' }]);
        connects('amd');
        await open();
        await toGateway();
        expect(await screen.findByText('AMD LLM Gateway is already set up on your Lemonade Server.')).toBeInTheDocument();
        expect(screen.queryByLabelText(/API key/)).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /^ ?Connect$/ }));
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('amd.m1'));
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenCalledWith('amd', { api_key: undefined }, expect.any(Function), expect.any(Function), expect.any(AbortSignal));
    });

    it("on the user's own Lemonade without the gateway, asks before adding it, then sends the key", async () => {
        USERS_SERVER();
        providers([GATEWAY_UP]);
        connects('amd');
        const ask = "Your Lemonade Server at http://localhost:13305/api/v1 doesn't have AMD LLM Gateway set up.";
        mockedApi.connectProviderWaitingForOs.mockRejectedValueOnce(
            new api.ApiError(ask, 409, ask, 'users_server_ask', [], { status: 'users_server_ask', message: ask }),
        );
        await open();
        await toGateway();
        fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'gw-secret' } });
        fireEvent.click(await screen.findByRole('button', { name: /Test and connect/ }));
        expect(await screen.findByText("Your Lemonade Server doesn't have AMD LLM Gateway yet. Add it there?")).toBeInTheDocument();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        // The server's own words wait behind Details.
        expect(screen.getByText(/doesn't have AMD LLM Gateway set up/).closest('details')).not.toHaveAttribute('open');
        fireEvent.click(screen.getByRole('button', { name: /Add to my server/ }));
        await waitFor(() => expect(mockedApi.selectModel).toHaveBeenCalledWith('amd.m1'));
        expect(mockedApi.connectProviderWaitingForOs).toHaveBeenLastCalledWith(
            'amd', { api_key: 'gw-secret', allow_server_change: true }, expect.any(Function), expect.any(Function), expect.any(AbortSignal),
        );
    });

    it('keeps an added provider picked after a reload', async () => {
        localStorage.setItem('gaia-setup-choice', 'venice');
        providers([
            { id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: '' },
            { id: 'venice', name: 'Venice', remote: true, privacy_notice: '', custom: true, key_source: 'stored' },
        ]);
        await open();
        await toKey();
        await waitFor(() => expect(screen.getByRole('radio', { name: /Venice/ })).toHaveAttribute('aria-checked', 'true'));
        fireEvent.click(screen.getByRole('radio', { name: /Fireworks AI/ }));
        expect(localStorage.getItem('gaia-setup-choice')).toBe('fireworks');
    });

    it('goes from the checks straight to the connect screen of an added provider already in use', async () => {
        providers([{ id: 'venice', name: 'Venice', remote: true, privacy_notice: '', custom: true, key_source: 'stored' }]);
        const active = { provider: 'venice', model: 'venice.m1', label: 'm1', remote: true, is_default: false };
        mockedApi.getActiveModel.mockResolvedValue(active as never);
        useModelStore.setState({ active: active as never });
        renderSetup();
        await waitFor(() => {
            if (screen.queryByRole('heading', { name: 'Connect a cloud provider' })) return;
            const go = screen.queryByRole('button', { name: 'Continue' });
            if (go) fireEvent.click(go);
            throw new Error('not on the connect screen yet');
        }, { timeout: 4000 });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Venice/ })).toHaveAttribute('aria-checked', 'true'));
    });

    // Product bug: the connected key lives in component state, so a reload mid-run strands the user on Download.
    it('finishes a cloud run reopened after a reload', async () => {
        localStorage.setItem('gaia-setup-choice', 'fireworks');
        mockedApi.getSetupStatus.mockResolvedValue({ ...READY, skip_chat_model: true });
        renderSetup();
        expect(await screen.findByLabelText('Fireworks AI API key').catch(() => startChatting())).toBeInTheDocument();
    });

    // Product bug: a saved cloud choice survives to the plan screen, whose button then starts a cloud run with no key.
    it('runs the local plan from the recommendation, whatever cloud choice was saved', async () => {
        localStorage.setItem('gaia-setup-choice', 'fireworks');
        await startLocal();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(mockedApi.startSetup.mock.calls[0][0]).toBe(false);
    });
});

describe('SetupScreen: a Lemonade the user already runs', () => {
    const FORM = 'Which model server GAIA uses';
    const pickMine = () => fireEvent.click(screen.getByRole('radio', { name: /^Use the one I have/ }));
    const proceed = () => fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    const useMine = () => {
        pickMine();
        proceed();
    };
    async function offer(found: LemonadeFound | null) {
        mockedApi.getLemonadeTarget.mockResolvedValue(TARGET);
        mockedApi.detectLemonade.mockResolvedValue({ found });
        mockedApi.setLemonadeTarget.mockResolvedValue({ ...TARGET, daemon: null });
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
    }
    /** The next plan read waits until the returned function answers it. */
    function holdPlan() {
        let answer!: (p: SetupPlan) => void;
        mockedApi.getSetupPlan.mockImplementationOnce(() => new Promise((r) => { answer = r; }));
        return (p: SetupPlan) => act(async () => { answer(p); });
    }
    const yourSetup = () => screen.findByRole('region', { name: 'Recommended setup' });

    // Product bug: the first Continue only saved the choice, and a second one took its place.
    it.each([['their own', true], ["GAIA's own", false]])('one Continue saves the choice of %s server and opens Your setup', async (_name, mine) => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        const answer = holdPlan();
        if (mine) pickMine();
        proceed();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledOnce());
        expect(await screen.findByRole('button', { name: 'Continue' })).toBeDisabled();
        await answer(COLD_BIG());
        expect(await yourSetup()).toBeInTheDocument();
    });

    it('stays on Check this PC while the server they chose is still to be installed', async () => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue({ state: 'running', server_only: true, steps: [] });
        proceed();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledOnce());
        expect(await screen.findByRole('button', { name: 'Cancel' })).toBeInTheDocument();
        expect(screen.queryByRole('region', { name: 'Recommended setup' })).toBeNull();
    });

    it('goes on to Your setup, which says so and offers Try again, when the new plan cannot be read', async () => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        mockedApi.getSetupPlan.mockRejectedValue(new Error('no plan'));
        proceed();
        expect(await yourSetup()).toBeInTheDocument();
        expect(screen.getByText(/no plan/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });

    it('asks with two choices, each saying what it means, and keeps the address in the details', async () => {
        await offer(FOUND);
        const form = await screen.findByRole('form', { name: FORM });
        expect(within(form).getByRole('group', { name: 'This PC already runs a model server. Which one should GAIA use?' })).toBeInTheDocument();
        const own = screen.getByRole('radio', { name: /^Install GAIA's own/ });
        const mine = screen.getByRole('radio', { name: /^Use the one I have/ });
        expect(own).toBeChecked();
        expect(own.closest('label')).toHaveTextContent("Install GAIA's ownRecommendedThe version GAIA is tested with");
        expect(mine.closest('label')).toHaveTextContent('Keeps one copy of each model.');
        expect(mine.closest('label')).not.toHaveTextContent('Recommended');
        // One name in setup: no "AI engine", and the address waits behind the chevron.
        expect(document.body.textContent).not.toMatch(/AI engine/);
        expect(form).not.toHaveTextContent('http://localhost:13305');
        const plain = "GAIA downloads and runs its models on your server. It leaves your server's settings and your own models as they are.";
        const more = screen.getByRole('button', { name: 'About your model server' });
        expect(more).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(more);
        expect(screen.getByText(plain)).toBeInTheDocument();
        expect(form).toHaveTextContent('Lemonade 10.3.0 · http://localhost:13305/api/v1');
    });

    it('saves the URL when the user picks theirs', async () => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        holdPlan();
        useMine();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith(
            { mode: 'external', base_url: FOUND.url, api_key: undefined },
        ));
        expect(await screen.findByText(/GAIA will use your model server at http:\/\/localhost:13305\/api\/v1/)).toBeInTheDocument();
    });

    it('says the checks wait on the choice, and keeps one Continue in the bottom bar', async () => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        expect(await screen.findByText('Waiting for your choice below')).toBeInTheDocument();
        const bar = () => [...(document.querySelector('.setup-footer') as HTMLElement).querySelectorAll('button')].map((b) => b.textContent?.trim());
        await waitFor(() => expect(bar()).toEqual(['Continue']));
        expect(screen.getByRole('button', { name: 'Continue' })).toHaveClass('btn-primary');
        proceed();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith({ mode: 'gaia' }));
        await waitFor(() => expect(bar()).toEqual(['Continue']));
    });

    it('keeps the Checks log free of unknown values and of a server verdict before the choice', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        fireEvent.click(screen.getByRole('button', { name: 'Logs and report' }));
        fireEvent.click(screen.getByRole('button', { name: 'Checks log' }));
        await screen.findByText(/Waiting for you to choose which Lemonade GAIA uses/);
        const text = document.querySelector('.setup-log-pre')?.textContent ?? '';
        expect(text).toMatch(/^This PC: AMD Radeon 8060S/);
        expect(text).not.toMatch(/\?/);
        expect(text).not.toMatch(/No model server answering yet/);
    });

    it('reads the device and the models again from their server', async () => {
        await offer(FOUND);
        const plans = mockedApi.getSetupPlan.mock.calls.length;
        await screen.findByRole('form', { name: FORM });
        holdPlan();
        useMine();
        await screen.findByText(/GAIA will use your model server at/);
        await waitFor(() => expect(mockedApi.getSetupPlan.mock.calls.length).toBeGreaterThan(plans));
        expect(mockedApi.getOnboardingPreflight).toHaveBeenCalledTimes(2);
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    // Product bug: the check starts GAIA's server by itself, and the offer waits behind Customize.
    it("offers it on a cold PC before installing GAIA's own server", async () => {
        mockedApi.getLemonadeTarget.mockResolvedValue(TARGET);
        mockedApi.detectLemonade.mockResolvedValue({ found: FOUND });
        mockedApi.getSetupPlan.mockResolvedValue(COLD_SERVER);
        mockedApi.startSetup.mockResolvedValue({ state: 'running', server_only: true, steps: [] });
        renderSetup();
        await waitFor(() => expect(mockedApi.getSetupPlan).toHaveBeenCalled());
        await new Promise((r) => setTimeout(r, 50));
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    // Product bug: theirs was still starting at the first look, so GAIA's own came up; found on
    // the second look, its Continue sat beside the checks' Continue, two buttons with one name.
    it("shows one Continue when theirs answers only after GAIA's own is running", async () => {
        mockedApi.getLemonadeTarget.mockResolvedValue(TARGET);
        mockedApi.detectLemonade
            .mockResolvedValueOnce({ found: null, unchecked: [] })
            .mockResolvedValue({ found: FOUND, unchecked: [] });
        mockedApi.getSetupPlan.mockResolvedValueOnce(COLD_SERVER).mockResolvedValue(COLD_BIG());
        mockedApi.startSetup.mockResolvedValue({ state: 'ready', server_only: true, steps: steps('done', 'pending'), models: [] });
        mockedApi.setLemonadeTarget.mockResolvedValue({ ...TARGET, daemon: null });
        renderSetup();
        await screen.findByRole('form', { name: FORM }, { timeout: 4000 });
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(screen.getAllByRole('button', { name: 'Continue' })).toHaveLength(1);
        const answer = holdPlan();
        proceed();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith({ mode: 'gaia' }));
        await screen.findByText('GAIA will install its own model server.');
        expect(screen.getAllByRole('button', { name: 'Continue' })).toHaveLength(1);
        await answer(COLD_BIG());
        expect(await yourSetup()).toBeInTheDocument();
    });

    it('keeps the newest plan when an older request answers last', async () => {
        let answerFirst!: (p: SetupPlan) => void;
        mockedApi.getSetupPlan
            .mockImplementationOnce(() => new Promise((r) => { answerFirst = r; }))
            .mockResolvedValue(COLD_BIG());
        mockedApi.getSetupStatus.mockResolvedValue({ state: 'ready', server_only: true, steps: [] });
        await open();
        await act(async () => { answerFirst(COLD_SERVER); });
        expect(screen.getByRole('region', { name: 'Recommended setup' })).toBeInTheDocument();
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it("saves GAIA's own when declined", async () => {
        await offer(FOUND);
        await screen.findByRole('form', { name: FORM });
        holdPlan();
        proceed();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith({ mode: 'gaia' }));
        expect(await screen.findByText('GAIA will install its own model server.')).toBeInTheDocument();
    });

    it('asks for the key a protected server needs, and never shows it back', async () => {
        await offer({ ...FOUND, status: 'needs_key' });
        await screen.findByRole('form', { name: FORM });
        // The key belongs to their server: asked for once it is the one picked.
        expect(screen.queryByLabelText('Model server API key')).toBeNull();
        pickMine();
        const key = screen.getByLabelText('Model server API key');
        expect(key).toHaveAttribute('type', 'password');
        expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled();
        fireEvent.change(key, { target: { value: 'sk-secret' } });
        holdPlan();
        proceed();
        await waitFor(() => expect(mockedApi.setLemonadeTarget).toHaveBeenCalledExactlyOnceWith(
            { mode: 'external', base_url: FOUND.url, api_key: 'sk-secret' },
        ));
        await screen.findByText(/GAIA will use your model server at/);
        expect(document.body.textContent).not.toContain('sk-secret');
    });

    it('says plainly that the key was rejected, without naming a setting, and reveals the key field', async () => {
        await offer(FOUND);
        const message = 'The Lemonade Server at http://localhost:13305/api/v1 rejected the API key. Check the key it was started with (its LEMONADE_API_KEY).';
        mockedApi.setLemonadeTarget.mockRejectedValue(Object.assign(new Error(message), { reason: 'bad_key' }));
        await screen.findByRole('form', { name: FORM });
        useMine();
        expect(await screen.findByRole('alert')).toHaveTextContent("That key wasn't accepted.");
        expect(screen.queryByText(/LEMONADE_API_KEY/)).toBeNull();
        expect(screen.getByLabelText('Model server API key')).toBeInTheDocument();
    });

    it("says it couldn't check a server that didn't answer in time, and checks again", async () => {
        mockedApi.getLemonadeTarget.mockResolvedValue(TARGET);
        mockedApi.detectLemonade
            .mockResolvedValueOnce({ found: null, unchecked: [FOUND.url] })
            .mockResolvedValueOnce({ found: FOUND, unchecked: [] });
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        expect(await screen.findByText(/Couldn.t check whether your model server at http:\/\/localhost:13305\/api\/v1 is running/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Check again/ }));
        expect(await screen.findByRole('radio', { name: /^Use the one I have/ })).toBeInTheDocument();
    });

    it('keeps the GAIA build, the running model server and the older server distinct', async () => {
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        mockedApi.getSetupPlan.mockResolvedValue(plan([{ ...QWEN, downloaded: true }, EMBED], {
            lemonade: { mode: 'gaia', url: 'http://127.0.0.1:13306/api/v1', reachable: true },
            system: {
                gaia_build: { kind: 'source', version: '0.28.3', commit: 'e3e1ac70', rc: null },
                gaia_version: '0.28.3', agent_version: null, gaia_home: null, lemonade_version: '2026.50.3',
                devices: [], os: null, processor: null, physical_memory: null,
            },
        }));
        await offer({ ...FOUND, status: 'too_old', version: '11.8.1', minimum: '2026.50.0' });
        expect(await screen.findByText('Some of your models are already on this PC.')).toBeVisible();
        const software = screen.getByText('Software').closest('.found-row');
        expect(software).toHaveTextContent('GAIA 0.28.3 (e3e1ac70)');
        expect(software).toHaveTextContent('Custom build from source');
        expect(software).not.toHaveTextContent('Lemonade');
        expect(await screen.findByText(/GAIA's own Lemonade/)).toHaveTextContent("GAIA's own Lemonade 2026.50.3");
        expect(screen.getByText(/Your Lemonade Server/)).toHaveTextContent('Your Lemonade Server 11.8.1 · http://localhost:13305/api/v1');
        fireEvent.click(screen.getByRole('button', { name: 'Logs and report' }));
        fireEvent.click(screen.getByRole('button', { name: 'Checks log' }));
        const log = document.querySelector('.setup-log-pre');
        expect(log).toHaveTextContent('Found your Lemonade 11.8.1');
        expect(log).toHaveTextContent('Model server answering at http://127.0.0.1:13306');
        expect(log).not.toHaveTextContent('Waiting for you to choose');
    });

    it('leaves the older server alone when the running version is unknown', async () => {
        const message = 'The Lemonade Server at http://localhost:8000/api/v1 is v9.0.0; GAIA needs v10.0.0 or newer. Upgrade it from https://lemonade-server.ai.';
        await offer({ ...FOUND, status: 'too_old', version: '9.0.0', message });
        expect(await screen.findByText(/GAIA uses its own model server because yours is too old/)).toBeInTheDocument();
        expect(screen.queryByText(/GAIA's own Lemonade/)).toBeNull();
        // The backend's English sentence, with its upgrade instruction, never reaches the screen.
        expect(screen.queryByText(/Upgrade it/)).not.toBeInTheDocument();
        expect(screen.queryByRole('radio', { name: /^Use the one I have/ })).not.toBeInTheDocument();
        await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument());
    });

    it('does not look for one once a choice is saved', async () => {
        renderSetup();
        await screen.findByRole('region', { name: 'What setup found' });
        await waitFor(() => expect(mockedApi.getLemonadeTarget).toHaveBeenCalled());
        expect(mockedApi.detectLemonade).not.toHaveBeenCalled();
    });
});

describe("SetupScreen: the user's server isn't answering", () => {
    const RAW = "Lemonade Server at http://127.0.0.1:9/api/v1 is not reachable: HTTPConnectionPool(host='127.0.0.1', port=9)";
    const UNREACHABLE: SetupRunStatus = {
        state: 'failed',
        steps: steps('failed', 'pending'),
        error: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
        problem: {
            kind: 'server_unreachable',
            message: "Your Lemonade Server at 127.0.0.1:9 isn't answering.",
            start: "The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.",
            use_gaia: true,
        },
        command: 'gaia init --profile gaia',
        log_tail: [`❌ ${RAW}`],
        logs: { check: ['$ gaia init --profile gaia --server-only', `❌ ${RAW}`] },
        models: [],
    };

    it('says so plainly, says how to start it, and keeps the exception in Details', async () => {
        mockedApi.startSetup.mockResolvedValue(UNREACHABLE);
        await startLocal();
        // A saved server's address isn't set outside the app: nothing to ignore.
        expect(await screen.findByRole('button', { name: /Use GAIA.s own instead/ })).toBeInTheDocument();
        expect(screen.queryByText(/set outside the app/)).not.toBeInTheDocument();
        expect(await screen.findByRole('alert')).toHaveTextContent("Your Lemonade Server at 127.0.0.1:9 isn't answering.");
        expect(screen.getByText("The model server GAIA uses is at 127.0.0.1:9. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do.")).toBeInTheDocument();
        expect(screen.queryByText(/HTTPConnectionPool/)).not.toBeInTheDocument();
        // A failed step opens "Logs and report" by itself.
        expect(screen.getByRole('button', { name: 'Logs and report' })).toHaveAttribute('aria-expanded', 'true');
        fireEvent.click(screen.getByRole('button', { name: 'Checks log' }));
        expect(screen.getByText(/HTTPConnectionPool/)).toBeInTheDocument();
    });

    it("switches to GAIA's own server and runs setup again", async () => {
        mockedApi.startSetup.mockResolvedValueOnce(UNREACHABLE).mockResolvedValueOnce(READY);
        await startLocal();
        fireEvent.click(await screen.findByRole('button', { name: /Use GAIA.s own instead/ }));
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, true, expect.any(Object)));
        expect(await startChatting()).toBeInTheDocument();
    });

    it("says plainly that a server the user chose is too old, and makes GAIA's own the way on", async () => {
        const message = 'Your Lemonade Server at 127.0.0.1:13305 is v9.0.0; GAIA needs v10.0.0 or newer.';
        mockedApi.startSetup.mockResolvedValueOnce({
            ...UNREACHABLE,
            error: message,
            problem: { kind: 'server_too_old', message, start: null, use_gaia: true },
        }).mockResolvedValueOnce(READY);
        await startLocal();
        expect(await screen.findByText(/older than GAIA needs\. Update it, or use GAIA.s own instead\./)).toBeInTheDocument();
        // No command to run, and the versions wait behind Details.
        expect(screen.queryByText(/gaia config set/)).not.toBeInTheDocument();
        expect(screen.getByText(message).closest('details')).not.toBeNull();
        const useGaia = screen.getByRole('button', { name: /Use GAIA.s own instead/ });
        expect(useGaia).toHaveClass('btn-primary');
        expect(screen.getByRole('button', { name: 'Try again' })).toHaveClass('btn-secondary');
        fireEvent.click(useGaia);
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, true, expect.any(Object)));
    });

    it("offers GAIA's own when an environment setting picked the server, and says that address will be ignored (#6671)", async () => {
        mockedApi.startSetup.mockResolvedValue({
            ...UNREACHABLE,
            problem: { ...UNREACHABLE.problem!, env_url: 'http://127.0.0.1:9' },
        });
        await startLocal();
        const useGaia = await screen.findByRole('button', { name: /Use GAIA.s own instead/ });
        expect(screen.getByText(
            "This server's address (http://127.0.0.1:9) is set outside the app. If you use GAIA's own, GAIA ignores that address until it changes.",
        )).toBeInTheDocument();
        expect(screen.queryByText(/LEMONADE_BASE_URL|unset|restart GAIA/i)).not.toBeInTheDocument();
        expect(screen.queryByText(/setting outside the app/i)).not.toBeInTheDocument();
        fireEvent.click(useGaia);
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenLastCalledWith(false, true, expect.any(Object)));
    });
});

describe('SetupScreen: an unreachable AMD gateway (#5604)', () => {
    const gateway = (reachable: boolean | null, extra: Record<string, unknown> = {}) => ({
        providers: [{
            id: 'amd' as const, name: 'AMD LLM Gateway', remote: true, privacy_notice: '', ...extra,
            ...(reachable === null ? {} : { network: { reachable, detail: reachable ? null : "Can't reach llm-api.amd.com. It needs AMD's network or VPN" } }),
        }],
        active: { provider: 'local' as const, model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true },
        lemonade_error: null,
    }) as never;
    const inUse = () => useModelStore.setState({ active: { provider: 'amd', model: 'amd.m1', label: 'm1', remote: true, is_default: false } as never });
    const gatewayCard = () => screen.queryByRole('radio', { name: 'Use the AMD LLM Gateway' });

    describe('while waiting for permission to read the gateway key', () => {
        const tick = () => act(() => vi.advanceTimersByTimeAsync(api.CONNECT_RETRY_MS));
        const retry = () => screen.getByRole('button', { name: 'Check the AMD gateway again' });
        beforeEach(async () => {
            vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
            mockedApi.listProviders.mockResolvedValue(gateway(true, { key_state: 'waiting_for_os_permission' }));
            await act(async () => { renderSetup(); });
            clickContinue();
            expect(screen.getByText('Waiting for the OS to allow reading the saved key.')).toBeVisible();
        });
        afterEach(() => { vi.useRealTimers(); });

        it('keeps checking until the OS allows the read, without submitting the key', async () => {
            await tick();
            mockedApi.listProviders.mockResolvedValue(gateway(true, { key_source: 'stored' }));
            await tick();
            expect(screen.getByText('GAIA found a saved gateway key.')).toBeVisible();
            expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        });

        it('does not select the gateway when retrying from its card', async () => {
            mockedApi.listProviders.mockRejectedValueOnce(new Error('Read failed'));
            await tick();
            mockedApi.listProviders.mockResolvedValue(gateway(true, { key_source: 'stored' }));
            await act(async () => { fireEvent.click(retry()); });
            expect(gatewayCard()).not.toBeChecked();
            expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        });

        it('keeps the selected gateway visible on refresh failure and lets the user check again', async () => {
            fireEvent.click(gatewayCard()!);
            mockedApi.listProviders.mockRejectedValueOnce(new Error('Read failed'));
            await tick();
            expect(gatewayCard()).toBeChecked();
            expect(screen.getByText("GAIA couldn't check for a saved gateway key.")).toBeVisible();
            await tick();
            expect(mockedApi.listProviders).toHaveBeenCalledTimes(2);
            mockedApi.listProviders.mockResolvedValue(gateway(true, { key_source: 'stored' }));
            await act(async () => { fireEvent.click(retry()); });
            expect(screen.getByText('GAIA found a saved gateway key.')).toBeVisible();
            expect(gatewayCard()).toBeChecked();
            await tick();
            expect(mockedApi.listProviders).toHaveBeenCalledTimes(3);
            expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        });

        it('rechecks from the form without submitting or losing an entered key', async () => {
            fireEvent.click(gatewayCard()!);
            clickContinue();
            const field = screen.getByLabelText('AMD LLM Gateway API key');
            fireEvent.change(field, { target: { value: 'replacement' } });
            mockedApi.listProviders.mockRejectedValueOnce(new Error('Read failed'));
            await tick();
            expect(field).toHaveAccessibleDescription(/couldn't check for a saved gateway key/);
            mockedApi.listProviders.mockResolvedValue(gateway(true, { key_source: 'stored' }));
            await act(async () => { fireEvent.click(retry()); });
            expect(field).toHaveAccessibleDescription(/GAIA found a saved gateway key/);
            expect(field).toHaveValue('replacement');
            expect(mockedApi.connectProviderWaitingForOs).not.toHaveBeenCalled();
        });

        it('cannot continue to a hidden gateway after a refresh confirms it is unreachable', async () => {
            fireEvent.click(gatewayCard()!);
            mockedApi.listProviders.mockResolvedValue(gateway(false));
            await tick();
            expect(gatewayCard()).toBeNull();
            expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
            expect(screen.getByRole('button', { name: 'Customize' })).toBeVisible();
            expect(mockedApi.startSetup).not.toHaveBeenCalled();
        });

        it('stops checking when setup unmounts', async () => {
            cleanup();
            await tick();
            expect(mockedApi.listProviders).toHaveBeenCalledTimes(1);
        });
    });

    /** The checks hand over to the gateway's screen when chat already runs on it. */
    const toGatewayScreen = () => waitFor(() => {
        if (screen.queryByRole('heading', { name: 'Connect the AMD LLM Gateway' })) return;
        const go = screen.queryByRole('button', { name: 'Continue' });
        if (go) fireEvent.click(go);
        throw new Error('not on the gateway screen yet');
    }, { timeout: 4000 });

    it.each([[false], [null]])("leaves the gateway out of setup when it isn't known to answer (reachable: %s)", async (reachable) => {
        localStorage.setItem('gaia-setup-choice', 'amd');
        mockedApi.listProviders.mockResolvedValue(gateway(reachable));
        await open();
        await act(async () => {});
        expect(gatewayCard()).toBeNull();
        await toKey();
        expect(screen.queryByRole('radio', { name: /AMD LLM Gateway/ })).toBeNull();
        expect(screen.getByRole('radio', { name: /Fireworks AI/ })).toHaveAttribute('aria-checked', 'true');
    });

    it("offers the gateway as its own choice on AMD's network, and Continue opens its screen", async () => {
        mockedApi.listProviders.mockResolvedValue(gateway(true));
        await open();
        fireEvent.click(await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' }));
        clickContinue();
        expect(await screen.findByRole('heading', { name: 'Connect the AMD LLM Gateway' })).toBeInTheDocument();
        expect(screen.queryByRole('radiogroup', { name: 'Cloud provider' })).toBeNull();
    });

    it('keeps the cloud card for third-party providers when the gateway has its own', async () => {
        localStorage.setItem('gaia-setup-choice', 'amd');
        mockedApi.listProviders.mockResolvedValue(gateway(true));
        await open();
        await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' });
        await toKey();
        expect(screen.queryByRole('radio', { name: /AMD LLM Gateway/ })).toBeNull();
    });

    it("says a gateway in use needs AMD's network, and refuses to connect until Check again finds it", async () => {
        inUse();
        mockedApi.listProviders.mockResolvedValue(gateway(false));
        renderSetup();
        await toGatewayScreen();
        expect(await screen.findByText(/Unavailable: needs AMD's network or VPN\./)).toBeInTheDocument();
        const connect = screen.getByRole('button', { name: /Test and connect/ });
        expect(connect).toBeDisabled();
        mockedApi.listProviders.mockResolvedValue(gateway(true));
        fireEvent.click(screen.getByRole('button', { name: 'Check the AMD gateway again' }));
        await waitFor(() => expect(connect).toBeEnabled());
        expect(screen.queryByText(/Unavailable/)).toBeNull();
    });

    it('keeps the gateway unavailable when Check again still finds no network', async () => {
        inUse();
        mockedApi.listProviders.mockResolvedValue(gateway(false));
        renderSetup();
        await toGatewayScreen();
        await screen.findByText(/Unavailable/);
        const calls = mockedApi.listProviders.mock.calls.length;
        fireEvent.click(screen.getByRole('button', { name: 'Check the AMD gateway again' }));
        await waitFor(() => expect(mockedApi.listProviders.mock.calls.length).toBeGreaterThan(calls));
        expect(screen.getByRole('button', { name: /Test and connect/ })).toBeDisabled();
    });

    it.each([
        [{}, 'Needs your gateway key.'],
        [{ key_source: 'stored' }, 'GAIA found a saved gateway key.'],
        [{ key_state: 'store_locked' }, "The OS key store is locked, so GAIA can't read your saved key."],
    ])('says on the gateway card what it needs (%o)', async (extra, line) => {
        mockedApi.listProviders.mockResolvedValue(gateway(true, extra));
        await open();
        const card = (await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' })).closest('section') as HTMLElement;
        expect(card).toHaveTextContent(line);
    });

    it("says the gateway card is set up already on the user's own Lemonade that has it", async () => {
        mockedApi.getLemonadeTarget.mockResolvedValue({
            ...TARGET, mode: 'external', saved_mode: 'external', source: 'config',
            base_url: FOUND.url, saved_base_url: FOUND.url, offer: false,
        });
        mockedApi.listProviders.mockResolvedValue(gateway(true, { registered: true, models_discovered: true, key_source: 'lemonade' }));
        await open();
        const card = (await screen.findByRole('radio', { name: 'Use the AMD LLM Gateway' })).closest('section') as HTMLElement;
        await waitFor(() => expect(card).toHaveTextContent('Already set up on your Lemonade Server.'));
        expect(card).not.toHaveTextContent('Needs your gateway key.');
    });
});

// #10946: Ready and Settings must agree on how documents are searched.
describe('SetupScreen: Ready and document search', () => {
    const done = (e: typeof QWEN) => ({ ...e, downloaded: true, size_gb: 0 });
    const READY_PLAN = () => plan([done(QWEN), done(GEMMA), done(EMBED)]);
    const WORDS = 'Chats search by words';
    const documentsRow = () => screen.getByText('Documents and memory').closest('div') as HTMLElement;

    it('explains document search after setup without an engine picker', async () => {
        mockedApi.getSetupPlan.mockImplementation(async () => (mockedApi.startSetup.mock.calls.length > 0 ? READY_PLAN() : COLD_BIG()));
        await open();
        await toModels();
        expect(screen.queryByRole('radio', { name: /gaiacpp/ })).toBeNull();
        clickContinue();
        await startChatting(4000);
        await waitFor(() => expect(documentsRow()).toHaveTextContent(WORDS));
    });

    it.each(['gaiacpp', 'gaiapy'] as const)('keeps the explanation on reload with a saved %s setting', async (current) => {
        mockedApi.getSetupStatus.mockResolvedValue(READY);
        mockedApi.getSetupPlan.mockResolvedValue(READY_PLAN());
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current });
        renderSetup();
        await startChatting(4000);
        expect(screen.queryByRole('region', { name: 'Recommended setup' })).toBeNull();
        await waitFor(() => expect(documentsRow()).toHaveTextContent(WORDS));
    });
});

describe('SetupScreen: a new plan before the person has chosen anything', () => {
    const QWEN4 = { ...QWEN_READS, id: 'Qwen4-35B-A3B-GGUF', name: 'Qwen4-35B-A3B', size_gb: 37.1, full_size_gb: 37.1 };
    const LOW_DISK = { disk: { path: 'C:\\Users\\me\\.cache', free_gb: 17, reserve_gb: 10, source: 'lemonade' as const } };
    const picks = (id: string) => ({ chat_model: { id, user_set: false, size_gb: null, downloaded: null }, recommended_model: id });
    /** An empty folder on a nearly full drive: Qwen4 doesn't fit, so Gemma is the pick. */
    const EMPTY_FOLDER = () => plan([
        { ...QWEN4, recommended: false, planned: false, selected: false }, GEMMA_CHAT, EMBED, WHISPER,
    ], { ...LOW_DISK, ...picks(GEMMA_CHAT.id) });
    const onDisk = { downloaded: true, size_gb: 0 };
    /** A folder that already holds both: Qwen4 is the pick, with nothing to download but memory. */
    const FULL_FOLDER = () => plan([
        { ...QWEN4, ...onDisk }, { ...GEMMA_CHAT, ...onDisk, recommended: false, planned: false, selected: false }, EMBED, WHISPER,
    ], { ...LOW_DISK, ...picks(QWEN4.id) });

    async function useFolder(next: SetupPlan) {
        fireEvent.click(await screen.findByRole('button', { name: /Use models already on this PC/ }));
        fireEvent.change(screen.getByRole('textbox', { name: 'Models folder' }), { target: { value: 'D:\\models' } });
        const reads = mockedApi.getSetupPlan.mock.calls.length;
        mockedApi.getSetupPlan.mockResolvedValue(next);
        fireEvent.click(screen.getByRole('button', { name: 'Use this folder' }));
        await waitFor(() => expect(mockedApi.getSetupPlan.mock.calls.length).toBeGreaterThan(reads));
        await act(async () => {});
    }
    const backToChecks = async () => {
        fireEvent.click(rail().getByRole('button', { name: /Check this PC/ }));
        await screen.findByRole('region', { name: 'What setup found' });
    };

    beforeEach(() => {
        mockedApi.getSetupPlan.mockResolvedValue(EMPTY_FOLDER());
        mockedApi.chooseSetupModelsFolder.mockResolvedValue({} as never);
        mockedApi.chooseSetupChatModel.mockImplementation(async (id) => ({ ...FULL_FOLDER(), ...picks(id) }));
        mockedApi.skipSetupModel.mockResolvedValue(FULL_FOLDER());
    });

    it('recommends and sets up Qwen4 once the models folder that holds it is chosen', async () => {
        renderSetup();
        await useFolder(FULL_FOLDER());
        expect(await planScreen()).toHaveTextContent('Run Qwen4-35B-A3B');
        clickStart();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
        // Any chat model saved here would become default_model in place of the pick.
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
        expect(mockedApi.skipSetupModel).not.toHaveBeenCalled();
    });

    it('can start once the chosen folder already holds the model the disk had no room for', async () => {
        const SHORT = { ...HARDWARE, compatible: false, blockers: ['Needs 39 GB of disk; 14 GB free.'] };
        mockedApi.getOnboardingPreflight.mockResolvedValue(SHORT);
        renderSetup();
        await screen.findByRole('button', { name: /Use models already on this PC/ });
        mockedApi.getOnboardingPreflight.mockResolvedValue(HARDWARE);
        await useFolder(FULL_FOLDER());
        await planScreen();
        expect(screen.queryByText(/Needs 39 GB of disk/)).not.toBeInTheDocument();
        clickStart();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalledTimes(1));
    });

    describe('when the disk has no room for the saved chat model', () => {
        const SHORT_FOR = (model: string | null) => ({
            ...HARDWARE, compatible: false, blockers: ['Not enough disk space.'],
            disk_short: { need_gb: 39.1, free_gb: 11.7, free_up_gb: 27.4, path: 'C:\\hub', model },
        });
        const QWEN4_SAVED = () => plan([
            QWEN4, { ...GEMMA_CHAT, recommended: false, planned: false, selected: false }, EMBED, WHISPER,
        ], { ...LOW_DISK, ...picks(QWEN4.id) });
        const start = () => screen.getByRole('button', { name: /^ ?(Download and start|Test and start)$/ });
        async function pickGemma() {
            await toModels();
            fireEvent.click(chatRadio(/Gemma-4-E4B-it/));
            fireEvent.click(screen.getByRole('button', { name: 'Back' }));
            await waitFor(start);
        }

        beforeEach(() => mockedApi.getSetupPlan.mockResolvedValue(QWEN4_SAVED()));

        it('can start with a smaller chat model picked under Customize', async () => {
            mockedApi.getOnboardingPreflight.mockResolvedValue(SHORT_FOR(QWEN4.id));
            await open();
            expect(start()).toBeDisabled();
            await pickGemma();
            expect(screen.queryByText(/Not enough free disk space/)).not.toBeInTheDocument();
            expect(start()).toBeEnabled();
        });

        it("stays blocked when GAIA's own drive is the full one", async () => {
            mockedApi.getOnboardingPreflight.mockResolvedValue(SHORT_FOR(null));
            await open();
            await pickGemma();
            expect(screen.getAllByText(/Not enough free disk space/)).not.toHaveLength(0);
            expect(start()).toBeDisabled();
        });
    });

    it('goes back to the smaller pick when the folder is changed back', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(FULL_FOLDER());
        renderSetup();
        await useFolder(EMPTY_FOLDER());
        expect(await planScreen()).toHaveTextContent('Run Gemma-4-E4B-it');
    });

    it('keeps a chat model the person picked when the plan changes', async () => {
        mockedApi.getSetupPlan.mockResolvedValue(FULL_FOLDER());
        await open();
        await toModels();
        fireEvent.click(chatRadio(/Gemma-4-E4B-it/));
        await backToChecks();
        await useFolder({ ...FULL_FOLDER(), left_for_apps_gb: 50 });
        clickContinue();
        expect(await planScreen()).toHaveTextContent('Run Gemma-4-E4B-it');
        clickStart();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(mockedApi.chooseSetupChatModel).toHaveBeenCalledWith(GEMMA_CHAT.id, expect.anything(), false);
    });

    it('keeps an optional model the person ticked, and takes the new chat model, when the plan changes', async () => {
        await open();
        await toModels();
        fireEvent.click(screen.getByRole('checkbox', { name: /Speech to text/ }));
        await backToChecks();
        await useFolder(FULL_FOLDER());
        expect(await planScreen()).toHaveTextContent('Run Qwen4-35B-A3B');
        clickStart();
        await waitFor(() => expect(mockedApi.startSetup).toHaveBeenCalled());
        expect(mockedApi.startSetup.mock.calls[0][2]?.extraModels).toEqual([WHISPER.id]);
        expect(mockedApi.chooseSetupChatModel).not.toHaveBeenCalled();
    });

    it("drops last time's unfinished download when the new folder has none, and offers one it does have", async () => {
        const half = () => plan([{ ...QWEN4, partial: true, partial_gb: 30, size_gb: 7.1 }, EMBED], picks(QWEN4.id));
        mockedApi.getSetupPlan.mockResolvedValue(half());
        renderSetup();
        await screen.findByText(/Last time’s download didn’t finish/);
        await useFolder(FULL_FOLDER());
        await waitFor(() => expect(screen.queryByText(/Last time’s download didn’t finish/)).not.toBeInTheDocument());
        cleanup();

        mockedApi.getSetupPlan.mockResolvedValue(EMPTY_FOLDER());
        renderSetup();
        await useFolder(half());
        expect(await screen.findByText(/Last time’s download didn’t finish/)).toBeInTheDocument();
        expect(await planScreen()).toHaveTextContent('Run Qwen4-35B-A3B');
        expect(mockedApi.startSetup).not.toHaveBeenCalled();
    });

    it('keeps what a run started with when a plan read during it picks another model', async () => {
        const running = runStatus([progress({ id: GEMMA_CHAT.id, state: 'failed', error: 'The drive is full.', error_kind: 'disk_full', can_retry: true })], { state: 'failed' });
        mockedApi.startSetup.mockResolvedValue(running);
        await open();
        mockedApi.getSetupPlan.mockResolvedValue(FULL_FOLDER());
        const reads = mockedApi.getSetupPlan.mock.calls.length;
        clickStart();
        // The full disk reads the plan again.
        await waitFor(() => expect(mockedApi.getSetupPlan.mock.calls.length).toBeGreaterThan(reads));
        await act(async () => {});
        fireEvent.click(rail().getByRole('button', { name: /Your setup/ }));
        expect(await planScreen()).toHaveTextContent('Run Gemma-4-E4B-it');
    });
});
