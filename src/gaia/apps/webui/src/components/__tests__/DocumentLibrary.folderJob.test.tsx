// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Adding a folder from the library shows the job file by file while it runs,
 * lists finished files as they land, can be stopped, and picks a running job
 * back up when the dialog reopens (#10930).
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentLibrary, resetFolderJobWatchers } from '../DocumentLibrary';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { stripIsolates } from '../../i18n/registry';
import type { Document, IndexJob } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const DOC_A: Document = {
    id: 'doc-a', filename: 'a.txt', filepath: 'C:/reports/a.txt', file_size: 10, chunk_count: 2,
    indexed_at: new Date().toISOString(), last_accessed_at: null, sessions_using: 0, indexing_status: 'complete',
};

const emptyList = { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 };

function job(patch: Partial<IndexJob>): IndexJob {
    return {
        job_id: 'job-1', state: 'running', folder: 'C:\\reports', total: 2, indexed: 0, failed: 0, skipped: 0,
        documents: [], errors: [], failures: [],
        files: [{ file: 'a.txt', state: 'extracting' }, { file: 'b.txt', state: 'queued' }],
        ...patch,
    };
}

const RUNNING = job({});
const HALF = job({ indexed: 1, documents: [DOC_A], files: [{ file: 'a.txt', state: 'done', doc_id: 'doc-a', chunk_count: 2 }, { file: 'b.txt', state: 'embedding', chunks_done: 3, chunks_total: 9 }] });
const DONE = job({ state: 'done', indexed: 2, documents: [DOC_A, { ...DOC_A, id: 'doc-b', filename: 'b.txt' }], files: [{ file: 'a.txt', state: 'done', doc_id: 'doc-a', chunk_count: 2 }, { file: 'b.txt', state: 'done', doc_id: 'doc-b', chunk_count: 4 }] });

function submitPath(path: string) {
    fireEvent.change(screen.getByLabelText('Add a file or folder by path'), { target: { value: path } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
}

beforeEach(() => {
    vi.clearAllMocks();
    resetFolderJobWatchers();
    mockedApi.listDocuments.mockResolvedValue(emptyList);
    mockedApi.listIndexJobs.mockResolvedValue({ jobs: [] });
    mockedApi.uploadDocumentByPath.mockRejectedValue(
        Object.assign(new Error('C:\\reports is a folder, not a file.'), { httpStatus: 400, reason: 'is_folder' }),
    );
    useChatStore.setState({ currentSessionId: null, sessions: [], showDocLibrary: true, draftDocumentIds: [] });
});

describe('adding a folder from the library', () => {
    it('shows the files and their states while the job runs, then sums it up', async () => {
        let report: (j: IndexJob) => void = () => {};
        let finish: (j: IndexJob) => void = () => {};
        mockedApi.indexFolder.mockImplementation((_folder, _recursive, onProgress) => {
            report = onProgress ?? report;
            return new Promise<IndexJob>((resolve) => { finish = resolve; });
        });
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        await waitFor(() => expect(mockedApi.indexFolder).toHaveBeenCalled());
        await act(async () => { report(RUNNING); });

        const box = await screen.findByRole('status');
        expect(stripIsolates(box.textContent ?? '')).toContain('Adding 0 of 2 files from "reports"');
        expect(box.textContent).toContain('a.txt');
        expect(box.textContent).toContain('Reading');
        expect(box.textContent).toContain('Waiting');
        // The path box is free again while the folder goes on in the background.
        expect(screen.getByLabelText('Add a file or folder by path')).toHaveValue('');
        expect(screen.getByRole('button', { name: 'Stop adding' })).toBeEnabled();

        mockedApi.listDocuments.mockResolvedValue({ ...emptyList, documents: [DOC_A], total: 1 });
        await act(async () => { report(HALF); });
        expect(screen.getByRole('status').textContent).toContain('Embedding 3 of 9');
        // A finished file is listed before the folder is done.
        await screen.findByText('a.txt', { selector: '.doc-name' });

        await act(async () => { finish(DONE); });
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop adding' })).toBeNull());
        const notice = await screen.findByRole('status');
        expect(notice.textContent).toContain('Added 2 files from "reports".');
        expect(useChatStore.getState().draftDocumentIds).toEqual(['doc-a', 'doc-b']);
    });

    it('says which file of a folder could not be attached to the chat', async () => {
        useChatStore.setState({ currentSessionId: 's1', sessions: [{ id: 's1', title: 'Budget', document_ids: [] } as never] });
        mockedApi.indexFolder.mockResolvedValue(DONE);
        mockedApi.attachDocument.mockImplementation(async (_session, id) => {
            if (id === 'doc-b') throw new Error('API 500');
        });
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        const alert = await screen.findByRole('alert');
        expect(stripIsolates(alert.textContent ?? '')).toContain("Couldn't attach b.txt to “Budget”: API 500");
        expect(useChatStore.getState().sessions[0].document_ids).toEqual(['doc-a']);
    });

    it('stops the job from its button and says what was kept', async () => {
        let report: (j: IndexJob) => void = () => {};
        let finish: (j: IndexJob) => void = () => {};
        mockedApi.indexFolder.mockImplementation((_folder, _recursive, onProgress) => {
            report = onProgress ?? report;
            return new Promise<IndexJob>((resolve) => { finish = resolve; });
        });
        mockedApi.cancelIndexJob.mockResolvedValue({ cancelled: true, job_id: 'job-1' });
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        await waitFor(() => expect(mockedApi.indexFolder).toHaveBeenCalled());
        await act(async () => { report(HALF); });
        fireEvent.click(screen.getByRole('button', { name: 'Stop adding' }));
        await waitFor(() => expect(mockedApi.cancelIndexJob).toHaveBeenCalledWith('job-1'));

        await act(async () => {
            finish(job({ state: 'cancelled', indexed: 1, documents: [DOC_A], files: [{ file: 'a.txt', state: 'done', doc_id: 'doc-a', chunk_count: 2 }, { file: 'b.txt', state: 'cancelled' }] }));
        });
        const notice = await screen.findByRole('status');
        expect(stripIsolates(notice.textContent ?? '')).toContain('Stopped after 1 of 2 files; the ones added stay.');
        expect(notice.textContent).toContain('Added 1 file from "reports".');
    });

    it('ends a job that failed as a whole with its reason, not a spinner', async () => {
        let finish: (j: IndexJob) => void = () => {};
        mockedApi.indexFolder.mockImplementation((_folder, _recursive, onProgress) => {
            onProgress?.(RUNNING);
            return new Promise<IndexJob>((resolve) => { finish = resolve; });
        });
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        await screen.findByRole('button', { name: 'Stop adding' });
        await act(async () => {
            finish(job({
                state: 'failed', error: 'embedder could not load.',
                files: [{ file: 'a.txt', state: 'failed', error: 'embedder could not load.' }, { file: 'b.txt', state: 'failed', error: 'embedder could not load.' }],
            }));
        });

        await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop adding' })).toBeNull());
        const alert = await screen.findByRole('alert');
        expect(alert.textContent).toContain('Failed to index "reports"');
        expect(stripIsolates(alert.textContent ?? '')).toContain(
            "Adding the folder failed after 0 of 2 files: embedder could not load. The files it didn't reach are in the library with Retry.",
        );
        expect(screen.queryByText(/has no documents GAIA can index/)).toBeNull();
    });

    it('says why the job could not be stopped', async () => {
        mockedApi.indexFolder.mockImplementation((_folder, _recursive, onProgress) => {
            onProgress?.(RUNNING);
            return new Promise<IndexJob>(() => {});
        });
        mockedApi.cancelIndexJob.mockRejectedValue(new Error('This folder job has already ended'));
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        fireEvent.click(await screen.findByRole('button', { name: 'Stop adding' }));

        const alert = await screen.findByRole('alert');
        expect(alert.textContent).toContain("Couldn't stop adding the folder");
    });

    it('picks a running job back up when the dialog opens', async () => {
        mockedApi.listIndexJobs.mockResolvedValue({ jobs: [RUNNING] });
        mockedApi.watchIndexJob.mockImplementation(async (j, onProgress) => {
            onProgress?.(j);
            return new Promise<IndexJob>(() => {});
        });
        render(<DocumentLibrary />);

        const box = await screen.findByRole('status');
        expect(stripIsolates(box.textContent ?? '')).toContain('Adding 0 of 2 files from "reports"');
        expect(mockedApi.indexFolder).not.toHaveBeenCalled();
    });

    it('shows the job in a reopened dialog without following it twice', async () => {
        let report: (j: IndexJob) => void = () => {};
        let finish: (j: IndexJob) => void = () => {};
        mockedApi.indexFolder.mockImplementation(async (_folder, _recursive, onProgress) => {
            report = (j) => onProgress?.(j);
            report(RUNNING);
            return new Promise<IndexJob>((resolve) => { finish = resolve; });
        });
        const first = render(<DocumentLibrary />);
        submitPath('C:\\reports');
        await screen.findByRole('button', { name: 'Stop adding' });
        first.unmount();

        mockedApi.listIndexJobs.mockResolvedValue({ jobs: [RUNNING] });
        render(<DocumentLibrary />);
        const box = await screen.findByRole('status');
        expect(stripIsolates(box.textContent ?? '')).toContain('Adding 0 of 2 files from "reports"');
        expect(mockedApi.watchIndexJob).not.toHaveBeenCalled();

        // The one poller's reports reach the reopened dialog, its end included.
        await act(async () => { report(HALF); });
        expect(stripIsolates(screen.getByRole('status').textContent ?? '')).toContain('Adding 1 of 2 files');
        await act(async () => { report(DONE); finish(DONE); });
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop adding' })).toBeNull());
        expect(stripIsolates(document.body.textContent ?? '')).toContain('Added 2 files from "reports"');
    });

    it('shows a waiting folder file in the library by its job state, with no Cancel of its own', async () => {
        const waitingB: Document = { ...DOC_A, id: 'doc-b', filename: 'b.txt', filepath: 'C:\\reports\\b.txt', chunk_count: 0, indexing_status: 'pending' };
        mockedApi.listDocuments.mockResolvedValue({ ...emptyList, documents: [waitingB], total: 1 });
        mockedApi.indexFolder.mockImplementation((_folder, _recursive, onProgress) => {
            onProgress?.(RUNNING);
            return new Promise<IndexJob>(() => {});
        });
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        await screen.findByRole('button', { name: 'Stop adding' });
        const name = await screen.findByText('b.txt', { selector: '.doc-name' });
        const row = name.closest('.doc-row') as HTMLElement;
        await waitFor(() => expect(row.textContent).toContain('Waiting'));
        expect(screen.queryByRole('button', { name: 'Cancel indexing b.txt' })).toBeNull();
    });

    it('picks up a folder another window starts while the dialog is open', async () => {
        const waitingB: Document = { ...DOC_A, id: 'doc-b', filename: 'b.txt', filepath: 'C:\\reports\\b.txt', chunk_count: 0, indexing_status: 'pending' };
        mockedApi.listIndexJobs.mockResolvedValueOnce({ jobs: [] }).mockResolvedValue({ jobs: [RUNNING] });
        mockedApi.listDocuments.mockResolvedValue({ ...emptyList, documents: [waitingB], total: 1 });
        mockedApi.watchIndexJob.mockImplementation(async (j, onProgress) => {
            onProgress?.(j);
            return new Promise<IndexJob>(() => {});
        });
        render(<DocumentLibrary />);

        await screen.findByRole('button', { name: 'Stop adding' });
        const row = (await screen.findByText('b.txt', { selector: '.doc-name' })).closest('.doc-row') as HTMLElement;
        await waitFor(() => expect(row.textContent).toContain('Waiting'));
        expect(screen.queryByRole('button', { name: 'Cancel indexing b.txt' })).toBeNull();
    });

    it('does not attach a folder another window or the MCP tool added', async () => {
        mockedApi.listIndexJobs.mockResolvedValue({ jobs: [RUNNING] });
        mockedApi.watchIndexJob.mockResolvedValue(DONE);
        render(<DocumentLibrary />);

        await waitFor(() => expect(stripIsolates(document.body.textContent ?? '')).toContain('Added 2 files from "reports"'));
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
        expect(mockedApi.attachDocument).not.toHaveBeenCalled();
    });

    it('refuses a second folder while one is added, and keeps the first on screen', async () => {
        mockedApi.indexFolder
            .mockImplementationOnce((_folder, _recursive, onProgress) => {
                onProgress?.(RUNNING);
                return new Promise<IndexJob>(() => {});
            })
            .mockRejectedValueOnce(Object.assign(
                new Error('A folder is already being added'), { httpStatus: 409, reason: 'folder_job_running' },
            ));
        render(<DocumentLibrary />);

        submitPath('C:\\reports');
        await screen.findByRole('button', { name: 'Stop adding' });
        submitPath('C:\\minutes');

        const toast = await screen.findByRole('alert');
        expect(toast.textContent).toContain('Another folder is still being added');
        expect(stripIsolates(screen.getByRole('status').textContent ?? '')).toContain('Adding 0 of 2 files from "reports"');
    });

    it('shows a toast when the server refuses the folder', async () => {
        mockedApi.indexFolder.mockRejectedValue(
            Object.assign(new Error('Permission denied while scanning folder'), { httpStatus: 403 }),
        );
        render(<DocumentLibrary />);

        submitPath('C:\\reports');

        const toast = await screen.findByRole('alert');
        expect(toast.textContent).toContain('Permission denied while scanning folder');
        expect(screen.queryByRole('button', { name: 'Stop adding' })).toBeNull();
    });
});
