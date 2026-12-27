// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { AGENT_PROGRAMS, withoutGaiacpp } from '../../../test/setupApiMocks';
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


describe('Test step, when the chat failed on gaiacpp', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
    });

    it('names the agent, shows what it said, and does not send the user to another model', () => {
        show([passedModel, failedOnNative]);
        const chat = screen.getByText(/A real chat with GAIA/).closest('li') as HTMLElement;
        expect(chat).toHaveTextContent("The test chat runs on Fast and light, and it didn't answer. The model passed its own test.");
        expect(chat).toHaveTextContent(`Fast and light said: ${SAID}`);
        expect(chat).not.toHaveTextContent("GAIA's assistant didn't answer a test message.");
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
        expect(api.updateSettings).not.toHaveBeenCalled();
        expect(screen.getByRole('alert')).toHaveTextContent("Fast and light didn't answer the test chat");
    });

    it('keeps the model message for an older backend that omits the program', () => {
        show([passedModel, row('agent', 'failed', { subject: QWEN.id, kind: 'agent', error: 'got no answer' })]);
        expect(screen.getByText("GAIA's assistant didn't answer a test message.")).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Choose another model' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
    });

    it('says a missing gaiacpp is missing and offers to download it (#8772)', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue({ ...withoutGaiacpp(), current: 'gaiacpp' });
        const detail = 'gaiacpp is chosen as the agent but it is not installed on this PC (looked in: C:\\gaia\\bin\\gaiacpp.exe).';
        show([passedModel, { ...failedOnNative, agent_error: detail, agent_problem: { code: 'gaiacpp_missing', detail } }]);
        expect(await screen.findByText("Fast and light, your GAIA agent, isn't on this PC, so GAIA can't start it.")).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Download Fast and light again' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Use Full-featured' })).toBeNull();
        expect(screen.getByRole('button', { name: 'Test again' })).toBeInTheDocument();
        // Recovery never offers another agent or exposes local paths in the chat.
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
        expect(screen.queryByText(/Fast and light said:/)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Choose another model' })).not.toBeInTheDocument();
    });

    it('keeps a single setup retry when a manual repair is needed', async () => {
        vi.mocked(api.getAgentPrograms).mockResolvedValue(withoutGaiacpp('Build gaiacpp first.'));
        const detail = 'gaiacpp has not been built yet.';
        const { onRetry } = show([passedModel, { ...failedOnNative, agent_error: detail, agent_problem: { code: 'gaiacpp_missing', detail } }]);

        await screen.findByText(/Build gaiacpp first/);
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
        await userEvent.click(screen.getByRole('button', { name: 'Test again' }));
        expect(onRetry).toHaveBeenCalledTimes(1);
        expect(api.startAgentDownload).not.toHaveBeenCalled();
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

    it('names a release with no gaiacpp instead of blaming the internet, and lets the user retry', async () => {
        const { chat, onRetry } = notInstalled('no_release');
        expect(chat).toHaveTextContent("This GAIA release doesn't include Fast and light, so it couldn't be downloaded. Update GAIA.");
        expect(chat).not.toHaveTextContent('internet');
        await userEvent.click(screen.getByRole('button', { name: 'Test again' }));
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).not.toHaveBeenCalled();
    });

    it('calls a custom build what it is, never says to update GAIA, and lets the user retry', async () => {
        const { chat, onRetry } = notInstalled('custom_build');
        expect(chat).toHaveTextContent('This custom build of GAIA has no Fast and light to download. Build gaiacpp first.');
        expect(chat).not.toHaveTextContent('release');
        expect(chat).not.toHaveTextContent('update GAIA');
        await userEvent.click(screen.getByRole('button', { name: 'Test again' }));
        await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
        expect(api.updateSettings).not.toHaveBeenCalled();
    });

    it.each(['transient', undefined] as const)('keeps the internet advice for a download that failed on the network (%s)', (kind) => {
        const { chat } = notInstalled(kind);
        expect(chat).toHaveTextContent("GAIA couldn't download its assistant. Check your internet connection, then test again to install it.");
        expect(screen.queryByRole('button', { name: 'Finish setup on Full-featured' })).not.toBeInTheDocument();
    });
});
