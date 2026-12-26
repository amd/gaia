// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentLibrary, REMOVE_UNDO_MS } from '../DocumentLibrary';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { Document, HarnessView } from '../../types';
import { LOCALES, stripIsolates, translate } from '../../i18n/registry';
import { ARABIC_MONTH, ENGLISH_MONTH, resetUiLocale, setUiLocale } from '../../test/dates';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const FAILED_DOC: Document = {
    id: 'doc-fail-1',
    filename: 'broken.pdf',
    filepath: '/tmp/broken.pdf',
    file_size: 1024,
    chunk_count: 0,
    indexed_at: new Date().toISOString(),
    last_accessed_at: null,
    sessions_using: 0,
    indexing_status: 'failed',
    last_error: 'RAG pipeline timed out',
};

const COMPLETE_DOC: Document = {
    id: 'doc-ok-1',
    filename: 'good.pdf',
    filepath: '/tmp/good.pdf',
    file_size: 2048,
    chunk_count: 5,
    indexed_at: new Date().toISOString(),
    last_accessed_at: null,
    sessions_using: 0,
    indexing_status: 'complete',
};

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getHarness.mockResolvedValue({ parts: { document_search: true } } as HarnessView);

    mockedApi.listDocuments.mockResolvedValue({
        documents: [FAILED_DOC],
        total: 1,
        total_size_bytes: 1024,
        total_chunks: 0,
    });
    mockedApi.reindexDocument.mockResolvedValue({ ...FAILED_DOC, indexing_status: 'complete', last_error: null, chunk_count: 3 });

    useChatStore.setState({
        currentSessionId: null,
        sessions: [],
        showDocLibrary: true,
        draftDocumentIds: [],
    });
});

it('closes on Escape', async () => {
    render(<DocumentLibrary />);
    await screen.findByText('broken.pdf');

    fireEvent.keyDown(document, { key: 'Escape' });

    expect(useChatStore.getState().showDocLibrary).toBe(false);
});

/** A focused button outside the dialog, standing in for the control that opened it. */
function focusTrigger(): HTMLButtonElement {
    const trigger = document.createElement('button');
    trigger.textContent = 'Open';
    document.body.appendChild(trigger);
    trigger.focus();
    return trigger;
}

it('takes focus when it opens and gives it back when it closes', async () => {
    const trigger = focusTrigger();
    const { unmount } = render(<DocumentLibrary />);
    await screen.findByText('broken.pdf');

    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
    unmount();
    expect(trigger).toHaveFocus();
    trigger.remove();
});

describe('DocumentLibrary with no chat open', () => {
    it('names the draft destination once when the queued group is visible', async () => {
        mockedApi.listDocuments.mockResolvedValue({
            documents: [COMPLETE_DOC], total: 1, total_size_bytes: 1024, total_chunks: 3,
        });
        useChatStore.setState({ draftDocumentIds: [COMPLETE_DOC.id] });
        render(<DocumentLibrary />);
        const heading = await screen.findByRole('heading', { name: 'For your next new chat' });
        expect(screen.getByText('For your next new chat')).toBe(heading);
    });

    it('keeps the destination above the filter unchanged when the queued group is filtered out', async () => {
        const documents = [COMPLETE_DOC, ...Array.from({ length: 5 }, (_, i) => ({
            ...COMPLETE_DOC, id: 'other-' + i, filename: 'other-' + i + '.pdf',
        }))];
        mockedApi.listDocuments.mockResolvedValue({ documents, total: documents.length, total_size_bytes: 6144, total_chunks: 18 });
        useChatStore.setState({ draftDocumentIds: [COMPLETE_DOC.id] });
        const { container } = render(<DocumentLibrary />);

        const filter = await screen.findByRole('searchbox', { name: 'Filter documents' });
        const heading = screen.getByRole('heading', { name: 'For your next new chat' });
        expect(container.querySelector('.doc-target')).toBeNull();
        fireEvent.change(filter, { target: { value: 'other' } });
        expect(heading).not.toBeVisible();
        expect(container.querySelector('.doc-target')).toBeNull();
        fireEvent.change(filter, { target: { value: '' } });
        expect(heading).toBeVisible();
        expect(useChatStore.getState().draftDocumentIds).toEqual([COMPLETE_DOC.id]);
    });

    it('holds a newly indexed document for the next chat instead of dropping it', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        mockedApi.uploadDocumentByPath.mockResolvedValue(COMPLETE_DOC);
        render(<DocumentLibrary />);

        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: '/tmp/good.pdf' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));

        await waitFor(() => expect(useChatStore.getState().draftDocumentIds).toEqual(['doc-ok-1']));
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
    });

    it('keeps a typed path in the box when adding it fails, and clears it on success', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        mockedApi.uploadDocumentByPath.mockRejectedValueOnce(new Error('File not found'));
        mockedApi.uploadDocumentByPath.mockResolvedValueOnce(COMPLETE_DOC);
        render(<DocumentLibrary />);
        const box = screen.getByLabelText('Add a file or folder by path') as HTMLInputElement;

        fireEvent.change(box, { target: { value: '/tmp/q3/reprot.pdf' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));
        await waitFor(() => expect(screen.getByText(/File not found/)).toBeInTheDocument());
        expect(box.value).toBe('/tmp/q3/reprot.pdf');

        fireEvent.change(box, { target: { value: '/tmp/q3/report.pdf' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));
        await waitFor(() => expect(box.value).toBe(''));
    });

    it.each([
        ['"C:\\Reports\\q3.pdf"', 'C:\\Reports\\q3.pdf'],
        ['file:///Users/sam/My%20Docs/q3.pdf', '/Users/sam/My Docs/q3.pdf'],
    ])('adds a pasted path written as %s', async (pasted, expected) => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        mockedApi.uploadDocumentByPath.mockResolvedValue(COMPLETE_DOC);
        render(<DocumentLibrary />);

        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: pasted } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));

        await waitFor(() => expect(mockedApi.uploadDocumentByPath).toHaveBeenCalledWith(expected));
    });

    it('offers an existing document for the next chat, once', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [COMPLETE_DOC], total: 1, total_size_bytes: 2048, total_chunks: 5 });
        render(<DocumentLibrary />);

        fireEvent.click(await screen.findByRole('button', { name: 'Add good.pdf to your next chat' }));

        expect(useChatStore.getState().draftDocumentIds).toEqual(['doc-ok-1']);
        expect(screen.queryByRole('button', { name: 'Add good.pdf to your next chat' })).toBeNull();
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
    });

    it('forgets a held document that is removed from the library', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [COMPLETE_DOC], total: 1, total_size_bytes: 2048, total_chunks: 5 });
        mockedApi.deleteDocument.mockResolvedValue(undefined as never);
        useChatStore.setState({ draftDocumentIds: ['doc-ok-1'] });
        render(<DocumentLibrary />);

        const remove = await screen.findByRole('button', { name: 'Remove good.pdf' });
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
        fireEvent.click(remove);
        act(() => { vi.advanceTimersByTime(REMOVE_UNDO_MS); });
        vi.useRealTimers();

        await waitFor(() => expect(useChatStore.getState().draftDocumentIds).toEqual([]));
    });

    it('still attaches straight to the open chat when there is one', async () => {
        const chat = {
            id: 'sess-1', title: 'Chat', created_at: '', updated_at: '', model: '',
            system_prompt: null, message_count: 1, document_ids: [],
        };
        useChatStore.setState({ currentSessionId: 'sess-1', sessions: [chat] });
        mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        mockedApi.uploadDocumentByPath.mockResolvedValue(COMPLETE_DOC);
        mockedApi.attachDocument.mockResolvedValue(undefined);
        render(<DocumentLibrary />);

        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: '/tmp/good.pdf' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));

        await waitFor(() => expect(mockedApi.attachDocument).toHaveBeenCalledWith('sess-1', 'doc-ok-1'));
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
    });
});

describe('DocumentLibrary says where documents go', () => {
    const chat = {
        id: 'sess-1', title: 'Budget review', created_at: '', updated_at: '', model: '',
        system_prompt: null, message_count: 1, document_ids: [],
    };

    beforeEach(() => {
        useChatStore.setState({ currentSessionId: 'sess-1', sessions: [chat] });
        mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        mockedApi.uploadDocumentByPath.mockResolvedValue(COMPLETE_DOC);
        mockedApi.attachDocument.mockResolvedValue(undefined);
    });

    const indexPath = () => {
        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: '/tmp/good.pdf' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    };

    it('names the open chat in the attach button label, for screen readers too', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [COMPLETE_DOC], total: 1, total_size_bytes: 2048, total_chunks: 5 });
        render(<DocumentLibrary />);

        const button = await screen.findByRole('button', { name: 'Add good.pdf to “Budget review”' });
        expect(button.getAttribute('title')).toBe('Use in “Budget review”');
    });

    it('names the open chat as the destination and confirms the attach', async () => {
        render(<DocumentLibrary />);

        const choice = screen.getByRole('combobox', { name: 'Add documents to' });
        expect(choice).toHaveValue('chat');
        expect(screen.getByRole('option', { name: 'This chat: “Budget review”' })).toBeInTheDocument();
        indexPath();

        expect(await screen.findByRole('status')).toHaveTextContent('Added good.pdf to “Budget review”.');
    });

    it('holds documents for the next new chat when chosen, leaving the open chat alone', async () => {
        render(<DocumentLibrary />);

        fireEvent.change(screen.getByRole('combobox', { name: 'Add documents to' }), { target: { value: 'next' } });
        indexPath();

        await waitFor(() => expect(useChatStore.getState().draftDocumentIds).toEqual(['doc-ok-1']));
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
        expect(screen.getByRole('status')).toHaveTextContent('good.pdf will be added to your next new chat.');
    });

    it('drops the "will be attached" line when that document is removed', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [COMPLETE_DOC], total: 1, total_size_bytes: 2048, total_chunks: 5 });
        mockedApi.deleteDocument.mockResolvedValue(undefined as never);
        render(<DocumentLibrary />);
        fireEvent.change(screen.getByRole('combobox', { name: 'Add documents to' }), { target: { value: 'next' } });
        indexPath();
        expect(await screen.findByRole('status')).toHaveTextContent('good.pdf will be added to your next new chat.');

        fireEvent.click(await screen.findByRole('button', { name: 'Remove good.pdf' }));

        expect(screen.queryByText(/will be added to your next new chat/)).toBeNull();
        await waitFor(() => expect(useChatStore.getState().draftDocumentIds).toEqual([]), { timeout: 10_000 });
    });

    it('says so when indexing worked but attaching did not', async () => {
        mockedApi.attachDocument.mockRejectedValue(new Error('Session not found'));
        render(<DocumentLibrary />);

        indexPath();

        expect(await screen.findByRole('alert')).toHaveTextContent('Indexed, but not attached to “Budget review”: Session not found');
    });

    it('with no chat open, says documents go to the next new chat', () => {
        useChatStore.setState({ currentSessionId: null });
        render(<DocumentLibrary />);

        expect(screen.getByText('For your next new chat')).toBeInTheDocument();
        expect(screen.queryByText(/Documents you add here/)).toBeNull();
        expect(screen.queryByRole('combobox', { name: 'Add documents to' })).toBeNull();
    });

    it('explains a file outside the readable folders without asking for a bug report', async () => {
        mockedApi.uploadDocumentByPath.mockRejectedValue(Object.assign(
            new Error('GAIA can only read documents under C:\\Users\\u. Move or copy the file there.'),
            { httpStatus: 403 },
        ));
        render(<DocumentLibrary />);

        indexPath();

        const toast = await screen.findByRole('alert');
        expect(toast).toHaveTextContent('Move or copy the file there');
        expect(toast).toHaveTextContent('Or drop the file here instead');
        expect(screen.queryByRole('link', { name: /report this issue/i })).toBeNull();
    });
});

describe('DocumentLibrary failed doc', () => {
    it('renders a failed document with a Retry button', async () => {
        render(<DocumentLibrary />);

        // Wait for the document list to load
        await screen.findByText('broken.pdf');

        const retryBtn = screen.getByRole('button', { name: /Retry indexing broken\.pdf/i });
        expect(retryBtn).toBeTruthy();
    });

    it('shows the error message as the badge title attribute', async () => {
        render(<DocumentLibrary />);

        await screen.findByText('broken.pdf');

        // The Failed badge wraps an AlertCircle + "Failed" text and carries the error as title
        const badge = screen.getByTitle('RAG pipeline timed out');
        expect(badge).toBeTruthy();
    });

    it('clicking Retry calls reindexDocument and refreshes the list', async () => {
        mockedApi.listDocuments.mockResolvedValueOnce({
            documents: [FAILED_DOC],
            total: 1,
            total_size_bytes: 1024,
            total_chunks: 0,
        }).mockResolvedValueOnce({
            documents: [{ ...FAILED_DOC, indexing_status: 'complete', last_error: null, chunk_count: 3 }],
            total: 1,
            total_size_bytes: 1024,
            total_chunks: 3,
        });

        render(<DocumentLibrary />);

        await screen.findByText('broken.pdf');

        const retryBtn = screen.getByRole('button', { name: /Retry indexing broken\.pdf/i });
        fireEvent.click(retryBtn);

        await waitFor(() => {
            expect(mockedApi.reindexDocument).toHaveBeenCalledWith('doc-fail-1');
        });

        await waitFor(() => {
            expect(mockedApi.listDocuments).toHaveBeenCalledTimes(2);
        });
    });
});

describe('DocumentLibrary failure reasons', () => {
    it('shows why a document failed as visible text, not only a tooltip', async () => {
        render(<DocumentLibrary />);

        await screen.findByText('broken.pdf');

        expect(screen.getByText('RAG pipeline timed out', { selector: 'p' })).toBeTruthy();
        expect(screen.getByText('Failed')).toBeTruthy();
    });

    it('says a corrupt file needs re-exporting and keeps the full reason expandable', async () => {
        const corrupt: Document = {
            ...FAILED_DOC,
            error_kind: 'corrupted',
            last_error: 'RAG indexing failed for broken.pdf: Could not read PDF: broken.pdf\n'
                + 'Reason: Stream has ended unexpectedly\n'
                + 'The file appears to be corrupted, truncated, or not a valid PDF.',
        };
        mockedApi.listDocuments.mockResolvedValue({ documents: [corrupt], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('broken.pdf');

        expect(screen.getByText("Can't be read")).toBeTruthy();
        expect(screen.getByText(/looks damaged\. Re-download or re-export it/)).toBeTruthy();
        // The hint says it plainly; the raw reason waits behind "Technical details".
        expect(screen.getByText('Technical details', { selector: 'summary' })).toBeTruthy();
        expect(screen.getByText(/Could not read PDF: broken\.pdf\s+Reason: Stream has ended unexpectedly/)).toBeTruthy();
        const retry = screen.getByRole('button', { name: /Retry indexing broken\.pdf/i });
        expect(retry.className).toContain('btn-retry-quiet');
    });

    it('says an empty file needs content instead of offering a plain Retry', async () => {
        const empty: Document = {
            ...FAILED_DOC,
            filename: 'empty.txt',
            file_size: 0,
            error_kind: 'empty_file',
            last_error: 'RAG indexing failed for empty.txt: File is empty',
        };
        mockedApi.listDocuments.mockResolvedValue({ documents: [empty], total: 1, total_size_bytes: 0, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('empty.txt');

        expect(screen.getByText("Can't be read")).toBeTruthy();
        expect(screen.getByText('This file is empty. Add content to it, then add it again.')).toBeTruthy();
        // "File is empty" under it said the same thing again.
        expect(screen.getByText('File is empty').closest('details')).not.toHaveAttribute('open');
        const retry = screen.getByRole('button', { name: /Retry indexing empty\.txt/i });
        expect(retry.className).toContain('btn-retry-quiet');
    });

    it('says a dropped damaged PDF can\'t be read, with no bug-report link', async () => {
        mockedApi.uploadDocumentBlob.mockRejectedValue(Object.assign(
            new Error('RAG indexing failed for 1a2b_broken.pdf: Could not read PDF'),
            { httpStatus: 422, reason: 'corrupted' },
        ));
        const { container } = render(<DocumentLibrary />);
        await screen.findByText('broken.pdf');

        const dropped = new File(['%PDF-1.4 truncated'], 'report.pdf', { type: 'application/pdf' });
        fireEvent.drop(container.querySelector('.drop-zone')!, { dataTransfer: { files: [dropped] } });

        expect(await screen.findByText('"report.pdf" can\'t be read')).toBeTruthy();
        expect(screen.getByRole('alert').textContent).toContain('looks damaged. Re-download or re-export it');
        expect(screen.queryByText(/Report this issue/)).toBeNull();
    });
});

describe('DocumentLibrary path box', () => {
    const emptyList = { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 };

    function submitPath(path: string) {
        fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: path } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    }

    it('indexes a folder path and says how many files it added and skipped', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('C:\\Users\\me\\.gaia\\documents is a folder, not a file.'), {
                httpStatus: 400, reason: 'is_folder',
            }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 2, failed: 0, skipped: 1, errors: [],
            documents: [COMPLETE_DOC, { ...COMPLETE_DOC, id: 'doc-ok-2', filename: 'b.md' }],
        });
        render(<DocumentLibrary />);

        submitPath('C:\\Users\\me\\.gaia\\documents');

        const notice = await screen.findByRole('status');
        expect(notice.textContent).toContain('Added 2 files from "documents".');
        expect(notice.textContent).toContain("Skipped 1 file of a type GAIA can't add.");
        expect(mockedApi.indexFolder).toHaveBeenCalledWith('C:\\Users\\me\\.gaia\\documents', false, expect.any(Function));
        expect(notice.textContent).toContain("Subfolders aren't included.");
        expect(useChatStore.getState().draftDocumentIds).toEqual(['doc-ok-1', 'doc-ok-2']);
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('indexes the subfolders too when Include subfolders is ticked', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({ indexed: 1, failed: 0, skipped: 0, errors: [], documents: [COMPLETE_DOC] });
        render(<DocumentLibrary />);

        fireEvent.click(await screen.findByRole('checkbox', { name: 'Include subfolders' }));
        submitPath('/home/me/projects');

        const notice = await screen.findByRole('status');
        expect(mockedApi.indexFolder).toHaveBeenCalledWith('/home/me/projects', true, expect.any(Function));
        expect(notice.textContent).not.toContain("Subfolders aren't included.");
    });

    it('names the files a folder skipped and why', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 3, skipped_files_truncated: true, errors: [],
            skipped_files: [
                { file: 'program.exe', reason: 'unsupported_type' },
                { file: 'secrets.json', reason: 'credential_file' },
                { file: 'song.mp3', reason: 'unsupported_type' },
            ],
            documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('/home/me/downloads');

        const notice = await screen.findByRole('status');
        const text = stripIsolates(notice.textContent ?? '');
        expect(text).toContain("Files GAIA can't add: program.exe, song.mp3.");
        expect(text).toContain("Credential files GAIA won't add: secrets.json.");
        expect(text).toContain('Showing the first 50 skipped files.');
    });

    it("reads a folder's skipped and unreadable files as separate sentences, without the indexer's wording", async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 12, failed: 1, skipped: 1, errors: ['empty.txt: RAG indexing failed for empty.txt: File is empty'],
            skipped_files: [{ file: 'weird.xyzunknown', reason: 'unsupported_type' }],
            documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('/home/me/stress');

        const notice = await screen.findByRole('status');
        const text = stripIsolates(notice.textContent ?? '');
        expect(text).toContain("Files GAIA can't add: weird.xyzunknown. 1 file couldn't be added.");
        expect(text).toContain("empty.txt: File is empty. Subfolders aren't included.");
        expect(text).not.toContain('RAG indexing failed');
    });

    it("names a folder's unreadable file once", async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 1, skipped: 0,
            errors: ['broken.pdf: Could not read PDF: broken.pdf\nReason: EOF marker not found\nSuggestions:'],
            documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('/home/me/docs');

        const notice = await screen.findByRole('status');
        const text = stripIsolates(notice.textContent ?? '');
        expect(text).toContain("1 file couldn't be added. broken.pdf: Could not read PDF. Subfolders aren't included.");
        expect(text.match(/broken\.pdf/g)).toHaveLength(1);
    });

    it("gives a folder's unreadable file the reason for its error kind", async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 1, skipped: 0,
            errors: ['broken.pdf: Could not read PDF: broken.pdf'],
            failures: [{ file: 'broken.pdf', kind: 'corrupted' }],
            documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('/home/me/docs');

        const notice = await screen.findByRole('status');
        const text = stripIsolates(notice.textContent ?? '');
        expect(text).toContain('1 file couldn\'t be added. "broken.pdf" looks damaged.');
        expect(text).not.toContain('Could not read PDF');
    });

    it('says how many images a folder left out and how to add them', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 0, skipped_images: 2, errors: [], documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('/home/me/scan');

        const notice = await screen.findByRole('status');
        expect(notice.textContent).toContain('Left out 2 images: add them one at a time and GAIA will read them.');
        expect(notice.textContent).not.toContain('Skipped');
    });

    it('reports a folder with nothing indexable plainly', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({ indexed: 0, failed: 0, skipped: 3, errors: [], documents: [] });
        render(<DocumentLibrary />);

        submitPath('/home/me/pictures');

        const notice = await screen.findByRole('status');
        expect(notice.textContent).toContain('"pictures" has no documents GAIA can index.');
        expect(notice.textContent).toContain('Skipped 3 files');
    });

    it('says a missing file does not exist instead of offering a bug report', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('File not found: there is no file at C:\\Users\\me\\missing.pdf. Check the path for typos.'), {
                httpStatus: 404, reason: null,
            }),
        );
        render(<DocumentLibrary />);

        submitPath('C:\\Users\\me\\missing.pdf');

        const toast = await screen.findByRole('alert');
        expect(toast.textContent).toContain(`"missing.pdf" doesn't exist`);
        expect(toast.textContent).toContain('Check the path');
        expect(toast.textContent).not.toContain('Report this issue');
        expect(mockedApi.indexFolder).not.toHaveBeenCalled();
    });

    it('indexes a dotted folder name typed with a trailing separator', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 0, errors: [], documents: [COMPLETE_DOC],
        });
        render(<DocumentLibrary />);

        submitPath('C:\\Users\\me\\notes.v2\\');

        const notice = await screen.findByRole('status');
        expect(notice.textContent).toContain('Added 1 file from "notes.v2".');
        expect(mockedApi.uploadDocumentByPath).toHaveBeenCalledWith('C:\\Users\\me\\notes.v2\\');
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('asks the server about an unsupported typed path, then names the file type', async () => {
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error("File type not allowed: GAIA can't index .heic files."), {
                httpStatus: 400, reason: null,
            }),
        );
        render(<DocumentLibrary />);

        submitPath('C:\\Users\\me\\photo.heic');

        const toast = await screen.findByRole('alert');
        expect(toast.textContent).toContain('This image format cannot be indexed.');
        expect(mockedApi.uploadDocumentByPath).toHaveBeenCalledWith('C:\\Users\\me\\photo.heic');
        expect(mockedApi.indexFolder).not.toHaveBeenCalled();
    });
});

describe('DocumentLibrary words', () => {
    it('shows sizes, not internal chunk counts', async () => {
        mockedApi.listDocuments.mockResolvedValue({
            documents: [COMPLETE_DOC],
            total: 1,
            total_size_bytes: 2048,
            total_chunks: 5,
        });
        render(<DocumentLibrary />);

        await screen.findByText('good.pdf');

        expect(screen.queryByText(/chunk/)).toBeNull();
        expect(screen.getByText('Drop files here to add them')).toBeTruthy();
    });
});

describe('DocumentLibrary dates follow the interface language', () => {
    afterEach(resetUiLocale);

    it('shows when an older document was indexed in Arabic, inline and in the tooltip', async () => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue({
            documents: [{ ...COMPLETE_DOC, indexed_at: '2025-03-14T10:00:00Z' }],
            total: 1,
            total_size_bytes: 2048,
            total_chunks: 5,
        });
        const { container } = render(<DocumentLibrary />);
        await screen.findByText('good.pdf');
        const stamp = container.querySelector('.doc-timestamp')!;
        for (const text of [stamp.textContent ?? '', stamp.getAttribute('title') ?? '']) {
            expect(stripIsolates(text)).toMatch(ARABIC_MONTH);
            expect(stripIsolates(text)).not.toMatch(ENGLISH_MONTH);
        }
    });
});

it('shows a right-to-left override in a document name as a code', async () => {
    mockedApi.listDocuments.mockResolvedValue({
        documents: [{ ...COMPLETE_DOC, filename: 'plan\u202Efdp.md', filepath: 'C:\\d\\plan\u202Efdp.md' }],
        total: 1, total_size_bytes: 2048, total_chunks: 5,
    });
    render(<DocumentLibrary />);
    expect(await screen.findByText('plan[U+202E]fdp.md')).toBeInTheDocument();
    const folder = screen.getByRole('button', { name: /Open containing folder for plan\[U\+202E\]fdp\.md/ });
    expect(folder.getAttribute('title')).toContain('C:\\d\\plan[U+202E]fdp.md');
    expect(document.querySelector('.doc-name')!.textContent).not.toContain('\u202E');
});

it('marks a right-to-left override in every row button name', async () => {
    mockedApi.listDocuments.mockResolvedValue({
        documents: [
            { ...COMPLETE_DOC, filename: 'report\u202Etxt.md', filepath: 'C:\\d\\report\u202Etxt.md' },
            { ...FAILED_DOC, filename: 'notes\u202Etxt.md', filepath: 'C:\\d\\notes\u202Etxt.md' },
        ],
        total: 2, total_size_bytes: 3072, total_chunks: 5,
    });
    render(<DocumentLibrary />);
    await screen.findByText('report[U+202E]txt.md');
    const labels = screen.getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? '');
    expect(labels.filter((l) => l.includes('report[U+202E]txt.md'))).toHaveLength(3);
    expect(labels.filter((l) => l.includes('notes[U+202E]txt.md'))).toHaveLength(3);
    expect(labels.join('\n')).not.toContain('\u202E');
});

it('marks a right-to-left override in the notice after a failed remove', async () => {
    mockedApi.listDocuments.mockResolvedValue({
        documents: [{ ...COMPLETE_DOC, filename: 'report\u202Etxt.md' }],
        total: 1, total_size_bytes: 2048, total_chunks: 5,
    });
    mockedApi.deleteDocument.mockRejectedValue(new Error('locked'));
    render(<DocumentLibrary />);
    fireEvent.click(await screen.findByRole('button', { name: /Remove report\[U\+202E\]txt\.md/ }));
    const notice = await screen.findByText(/Couldn't remove/);
    expect(notice.textContent).toContain('report[U+202E]txt.md');
    expect(notice.textContent).not.toContain('\u202E');
});

describe('DocumentLibrary notices follow the interface language', () => {
    afterEach(resetUiLocale);
    const emptyList = { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 };

    function submitPath(container: HTMLElement, path: string) {
        const input = container.querySelector('.path-input') as HTMLInputElement;
        fireEvent.change(input, { target: { value: path } });
        fireEvent.submit(input.form!);
    }

    it.each(LOCALES.map((l) => l.meta.code))('labels the target, formats and folder choice in %s', async (code) => {
        setUiLocale(code);
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        render(<DocumentLibrary />);

        // A bracketed translation renders its English gloss in a separate element.
        expect(screen.getByRole('dialog')).toHaveTextContent(translate(code, 'docs.group.next'));
        const drop = await screen.findByRole('button', { name: translate(code, 'docs.drop') });
        expect(drop).toHaveAccessibleDescription(translate(code, 'docs.dropHint'));
        expect(screen.getByRole('checkbox', { name: translate(code, 'docs.includeSubfolders') })).not.toBeChecked();
    });

    it('says in Arabic what a folder added and skipped', async () => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 2, failed: 0, skipped: 1, errors: [],
            documents: [COMPLETE_DOC, { ...COMPLETE_DOC, id: 'doc-ok-2', filename: 'b.md' }],
        });
        const { container } = render(<DocumentLibrary />);

        submitPath(container, '/home/me/trip');

        const text = stripIsolates((await screen.findByRole('status')).textContent ?? '');
        expect(text).toContain('الملفات المضافة من «trip»: 2.');
        expect(text).toContain('الملفات المتخطّاة لأن GAIA لا يستطيع إضافة نوعها: 1.');
        expect(text).toContain('لا تُضمَّن المجلدات الفرعية.');
        expect(text.indexOf('الملفات المضافة')).toBe(0);
    });

    it.each([
        ['corrupted', 'يبدو أن «broken.pdf» تالف.'],
        ['empty_file', 'الملف «broken.pdf» فارغ.'],
        ['model_server_down', 'ينتظر «broken.pdf» خادم النماذج في GAIA لأنه لا يستجيب.'],
        ['model_server_failed', 'توقّف خادم النماذج في GAIA أثناء قراءة «broken.pdf». حاول إضافته مرة أخرى.'],
        ['embedder_missing', 'الإعدادات ← النماذج ← مزوّد النموذج'],
    ])("reads a folder's %s file in Arabic, not the indexer's English", async (kind, reason) => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 0, failed: 1, skipped: 0,
            errors: ['broken.pdf: Could not read PDF: broken.pdf'],
            failures: [{ file: 'broken.pdf', kind }],
            documents: [],
        });
        const { container } = render(<DocumentLibrary />);

        submitPath(container, '/home/me/docs');

        const notice = await screen.findByRole('status');
        const text = stripIsolates(notice.textContent ?? '');
        expect(text).toContain(reason);
        expect(text).not.toContain('Could not read PDF');
    });

    it('names skipped files with translated reasons in Arabic', async () => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 2, errors: [],
            skipped_files: [
                { file: 'ملاحظات.exe', reason: 'unsupported_type' },
                { file: 'credentials.json', reason: 'credential_file' },
            ],
            documents: [COMPLETE_DOC],
        });
        const { container } = render(<DocumentLibrary />);

        submitPath(container, '/home/me/trip');

        const text = stripIsolates((await screen.findByRole('status')).textContent ?? '');
        expect(text).toContain('الملفات التي لا يستطيع GAIA إضافتها: ملاحظات.exe');
        expect(text).toContain('ملفات بيانات الدخول التي لن يضيفها GAIA: credentials.json');
    });

    it('says in Arabic how many images a folder left out', async () => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 0, skipped_images: 2, errors: [], documents: [COMPLETE_DOC],
        });
        const { container } = render(<DocumentLibrary />);

        submitPath(container, '/home/me/scan');

        const text = stripIsolates((await screen.findByRole('status')).textContent ?? '');
        expect(text).toContain('الصور المستبعدة: 2. أضِف كل صورة وحدها ليقرأها GAIA.');
    });

    it('says in Arabic that a mistyped path does not exist', async () => {
        setUiLocale('ar');
        mockedApi.listDocuments.mockResolvedValue(emptyList);
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('File not found: there is no file at /home/me/tirp.pdf. Check the path for typos.'), {
                httpStatus: 404, reason: null,
            }),
        );
        const { container } = render(<DocumentLibrary />);

        submitPath(container, '/home/me/tirp.pdf');

        const text = stripIsolates((await screen.findByRole('alert')).textContent ?? '');
        expect(text).toContain('«tirp.pdf» غير موجود');
        expect(text).toContain('تحقّق من المسار');
        expect(text).not.toContain('there is no file');
    });
});
