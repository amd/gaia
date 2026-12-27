// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document pane's rules: when it opens by itself, who gets the right side, and what a turn's events do. */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
    beginDocumentTurn, followDocumentEvent, isDocumentPath, isDocumentPaneOpen, samePath, settleDocumentTurn, useArtifactStore,
} from '../artifactStore';
import { useChatStore } from '../chatStore';
import { useSessionPanelStore } from '../sessionPanelStore';
import * as documents from '../../services/artifactApi';
import type { StreamEvent } from '../../types';

vi.mock('../../services/artifactApi');

const CHAT = 'chat-1';
const PLAN = '/home/me/notes/plan.md';
const listDocuments = vi.mocked(documents.listDocuments);

const draft = (text: string, target = PLAN): StreamEvent => ({ type: 'draft', tool: 'write_file', text, target } as StreamEvent);
const result = (success = true, tool = 'write_file'): StreamEvent => ({ type: 'tool_result', tool, success } as StreamEvent);
const state = () => useArtifactStore.getState();
const flush = () => new Promise((done) => setTimeout(done, 0));

function narrow(matches: boolean): void {
    window.matchMedia = ((query: string) => ({ matches, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    narrow(false);
    useChatStore.setState({ currentSessionId: CHAT });
    useSessionPanelStore.getState().reload();
    state().reload();
    listDocuments.mockResolvedValue({ session_id: CHAT, items: [] });
});

describe('which files are documents', () => {
    it('takes Markdown and plain text, whatever the case, and nothing that can run', () => {
        expect(['a.md', 'A.MD', 'b.markdown', 'c.mdx', 'd.txt'].every(isDocumentPath)).toBe(true);
        expect(['a.py', 'b.html', 'c.md.exe', 'd', '', null, undefined].some(isDocumentPath)).toBe(false);
    });

    it('treats a Windows path as the same file across case and slashes', () => {
        expect(samePath('C:\\Users\\Me\\plan.md', 'c:/users/me/plan.md')).toBe(true);
        expect(samePath('/home/me/Plan.md', '/home/me/plan.md')).toBe(false);
    });
});

describe('opening by hand', () => {
    it('opens the document, remembers it, and takes the side from the session panel', () => {
        useSessionPanelStore.getState().setOpen(true);
        state().show(CHAT, PLAN);
        expect(state().chats[CHAT]).toEqual({ tabs: [PLAN], active: PLAN, open: true, closedByUser: false });
        expect(useSessionPanelStore.getState().open).toBe(false);
        state().reload();
        expect(isDocumentPaneOpen(CHAT)).toBe(true);
    });

    it('gives the side back when the session panel is opened', () => {
        state().show(CHAT, PLAN);
        useSessionPanelStore.getState().setOpen(true);
        expect(state().chats[CHAT].open).toBe(false);
        // Yielding is not the user closing it: GAIA may open it again.
        expect(state().chats[CHAT].closedByUser).toBe(false);
    });

    it('keeps a second document as a tab and closes tabs one at a time', () => {
        state().show(CHAT, PLAN);
        state().show(CHAT, '/home/me/notes/todo.md');
        expect(state().chats[CHAT].tabs).toHaveLength(2);
        state().closeTab(CHAT, '/home/me/notes/todo.md');
        expect(state().chats[CHAT]).toMatchObject({ tabs: [PLAN], active: PLAN, open: true });
        state().closeTab(CHAT, PLAN);
        expect(state().chats[CHAT]).toMatchObject({ tabs: [], active: null, open: false });
    });

    it('opens over the chat on a narrow window, and remembers nothing as open', () => {
        narrow(true);
        state().show(CHAT, PLAN);
        expect(state().overlayOpen).toBe(true);
        expect(state().chats[CHAT].open).toBe(false);
    });
});

describe('opening while GAIA writes', () => {
    it('opens on the first words of a document and shows them', () => {
        followDocumentEvent(CHAT, draft('# Plan\n\nFirst'));
        expect(isDocumentPaneOpen(CHAT)).toBe(true);
        expect(state().live[CHAT]).toEqual({ path: PLAN, text: '# Plan\n\nFirst', status: 'writing' });
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'writing' }]);
    });

    it('marks an appending draft, whose text is only the new part', () => {
        followDocumentEvent(CHAT, { ...draft('more lines'), append: true } as StreamEvent);
        expect(state().live[CHAT]).toEqual({ path: PLAN, text: 'more lines', status: 'writing', append: true });
        // The next draft is the whole part so far again, not a second copy of it.
        followDocumentEvent(CHAT, { ...draft('more lines, and more'), append: true } as StreamEvent);
        expect(state().live[CHAT]?.text).toBe('more lines, and more');
    });

    it('ignores a draft that names no document', () => {
        expect(followDocumentEvent(CHAT, { type: 'draft', tool: 'slide-decks/build_deck_from_markdown', text: '# Deck' } as StreamEvent)).toBe(true);
        followDocumentEvent(CHAT, draft('print(1)', '/home/me/build.py'));
        expect(state().live[CHAT]).toBeUndefined();
        expect(isDocumentPaneOpen(CHAT)).toBe(false);
    });

    it.each([
        ['the user closed the pane in this chat', () => { state().show(CHAT, PLAN); state().close(CHAT); }],
        ['the window is narrow', () => narrow(true)],
        ['another chat is on screen', () => useChatStore.setState({ currentSessionId: 'chat-2' })],
        ['the user opened the session panel', () => useSessionPanelStore.getState().setOpen(true)],
    ])('stays shut when %s, and still makes the card', (_why, arrange) => {
        arrange();
        followDocumentEvent(CHAT, draft('# Plan'));
        expect(isDocumentPaneOpen(CHAT)).toBe(false);
        expect(state().overlayOpen).toBe(false);
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'writing' }]);
    });

    it('takes the side from a session panel that opened by itself', () => {
        useSessionPanelStore.getState().autoOpen();
        followDocumentEvent(CHAT, draft('# Plan'));
        expect(isDocumentPaneOpen(CHAT)).toBe(true);
        expect(useSessionPanelStore.getState().open).toBe(false);
    });

    it('rebuilds the card but opens nothing when a running reply is re-attached', () => {
        followDocumentEvent(CHAT, draft('# Plan'), true);
        expect(isDocumentPaneOpen(CHAT)).toBe(false);
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'writing' }]);
    });

    it('puts a second document of the turn in a tab behind the first', () => {
        followDocumentEvent(CHAT, draft('# Plan'));
        followDocumentEvent(CHAT, result());
        followDocumentEvent(CHAT, draft('# Todo', '/home/me/notes/todo.md'));
        expect(state().chats[CHAT]).toMatchObject({ tabs: [PLAN, '/home/me/notes/todo.md'], active: PLAN });
    });
});

describe('when the write ends', () => {
    it('drops the draft for the file on disk once the tool succeeds', async () => {
        listDocuments.mockResolvedValue({ session_id: CHAT, items: [{ path: PLAN, name: 'plan.md', kind: 'markdown', message_id: null, change: null, created_at: null }] });
        followDocumentEvent(CHAT, draft('# Plan'));
        const before = state().refresh;
        followDocumentEvent(CHAT, result());
        expect(state().live[CHAT]).toBeUndefined();
        expect(state().refresh).toBeGreaterThan(before);
        await flush();
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'ready' }]);
    });

    it('marks the draft unfinished when the call fails or is declined', () => {
        followDocumentEvent(CHAT, draft('# Plan'));
        followDocumentEvent(CHAT, result(false));
        expect(state().live[CHAT]).toMatchObject({ status: 'stopped' });
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'stopped' }]);
        expect(listDocuments).not.toHaveBeenCalled();
    });

    it('marks the draft unfinished when the turn ends before the file is written', () => {
        followDocumentEvent(CHAT, draft('# Plan'));
        settleDocumentTurn(CHAT);
        expect(state().live[CHAT]).toMatchObject({ status: 'stopped', text: '# Plan' });
        expect(state().turn[CHAT]).toBeUndefined();
        beginDocumentTurn(CHAT);
        expect(state().live[CHAT]).toBeUndefined();
    });

    it('opens a document a tool wrote without streaming it, as the native agent does', async () => {
        listDocuments.mockResolvedValue({ session_id: CHAT, items: [{ path: PLAN, name: 'plan.md', kind: 'markdown', message_id: null, change: null, created_at: null }] });
        followDocumentEvent(CHAT, { type: 'tool_start', tool: 'edit_file' } as StreamEvent);
        // A relayed result does not name its tool.
        followDocumentEvent(CHAT, { type: 'tool_result', success: true } as StreamEvent);
        await flush();
        expect(isDocumentPaneOpen(CHAT)).toBe(true);
        expect(state().turn[CHAT]).toEqual([{ path: PLAN, status: 'ready' }]);
    });

    it('does not ask the server after a tool that writes nothing', () => {
        followDocumentEvent(CHAT, result(true, 'read_file'));
        expect(listDocuments).not.toHaveBeenCalled();
    });

    it('drops the tab when the tool wrote the file somewhere else than the draft said', async () => {
        const real = '/home/me/project/plan.md';
        listDocuments.mockResolvedValue({ session_id: CHAT, items: [{ path: real, name: 'plan.md', kind: 'markdown', message_id: null, change: null, created_at: null }] });
        followDocumentEvent(CHAT, draft('# Plan'));
        followDocumentEvent(CHAT, result());
        await flush();
        expect(state().chats[CHAT]).toEqual({ tabs: [real], active: real, open: true, closedByUser: false });
        expect(state().turn[CHAT]).toEqual([{ path: real, status: 'ready' }]);
    });

    it('keeps the drafted document open when the list does not show it yet', async () => {
        followDocumentEvent(CHAT, draft('# Plan'));
        followDocumentEvent(CHAT, result());
        await flush();
        expect(state().chats[CHAT]).toMatchObject({ tabs: [PLAN], active: PLAN, open: true });
    });

    it('leaves older answers\' documents alone', async () => {
        listDocuments.mockResolvedValue({ session_id: CHAT, items: [{ path: '/home/me/old.md', name: 'old.md', kind: 'markdown', message_id: 4, change: 'created', created_at: null }] });
        followDocumentEvent(CHAT, result(true, 'write_file'));
        await flush();
        expect(isDocumentPaneOpen(CHAT)).toBe(false);
        expect(state().turn[CHAT]).toBeUndefined();
    });
});
