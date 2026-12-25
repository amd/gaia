// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Try again follows whether the failure can be retried (#7981, residual half). */

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TranscriptRow } from '../TranscriptRow';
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

function renderRow(message: Message) {
    return render(
        <TranscriptRow
            message={message}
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

describe('TranscriptRow Try again', () => {
    it('is hidden on a model-not-found failure the server marked not retryable', () => {
        renderRow({ ...base, content: CLOUD_404, retryable: false });
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('is hidden on a saved model-not-found failure with no retryable flag', () => {
        renderRow({ ...base, content: 'There is no model called `nope` to download: the model server doesn\'t list it. Check the name for a typo.' });
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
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

    it('is hidden on a voice turn GAIA declined, which is refused again until the setup changes', () => {
        renderRow({ ...base, failure: 'voice_unavailable' });
        expect(screen.queryByRole('button', { name: /try again/i })).toBeNull();
    });

    it('is hidden on a voice turn GAIA declined, which is refused again until the setup changes', () => {
        renderRow({ ...base, failure: 'voice_unavailable' });
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('stays on a stopped turn even when its failure flag says not retryable', () => {
        renderRow({ ...base, content: 'Partial wor', failed: undefined, retryable: false, stopState: 'stopped' });
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });
});
