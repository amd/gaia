// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document pane: it shows the file, saves the user's edits, and never saves over a version they have not seen. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ArtifactPane, AUTOSAVE_MS, CHANGED_MS } from '../ArtifactPane';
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
    fireEvent.click(screen.getByRole('button', { name: 'Source' }));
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
        expect((screen.getByRole('button', { name: 'Source' }) as HTMLButtonElement).disabled).toBe(true);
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
        expect((screen.getByRole('button', { name: 'Source' }) as HTMLButtonElement).disabled).toBe(true);
    });

    it('streams a document GAIA is writing, before the file exists, and never as saved', async () => {
        read.mockRejectedValue(refusal(404, 'not_in_chat'));
        render(<ArtifactPane />);
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '# Plan\n\nWriting no', target: PLAN } as StreamEvent); });
        expect(await screen.findByRole('heading', { name: 'Plan' })).toBeTruthy();
        expect(screen.getByText('GAIA is writing')).toBeTruthy();
        expect(screen.queryByText('Saved')).toBeNull();
        expect((screen.getByRole('button', { name: 'Source' }) as HTMLButtonElement).disabled).toBe(true);
        expect(screen.getByText('GAIA is writing plan.md')).toBeTruthy();
        expect(read).not.toHaveBeenCalled();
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
        fireEvent.click(screen.getByRole('button', { name: 'Source' }));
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

describe('ArtifactPane: editing in the preview', () => {
    const DOC = '# Plan\n\nSaturday in Belém.\n\n- LX Factory\n- Sunset at Graça\n';
    const block = () => screen.getByRole('textbox', { name: 'Edit this part of plan.md' }) as HTMLTextAreaElement;

    beforeEach(() => read.mockResolvedValue(content({ content: DOC })));

    it('turns the paragraph that was selected into its source, and leaves the rest rendered', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        expect(block().value).toBe('Saturday in Belém.');
        expect(screen.getByRole('heading', { name: 'Plan' })).toBeTruthy();
        expect(screen.getByText('LX Factory')).toBeTruthy();
    });

    it('saves the whole file with only that block changed', async () => {
        await openPlan();
        vi.useFakeTimers();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        fireEvent.change(block(), { target: { value: 'Saturday in Belém, early.' } });
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nSaturday in Belém, early.\n\n- LX Factory\n- Sunset at Graça\n', 'v1');
    });

    it('keeps the block open while a blank line is typed into it', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        fireEvent.change(block(), { target: { value: 'Saturday in Belém.\n\nThen Alfama.' } });
        expect(block().value).toBe('Saturday in Belém.\n\nThen Alfama.');
        fireEvent.blur(block());
        expect(screen.getByText('Then Alfama.')).toBeTruthy();
        expect(screen.queryByRole('textbox')).toBeNull();
    });

    it('opens a whole list as one block and a heading as its own', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('LX Factory'));
        expect(block().value).toBe('- LX Factory\n- Sunset at Graça');
        fireEvent.keyDown(block(), { key: 'Escape' });
        fireEvent.click(screen.getByRole('heading', { name: 'Plan' }));
        expect(block().value).toBe('# Plan');
    });

    it('adds new text at the end as a paragraph of its own', async () => {
        await openPlan();
        vi.useFakeTimers();
        fireEvent.click(screen.getByRole('button', { name: 'Add text' }));
        fireEvent.change(block(), { target: { value: 'Monday: Sintra.' } });
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, `${DOC}\nMonday: Sintra.`, 'v1');
    });

    it('does not open a block when a link in it is followed', async () => {
        read.mockResolvedValue(content({ content: 'See [the site](https://example.com) first.\n' }));
        render(<ArtifactPane />);
        act(() => useArtifactStore.getState().show(CHAT, PLAN));
        fireEvent.click(await screen.findByRole('link', { name: 'the site' }));
        expect(screen.queryByRole('textbox')).toBeNull();
    });

    it('offers no editing in the preview for a file that can only be read', async () => {
        read.mockResolvedValue(content({ content: DOC, read_only_reason: 'encoding' }));
        await openPlan();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        expect(screen.queryByRole('textbox')).toBeNull();
        expect(screen.queryByRole('button', { name: 'Add text' })).toBeNull();
    });

    it('keeps the block being typed in open when GAIA adds text above it', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('LX Factory'));
        fireEvent.change(block(), { target: { value: '- LX Factory, 10am\n- Sunset at Graça' } });
        block().setSelectionRange(18, 18);
        read.mockResolvedValue(content({ content: '# Plan\n\nTwo days.\n\nSaturday in Belém.\n\n- LX Factory\n- Sunset at Graça\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 60 }));
        expect(await screen.findByText('Two days.')).toBeTruthy();
        expect(block().value).toBe('- LX Factory, 10am\n- Sunset at Graça');
        expect(block().selectionStart).toBe(18);
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('keeps an opened block on the same text when GAIA adds text above it before anything is typed', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('LX Factory'));
        read.mockResolvedValue(content({ content: '# Plan\n\nTwo days.\n\nSaturday in Belém.\n\n- LX Factory\n- Sunset at Graça\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 60 }));
        expect(await screen.findByText('Two days.')).toBeTruthy();
        expect(block().value).toBe('- LX Factory\n- Sunset at Graça');
        vi.useFakeTimers();
        fireEvent.change(block(), { target: { value: '- LX Factory, 10am\n- Sunset at Graça' } });
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(save).toHaveBeenCalledWith(CHAT, PLAN, '# Plan\n\nTwo days.\n\nSaturday in Belém.\n\n- LX Factory, 10am\n- Sunset at Graça\n', 'v9');
    });

    it('closes an opened block that GAIA removed', async () => {
        await openPlan();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        read.mockResolvedValue(content({ content: '# Plan\n\n- LX Factory\n- Sunset at Graça\n', version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 40 }));
        await waitFor(() => expect(screen.queryByText('Saturday in Belém.')).toBeNull());
        expect(screen.queryByRole('textbox')).toBeNull();
    });

    it('marks what GAIA changed for a moment after the change lands', async () => {
        await openPlan();
        vi.useFakeTimers();
        read.mockResolvedValue(content({ content: `${DOC}\nMonday: Sintra by train.\n`, version: 'v9' }));
        act(() => push({ type: 'changed', version: 'v9', size: 90 }));
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        const added = screen.getByText('Monday: Sintra by train.').closest('.dp-block') as HTMLElement;
        expect(added.className).toContain('is-changed');
        expect((screen.getByText('Saturday in Belém.').closest('.dp-block') as HTMLElement).className).not.toContain('is-changed');
        await act(async () => { await vi.advanceTimersByTimeAsync(CHANGED_MS + 10); });
        expect((screen.getByText('Monday: Sintra by train.').closest('.dp-block') as HTMLElement).className).not.toContain('is-changed');
    });

    it('does not mark the user\'s own saved edit as a change', async () => {
        await openPlan();
        vi.useFakeTimers();
        fireEvent.click(screen.getByText('Saturday in Belém.'));
        fireEvent.change(block(), { target: { value: 'Saturday in Belém, early.' } });
        fireEvent.blur(block());
        await act(async () => { await vi.advanceTimersByTimeAsync(AUTOSAVE_MS + 10); });
        expect(document.querySelector('.dp-block.is-changed')).toBeNull();
    });

    it('shows where GAIA is editing while its edit runs, and that it is reading', async () => {
        await openPlan();
        act(() => { followDocumentEvent(CHAT, { type: 'tool_args', tool: 'read_file', args: { file_path: PLAN } } as unknown as StreamEvent); });
        expect(screen.getByText('GAIA is reading this')).toBeTruthy();
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'read_file', success: true } as StreamEvent); });
        expect(screen.queryByText('GAIA is reading this')).toBeNull();

        act(() => { followDocumentEvent(CHAT, { type: 'tool_args', tool: 'edit_file', args: { file_path: 'notes/plan.md', old_content: '- LX Factory\n', new_content: '- LX Factory, 10am\n' } } as unknown as StreamEvent); });
        const list = screen.getByText('LX Factory').closest('.dp-block') as HTMLElement;
        expect(list.className).toContain('is-working');
        expect(list.textContent).toContain('GAIA is editing here');
        expect((screen.getByText('Saturday in Belém.').closest('.dp-block') as HTMLElement).className).not.toContain('is-working');
        act(() => { followDocumentEvent(CHAT, { type: 'tool_result', tool: 'edit_file', success: true } as StreamEvent); });
        expect(document.querySelector('.dp-block.is-working')).toBeNull();
    });

    it('says nothing about a file tool working on some other document', async () => {
        await openPlan();
        act(() => { followDocumentEvent(CHAT, { type: 'tool_args', tool: 'edit_file', args: { file_path: '/home/me/notes/other.md', old_content: '- LX Factory' } } as unknown as StreamEvent); });
        expect(document.querySelector('.dp-block.is-working')).toBeNull();
        expect(screen.queryByText('GAIA is editing here')).toBeNull();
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
