// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { AGENT_PROGRAMS, SETTINGS, withoutGaiacpp } from '../../../test/setupApiMocks';
import type { SetupTest } from '../../../types';
import { TestStep } from '../TestStep';
import { GEMMA, QWEN, runStatus } from './fixtures';

vi.mock('../../../services/api');

const SAID = 'the model server at http://127.0.0.1:13305 did not answer.';

const row = (job: SetupTest['job'], state: SetupTest['state'], over: Partial<SetupTest> = {}): SetupTest => ({
    job, subject: null, state, error: null, kind: null, seconds: null, ...over,
});

const passedModel = row('chat', 'passed', { subject: QWEN.id, seconds: 12 });
const failedOnNative = row('agent', 'failed', {
    subject: QWEN.id, kind: 'agent', agent: 'gaiacpp', agent_error: SAID,
    error: `The test chat runs on gaiacpp, and it didn't answer: ${SAID}`,
});

function show(tests: SetupTest[], state: 'verifying' | 'failed' | 'cancelled' = 'failed') {
    const handlers = { onRetry: vi.fn(), onChooseAnother: vi.fn(), onDownloadAgain: vi.fn() };
    render(
        <TestStep
            run={runStatus([], { state, tests })}
            expected={[]}
            names={{ [QWEN.id]: QWEN.name, [GEMMA.id]: GEMMA.name }}
            catalog={[QWEN, GEMMA]}
            busy={false}
            {...handlers}
        />,
    );
    return handlers;
}

const finish = () => screen.getByRole('button', { name: 'Finish setup on Full-featured' });

describe('Test step, when the chat failed on gaiacpp', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        vi.mocked(api.updateSettings).mockResolvedValue({ ...SETTINGS, flagship_agent: 'gaiapy' });
    });

    it('names the agent, shows what it said, and does not send the user to another model', () => {
        show([passedModel, failedOnNative]);
        const chat = screen.getByText(/A real chat with GAIA/).closest('li') as HTMLElement;
        expect(chat).toHaveTextContent("The test chat runs on Fast and light, and it didn't answer. The model passed its own test.");
        expect(chat).toHaveTextContent(`Fast and light said: ${SAID}`);
        expect(chat).not.toHaveTextContent("GAIA's assistant didn't answer a test message.");
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
        expect(finish()).toBeInTheDocument();
        expect(screen.getByRole('alert')).toHaveTextContent("Fast and light didn't answer the test chat");
    });

    it('switches to the Python agent only on the button, then runs the test again', async () => {
        const { onRetry } = show([passedModel, failedOnNative]);
        expect(api.updateSettings).not.toHaveBeenCalled();
        await userEvent.click(finish());
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' });
    });

    it('keeps gaiacpp and runs nothing when the Python agent is not on this PC', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue({
            ...AGENT_PROGRAMS, current: 'gaiacpp',
            programs: [{ ...AGENT_PROGRAMS.programs[0], installed: false }, AGENT_PROGRAMS.programs[1]],
        });
        const { onRetry } = show([passedModel, failedOnNative]);
        await userEvent.click(finish());
        expect(await screen.findByText(/Couldn't switch to Full-featured: it isn’t installed on this PC, so Fast and light stays your agent\./)).toBeInTheDocument();
        expect(api.updateSettings).not.toHaveBeenCalled();
        expect(onRetry).not.toHaveBeenCalled();
    });

    it('says why a refused switch failed and runs nothing', async () => {
        vi.mocked(api.updateSettings).mockRejectedValue(new Error('GAIA is answering in a chat'));
        const { onRetry } = show([passedModel, failedOnNative]);
        await userEvent.click(finish());
        expect(await screen.findByText(/Couldn't switch to Full-featured: GAIA is answering in a chat/)).toBeInTheDocument();
        expect(onRetry).not.toHaveBeenCalled();
    });

    it('keeps the model message when the chat failed on the Python agent', () => {
        show([passedModel, row('agent', 'failed', { subject: QWEN.id, kind: 'agent', error: 'got no answer' })]);
        expect(screen.getByText("GAIA's assistant didn't answer a test message.")).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Choose another model' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
    });

    it('says a missing gaiacpp is missing and offers to download it or use the Python agent (#8772)', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...withoutGaiacpp(), current: 'gaiacpp' });
        const detail = 'gaiacpp is chosen as the agent but it is not installed on this PC (looked in: C:\\gaia\\bin\\gaiacpp.exe).';
        show([passedModel, { ...failedOnNative, agent_error: detail, agent_problem: { code: 'gaiacpp_missing', detail } }]);
        expect(await screen.findByText("Fast and light, your GAIA agent, isn't on this PC, so GAIA can't start it.")).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Download Fast and light again' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Use Full-featured' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
        // One way to switch, not two, and the path stays behind Details.
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
        expect(screen.queryByText(/Fast and light said:/)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
    });

    it('downloads the missing gaiacpp on the button, then runs the test again', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...withoutGaiacpp(), current: 'gaiacpp' });
        vi.mocked(api.startAgentDownload).mockResolvedValue({ state: 'done', bytes_done: 10, bytes_total: 10, error: null });
        const detail = 'gaiacpp is chosen as the agent but it is not installed on this PC.';
        const { onRetry } = show([passedModel, { ...failedOnNative, agent_error: detail, agent_problem: { code: 'gaiacpp_missing', detail } }]);
        await userEvent.click(await screen.findByRole('button', { name: 'Download Fast and light again' }));
        await waitFor(() => expect(api.startAgentDownload).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).not.toHaveBeenCalled();
    });

    it('holds Test again while the gaiacpp download runs, and announces the failure once', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...withoutGaiacpp(), current: 'gaiacpp' });
        vi.mocked(api.startAgentDownload).mockResolvedValue({ state: 'downloading', bytes_done: 1, bytes_total: 10, error: null });
        vi.mocked(api.getAgentDownload).mockResolvedValue({ state: 'downloading', bytes_done: 2, bytes_total: 10, error: null });
        const detail = 'gaiacpp is chosen as the agent but it is not installed on this PC.';
        const { onRetry } = show([passedModel, { ...failedOnNative, agent_error: detail, agent_problem: { code: 'gaiacpp_missing', detail } }]);
        expect(screen.getByRole('button', { name: 'Test again' })).toBeEnabled();
        expect(screen.getAllByRole('alert')).toHaveLength(1);
        await userEvent.click(await screen.findByRole('button', { name: 'Download Fast and light again' }));
        await waitFor(() => expect(screen.getByRole('button', { name: 'Test again' })).toBeDisabled());
        expect(onRetry).not.toHaveBeenCalled();
    });

    it('offers no switch while the tests are still running', () => {
        show([passedModel, failedOnNative], 'verifying');
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
    });
});

describe('Test step, when the assistant never installed', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        vi.mocked(api.updateSettings).mockResolvedValue({ ...SETTINGS, flagship_agent: 'gaiapy' });
    });

    function notInstalled(kind?: 'transient' | 'no_release' | 'custom_build' | 'other') {
        const handlers = { onRetry: vi.fn(), onChooseAnother: vi.fn(), onDownloadAgain: vi.fn() };
        render(
            <TestStep
                run={runStatus([], {
                    state: 'failed', tests: [passedModel], components: { agent: 'failed' },
                    ...(kind ? { component_kinds: { agent: kind } } : {}),
                })}
                expected={['chat', 'agent']}
                names={{ [QWEN.id]: QWEN.name }}
                catalog={[QWEN]}
                busy={false}
                {...handlers}
            />,
        );
        return { ...handlers, chat: screen.getByText(/A real chat with GAIA/).closest('li') as HTMLElement };
    }

    it('names a release with no gaiacpp instead of blaming the internet, and offers the Python agent', async () => {
        const { chat, onRetry } = notInstalled('no_release');
        expect(chat).toHaveTextContent("This GAIA release doesn't include Fast and light, so it couldn't be downloaded. Finish setup on Full-featured, or update GAIA.");
        expect(chat).not.toHaveTextContent('internet');
        await userEvent.click(finish());
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' });
    });

    it('calls a custom build what it is, never says to update GAIA, and offers the Python agent', async () => {
        const { chat, onRetry } = notInstalled('custom_build');
        expect(chat).toHaveTextContent('This custom build of GAIA has no Fast and light to download. Finish setup on Full-featured.');
        expect(chat).not.toHaveTextContent('release');
        expect(chat).not.toHaveTextContent('update GAIA');
        await userEvent.click(finish());
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' });
    });

    it.each(['transient', undefined] as const)('keeps the internet advice for a download that failed on the network (%s)', (kind) => {
        const { chat } = notInstalled(kind);
        expect(chat).toHaveTextContent("GAIA couldn't download its assistant. Check your internet connection, then test again to install it.");
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
    });
});
