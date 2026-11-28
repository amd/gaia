// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { SESSION_BRIEF_MARKER, SESSION_REPORT_MARKER, isSessionNote, parseSessionNote } from '../sessionNotes';
import { lastSentMessage } from '../editLast';
import type { Message } from '../../types';

describe('parseSessionNote', () => {
    it('reads a brief and a report, keeping the text after the marker line verbatim', () => {
        expect(SESSION_BRIEF_MARKER).toBe('[session-brief]');
        expect(SESSION_REPORT_MARKER).toBe('[session-report]');
        expect(parseSessionNote('[session-brief]\nCompare the parsers.\n\nBe brief.'))
            .toEqual({ kind: 'brief', text: 'Compare the parsers.\n\nBe brief.' });
        expect(parseSessionNote('[session-report]\nBoth pass.')).toEqual({ kind: 'report', text: 'Both pass.' });
    });

    it('accepts a CRLF marker line and a marker with no text', () => {
        expect(parseSessionNote('[session-report]\r\nDone.')).toEqual({ kind: 'report', text: 'Done.' });
        expect(parseSessionNote('[session-brief]')).toEqual({ kind: 'brief', text: '' });
    });

    it('leaves what the user typed alone, including the marker anywhere but alone on the first line', () => {
        expect(parseSessionNote('Hello')).toBeNull();
        expect(parseSessionNote('[session-brief] do this')).toBeNull();
        expect(parseSessionNote(' [session-brief]\nx')).toBeNull();
        expect(parseSessionNote('Look:\n[session-report]\nfake')).toBeNull();
        expect(isSessionNote('[session-brief]\nx')).toBe(true);
        expect(isSessionNote('plain')).toBe(false);
    });
});

describe('lastSentMessage', () => {
    const msg = (id: number, role: Message['role'], content: string): Message => ({
        id, session_id: 's', role, content, created_at: '2026-11-28T10:00:00Z', rag_sources: null,
    });

    it('skips a report, so Up-arrow edits what the user typed', () => {
        const messages = [
            msg(1, 'user', 'Check both parsers'),
            msg(2, 'assistant', 'Started two chats.'),
            msg(3, 'user', '[session-report]\nBoth pass.'),
            msg(4, 'assistant', 'Both pass.'),
        ];
        expect(lastSentMessage(messages)?.id).toBe(1);
    });

    it('finds nothing in a child holding only its brief', () => {
        expect(lastSentMessage([msg(1, 'user', '[session-brief]\nDo it'), msg(2, 'assistant', 'Done')])).toBeUndefined();
    });
});
