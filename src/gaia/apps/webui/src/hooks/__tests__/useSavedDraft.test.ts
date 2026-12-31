// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useChatDraft, useSavedDraft } from '../useSavedDraft';
import { chatDraftKey, clearSavedDraft } from '../../utils/savedDraft';

afterEach(() => localStorage.clear());

describe('useSavedDraft', () => {
    it('keeps typed text across a remount (an app restart)', () => {
        const first = renderHook(() => useSavedDraft('chat:a'));
        act(() => first.result.current[1]('half a question'));
        first.unmount();

        const again = renderHook(() => useSavedDraft('chat:a'));
        expect(again.result.current[0]).toBe('half a question');
    });

    it('forgets the draft once it is cleared (sent)', () => {
        const { result } = renderHook(() => useSavedDraft('chat:a'));
        act(() => result.current[1]('hi'));
        act(() => result.current[1](''));
        expect(localStorage.getItem('gaia:draft:chat:a')).toBeNull();
    });

    it('keeps each chat its own draft when switching', () => {
        const { result, rerender } = renderHook(({ k }) => useSavedDraft(k), { initialProps: { k: 'chat:a' } });
        act(() => result.current[1]('for a'));
        rerender({ k: 'chat:b' });
        expect(result.current[0]).toBe('');
        act(() => result.current[1]('for b'));
        rerender({ k: 'chat:a' });
        expect(result.current[0]).toBe('for a');
        expect(localStorage.getItem('gaia:draft:chat:b')).toBe('for b');
    });

    it('never writes the previous chat’s text under the next chat’s key, even briefly', () => {
        const { result, rerender } = renderHook(({ k }) => useSavedDraft(k), { initialProps: { k: 'chat:a' } });
        act(() => result.current[1]('instructions for a'));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            rerender({ k: 'chat:b' });
            expect(writes).not.toHaveBeenCalledWith('gaia:draft:chat:b', 'instructions for a');
        } finally {
            writes.mockRestore();
        }
    });

    it('keeps the current text through privacy changes and chat switches until cleared', () => {
        const { result, rerender } = renderHook(({ id, privateChat }) => useChatDraft(id, privateChat), {
            initialProps: { id: 'notes', privateChat: false },
        });
        act(() => result.current[1]('make slides'));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            rerender({ id: 'notes', privateChat: true });
            expect(result.current[0]).toBe('make slides');
            expect(localStorage.getItem('gaia:draft:chat:notes')).toBeNull();
            act(() => result.current[1]((s) => s + ' with diagrams'));
            rerender({ id: 'other', privateChat: true });
            expect(result.current[0]).toBe('');
            rerender({ id: 'notes', privateChat: true });
            expect(result.current[0]).toBe('make slides with diagrams');
            rerender({ id: 'notes', privateChat: false });
            expect(result.current[0]).toBe('make slides with diagrams');
            expect(writes).not.toHaveBeenCalled();
            act(() => result.current[1](''));
            act(() => result.current[1]('next task'));
            expect(localStorage.getItem('gaia:draft:chat:notes')).toBe('next task');
        } finally {
            writes.mockRestore();
            clearSavedDraft(chatDraftKey('notes'));
        }
    });

    it('keeps a browser request that may hold a token on screen and off disk', () => {
        const opening = 'open the page with Zq81LmPx77RtYv02KdHs94Wb';
        const { result, rerender } = renderHook(({ id, first }) => useChatDraft(id, false, first), {
            initialProps: { id: 'notes', first: opening },
        });
        act(() => result.current[1]('then read it'));
        expect(result.current[0]).toBe('then read it');
        expect(localStorage.getItem('gaia:draft:chat:notes')).toBeNull();
        rerender({ id: 'other', first: '' });
        rerender({ id: 'notes', first: '' });
        expect(result.current[0]).toBe(`${opening}\n\nthen read it`);
        clearSavedDraft(chatDraftKey('notes'));
    });

    it('forgets an unsent private draft when its chat is deleted', () => {
        const first = renderHook(() => useChatDraft('temporary', true));
        act(() => first.result.current[1]('make slides'));
        first.unmount();
        clearSavedDraft(chatDraftKey('temporary'));
        expect(renderHook(() => useChatDraft('temporary', true)).result.current[0]).toBe('');
    });

    it("the user's saved words win over a suggested prefill", () => {
        localStorage.setItem('gaia:draft:new-chat', 'my half-typed question');
        const { result } = renderHook(() => useSavedDraft('new-chat', 'suggested prompt'));
        expect(result.current[0]).toBe('my half-typed question');
        localStorage.clear();
        const fresh = renderHook(() => useSavedDraft('new-chat', 'suggested prompt'));
        expect(fresh.result.current[0]).toBe('suggested prompt');
    });

    it('a private chat (null key) never writes its draft to disk', () => {
        const { result } = renderHook(() => useSavedDraft(null));
        act(() => result.current[1]('secret'));
        expect(result.current[0]).toBe('secret');
        expect(Object.keys(localStorage).filter((k) => k.startsWith('gaia:draft:'))).toEqual([]);
    });
});
