// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A folder being added lists each file with its state, and a failed file says why (#10930). */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FolderIndexProgress, folderFileReason, folderFileState } from '../FolderIndexProgress';
import { stripIsolates } from '../../i18n/registry';
import { resetUiLocale, setUiLocale } from '../../test/dates';
import type { IndexJob } from '../../types';
import type { Translate } from '../../i18n/translator';

/** A translator that answers with the key (and the params, when given), for pure helpers. */
const keyOnly = ((k: string, p?: Record<string, string>) => `${k}${p ? JSON.stringify(p) : ''}`) as unknown as Translate;

const JOB: IndexJob = {
    job_id: 'job-1',
    state: 'running',
    folder: 'C:\\Users\\me\\Documents\\reports',
    total: 5,
    indexed: 1,
    failed: 1,
    skipped: 0,
    documents: [],
    errors: ['broken.docx: RAG indexing failed for broken.docx: The file appears to be corrupted'],
    failures: [{ file: 'broken.docx', kind: 'corrupted' }],
    files: [
        { file: 'a-done.txt', state: 'done', doc_id: 'd1', chunk_count: 12 },
        { file: 'broken.docx', state: 'failed', error_kind: 'corrupted', error: 'RAG indexing failed for broken.docx: The file appears to be corrupted' },
        { file: 'big.csv', state: 'embedding', chunks_done: 412, chunks_total: 1180 },
        { file: 'scan.pdf', state: 'queued' },
        { file: 'later.md', state: 'queued' },
    ],
};

afterEach(resetUiLocale);

describe('FolderIndexProgress', () => {
    it('names the folder, counts settled files, and shows each file with its state', () => {
        render(<FolderIndexProgress job={JOB} onCancel={vi.fn().mockResolvedValue(true)} />);

        const box = screen.getByRole('status');
        expect(stripIsolates(box.textContent ?? '')).toContain('Adding 2 of 5 files from "reports"');
        const rows = box.querySelectorAll('.doc-folder-job-file');
        expect(rows).toHaveLength(5);
        expect(rows[0].textContent).toContain('a-done.txt');
        expect(rows[0].textContent).toContain('Added');
        expect(rows[2].textContent).toContain('Embedding 412 of 1,180');
        expect(rows[3].textContent).toContain('Waiting');
        expect(rows[1].className).toContain('is-failed');
    });

    it('says why a failed file could not be added, inline, in the UI language', () => {
        render(<FolderIndexProgress job={JOB} onCancel={vi.fn().mockResolvedValue(true)} />);

        const broken = screen.getByRole('status').querySelectorAll('.doc-folder-job-file')[1];
        expect(broken.querySelector('.doc-folder-job-reason')?.textContent).toBe('"broken.docx" looks damaged.');
    });

    it('falls back to the first line of the server error when the kind is unknown', () => {
        const reason = folderFileReason(keyOnly, {
            file: 'odd.txt', state: 'failed', error: 'RAG indexing failed for odd.txt: the embedder was restarting\nmore detail',
        });
        expect(reason).toBe('the embedder was restarting');
        expect(folderFileReason(keyOnly, { file: 'ok.txt', state: 'done' })).toBeNull();
    });

    it('asks to stop the job once, and offers no button once it has ended', () => {
        const onCancel = vi.fn().mockResolvedValue(true);
        const { rerender } = render(<FolderIndexProgress job={JOB} onCancel={onCancel} />);

        const stop = screen.getByRole('button', { name: 'Stop adding' });
        fireEvent.click(stop);
        expect(onCancel).toHaveBeenCalledWith('job-1');
        expect(stop).toBeDisabled();
        fireEvent.click(stop);
        expect(onCancel).toHaveBeenCalledTimes(1);

        rerender(<FolderIndexProgress job={{ ...JOB, state: 'cancelled' }} onCancel={onCancel} />);
        expect(screen.queryByRole('button', { name: 'Stop adding' })).toBeNull();
    });

    it('offers Stop again when the request to stop failed', async () => {
        const onCancel = vi.fn().mockResolvedValue(false);
        render(<FolderIndexProgress job={JOB} onCancel={onCancel} />);

        const stop = screen.getByRole('button', { name: 'Stop adding' });
        fireEvent.click(stop);
        await waitFor(() => expect(stop).toBeEnabled());
    });

    it('reads page counts while a PDF is read, and translates the states', () => {
        setUiLocale('de');
        const t = keyOnly;
        expect(folderFileState(t, { file: 'x.pdf', state: 'extracting', pages_done: 37, pages_total: 229 })).toBe(
            'docs.progress.reading{"done":"37","total":"229"}',
        );
        expect(folderFileState(t, { file: 'x.csv', state: 'extracting' })).toBe('docs.job.extracting');
        expect(folderFileState(t, { file: 'x.csv', state: 'cancelled' })).toBe('docs.job.cancelled');

        render(<FolderIndexProgress job={JOB} onCancel={vi.fn().mockResolvedValue(true)} />);
        expect(screen.getByRole('button', { name: 'Hinzufügen stoppen' })).toBeInTheDocument();
        expect(screen.getByRole('status').textContent).toContain('Hinzugefügt');
    });
});
