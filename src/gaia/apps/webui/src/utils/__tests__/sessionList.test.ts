// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import type { Session } from '../../types';
import { sameChatList } from '../sessionList';

const chat: Session = {
    id: 'a', title: 'Plan', created_at: '2026-10-01', updated_at: '2026-10-01',
    model: 'example', system_prompt: null, message_count: 2, document_ids: ['a', 'b'],
};

describe('chat list refresh', () => {
    it('keeps an unchanged list even with new objects and arrays, but catches reordering and removal', () => {
        const next = { ...chat, id: 'b' };
        const list = [chat, next];
        expect(sameChatList(list, structuredClone(list))).toBe(true);
        expect(sameChatList(list, [next, chat])).toBe(false);
        expect(sameChatList(list, [chat])).toBe(false);
        expect(sameChatList([], [chat])).toBe(false);
    });

    it('checks every displayed field even when the chat timestamp stays the same', () => {
        const changes: Partial<Session>[] = [
            { title: 'Trip' }, { icon: 'ski' }, { icon_hue: 'gold' }, { icon_is_custom: true },
            { inference_remote: true }, { inference_provider: 'remote' }, { inference_description: 'Local' },
            { effective_model: 'new' }, { unread: true }, { pinned: true }, { last_run_status: 'done' },
            { kind: 'scheduled' }, { private: true }, { message_count: 3 }, { document_ids: ['a', 'c'] },
            { document_ids: ['b', 'a'] }, { document_ids: [] }, { updated_at: '2026-10-02' },
        ];
        for (const change of changes) {
            expect(sameChatList([chat], [{ ...chat, ...change }]), JSON.stringify(change)).toBe(false);
        }
    });

    it('treats punctuation in names and file IDs literally', () => {
        expect(sameChatList([chat], [{ ...chat, document_ids: ['a,b'] }])).toBe(false);
        expect(sameChatList([{ ...chat, title: 'Plan|one', icon: 'two' }], [
            { ...chat, title: 'Plan', icon: 'one|two' },
        ])).toBe(false);
    });
});
