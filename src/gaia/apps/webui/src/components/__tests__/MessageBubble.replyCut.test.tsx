// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The model server dies mid-answer: what it had written stays, with a plain note under it. */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types';

// Words that would read as a raw error, or name a Settings tab, were they taken for the failure.
const STORY = 'The keeper wrote "run: the light" beside Settings > Safety and privacy.';
const NOTE = 'The model server stopped before it finished this answer. What was already written is kept above. Send your message again.';
const REPORT = 'A problem report for this was saved on this PC as GF-20261221-101112-abcd; nothing was sent anywhere.';

const reply = {
    id: 7, session_id: 's', role: 'assistant', content: `${STORY}\n\n${NOTE}\n\n${REPORT}`,
    created_at: '2026-12-21T00:00:00Z', rag_sources: null, failed: true, failure: 'reply_cut',
    turnSummary: { model: { remote: false } },
} as unknown as Message;

describe('an answer the model server died writing', () => {
    it('keeps the text and sets the note apart, once', () => {
        const { container } = render(<MessageBubble message={reply} agentSteps={[]} />);
        expect(container.querySelector('.md-content')?.textContent).toContain('The keeper wrote');
        expect(container.querySelector('.md-content')?.textContent).not.toContain('model server stopped');
        expect(container.querySelector('.msg-cut-off')?.textContent).toBe(`${NOTE}\n\n${REPORT}`);
        expect(container.querySelector('.msg-failed-details')).toBeNull();
    });

    it('still offers Try again, the server log and the report, and no unrelated setting', () => {
        render(<MessageBubble message={reply} agentSteps={[]} onTryAgain={vi.fn()} />);
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Model server log' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /troubleshooting report/i })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Privacy/ })).toBeNull();
    });
});
