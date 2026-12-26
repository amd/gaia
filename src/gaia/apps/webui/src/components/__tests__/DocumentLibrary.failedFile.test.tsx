// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { DocumentLibrary } from '../DocumentLibrary';
import { SessionDocsBar } from '../SessionDocsBar';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { Document } from '../../types';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => true) }));

const mockedApi = vi.mocked(api);

const BROKEN: Document = {
    id: 'doc-broken',
    filename: 'broken.pdf',
    filepath: '/tmp/broken.pdf',
    file_size: 1024,
    chunk_count: 0,
    indexed_at: new Date().toISOString(),
    last_accessed_at: null,
    sessions_using: 0,
    indexing_status: 'failed',
    error_kind: 'corrupt',
    last_error: 'Could not read PDF: broken.pdf',
};

const GOOD: Document = {
    id: 'doc-good',
    filename: 'notes.txt',
    filepath: '/tmp/notes.txt',
    file_size: 2048,
    chunk_count: 3,
    indexed_at: new Date().toISOString(),
    last_accessed_at: null,
    sessions_using: 1,
    indexing_status: 'complete',
};

const chat = {
    id: 'sess-1', title: 'Budget review', created_at: '', updated_at: '', model: '',
    system_prompt: null, message_count: 1, document_ids: [] as string[],
};

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ currentSessionId: 'sess-1', sessions: [chat], showDocLibrary: true, draftDocumentIds: [], documents: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.attachDocument.mockResolvedValue(undefined);
});

function addByPath(path: string) {
    fireEvent.change(screen.getByLabelText(/^Add a file or folder by path/), { target: { value: path } });
    fireEvent.submit(screen.getByLabelText(/^Add a file or folder by path/).closest('form')!);
}

describe('a file GAIA could not read', () => {
    it('is not announced as attached, and is not attached', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue(BROKEN);
        mockedApi.listDocuments
            .mockResolvedValueOnce({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 })
            .mockResolvedValue({ documents: [BROKEN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        addByPath('/tmp/broken.pdf');

        expect(await screen.findByRole('alert')).toHaveTextContent("broken.pdf couldn't be added");
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
        expect(screen.queryByText(/Added broken\.pdf/)).toBeNull();
    });

    it('is not held for the next new chat either', async () => {
        useChatStore.setState({ currentSessionId: null, sessions: [] });
        mockedApi.uploadDocumentByPath.mockResolvedValue(BROKEN);
        render(<DocumentLibrary />);

        addByPath('/tmp/broken.pdf');

        expect(await screen.findByRole('alert')).toHaveTextContent("broken.pdf couldn't be added");
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
    });

    it('is counted apart from the documents GAIA can read', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [BROKEN, GOOD], total: 2, total_size_bytes: 3072, total_chunks: 3 });
        render(<DocumentLibrary />);

        await screen.findByText('notes.txt');
        const stats = document.querySelector('.doc-stats')!;
        const text = stripIsolates(stats.textContent ?? '');
        expect(text).toContain('1 document');
        expect(text).toContain("1 couldn't be read");
        expect(text).not.toContain('2 documents');
    });
});

describe('the chat bar with a document that failed', () => {
    it('counts only readable documents and marks the failed one', () => {
        useChatStore.setState({
            sessions: [{ ...chat, document_ids: ['doc-broken', 'doc-good'] }],
            documents: [BROKEN, GOOD],
        });
        render(<SessionDocsBar sessionId="sess-1" onDetachFailed={() => {}} />);

        expect(screen.getByRole('button', { name: "1 document · 1 couldn't be read" })).toBeInTheDocument();
        const failedPill = screen.getByText('broken.pdf').closest('.doc-pill')!;
        expect(failedPill).toHaveClass('doc-pill-failed');
        expect(failedPill.getAttribute('title')).toMatch(/couldn't be read/);
    });

    it('shows nothing green when the only document failed', async () => {
        useChatStore.setState({
            sessions: [{ ...chat, document_ids: ['doc-broken'] }],
            documents: [BROKEN],
        });
        render(<SessionDocsBar sessionId="sess-1" onDetachFailed={() => {}} />);

        await waitFor(() => expect(screen.getByRole('button', { name: "1 couldn't be read" })).toBeInTheDocument());
        expect(document.querySelector('.doc-context-icon.lucide-circle-check')).toBeNull();
    });
});

describe('a file the model server could not embed', () => {
    const DOWN: Document = {
        ...BROKEN,
        id: 'doc-down',
        filename: 'third.md',
        filepath: '/tmp/third.md',
        error_kind: 'model_server_down',
        last_error: 'RAG indexing failed for third.md: Lemonade Server is not reachable, so the embedding model x could not run: '
            + "HTTPConnectionPool(host='127.0.0.1', port=59999): Max retries exceeded [WinError 10061]",
    };

    it('blames the model server, not the file, and keeps the typed path', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue(DOWN);
        mockedApi.listDocuments
            .mockResolvedValueOnce({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 })
            .mockResolvedValue({ documents: [DOWN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        addByPath('/tmp/third.md');

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent("third.md couldn't be added: GAIA's model server isn't answering");
        expect(alert).not.toHaveTextContent("can't read it");
        expect(screen.getByLabelText(/^Add a file or folder by path/)).toHaveValue('/tmp/third.md');
    });

    it('says so when the server refuses the add with a 503', async () => {
        const refused = Object.assign(new Error('Server error 503'), {
            httpStatus: 503, reason: 'model_server_down', body: null,
        });
        mockedApi.uploadDocumentByPath.mockRejectedValue(refused);
        render(<DocumentLibrary />);

        addByPath('/tmp/third.md');

        await waitFor(() => expect(document.querySelector('.upload-error-toast')).not.toBeNull());
        const toast = document.querySelector('.upload-error-toast')!;
        expect(toast).toHaveTextContent("GAIA's model server isn't answering");
        expect(toast).not.toHaveTextContent('Server error 503');
        expect(screen.getByLabelText(/^Add a file or folder by path/)).toHaveValue('/tmp/third.md');
    });

    it('is not counted as a file that could not be read', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [DOWN, BROKEN, GOOD], total: 3, total_size_bytes: 4096, total_chunks: 3 });
        render(<DocumentLibrary />);

        await screen.findByText('third.md');
        const stats = stripIsolates(document.querySelector('.doc-stats')!.textContent ?? '');
        expect(stats).toContain('1 document');
        expect(stats).toContain("1 couldn't be read");
        expect(stats).toContain('1 waiting for the model server');
    });

    it('counts a server-down file in Arabic too', async () => {
        useChatStore.setState({ locale: 'ar' });
        try {
            mockedApi.listDocuments.mockResolvedValue({ documents: [DOWN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
            render(<DocumentLibrary />);

            await screen.findByText('third.md');
            const stats = document.querySelector('.doc-stats')!;
            expect(stats).toHaveTextContent('بانتظار خادم النماذج: 1');
            expect(stats).not.toHaveTextContent('تعذّرت قراءتها');
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });

    it('says so on its row without the connection error', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [DOWN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('third.md');
        const row = document.querySelector('.doc-failure')!;
        expect(row).toHaveTextContent("GAIA's model server isn't answering");
        expect(row.textContent).not.toMatch(/HTTPConnectionPool|WinError|Lemonade/);
    });

    it('marks its row as waiting, matching the header, not as failed', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [DOWN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('third.md');
        const badge = document.querySelector('.doc-failure .doc-status-badge')!;
        expect(badge).toHaveTextContent('Waiting');
        expect(badge).not.toHaveClass('doc-status-failed');
        expect(badge.getAttribute('aria-label')).toMatch(/^Waiting: /);
    });

    it('marks it waiting in Arabic too', async () => {
        useChatStore.setState({ locale: 'ar' });
        try {
            mockedApi.listDocuments.mockResolvedValue({ documents: [DOWN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
            render(<DocumentLibrary />);

            await screen.findByText('third.md');
            const badge = document.querySelector('.doc-failure .doc-status-badge')!;
            expect(badge).toHaveTextContent('قيد الانتظار');
            expect(badge.getAttribute('aria-label')).toContain('قيد الانتظار: ');
            expect(badge.getAttribute('aria-label')).not.toContain('فشلت');
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });

    // #8814: a file dropped while the server is down is kept as a Waiting row, not lost.
    it('keeps a file dropped while the server is down as a Waiting row', async () => {
        const LANTERN: Document = { ...DOWN, id: 'doc-lantern', filename: 'lantern.md', filepath: '/home/you/.gaia/chat/documents/lantern.md' };
        mockedApi.uploadDocumentBlob.mockResolvedValue(LANTERN);
        mockedApi.listDocuments
            .mockResolvedValueOnce({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 })
            .mockResolvedValue({ documents: [LANTERN], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        const { container } = render(<DocumentLibrary />);

        const dropped = new File(['# Lantern'], 'lantern.md', { type: 'text/markdown' });
        fireEvent.drop(container.querySelector('.drop-zone')!, { dataTransfer: { files: [dropped] } });

        expect(await screen.findByRole('alert')).toHaveTextContent('GAIA adds it when the server is back');
        await screen.findByText('lantern.md');
        const badge = document.querySelector('.doc-failure .doc-status-badge')!;
        expect(badge).toHaveTextContent('Waiting');
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
    });
});

describe('a missing document search model', () => {
    const missing: Document = { ...BROKEN, filename: 'report.pdf', error_kind: 'embedder_missing', last_error: 'raw backend error' };

    it('points to the download on the failed row and notice, and leaves the file unattached', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue(missing);
        mockedApi.listDocuments
            .mockResolvedValueOnce({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 })
            .mockResolvedValue({ documents: [missing], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);
        addByPath('/tmp/report.pdf');

        const notice = await screen.findByRole('alert');
        expect(notice).toHaveTextContent('report.pdf');
        expect(notice).toHaveTextContent('Settings › Models › Model provider');
        await screen.findByText('report.pdf');
        const row = document.querySelector('.doc-failure')!;
        expect(row).toHaveTextContent("The document search model isn't downloaded.");
        expect(row).toHaveTextContent('Settings › Models › Model provider');
        expect(row).not.toHaveTextContent(/raw backend error|stopped|busy|Waiting/);
        expect(document.querySelector('.doc-stats')).toHaveTextContent('1 to retry');
        expect(screen.getByRole('button', { name: /Retry.*report.pdf/ })).toBeEnabled();
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
    });

    it('keeps the download advice on an early retry and clears it after installation', async () => {
        const listing = { documents: [missing], total: 1, total_size_bytes: 1024, total_chunks: 0 };
        mockedApi.listDocuments.mockResolvedValue(listing);
        mockedApi.reindexDocument.mockRejectedValueOnce(Object.assign(new Error('raw backend error'), { reason: 'embedder_missing' }));
        render(<DocumentLibrary />);
        fireEvent.click(await screen.findByRole('button', { name: /Retry.*report.pdf/ }));

        expect(await screen.findByRole('alert')).toHaveTextContent('Settings › Models › Model provider');
        expect(screen.queryByText(/raw backend error/)).toBeNull();
        const ready = { ...missing, indexing_status: 'complete', chunk_count: 1, error_kind: null, last_error: null } as const;
        mockedApi.reindexDocument.mockResolvedValueOnce(ready);
        mockedApi.listDocuments.mockResolvedValue({ ...listing, documents: [ready], total_chunks: 1 });
        fireEvent.click(await screen.findByRole('button', { name: /Retry.*report.pdf/ }));
        await waitFor(() => expect(document.querySelector('.doc-failure')).toBeNull());
        expect(screen.queryByRole('alert')).toBeNull();
    });
});

describe('a file the model server failed on while reading it', () => {
    // #11031: an embedder 500 after a GPU reset showed the server's raw JSON.
    const RAW = 'The embedding model user.embeddinggemma-300m-GGUF failed: Error generating embeddings: '
        + 'Request failed with status 500: {"error":{"code":500,"message":"decode() failed: vk::Queue::submit: ErrorDeviceLost"}}';
    const FAILED: Document = {
        ...BROKEN,
        id: 'doc-orders',
        filename: 'orders_big.csv',
        filepath: '/tmp/orders_big.csv',
        error_kind: 'model_server_failed',
        last_error: `RAG indexing failed for orders_big.csv: ${RAW}`,
    };

    it('says so on its row in one plain sentence, without the server JSON', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [FAILED], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('orders_big.csv');
        const row = document.querySelector('.doc-failure')!;
        expect(row).toHaveTextContent("GAIA's model server stopped while reading this file. Retry in a moment.");
        expect(row.textContent).not.toMatch(/status 500|"error"|ErrorDeviceLost/);
        expect(document.querySelector('.doc-failure .doc-status-badge')).toHaveClass('doc-status-failed');
    });

    it('is counted as a file to retry, not as one GAIA could not read', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [FAILED], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('orders_big.csv');
        const stats = stripIsolates(document.querySelector('.doc-stats')!.textContent ?? '');
        expect(stats).toContain('1 to retry');
        expect(stats).not.toContain("couldn't be read");
    });

    it('names the model server in the folder summary, not its JSON', async () => {
        mockedApi.uploadDocumentByPath.mockRejectedValue(
            Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }),
        );
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 0, failed: 1, skipped: 0,
            errors: [`orders_big.csv: RAG indexing failed for orders_big.csv: ${RAW}`],
            failures: [{ file: 'orders_big.csv', kind: 'model_server_failed' }],
            documents: [],
        });
        render(<DocumentLibrary />);

        addByPath('/tmp/orders');

        const text = stripIsolates((await screen.findByRole('status')).textContent ?? '');
        expect(text).toContain('GAIA\'s model server stopped while reading "orders_big.csv". Try adding it again.');
        expect(text).not.toMatch(/status 500|"error"|ErrorDeviceLost/);
    });
});

describe('a file the model server was too busy to embed', () => {
    // GAIA never retries these by itself, so the row and the header must not say it waits.
    const BUSY: Document = {
        ...BROKEN,
        id: 'doc-busy',
        filename: 'busy.md',
        filepath: '/tmp/busy.md',
        error_kind: 'model_server_busy',
        last_error: 'RAG indexing failed for busy.md: Lemonade Server timed out',
    };

    it('stays Failed with Retry, not Waiting', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [BUSY], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('busy.md');
        const badge = document.querySelector('.doc-failure .doc-status-badge')!;
        expect(badge).toHaveClass('doc-status-failed');
        expect(badge).toHaveTextContent('Failed');
        const row = document.querySelector('.doc-failure')!;
        expect(row).toHaveTextContent('Retry in a moment');
        expect(row).not.toHaveTextContent('when the server is back');
    });

    it('is counted as a file to retry, not as waiting for the model server', async () => {
        mockedApi.listDocuments.mockResolvedValue({ documents: [BUSY, BROKEN], total: 2, total_size_bytes: 2048, total_chunks: 0 });
        render(<DocumentLibrary />);

        await screen.findByText('busy.md');
        const stats = stripIsolates(document.querySelector('.doc-stats')!.textContent ?? '');
        expect(stats).toContain('1 to retry');
        expect(stats).not.toContain('waiting for the model server');
        expect(stats).toContain("1 couldn't be read");
    });

    it('asks for a Retry when the add fails, instead of promising GAIA adds it later', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue(BUSY);
        mockedApi.listDocuments
            .mockResolvedValueOnce({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 })
            .mockResolvedValue({ documents: [BUSY], total: 1, total_size_bytes: 1024, total_chunks: 0 });
        render(<DocumentLibrary />);

        addByPath('/tmp/busy.md');

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent("busy.md couldn't be added: GAIA's model server was busy. Retry on its row in a moment.");
        expect(alert).not.toHaveTextContent('when the server is back');
    });
});
