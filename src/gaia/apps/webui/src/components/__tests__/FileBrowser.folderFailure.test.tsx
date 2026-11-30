// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A folder the file browser adds says why its files failed, in the UI's language (#9382). */

import { render, screen, within, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FileBrowser } from '../FileBrowser';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { resetUiLocale, setUiLocale } from '../../test/dates';
import type { Document } from '../../types';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => true) }));

const mockedApi = vi.mocked(api);

const EMPTY: Document = {
    id: 'doc-empty', filename: 'empty.txt', filepath: '/home/user/docs/empty.txt', file_size: 0,
    chunk_count: 0, indexed_at: '', last_accessed_at: null, sessions_using: 0,
    indexing_status: 'failed', error_kind: 'empty_file', last_error: 'File is empty: empty.txt',
};

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.browseFiles.mockResolvedValue({
        current_path: '/home/user/docs',
        parent_path: '/home/user',
        entries: [
            { name: 'reports', path: '/home/user/docs/reports', type: 'folder', size: 0, extension: '', modified: '' },
            { name: 'empty.txt', path: '/home/user/docs/empty.txt', type: 'file', size: 0, extension: '.txt', modified: '' },
        ],
        quick_links: [],
    });
    mockedApi.uploadDocumentByPath.mockResolvedValue(EMPTY);
    useChatStore.setState({ currentSessionId: null, sessions: [], showFileBrowser: true, draftDocumentIds: [] });
});

afterEach(resetUiLocale);

async function add(...names: string[]) {
    render(<FileBrowser onStartChat={vi.fn()} />);
    for (const name of names) {
        const row = (await screen.findByText(name)).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
    }
    fireEvent.click(screen.getByRole('button', { name: /Add to library|إضافة إلى المكتبة/ }));
    await waitFor(() => expect(mockedApi.indexFolder).toHaveBeenCalled());
}

describe('a folder whose file GAIA could not read', () => {
    it('says the file looks damaged in Arabic, not the indexer\'s English', async () => {
        setUiLocale('ar');
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 0, failed: 1, skipped: 0,
            errors: ['broken.pdf: Could not read PDF: broken.pdf'],
            failures: [{ file: 'broken.pdf', kind: 'corrupted' }],
            documents: [],
        });

        await add('reports');

        expect(await screen.findByText(/يبدو أن الملف تالف/)).toBeInTheDocument();
        expect(screen.queryByText(/Could not read PDF/)).not.toBeInTheDocument();
    });

    it('does not take the kind of a file that failed before it', async () => {
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 0, failed: 1, skipped: 0,
            errors: ['notes.bin: Unexpected indexer error'],
            failures: [{ file: 'notes.bin', kind: null }],
            documents: [],
        });

        await add('empty.txt', 'reports');

        expect(await screen.findByText(/Unexpected indexer error/)).toBeInTheDocument();
        expect(screen.queryByText(/is empty/i)).not.toBeInTheDocument();
    });
});
