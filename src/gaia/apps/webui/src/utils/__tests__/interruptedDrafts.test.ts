// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { editInterrupted, forgetInterrupted, interruptedDrafts, keepInterrupted, updateEditing, type Interrupted } from '../interruptedDrafts';
import {
    chatDraftKey, clearSavedDraft, draftEditTimes, draftKeys, hasUnsavedDrafts, keepDraft, markDraftEdited, moveNewChatDraft,
    NEW_CHAT_DRAFT_KEY, readDraft, sessionDraftKeys, takeNewChatDraft, updateDraftChoices, watchDraftKeys, watchUnsavedDrafts,
} from '../savedDraft';

const message: Interrupted = {
    text: 'Read the local notes', privateChat: false, files: [],
    choices: {
        draftFolder: '/plans', draftDocumentIds: ['doc-one'], draftPermissionMode: 'ask',
        draftPermissionModeChosen: true, draftInternet: false, researchOn: true,
    },
};

afterEach(() => {
    vi.restoreAllMocks();
    clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    clearSavedDraft(chatDraftKey('first'));
    localStorage.clear();
});

describe('drafts used to rank previous chats', () => {
    it('keeps the session snapshot stable across new-chat edits and tracks moving the draft', () => {
        const key = chatDraftKey('first');
        const before = sessionDraftKeys();
        keepDraft(NEW_CHAT_DRAFT_KEY, 'A new request');
        expect(draftKeys().has(NEW_CHAT_DRAFT_KEY)).toBe(true);
        expect(sessionDraftKeys()).toBe(before);
        expect(before.has(NEW_CHAT_DRAFT_KEY)).toBe(false);
        keepDraft(key, 'Follow up');
        const withChat = sessionDraftKeys();
        expect(withChat).not.toBe(before);
        expect(withChat.has(key)).toBe(true);
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
        expect(sessionDraftKeys()).toBe(withChat);
        clearSavedDraft(key);
        expect(sessionDraftKeys().has(key)).toBe(false);
    });

    it('shares edit times across home and My work until an edit here or in another window', () => {
        const key = chatDraftKey('first');
        const marker = 'gaia:draft-edited:' + key;
        const stop = watchDraftKeys(vi.fn());
        try {
            keepDraft(key, 'Follow up');
            const read = () => draftEditTimes(sessionDraftKeys()).get(key);
            expect(read()).toBeUndefined();
            markDraftEdited(key);
            const get = vi.spyOn(Storage.prototype, 'getItem');
            const at = read();
            expect(at).toBeGreaterThan(0);
            get.mockClear();
            keepDraft(NEW_CHAT_DRAFT_KEY, 'Another thought');
            expect(read()).toBe(at);
            expect(get).not.toHaveBeenCalledWith(marker);
            const next = String(Number(at) + 60000);
            localStorage.setItem(marker, next);
            window.dispatchEvent(new StorageEvent('storage', { key: marker, oldValue: String(at), newValue: next }));
            expect(read()).toBe(Number(next));
            clearSavedDraft(key);
            expect(read()).toBeUndefined();
        } finally {
            stop();
        }
    });

    it('drops a visible edit time when the draft becomes private without changing its key', () => {
        const key = chatDraftKey('first');
        const changed = vi.fn();
        const stop = watchDraftKeys(changed);
        try {
            keepDraft(key, 'Follow up');
            markDraftEdited(key);
            const before = sessionDraftKeys();
            expect(draftEditTimes(before).has(key)).toBe(true);
            changed.mockClear();
            keepDraft(key, 'Follow up', true);
            expect(changed).toHaveBeenCalledOnce();
            expect(sessionDraftKeys()).not.toBe(before);
            expect(draftEditTimes(sessionDraftKeys()).has(key)).toBe(false);
            keepDraft(key, 'Private revision', true);
            expect(changed).toHaveBeenCalledOnce();
        } finally {
            stop();
        }
    });

    it('notices draft creation and removal in another window without repeating a search per edit', () => {
        const key = chatDraftKey('first');
        const storage = 'gaia:draft:' + key;
        const stop = watchDraftKeys(vi.fn());
        try {
            expect(sessionDraftKeys().has(key)).toBe(false);
            localStorage.setItem(storage, 'F');
            window.dispatchEvent(new StorageEvent('storage', { key: storage, newValue: 'F' }));
            const snapshot = sessionDraftKeys();
            expect(snapshot.has(key)).toBe(true);
            localStorage.setItem(storage, 'Follow up');
            window.dispatchEvent(new StorageEvent('storage', { key: storage, oldValue: 'F', newValue: 'Follow up' }));
            expect(sessionDraftKeys()).toBe(snapshot);
            localStorage.removeItem(storage);
            window.dispatchEvent(new StorageEvent('storage', { key: storage, oldValue: 'Follow up' }));
            expect(sessionDraftKeys().has(key)).toBe(false);
        } finally {
            stop();
        }
    });
});

describe('telling the desktop app to write a draft to disk', () => {
    const draftsChanged = vi.fn();
    beforeEach(() => {
        draftsChanged.mockClear();
        window.gaiaWindow = { titleBar: 'native', setColors: async () => true, draftsChanged };
    });
    afterEach(() => { delete window.gaiaWindow; });

    it('happens however the text was saved, and again when it is cleared', () => {
        keepDraft(chatDraftKey('first'), 'put back after a failed send');
        expect(draftsChanged).toHaveBeenCalledTimes(1);
        clearSavedDraft(chatDraftKey('first'));
        expect(draftsChanged).toHaveBeenCalledTimes(2);
    });

    it('covers a recovered message, its edits and its removal', () => {
        const item = keepInterrupted(message);
        expect(draftsChanged).toHaveBeenCalledTimes(1);
        editInterrupted(item);
        updateEditing('Read the notes twice');
        expect(draftsChanged).toHaveBeenCalledTimes(2);
        updateEditing('');
        expect(draftsChanged).toHaveBeenCalledTimes(3);
    });

    it('never puts private text on disk', () => {
        keepDraft(chatDraftKey('first'), 'private words', true);
        expect(JSON.stringify({ ...localStorage })).not.toContain('private words');
    });
});

describe('recovering a failed first message', () => {
    it('keeps each ordinary request and its options separate across restarts', () => {
        const a = keepInterrupted(message);
        const b = keepInterrupted({ ...message, text: 'Different task' });
        expect(a.saved).not.toBe(b.saved);
        expect(interruptedDrafts()).toContainEqual(a);
        expect(forgetInterrupted(a)).toBe(true);
        expect(interruptedDrafts()).toEqual([b]);
        expect(forgetInterrupted(b)).toBe(true);
        expect(interruptedDrafts()).toEqual([]);
    });

    it('keeps a restored draft and options together until explicitly cleared', () => {
        const item = keepInterrupted(message);
        editInterrupted(item);
        keepDraft(NEW_CHAT_DRAFT_KEY, 'Edited');
        expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe('Edited');
        expect(interruptedDrafts()).toEqual([{ ...item, text: 'Edited' }]);
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
        keepDraft(NEW_CHAT_DRAFT_KEY, 'Edited', true);
        expect(interruptedDrafts()).toEqual([]);
        expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe('Edited');
    });

    it('warns if a change of settings cannot be saved and retries with the next edit', () => {
        editInterrupted(keepInterrupted(message));
        const failure = vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
            throw new DOMException('Storage full', 'QuotaExceededError');
        });
        updateDraftChoices({ ...message.choices, draftFolder: '/new' });
        expect(hasUnsavedDrafts()).toBe(true);
        expect(interruptedDrafts()[0].choices.draftFolder).toBe('/plans');
        failure.mockRestore();
        keepDraft(NEW_CHAT_DRAFT_KEY, 'Edited');
        expect(interruptedDrafts()[0].choices.draftFolder).toBe('/new');
        expect(hasUnsavedDrafts()).toBe(false);
    });

    it('never serializes private words, page selections, tabs or uploads', () => {
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        for (const change of [{ privateChat: true }, { pane: {} }, { elements: [{}] }, { files: [{}] }]) {
            const kept = keepInterrupted({ ...message, ...change } as Interrupted);
            expect(kept.saved).toBeUndefined();
            expect(kept.text).toBe(message.text);
        }
        expect(writes).not.toHaveBeenCalled();
    });

    it('leaves malformed data untouched and never applies unexpected fields to state', () => {
        const a = keepInterrupted(message);
        const b = keepInterrupted(message);
        localStorage.setItem(a.saved!, '{"text":');
        const value = JSON.parse(localStorage.getItem(b.saved!)!);
        value.choices.sessions = ['bad'];
        localStorage.setItem(b.saved!, JSON.stringify(value));
        expect(interruptedDrafts()).toEqual([b]);
        expect(localStorage.getItem(a.saved!)).toBe('{"text":');
        value.choices.draftPermissionMode = 'not-a-mode';
        localStorage.setItem(b.saved!, JSON.stringify(value));
        expect(interruptedDrafts()).toEqual([]);
    });

    it.each([true, false])('keeps a moved follow-up in the right chat on quota failure (left %s)', (left) => {
        keepDraft(NEW_CHAT_DRAFT_KEY, 'earlier thought');
        const owner = left ? takeNewChatDraft() : undefined;
        if (left) keepDraft(NEW_CHAT_DRAFT_KEY, 'new draft');
        const listener = vi.fn();
        const off = watchUnsavedDrafts(listener);
        const writes = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
            throw new DOMException('Storage full', 'QuotaExceededError');
        });
        try {
            moveNewChatDraft('first', false, '', owner);
            expect(hasUnsavedDrafts()).toBe(true);
            expect(readDraft(chatDraftKey('first'))).toBe('earlier thought');
            expect(draftKeys().has(chatDraftKey('first'))).toBe(true);
            expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe(left ? 'new draft' : '');
            expect(keepInterrupted(message).saved).toBeUndefined();
            writes.mockRestore();
            keepDraft(chatDraftKey('first'), 'still here');
            expect(listener).toHaveBeenCalledTimes(2);
            expect(hasUnsavedDrafts()).toBe(false);
            expect(localStorage.getItem('gaia:draft:chat:first')).toBe('still here');
        } finally {
            off();
        }
    });
});
