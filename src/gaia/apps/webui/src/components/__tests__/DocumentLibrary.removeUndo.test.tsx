// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentLibrary, REMOVE_UNDO_MS } from '../DocumentLibrary';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { Document, HarnessView } from '../../types';
import { addDroppedFiles } from '../../utils/chatDocuments';
import { stripIsolates } from '../../i18n/registry';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => true) }));

const mockedApi = vi.mocked(api);

const NOTES: Document = {
    id: 'd1',
    filename: 'garden-notes.txt',
    filepath: '/tmp/garden-notes.txt',
    file_size: 7270,
    chunk_count: 7,
    indexed_at: new Date().toISOString(),
    last_accessed_at: null,
    sessions_using: 0,
    indexing_status: 'complete',
};

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getHarness.mockResolvedValue({ parts: { document_search: true } } as HarnessView);
    mockedApi.listDocuments.mockResolvedValue({ documents: [NOTES], total: 1, total_size_bytes: 7270, total_chunks: 7 });
    mockedApi.deleteDocument.mockResolvedValue(undefined as never);
    useChatStore.setState({ currentSessionId: null, sessions: [], documents: [], showDocLibrary: true, draftDocumentIds: [] });
});

afterEach(() => {
    vi.useRealTimers();
});

/** Lets the Undo window run out, then hands the clock back for the async checks. */
function waitOutUndo() {
    act(() => { vi.advanceTimersByTime(REMOVE_UNDO_MS); });
    vi.useRealTimers();
}

describe('removing a document', () => {
    it('hides the row, says the file is untouched and waits before deleting', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

        fireEvent.click(screen.getByRole('button', { name: 'Remove garden-notes.txt' }));

        expect(screen.getByRole('status')).toHaveTextContent('Removed garden-notes.txt from your library. The file on your PC is untouched.');
        expect(screen.queryByText('garden-notes.txt')).toBeNull();
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();

        waitOutUndo();

        await waitFor(() => expect(mockedApi.deleteDocument).toHaveBeenCalledWith('d1'));
        await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
    });

    it('keeps the failed-file count line while Undo shows, without the removed file', async () => {
        const second: Document = { ...NOTES, id: 'd2', filename: 'budget-memo.txt' };
        const broken: Document = { ...NOTES, id: 'd3', filename: 'broken.pdf', indexing_status: 'failed', error_kind: 'corrupted' };
        mockedApi.listDocuments.mockResolvedValue({ documents: [NOTES, second, broken], total: 3, total_size_bytes: 14540, total_chunks: 14 });
        const { container } = render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');
        expect(stripIsolates(container.querySelector('.doc-stats')?.textContent ?? '')).toContain('2 documents');

        fireEvent.click(screen.getByRole('button', { name: 'Remove garden-notes.txt' }));

        expect(screen.getByRole('button', { name: /Undo/ })).toBeInTheDocument();
        expect(stripIsolates(container.querySelector('.doc-stats')?.textContent ?? '')).toContain('1 document');
    });

    it('shows no count line when every document is readable', async () => {
        const { container } = render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');

        expect(container.querySelector('.doc-stats')).toBeNull();
    });

    it('replaces the last add\'s line rather than stacking under it', async () => {
        useChatStore.setState({
            currentSessionId: 's1',
            sessions: [{ id: 's1', title: 'Study guide', document_ids: [] } as never],
        });
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');
        fireEvent.click(screen.getByRole('button', { name: 'Add garden-notes.txt to “Study guide”' }));
        await screen.findByText(/Added garden-notes\.txt to/);

        fireEvent.click(screen.getByRole('button', { name: 'Remove garden-notes.txt' }));

        expect(screen.queryByText(/Added garden-notes\.txt to/)).toBeNull();
        expect(screen.getByText(/Removed garden-notes\.txt/)).toBeInTheDocument();
    });

    it('puts the row back on Undo and never deletes it', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

        fireEvent.click(screen.getByRole('button', { name: 'Remove garden-notes.txt' }));
        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        act(() => { vi.advanceTimersByTime(REMOVE_UNDO_MS * 2); });

        expect(screen.getByText('garden-notes.txt')).toBeInTheDocument();
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
    });

    it('still deletes when the library closes before Undo runs out', async () => {
        const { unmount } = render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');

        fireEvent.click(screen.getByRole('button', { name: 'Remove garden-notes.txt' }));
        unmount();

        await waitFor(() => expect(mockedApi.deleteDocument).toHaveBeenCalledWith('d1'));
    });
});

describe('adding a file during Remove', () => {
    function list(...documents: Document[]) {
        mockedApi.listDocuments.mockResolvedValue({
            documents, total: documents.length, total_size_bytes: 7270, total_chunks: 7,
        });
    }

    async function removeFirst(first: Document, ...others: Document[]) {
        list(first, ...others);
        const view = render(<DocumentLibrary />);
        await screen.findByText(first.filename);
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
        fireEvent.click(screen.getByRole('button', { name: 'Remove ' + first.filename }));
        expect(screen.queryByText(first.filename)).toBeNull();
        return view;
    }

    function holdUpload() {
        let finish!: (doc: Document) => void;
        mockedApi.uploadDocumentBlob.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
        return finish;
    }

    async function drop(name = NOTES.filename) {
        await act(async () => {
            fireEvent.drop(document.querySelector('.drop-zone')!, {
                dataTransfer: { files: [new File(['notes'], name)] },
            });
        });
    }

    it.each(['cancelled', 'failed', 'complete'] as const)('keeps a %s document dropped again', async (status) => {
        const { unmount } = await removeFirst({ ...NOTES, indexing_status: status });
        const added: Document = { ...NOTES, indexing_status: status === 'complete' ? 'complete' : 'indexing' };
        list(added);
        mockedApi.uploadDocumentBlob.mockResolvedValue(added);
        await drop();
        expect(screen.queryByRole('button', { name: /Undo/ })).toBeNull();
        expect(screen.getByText(NOTES.filename)).toBeInTheDocument();
        waitOutUndo();
        unmount();
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
        expect(useChatStore.getState().draftDocumentIds).toEqual([NOTES.id]);
    });

    it('keeps the same row even when adding by path fails to read it again', async () => {
        const failed: Document = { ...NOTES, indexing_status: 'failed', last_error: 'Cannot read' };
        await removeFirst(failed);
        mockedApi.uploadDocumentByPath.mockResolvedValue(failed);
        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: NOTES.filepath } });
        await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Add' })); });
        waitOutUndo();
        expect(mockedApi.uploadDocumentByPath).toHaveBeenCalledWith(NOTES.filepath);
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
        expect(screen.getByText(NOTES.filename)).toBeInTheDocument();
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
    });

    it('still removes the old row when a different document has the same name', async () => {
        await removeFirst(NOTES);
        const other = { ...NOTES, id: 'other' };
        mockedApi.uploadDocumentBlob.mockResolvedValue(other);
        list(other, NOTES);
        await drop();
        expect(screen.getByRole('button', { name: /Undo/ })).toBeInTheDocument();
        waitOutUndo();
        await waitFor(() => expect(mockedApi.deleteDocument).toHaveBeenCalledWith(NOTES.id));
        expect(useChatStore.getState().draftDocumentIds).toEqual(['other']);
    });

    it('keeps a renamed copy if its upload returns after Undo expires and the library closes', async () => {
        const { unmount } = await removeFirst(NOTES);
        const finish = holdUpload();
        await drop('renamed.txt');
        waitOutUndo();
        const expiredUndo = screen.queryByRole('button', { name: /Undo/ });
        unmount();
        await act(async () => { finish(NOTES); });
        expect(expiredUndo).toBeNull();
        expect(mockedApi.uploadDocumentBlob).toHaveBeenCalledTimes(1);
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
        expect(useChatStore.getState().draftDocumentIds).toEqual([NOTES.id]);
    });

    it('waits for every overlapping upload and preserves a newer removal', async () => {
        const second = { ...NOTES, id: 'second', filename: 'second.txt' };
        const third = { ...NOTES, id: 'third', filename: 'third.txt' };
        await removeFirst(NOTES, second);
        const finish = holdUpload();
        mockedApi.uploadDocumentBlob.mockResolvedValueOnce(third);
        await drop('renamed.txt');
        list(NOTES, second, third);
        await drop(third.filename);
        fireEvent.click(screen.getByRole('button', { name: 'Remove second.txt' }));
        await act(async () => { finish(NOTES); });
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: /Undo/ })).toBeInTheDocument();
        waitOutUndo();
        await waitFor(() => expect(mockedApi.deleteDocument).toHaveBeenCalledWith(second.id));
        expect(mockedApi.deleteDocument).toHaveBeenCalledTimes(1);
    });

    it('honors Undo while a different upload is still in flight', async () => {
        await removeFirst(NOTES);
        const other = { ...NOTES, id: 'other', filename: 'different.txt' };
        const finish = holdUpload();
        await drop(other.filename);
        fireEvent.click(screen.getByRole('button', { name: /Undo/ }));
        list(NOTES, other);
        await act(async () => { finish(other); });
        waitOutUndo();
        expect(mockedApi.deleteDocument).not.toHaveBeenCalled();
        expect(screen.getByText(NOTES.filename)).toBeInTheDocument();
    });

    it('commits a removal if an upload is rejected before returning a row', async () => {
        await removeFirst(NOTES);
        mockedApi.uploadDocumentBlob.mockRejectedValueOnce(new Error('File is empty'));
        await drop('empty.txt');
        waitOutUndo();
        await waitFor(() => expect(mockedApi.deleteDocument).toHaveBeenCalledWith(NOTES.id));
    });

    it('waits for a removal committed on close before accepting a chat drop', async () => {
        let deleted!: () => void;
        mockedApi.deleteDocument.mockReturnValueOnce(new Promise<void>((resolve) => { deleted = resolve; }));
        const { unmount } = await removeFirst(NOTES);
        unmount();
        const fresh = { ...NOTES, id: 'fresh' };
        mockedApi.uploadDocumentBlob.mockResolvedValueOnce(fresh);
        list(fresh);
        const upload = addDroppedFiles(null, [new File(['notes'], NOTES.filename)]);
        const uploadsBeforeDelete = mockedApi.uploadDocumentBlob.mock.calls.length;
        deleted();
        expect(await upload).toEqual([]);
        expect(uploadsBeforeDelete).toBe(0);
        expect(mockedApi.uploadDocumentBlob).toHaveBeenCalledTimes(1);
        expect(useChatStore.getState().documents).toEqual([fresh]);
    });

    it('waits for an already submitted deletion before uploading again', async () => {
        let deleted!: () => void;
        mockedApi.deleteDocument.mockReturnValueOnce(new Promise<void>((resolve) => { deleted = resolve; }));
        await removeFirst(NOTES);
        act(() => { vi.advanceTimersByTime(REMOVE_UNDO_MS); });
        const fresh = { ...NOTES, id: 'fresh' };
        mockedApi.uploadDocumentBlob.mockResolvedValueOnce(fresh);
        list(fresh);
        await drop();
        const uploadsBeforeDelete = mockedApi.uploadDocumentBlob.mock.calls.length;
        await act(async () => { deleted(); });
        expect(uploadsBeforeDelete).toBe(0);
        expect(mockedApi.uploadDocumentBlob).toHaveBeenCalledTimes(1);
        expect(useChatStore.getState().draftDocumentIds).toEqual([fresh.id]);
    });
});
