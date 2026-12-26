// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document pane: it shows the file, saves the user's edits, and never saves over a version they have not seen. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ArtifactPane, AUTOSAVE_MS } from '../ArtifactPane';
import { DocumentCards } from '../DocumentCards';
import { beginDocumentTurn, followDocumentEvent, leaveDocumentTurn, settleDocumentTurn, useArtifactStore } from '../../../stores/artifactStore';
import { useChatStore } from '../../../stores/chatStore';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import { stripIsolates, translate } from '../../../i18n/registry';
import * as documents from '../../../services/artifactApi';
import { ApiError } from '../../../services/api';
import type { DocumentContent, DocumentEvent } from '../../../types/artifact';
import type { StreamEvent } from '../../../types';

vi.mock('../../../services/artifactApi');

const CHAT = 'chat-1';
const PLAN = '/home/me/notes/plan.md';
const read = vi.mocked(documents.readDocument);
const save = vi.mocked(documents.saveDocument);
const watch = vi.mocked(documents.watchDocument);

let push: (event: DocumentEvent) => void = () => undefined;

const content = (over: Partial<DocumentContent> = {}): DocumentContent => ({
    path: PLAN, name: 'plan.md', kind: 'markdown', content: '# Plan\n\nFirst draft.\n', version: 'v1', size: 21, modified: 0, read_only_reason: null, ...over,
});

const refusal = (status: number, reason: string, body: Record<string, unknown> = {}) =>
    new ApiError(reason, status, reason, reason, [], { status: reason, ...body });

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    useChatStore.setState({ currentSessionId: CHAT, isStreaming: false });
    act(() => useChatStore.getState().setLocale('en'));
    useSessionPanelStore.getState().reload();
    useArtifactStore.getState().reload();
    read.mockResolvedValue(content());
    vi.mocked(documents.listDocuments).mockResolvedValue({ session_id: CHAT, items: [] });
    save.mockResolvedValue({ path: PLAN, version: 'v2', size: 30, modified: 1 });
    watch.mockImplementation((_chat, _path, onEvent) => { push = onEvent; return () => undefined; });
});

afterEach(() => vi.useRealTimers());

async function openPlan() {
    const watchesBefore = watch.mock.calls.length;
    render(<ArtifactPane />);
    act(() => useArtifactStore.getState().show(CHAT, PLAN));
    await screen.findByRole('heading', { name: 'Plan' });
    // The watcher subscribes in an effect once the document is ready. A push
    // before it does would reach the previous test's callback instead.
    await waitFor(() => expect(watch.mock.calls.length).toBeGreaterThan(watchesBefore));
}

async function edit(text: string) {
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Edit plan.md' }), { target: { value: text } });
}

describe('ArtifactPane', () => {
    it('shows nothing until a document is opened, then renders it', async () => {
        const { container } = render(<ArtifactPane />);
        expect(container.querySelector('.document-pane')).toBeNull();
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        expect(await screen.findByRole('heading', { name: 'Plan' })).toBeTruthy();
        expect(screen.getByRole('complementary', { name: 'Document' })).toBeTruthy();
        expect(screen.getByRole('button', { name: 'plan.md' }).getAttribute('aria-current')).toBe('true');
        expect(read).toHaveBeenCalledWith(CHAT, PLAN);
    });

    it('saves an edit by itself once typing pauses, naming the version it started from', async () => {
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        expect(screen.getByText('Unsaved changes')).toBeTruthy();
        expect(save).not.toHaveBeenCalled();
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v1');
        expect(screen.getByText('Saved')).toBeTruthy();
    });

    it('reloads without asking when the file changes and nothing is unsaved', async () => {
        await openPlan();
        read.mockResolvedValue(content({ content: '# Plan\n\nGAIA rewrote this.\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 30 }));
        expect(await screen.findByText('GAIA rewrote this.')).toBeTruthy();
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('asks before anything when the file changes under unsaved edits, and saves nothing meanwhile', async () => {
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        // The same line changed on disk.
        read.mockResolvedValue(content({ content: '# Plan\n\nGAIA rewrote this.\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 30 }));
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS * 3); });
        expect(save).not.toHaveBeenCalled();
        expect(screen.getByRole('alert').textContent).toContain('This file changed on disk while you were editing.');

        fireEvent.click(screen.getByRole('button', { name: 'Keep mine' }));
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v9');
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('drops the edit for the file on disk when the user takes the new version', async () => {
        await openPlan();
        await edit('# Plan\n\nMine.\n');
        read.mockResolvedValue(content({ content: '# Plan\n\nTheirs.\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 30 }));
        fireEvent.click(await screen.findByRole('button', { name: 'Use the new version' }));
        await waitFor(() => expect((screen.getByRole('textbox', { name: 'Edit plan.md' }) as HTMLTextAreaElement).value).toBe('# Plan\n\nTheirs.\n'));
        expect(save).not.toHaveBeenCalled();
    });

    it('treats a conflict the server reports the same way', async () => {
        save.mockRejectedValueOnce(refusal(409, 'conflict', { version: 'v7' }));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(screen.getByRole('alert').textContent).toContain('This file changed on disk');
        fireEvent.click(screen.getByRole('button', { name: 'Keep mine' }));
        expect(save).toHaveBeenLastCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v7');
    });

    it('saves an edit while GAIA is working: the document is shared', async () => {
        await openPlan();
        vi.useFakeTimers();
        act(() => useChatStore.setState({ isStreaming: true }));
        await edit('# Plan\n\nMine.\n');
        expect((screen.getByRole('textbox', { name: 'Edit plan.md' }) as HTMLTextAreaElement).readOnly).toBe(false);
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v1');
        expect(screen.getByText('Saved')).toBeTruthy();
    });

    it('saves what was typed the moment a message is sent, so GAIA starts from it', async () => {
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        expect(save).not.toHaveBeenCalled();
        act(() => beginDocumentTurn(CHAT));
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v1');
    });

    it('says why a save failed and offers it again', async () => {
        save.mockRejectedValueOnce(refusal(423, 'locked'));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(screen.getByRole('alert').textContent).toContain('another app has this file open');
        expect(screen.getByText('Not saved')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Save again' }));
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(save).toHaveBeenCalledTimes(2);
        expect(screen.getByText('Saved')).toBeTruthy();
    });

    it('shows a file it may not save, with Edit off and the reason', async () => {
        read.mockResolvedValue(content({ read_only_reason: 'encoding' }));
        await openPlan();
        expect((screen.getByRole('button', { name: 'Edit' }) as HTMLButtonElement).disabled).toBe(true);
        expect(screen.getByText(/isn't saved as UTF-8/)).toBeTruthy();
    });

    it('says why a document can\'t be opened and tries again on request', async () => {
        read.mockRejectedValueOnce(refusal(404, 'gone'));
        render(<ArtifactPane />);
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        expect((await screen.findByRole('alert')).textContent).toContain('This file is no longer on disk.');
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('heading', { name: 'Plan' })).toBeTruthy();
    });

    it.each([
        ['unreadable', 'docPane.error.unreadable'],
        ['bad_path', 'docPane.error.badPath'],
    ] as const)('translates the %s refusal instead of showing the server English', async (reason, key) => {
        act(() => useChatStore.getState().setLocale('ar'));
        read.mockRejectedValueOnce(refusal(400, reason));
        render(<ArtifactPane />);
        act(() => useArtifactStore.getState().show(CHAT, PLAN));

        const text = stripIsolates((await screen.findByRole('alert')).textContent ?? '');
        expect(text).toContain(stripIsolates(translate('ar', key)));
        expect(text).not.toContain('docPane.error.other');
    });

    it('gives a failed save its own translated message', async () => {
        save.mockRejectedValueOnce(refusal(500, 'save_failed'));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        act(() => useChatStore.getState().setLocale('ar'));
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });

        const text = stripIsolates(screen.getByRole('alert').textContent ?? '');
        expect(text).toContain(stripIsolates(translate('ar', 'docPane.error.saveFailed')));
        expect(text).not.toContain('Couldn\'t open this document');
    });

    it('keeps the last text on screen when the file is deleted', async () => {
        await openPlan();
        act(() => push({ type: 'deleted' }));
        expect(screen.getByText('Deleted')).toBeTruthy();
        expect(screen.getByRole('heading', { name: 'Plan' })).toBeTruthy();
        expect((screen.getByRole('button', { name: 'Edit' }) as HTMLButtonElement).disabled).toBe(true);
    });

    it('streams a document GAIA is writing, before the file exists, and never as saved', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nWriting no', target: PLAN } as StreamEvent); });
        expect(await screen.findByRole('heading', { name: 'Plan' })).toBeTruthy();
        expect(screen.getByText('GAIA is writing')).toBeTruthy();
        expect(screen.queryByText('Saved')).toBeNull();
        expect((screen.getByRole('button', { name: 'Edit' }) as HTMLButtonElement).disabled).toBe(true);
        expect(screen.getByText('GAIA is writing plan.md')).toBeTruthy();
        expect(read).not.toHaveBeenCalled();
    });

    it('says an appending draft is being added to the end, not that the file is rewritten', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: 'more lines', target: PLAN, append: true } as StreamEvent); });
        expect(await screen.findByText('Adding to the end of the file')).toBeTruthy();
        expect(screen.queryByText('GAIA is writing')).toBeNull();
        expect(screen.getByText('more lines')).toBeTruthy();
    });

    it('does not read a live draft the server says is not there yet', async () => {
        // #10068/#10067: while GAIA writes the file it is not on disk yet, so
        // the pane must not read it at all, and never once per 404.
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nWriting no', target: PLAN } as StreamEvent); });
        await screen.findByRole('heading', { name: 'Plan' });
        await act(async () => { await Promise.resolve(); });
        expect(read).not.toHaveBeenCalled();
    });

    it('gives up after one 404 instead of reading the document again', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
        await act(async () => { await Promise.resolve(); });
        expect(read).toHaveBeenCalledTimes(1);
    });

    it('marks a draft the turn never finished, instead of showing it as a document', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nHalf', target: PLAN } as StreamEvent); });
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'write_file', success: false } as StreamEvent); });
        expect(await screen.findByText('Not finished')).toBeTruthy();
        expect(screen.getByText(/stopped before it finished this document/)).toBeTruthy();
        expect(screen.getByText('Half')).toBeTruthy();
    });

    it('says a draft the user declined was declined, not stopped', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nAll of it', target: PLAN } as StreamEvent); });
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'write_file', success: false, status: 'denied' } as StreamEvent); });
        expect(await screen.findByText('Declined')).toBeTruthy();
        expect(screen.getByText('You declined this write, so the file was not saved.')).toBeTruthy();
        expect(screen.getByText('All of it')).toBeTruthy();
        expect(screen.queryByText(/stopped before it finished/)).toBeNull();
    });

    it('scrolls the tab of a newly opened file into view', async () => {
        await openPlan();
        const scrolled = vi.mocked(HTMLElement.prototype.scrollIntoView);
        scrolled.mockClear();
        act(() => useArtifactStore.getState().show(CHAT, '/home/me/notes/budget.md'));
        const tab = screen.getByRole('button', { name: 'budget.md' }).closest('.dp-tab');
        await waitFor(() => expect(scrolled.mock.contexts).toContain(tab));
    });

    it('closes for good in this chat when the user closes it', async () => {
        await openPlan();
        fireEvent.click(screen.getByRole('button', { name: 'Close document' }));
        expect(screen.queryByRole('complementary')).toBeNull();
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Again', target: PLAN } as StreamEvent); });
        expect(screen.queryByRole('complementary')).toBeNull();
    });
});

describe('ArtifactPane: an edit and a change to the file never overwrite each other', () => {
    const editor = () => screen.getByRole('textbox', { name: 'Edit plan.md' }) as HTMLTextAreaElement;
    const bumpRefresh = () => act(() => useArtifactStore.setState((s) => ({ refresh: s.refresh + 1 })));

    it('keeps both when GAIA and the user changed different lines, and saves the result', async () => {
        read.mockResolvedValue(content({ content: '# Plan\n\nSaturday.\n\nSunday.\n', version: 'v1' }));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nSaturday, early.\n\nSunday.\n');
        const box = editor();
        box.setSelectionRange(24, 24);
        // GAIA's tool adds a section at the end while the user is still typing.
        read.mockResolvedValue(content({ content: '# Plan\n\nSaturday.\n\nSunday.\n\nMonday.\n', version: 'v9' }));
        bumpRefresh();
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(screen.queryByRole('alert')).toBeNull();
        expect(editor().value).toBe('# Plan\n\nSaturday, early.\n\nSunday.\n\nMonday.\n');
        expect(editor().selectionStart).toBe(24);
        expect(screen.getByText('Merged with the newer version')).toBeTruthy();
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nSaturday, early.\n\nSunday.\n\nMonday.\n', 'v9');
    });

    it('moves the caret with the text when GAIA adds lines above it', async () => {
        read.mockResolvedValue(content({ content: '# Plan\n\nSunday.\n', version: 'v1' }));
        await openPlan();
        await edit('# Plan\n\nSunday, late.\n');
        editor().setSelectionRange(21, 21);
        read.mockResolvedValue(content({ content: '# Plan\n\nSaturday.\n\nSunday.\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 30 }));
        await waitFor(() => expect(editor().value).toBe('# Plan\n\nSaturday.\n\nSunday, late.\n'));
        expect(editor().value.slice(0, editor().selectionStart)).toBe('# Plan\n\nSaturday.\n\nSunday, late.');
    });

    it('asks, instead of saving over it, when GAIA rewrote the very lines the user is typing in', async () => {
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        read.mockResolvedValue(content({ content: '# Plan\n\nGAIA rewrote this.\n', version: 'v9' }));
        bumpRefresh();
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS * 3); });
        expect(save).not.toHaveBeenCalled();
        expect(screen.getByRole('alert').textContent).toContain('This file changed on disk while you were editing.');
        expect(editor().value).toBe('# Plan\n\nMine.\n');
    });

    it('does not mistake its own save for a change on disk', async () => {
        let land!: (saved: { path: string; version: string; size: number; modified: number }) => void;
        save.mockImplementationOnce(() => new Promise((resolve) => { land = resolve; }));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        // The watcher sees the write before the save request answers.
        act(() => push({ type: 'changed', version: 'v2', size: 30 }));
        expect(screen.queryByRole('alert')).toBeNull();
        await act(async () => { land({ path: PLAN, version: 'v2', size: 30, modified: 1 }); await vi.advanceTimersByTimeAsync(0); });
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.getByText('Saved')).toBeTruthy();
        expect(read).toHaveBeenCalledTimes(1);
    });

    it('keeps a real change that landed while a save was in flight', async () => {
        let land!: (saved: { path: string; version: string; size: number; modified: number }) => void;
        save.mockImplementationOnce(() => new Promise((resolve) => { land = resolve; }));
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        fireEvent.change(editor(), { target: { value: '# Plan\n\nMine, and more.\n' } });
        act(() => push({ type: 'changed', version: 'v-other', size: 40 }));
        read.mockResolvedValue(content({ content: '# Plan\n\nSomeone else.\n', version: 'v-other' }));
        await act(async () => { land({ path: PLAN, version: 'v2', size: 30, modified: 1 }); await vi.advanceTimersByTimeAsync(AUTOSAVE_MS * 3); });
        expect(screen.getByRole('alert').textContent).toContain('This file changed on disk');
        expect(save).toHaveBeenCalledTimes(1);
    });

    it('runs one save at a time, and bases the next on the one before', async () => {
        let land!: (saved: { path: string; version: string; size: number; modified: number }) => void;
        save.mockImplementationOnce(() => new Promise((resolve) => { land = resolve; }));
        save.mockResolvedValueOnce({ path: PLAN, version: 'v3', size: 40, modified: 2 });
        await openPlan();
        vi.useFakeTimers();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        fireEvent.change(editor(), { target: { value: '# Plan\n\nMine, and more.\n' } });
        fireEvent.keyDown(editor(), { key: 's', ctrlKey: true });
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledTimes(1);
        await act(async () => { land({ path: PLAN, version: 'v2', size: 30, modified: 1 }); await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledTimes(2);
        expect(save).toHaveBeenLastCalledWith(CHAT, PLAN, '# Plan\n\nMine, and more.\n', 'v2');
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('saves text typed a moment before the document is closed', async () => {
        await openPlan();
        await edit('# Plan\n\nMine.\n');
        fireEvent.click(screen.getByRole('button', { name: 'Close document' }));
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nMine.\n', 'v1');
    });

    it('keeps text it could not save when the document is closed, and shows it again on reopening', async () => {
        save.mockRejectedValueOnce(refusal(423, 'locked'));
        await openPlan();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Close document' })); });
        expect(save).toHaveBeenCalledTimes(1);
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        await screen.findByRole('heading', { name: 'Plan' });
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        expect(editor().value).toBe('# Plan\n\nMine.\n');
        expect(screen.getByText('Unsaved changes')).toBeTruthy();
    });

    it('asks first when the file changed while unsaved text was off screen', async () => {
        save.mockRejectedValueOnce(refusal(423, 'locked'));
        await openPlan();
        await edit('# Plan\n\nMine.\n');
        await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Close document' })); });
        read.mockResolvedValue(content({ content: '# Plan\n\nTheirs.\n', version: 'v9' }));
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        expect((await screen.findByRole('alert')).textContent).toContain('This file changed on disk');
        expect(save).toHaveBeenCalledTimes(1);
    });

    it('goes from the streamed draft to the file without flashing an error', async () => {
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nWriting', target: PLAN } as StreamEvent); });
        await screen.findByText('GAIA is writing');
        expect(read).not.toHaveBeenCalled();
        let landRead!: (doc: DocumentContent) => void;
        read.mockImplementationOnce(() => new Promise((resolve) => { landRead = resolve; }));
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'write_file', success: true } as StreamEvent); });
        expect(screen.queryByRole('alert')).toBeNull();
        // The list of the turn's documents lands and asks for a second read while the first is out.
        await act(async () => { await Promise.resolve(); });
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.getByRole('complementary', { name: 'Document' })).toBeTruthy();
        await act(async () => { landRead(content()); });
        expect(await screen.findByText('First draft.')).toBeTruthy();
    });

    it('does not call a document unfinished because the user looked at another chat', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan', target: PLAN } as StreamEvent); });
        act(() => leaveDocumentTurn(CHAT));
        expect(useArtifactStore.getState().live[CHAT]).toBeUndefined();
        expect(screen.queryByText('Not finished')).toBeNull();
        // Stopping the turn is what makes it unfinished.
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan', target: PLAN } as StreamEvent); });
        act(() => settleDocumentTurn(CHAT));
        expect(await screen.findByText('Not finished')).toBeTruthy();
    });
});

describe('DocumentCards', () => {
    it('makes a card for each document an answer wrote, and none for other files', () => {
        render(<DocumentCards files={[PLAN, '/home/me/build.py', '/home/me/notes.txt']} />);
        expect(screen.getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(['Open plan.md', 'Open notes.txt']);
    });

    it('opens the document beside the chat and marks the card as the one shown', () => {
        render(<DocumentCards files={[PLAN]} />);
        const card = screen.getByRole('button', { name: 'Open plan.md' });
        fireEvent.click(card);
        expect(useArtifactStore.getState().chats[CHAT]).toMatchObject({ active: PLAN, open: true });
        expect(card.getAttribute('aria-current')).toBe('true');
    });

    it('follows the running turn: writing, then ready, or stopped with nothing to open', () => {
        render(<DocumentCards live />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan', target: PLAN } as StreamEvent); });
        expect(screen.getByRole('button', { name: 'Open plan.md' }).textContent).toContain('Writing…');
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'write_file', success: false } as StreamEvent); });
        const card = screen.getByRole('button', { name: 'Open plan.md' }) as HTMLButtonElement;
        expect(card.textContent).toContain('Stopped before it finished');
        expect(card.disabled).toBe(true);
    });

    // gaiapy puts the outcome on the event; a relayed gaiacpp result may carry it only in its data.
    it.each([
        ['gaiapy', { type: 'tool_result', tool: 'write_file', success: false, status: 'denied', summary: 'Declined by user' }],
        ['gaiacpp', { type: 'tool_result', tool: 'write_file', success: false, summary: 'Declined by user', data: { status: 'denied', summary: 'Declined by user' } }],
    ])('says the user declined a write, never that it stopped (%s)', (_harness, declined) => {
        render(<DocumentCards live />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan', target: PLAN } as StreamEvent); });
        act(() => { followDocumentEvent(CHAT, declined as StreamEvent); });
        const card = screen.getByRole('button', { name: 'Open plan.md' }) as HTMLButtonElement;
        expect(card.textContent).toContain('You declined this write');
        expect(card.textContent).not.toContain('Stopped');
        expect(card.disabled).toBe(true);
        act(() => { settleDocumentTurn(CHAT); });
        expect(useArtifactStore.getState().live[CHAT]).toMatchObject({ status: 'declined' });
    });

    it('still calls a write stopped when its prompt timed out, not declined', () => {
        render(<DocumentCards live />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan', target: PLAN } as StreamEvent); });
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'write_file', success: false, status: 'denied', timed_out: true } as StreamEvent); });
        expect(screen.getByRole('button', { name: 'Open plan.md' }).textContent).toContain('Stopped before it finished');
    });
});
