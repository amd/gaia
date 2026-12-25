// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A voice turn the server declines (Fast and light) is a notice, not a failed turn. */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MessageBubble } from '../MessageBubble';
import * as modelStore from '../../stores/modelStore';
import type { AgentStep, Message } from '../../types';

vi.mock('../../stores/modelStore', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../stores/modelStore')>();
    return { ...actual, useInferencePlace: vi.fn() };
});

const REASON = "Voice mode needs the Full-featured agent: Fast and light doesn't give spoken replies yet. Switch to Full-featured in Settings › Models › Agent, then try again.";

const refused: Message = {
    id: 1,
    session_id: 'sess-1',
    role: 'assistant',
    content: '',
    created_at: '2026-11-04T00:00:00.000Z',
    rag_sources: null,
    failed: true,
    failure: 'voice_unavailable',
};
const steps: AgentStep[] = [
    { id: 1, type: 'error', label: 'Error', detail: REASON, active: false, success: false, timestamp: 1 },
];

describe('a declined voice turn', () => {
    it('is recognized by its failure code, not its wording', () => {
        vi.mocked(modelStore.useInferencePlace).mockReturnValue({ remote: false, label: 'Local', description: null });
        const reason = 'Ein anderer Wortlaut.';
        render(<MessageBubble message={refused} agentSteps={[{ ...steps[0], detail: reason }]} />);
        expect(screen.getByText(reason)).toBeInTheDocument();
        expect(screen.queryByText('Something went wrong')).toBeNull();
    });

    it('shows the reason without an error card or a server log button', () => {
        vi.mocked(modelStore.useInferencePlace).mockReturnValue({ remote: false, label: 'Local', description: null });
        render(<MessageBubble message={refused} agentSteps={steps} />);
        expect(screen.getAllByText(REASON)).toHaveLength(1);
        expect(screen.queryByText('Something went wrong')).toBeNull();
        expect(screen.queryByRole('button', { name: 'Model server log' })).toBeNull();
        expect(document.querySelector('.error-banner')).toBeNull();
    });
});
