// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Try again follows whether the failure can be retried (#7981, residual half). */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TranscriptRow, type TranscriptRowProps } from '../TranscriptRow';
import { useModelStore } from '../../stores/modelStore';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { Message } from '../../types';

vi.mock('../../services/api');
const mockedApi = vi.mocked(api);

const CLOUD_404 = "The model call failed at step 1, so this request is unfinished. "
    + "`fireworks.nope` isn't available on Fireworks AI (HTTP 404): it isn't deployed there, "
    + "was renamed, or your account has no access to it. Trying again won't help. "
    + 'Pick another model with /model in the TUI.';
const TRANSIENT = 'The model stopped responding at step 1, so this request is unfinished. '
    + 'The model service is busy (HTTP 429). Send the message again once the service is back.';
const PARTIAL = 'Here is the partial answer.\n\n' + TRANSIENT;

const base: Message = {
    id: 0, session_id: 's', role: 'assistant', content: TRANSIENT,
    created_at: '2026-07-16T00:00:00.000Z', rag_sources: null, failed: true,
};

function renderRow(message: Message, state: Partial<TranscriptRowProps> = {}) {
    return render(
        <TranscriptRow
            message={message}
            latencyMs={message.stats?.seconds != null ? message.stats.seconds * 1000 : undefined}
            busy={false}
            readOnly={false}
            unsent={false}
            isLast
            comparing={false}
            comparison={null}
            laterCount={0}
            editing={false}
            editDraft={null}
            onDelete={vi.fn()}
            onResend={vi.fn()}
            onEditStart={vi.fn()}
            onEditDraft={vi.fn()}
            onEdit={vi.fn()}
            onEditCancel={vi.fn()}
            onRegenerate={vi.fn()}
            onRetryWith={vi.fn()}
            onTryAgain={vi.fn()}
            onContinue={vi.fn()}
            onKeepAnswer={vi.fn()}
            onCloseComparison={vi.fn()}
            {...state}
        />,
    );
}

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getStartScreen.mockResolvedValue({
        cards: [], working_folder: { path: '/', name: '', gaia_folder: false, choosable: false },
        skills_error: null, agent_problem: null,
    } as never);
});

afterEach(() => useChatStore.setState({ settingsSection: null, settingsProvider: null, settingsJump: null }));

describe('a failed turn with an active custom model ID', () => {
    const model = 'fireworks.nope';
    const stats = { model, seconds: 2, input_tokens: 0, output_tokens: 0, time_to_first_token: 0 };
    const failed = { ...base, stats, content: CLOUD_404 };
    beforeEach(() => {
        useModelStore.setState({ active: { provider: 'fireworks', model, label: model, remote: true, is_default: false, is_custom: true } });
    });
    afterEach(() => useModelStore.setState({ active: null }));

    it('shows both remedies and the failed footer on a saved 404', () => {
        renderRow(failed);
        expect(screen.getByText("This model isn't available")).toBeVisible();
        expect(screen.getByRole('button', { name: 'Choose a model' })).toBeVisible();
        expect(screen.getByRole('button', { name: 'Clear custom model ID' })).toBeVisible();
        expect(screen.getByRole('button', { name: 'Failed after 2 s' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it.each([{ isLast: false }, { busy: true }, { readOnly: true }])('hides the clear action when the chat is busy or the row cannot be changed (%o)', state => {
        renderRow(failed, state);
        expect(screen.queryByRole('button', { name: 'Clear custom model ID' })).toBeNull();
    });
});

describe('Desktop takeover', () => {
    const interruption = {
        id: 2, timestamp: 1, type: 'tool' as const, tool: 'pc_app', label: 'Click',
        success: false, active: false, result: 'error: User input interrupted the action.',
    };
    const paused = {
        ...base, failed: false, content: "Paused for your input. Say or type resume when you're ready.",
        agentSteps: [interruption],
    };

    it('resumes without retrying or offering another model', () => {
        const resume = vi.fn();
        const retry = vi.fn();
        renderRow(paused, { onResumeDesktop: resume, onTryAgain: retry, latencyMs: 3200 });
        fireEvent.click(screen.getByRole('button', { name: 'Resume' }));
        expect(resume).toHaveBeenCalledTimes(1);
        expect(retry).not.toHaveBeenCalled();
        expect(screen.queryByText(/Answered in/)).toBeNull();
        expect(screen.queryByRole('button', { name: /Try again|Retry with/ })).toBeNull();
    });

    it.each([{ busy: true }, { readOnly: true }, { isLast: false }, { comparing: true }, { unsent: true }])(
        'does not resume unavailable turns %j', (overrides) => {
            renderRow(paused, { onResumeDesktop: vi.fn(), ...overrides });
            expect(screen.queryByRole('button', { name: 'Resume' })).toBeNull();
        },
    );

    it.each([
        { agentSteps: [] }, { content: 'Quoted pause' },
        { agentSteps: [interruption, { ...interruption, success: true }] },
        { agentSteps: [{ ...interruption, tool: 'read_file' }] },
        { agentSteps: [{ ...interruption, active: true }] },
    ])('ignores quoted text, unverified and superseded interruptions %j', (change) => {
        renderRow({ ...paused, ...change }, { onResumeDesktop: vi.fn() });
        expect(screen.queryByRole('button', { name: 'Resume' })).toBeNull();
    });
});

describe('TranscriptRow Try again', () => {
    it('is hidden on a model-not-found failure the server marked not retryable', () => {
        renderRow({ ...base, content: CLOUD_404, retryable: false });
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('is hidden on a saved model-not-found failure with no retryable flag', () => {
        renderRow({ ...base, content: 'There is no model called `nope` to download: the model server doesn\'t list it. Check the name for a typo.' });
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('offers a new model, without a futile retry, when the provider has removed it', () => {
        renderRow({ ...base, failure: 'model_unavailable', content: 'Fireworks AI no longer offers nope. Pick another model.' });
        expect(screen.getByRole('button', { name: 'Choose a model' })).toBeVisible();
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('keeps Try again when a missing provider key can be restored', () => {
        renderRow({ ...base, failure: 'model_unavailable', content: "Kimi isn't connected, so GAIA can't answer. Reconnect Fireworks AI under Settings > Models > Model provider, or pick another model." });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeVisible();
        expect(screen.getByRole('button', { name: 'Open Settings › Model provider' })).toBeVisible();
    });

    it('stays on a transient failure, including one after partial output', () => {
        const { unmount } = renderRow({ ...base, content: PARTIAL });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
        unmount();
        renderRow({ ...base, content: TRANSIENT, retryable: true });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });

    it('stays on a fixable engine-start failure saved without a retryable flag', () => {
        renderRow({ ...base, content: "GAIA's AI engine couldn't start. Sending the message again won't help until it is repaired. Details are in the daemon log." });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });

    it('stays on a stopped turn even when its failure flag says not retryable', () => {
        renderRow({ ...base, content: 'Partial wor', failed: undefined, retryable: false, stopState: 'stopped' });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });
});
