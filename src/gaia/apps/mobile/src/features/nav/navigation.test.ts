// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { activeChatId, liveRunsOf, openChat, openNewChat } from './navigation';

describe('drawer navigation', () => {
    it('opens a chat by replacing the current screen, and New chat goes to /new', () => {
        const router = { replace: jest.fn() };
        openChat(router, 'abc');
        expect(router.replace).toHaveBeenCalledWith({ pathname: '/chat/[id]', params: { id: 'abc' } });
        openNewChat(router);
        expect(router.replace).toHaveBeenLastCalledWith('/new');
    });

    it('reads the open chat from the path', () => {
        expect(activeChatId('/chat/a%20b')).toBe('a b');
        expect(activeChatId('/chat/100%zz')).toBeNull();
        expect(activeChatId('/new')).toBeNull();
        expect(activeChatId('/')).toBeNull();
    });

    it('marks running chats live, awaiting when blocked on a prompt, and queued only while still running', () => {
        const live = liveRunsOf({ a: 'running', c: 'question' }, ['a', 'ended']);
        expect(live.running).toEqual(['a', 'c']);
        expect(Object.keys(live.awaiting)).toEqual(['c']);
        expect(live.queued).toEqual(['a']);
    });
});
