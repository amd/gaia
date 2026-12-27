// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A reply that says a mailbox is not connected carries a Connect button. */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types';

const reply = (content: string): Message => ({
    id: 1,
    session_id: 'sess-1',
    role: 'assistant',
    content,
    created_at: '2026-07-16T00:00:00.000Z',
    rag_sources: null,
});

describe('MessageBubble connect prompt', () => {
    it('offers Connect Google under a reply that says Google is not connected', () => {
        render(
            <MessageBubble
                message={reply(
                    'NOT_CONNECTED: google is not currently connected. Connect it in Settings → Connectors → Google.',
                )}
            />,
        );

        expect(screen.getByRole('region', { name: 'Connect email account' })).toBeTruthy();
        expect(screen.getByRole('button', { name: 'Connect Google' })).toBeTruthy();
        expect(screen.queryByRole('button', { name: /Connect Microsoft/ })).toBeNull();
        expect(screen.queryByText(/work or school/)).toBeNull();
    });

    it('offers every provider when the reply names none', () => {
        render(<MessageBubble message={reply('AUTH_REQUIRED: connect an email account to continue.')} />);

        for (const name of ['Connect Google', 'Connect Microsoft Personal']) {
            expect(screen.getByRole('button', { name })).toBeTruthy();
        }
        // GAIA cannot read a work Microsoft 365 mailbox, so it is not offered.
        expect(screen.queryByRole('button', { name: 'Connect Microsoft 365' })).toBeNull();
    });

    it('shows no connect prompt under an ordinary reply', () => {
        render(<MessageBubble message={reply('Your inbox has three unread messages.')} />);

        expect(screen.queryByRole('region', { name: 'Connect email account' })).toBeNull();
    });

    it('draws the Connect card under the finished answer, and other cards above it', () => {
        const message = reply('No mailbox is connected.');
        message.cards = [
            { render: 'connect_account', data: { kind: 'connect_account', providers: ['google'] } },
            { render: 'list', data: { items: ['another card'] } },
        ];
        const { rerender } = render(<MessageBubble message={message} />);
        const answer = screen.getByText('No mailbox is connected.');
        const follows = (el: Element) => !!(answer.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
        expect(follows(screen.getByRole('button', { name: 'Connect Google' }))).toBe(true);
        expect(follows(screen.getByText('another card'))).toBe(false);

        rerender(<MessageBubble message={message} isStreaming />);
        expect(screen.queryByRole('button', { name: 'Connect Google' })).toBeNull();
    });

    it('does not add personal sign-in beside a work connector card based on reply text', () => {
        const message = reply('AUTH_REQUIRED: Microsoft is not currently connected.');
        message.cards = [{ render: 'connect_account', data: { kind: 'connect_account', providers: ['microsoft_work'] } }];
        render(<MessageBubble message={message} />);

        expect(screen.getByRole('button', { name: 'Connect Microsoft 365' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Connect Microsoft Personal' })).toBeNull();
    });

    it('shows no connect prompt while the reply is still streaming', () => {
        render(<MessageBubble isStreaming message={reply('NOT_CONNECTED: google is not currently connected.')} />);

        expect(screen.queryByRole('region', { name: 'Connect email account' })).toBeNull();
    });
});
