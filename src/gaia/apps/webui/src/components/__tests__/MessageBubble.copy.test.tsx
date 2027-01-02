// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Copy on an answer puts the text a person sees on the clipboard, not its markdown marks. */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import type { AgentStep, Message } from '../../types';

vi.mock('../../services/api');

const base: Message = {
    id: 2, session_id: 's', role: 'assistant', content: '', created_at: '', rag_sources: null,
};

function copied(message: Message, agentSteps?: AgentStep[]): string {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<MessageBubble message={message} agentSteps={agentSteps} />);
    fireEvent.click(screen.getByRole('button', { name: 'Copy message' }));
    return writeText.mock.calls[0][0];
}

describe('Copy message', () => {
    it('copies an answer without bold marks or list dashes', () => {
        const text = copied({ ...base, content: '- **Sunlight** — light energy\n- **Water** — from the roots' });
        expect(text).toBe('• Sunlight — light energy\n• Water — from the roots');
    });

    it('copies a note, the spoken words and the detail without tags', () => {
        const text = copied({ ...base, content: 'Let me check. <spoken>Four invoices.</spoken> Table below.' });
        expect(text).toBe('Let me check.\n\nFour invoices.\n\nTable below.');
    });

    it('copies what the user typed exactly', () => {
        const text = copied({ ...base, role: 'user', content: 'make **this** bold' });
        expect(text).toBe('make **this** bold');
    });

    it('leaves out the model reasoning the bubble hides', () => {
        const text = copied({ ...base, content: '<think>plan</think>Answer **hi**' });
        expect(text).toBe('Answer hi');
    });

    it('copies what a turn stopped before its answer had written, not "Cancelled."', () => {
        const steps: AgentStep[] = [
            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Let me ask.', active: false, timestamp: 0 },
            { id: 2, type: 'commentary', label: 'Commentary', detail: 'I hit a wall: **Python** was declined.', active: false, timestamp: 1 },
            { id: 3, type: 'tool', label: 'Ask', tool: 'request_user_input', active: false, timestamp: 2 },
            { id: 4, type: 'commentary', label: 'Commentary', detail: 'How should I get the prices?', active: false, timestamp: 3 },
        ];
        const text = copied({ ...base, content: 'Cancelled.', stopState: 'stopped' }, steps);
        expect(text).toBe('I hit a wall: Python was declined.\n\nHow should I get the prices?');
    });
});
