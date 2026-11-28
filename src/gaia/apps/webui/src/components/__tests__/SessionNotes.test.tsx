// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A brief or report another session wrote reads as a labelled note, never as the user's own message.

import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { TranscriptRow, type TranscriptRowProps } from '../TranscriptRow';
import { SessionOrigin } from '../SessionOrigin';
import { useChatStore } from '../../stores/chatStore';
import { stripIsolates } from '../../i18n/registry';
import { resetUiLocale, setUiLocale } from '../../test/dates';
import type { Message, Session } from '../../types';

vi.mock('../../services/api');

const message = (content: string): Message => ({
    id: 7, session_id: 'kid', role: 'user', content, created_at: '2026-11-28T09:00:00.000Z', rag_sources: null,
});

function row(content: string) {
    const props: TranscriptRowProps = {
        message: message(content), busy: false, readOnly: false, unsent: false, isLast: false, comparing: false,
        comparison: null, laterCount: 0, editing: false, editDraft: null,
        onDelete: vi.fn(), onResend: vi.fn(), onEditStart: vi.fn(), onEditDraft: vi.fn(), onEdit: vi.fn(),
        onEditCancel: vi.fn(), onRegenerate: vi.fn(), onRetryWith: vi.fn(), onTryAgain: vi.fn(),
        onContinue: vi.fn(), onKeepAnswer: vi.fn(), onCloseComparison: vi.fn(),
    };
    return render(<TranscriptRow {...props} />);
}

function chat(id: string, title: string, extra: Partial<Session> = {}): Session {
    return {
        id, title, created_at: '2026-11-28T09:00:00Z', updated_at: '2026-11-28T09:00:00Z', model: '',
        system_prompt: null, message_count: 2, document_ids: [], ...extra,
    };
}

afterEach(resetUiLocale);

describe('session notes in the transcript', () => {
    it('labels a brief, shows only its text, and offers no Edit or Resend', () => {
        const { container } = row('[session-brief]\nCompare the two CSV parsers in vendor/.');
        const bubble = container.querySelector('.msg')!;
        expect(bubble).toHaveClass('msg-user', 'msg-session-note');
        expect(bubble.querySelector('.msg-session-note-label')?.textContent).toBe('From the session that started this chat');
        expect(bubble.textContent).toContain('Compare the two CSV parsers in vendor/.');
        expect(bubble.textContent).not.toContain('[session-brief]');
        expect(screen.queryByRole('button', { name: 'Edit message' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Resend message' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Copy message' })).toBeInTheDocument();
    });

    it('labels a report in Arabic', () => {
        setUiLocale('ar');
        const { container } = row('[session-report]\nBoth parsers handle quoted fields.');
        const label = container.querySelector('.msg-session-note-label')?.textContent ?? '';
        expect(stripIsolates(label)).toContain('تقرير من محادثة بدأتها هذه المحادثة');
        expect(container.textContent).not.toContain('[session-report]');
    });

    it('leaves a message the user typed as their own, with Edit and Resend', () => {
        const { container } = row('Compare the two CSV parsers.');
        expect(container.querySelector('.msg-session-note')).toBeNull();
        expect(container.querySelector('.msg-session-note-label')).toBeNull();
        expect(screen.getByRole('button', { name: 'Edit message' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Resend message' })).toBeInTheDocument();
    });
});

describe('SessionOrigin', () => {
    it('names the parent and opens it', () => {
        const parent = chat('p', 'Parsers');
        const child = chat('kid', 'Compare CSV parsers', { parent_session_id: 'p' });
        useChatStore.setState({ sessions: [parent, child], currentSessionId: 'kid' });
        render(<SessionOrigin session={child} />);
        const link = screen.getByRole('button', { name: 'Parsers' });
        expect(link.closest('.task-origin')?.textContent).toBe('Started byParsers');
        expect(link.querySelector('bdi')).not.toBeNull();
        fireEvent.click(link);
        expect(useChatStore.getState().currentSessionId).toBe('p');
    });

    it('shows nothing for a chat the user started, or once the parent is gone', () => {
        const mine = chat('a', 'Mine');
        const orphan = chat('kid', 'Orphan', { parent_session_id: 'gone' });
        useChatStore.setState({ sessions: [mine, orphan] });
        const { container, rerender } = render(<SessionOrigin session={mine} />);
        expect(container).toBeEmptyDOMElement();
        rerender(<SessionOrigin session={orphan} />);
        expect(container).toBeEmptyDOMElement();
    });
});
