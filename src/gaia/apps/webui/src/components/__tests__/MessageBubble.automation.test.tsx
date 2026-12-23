// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A reminder in its chat: one quiet card with what it says and when it was due.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MessageBubble } from '../MessageBubble';
import { stripIsolates } from '../../i18n/registry';
import { lastTurnMessage, onlyFailureAfter } from '../../utils/chatStream';
import type { Message } from '../../types';

const due = new Date(2026, 11, 22, 14, 5);
const note = (extra: Partial<Message> = {}, automation: Partial<NonNullable<Message['automation']>> = {}): Message => ({
    id: 9, session_id: 's', role: 'system', content: 'Call **Sam**', created_at: due.toISOString(), rag_sources: null,
    automation: { name: 'Venue', kind: 'reminder', due_at: due.getTime() / 1000, late: false, ...automation }, ...extra,
});

beforeEach(() => { vi.useFakeTimers({ now: due, toFake: ['Date'] }); });
afterEach(() => { vi.useRealTimers(); });

const text = (message: Message) => stripIsolates(render(<MessageBubble message={message} />).container.textContent ?? '');

describe('a message an automation posted', () => {
    it('says what it is, what it says and when it was due', () => {
        const said = text(note());
        expect(said).toContain('Reminder · Venue');
        expect(said).toMatch(/Due (14:05|02:05 PM)/);
        expect(said).toContain('Call Sam');
    });

    it('leaves out a name the text already says', () => {
        expect(text(note({}, { name: 'Call' }))).not.toContain('·');
    });

    it('says it is late, with the day when that was not today', () => {
        vi.setSystemTime(new Date(2026, 11, 23, 9, 0));
        expect(text(note({}, { late: true }))).toMatch(/Late: this was due Tue, Dec 22/);
    });

    it('marks one that failed', () => {
        expect(text(note({ failed: true }))).toContain('Ran into a problem');
    });

    it('can be deleted, after asking', () => {
        const onDelete = vi.fn();
        render(<MessageBubble message={note()} onDelete={onDelete} />);
        fireEvent.click(screen.getByRole('button', { name: /Delete/ }));
        expect(onDelete).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: /delet/i }));
        expect(onDelete).toHaveBeenCalledWith(9);
    });
});

describe('a turn with a reminder after it', () => {
    const question = { ...note(), id: 1, role: 'user', content: 'Hi', automation: null } as Message;
    const reply = { ...question, id: 2, role: 'assistant', content: 'Hello' } as Message;

    it('still ends at its answer, so Try again stays there', () => {
        expect(lastTurnMessage([question, reply, note()])).toBe(reply);
        expect(onlyFailureAfter([question, reply, note()], question, reply)).toBe(true);
    });
});
