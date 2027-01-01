// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen, fireEvent, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentLibrary } from '../DocumentLibrary';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { Document } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

function doc(id: string, filename: string, sessions_using: number): Document {
    return {
        id, filename, filepath: `/home/me/${filename}`, file_size: 2048, chunk_count: 4,
        indexed_at: new Date().toISOString(), last_accessed_at: null, sessions_using,
        indexing_status: 'complete',
    };
}

const HERE = doc('d1', 'budget.xlsx', 2);
const ELSEWHERE = doc('d2', 'lease.pdf', 3);
const NOWHERE = doc('d3', 'garden-notes.txt', 0);

const chat = {
    id: 'sess-1', title: 'Budget review', created_at: '', updated_at: '', model: '',
    system_prompt: null, message_count: 1, document_ids: ['d1'],
};

function listing(documents: Document[]) {
    return { documents, total: documents.length, total_size_bytes: 2048 * documents.length, total_chunks: 4 };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.listDocuments.mockResolvedValue(listing([HERE, ELSEWHERE, NOWHERE]));
    useChatStore.setState({ currentSessionId: 'sess-1', sessions: [chat], documents: [], showDocLibrary: true, draftDocumentIds: [] });
});

function row(name: string): HTMLElement {
    return screen.getByText(name).closest('.doc-row') as HTMLElement;
}

describe('the library says where each document is used', () => {
    it('marks the open chat, other chats and no chat', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('budget.xlsx');

        expect(within(row('budget.xlsx')).getByText('also in 1 other chat')).toBeInTheDocument();
        expect(within(row('lease.pdf')).getByText('in 3 chats')).toBeInTheDocument();
        expect(within(row('garden-notes.txt')).getByText('not in a chat')).toBeInTheDocument();
    });

    it('lists what this chat searches first, under its own heading, instead of tagging each row', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('budget.xlsx');

        const here = screen.getByRole('region', { name: 'In this chat' });
        const other = screen.getByRole('region', { name: 'Other documents' });
        expect(within(here).getByText('budget.xlsx')).toBeInTheDocument();
        expect(within(other).getByText('lease.pdf')).toBeInTheDocument();
        expect(within(other).getByText('garden-notes.txt')).toBeInTheDocument();
        expect(here.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('calls the list "Your documents" when the open chat has none', async () => {
        mockedApi.listDocuments.mockResolvedValue(listing([ELSEWHERE, NOWHERE]));
        render(<DocumentLibrary />);
        await screen.findByText('lease.pdf');

        expect(screen.getByRole('region', { name: 'Your documents' })).toBeInTheDocument();
        expect(screen.queryByRole('region', { name: 'In this chat' })).toBeNull();
    });

    it('puts size, age and chats on one muted line under the name', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('lease.pdf');

        const meta = row('lease.pdf').querySelector('.doc-meta')!;
        expect(meta.textContent).toContain('2 KB');
        expect(meta.textContent).toContain('in 3 chats');
    });

    it('says "1 chat", not "1 chats"', async () => {
        mockedApi.listDocuments.mockResolvedValue(listing([doc('d4', 'one.pdf', 1)]));
        render(<DocumentLibrary />);

        expect(await screen.findByText('in 1 chat')).toBeInTheDocument();
    });

    it('offers a labelled add-to-this-chat button on a document the chat does not have', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('budget.xlsx');

        expect(within(row('lease.pdf')).getByRole('button', { name: 'Add lease.pdf to “Budget review”' })).toHaveAttribute('title', 'Use in “Budget review”');
        expect(within(row('budget.xlsx')).queryByRole('button', { name: /^Add budget\.xlsx/ })).toBeNull();
    });

    it('still counts the other chats right after a document is added to this one', async () => {
        mockedApi.attachDocument.mockResolvedValue(undefined);
        render(<DocumentLibrary />);
        await screen.findByText('lease.pdf');

        fireEvent.click(within(row('lease.pdf')).getByRole('button', { name: 'Add lease.pdf to “Budget review”' }));

        // The row moves up to the chat's own group, so look it up again.
        const here = await screen.findByRole('region', { name: 'In this chat' });
        await within(here).findByText('lease.pdf');
        expect(within(row('lease.pdf')).getByText('also in 3 other chats')).toBeInTheDocument();
    });
});

describe('the library filter', () => {
    it('narrows the list by name once there are enough documents to need it', async () => {
        const many = Array.from({ length: 7 }, (_, i) => doc(`m${i}`, `report-${i}.pdf`, 0));
        mockedApi.listDocuments.mockResolvedValue(listing([...many, NOWHERE]));
        render(<DocumentLibrary />);
        await screen.findByText('garden-notes.txt');

        fireEvent.change(screen.getByRole('searchbox', { name: 'Filter documents' }), { target: { value: 'GARDEN' } });

        expect(screen.getByText('garden-notes.txt')).toBeVisible();
        expect(screen.queryByText('report-0.pdf')).toBeNull();
    });

    it('says so when nothing matches', async () => {
        const many = Array.from({ length: 7 }, (_, i) => doc(`m${i}`, `report-${i}.pdf`, 0));
        mockedApi.listDocuments.mockResolvedValue(listing(many));
        render(<DocumentLibrary />);
        await screen.findByText('report-0.pdf');

        fireEvent.change(screen.getByRole('searchbox', { name: 'Filter documents' }), { target: { value: 'zzz' } });

        expect(screen.getByText('No documents match “zzz”.')).toBeInTheDocument();
    });

    it('is not shown for a short list', async () => {
        render(<DocumentLibrary />);
        await screen.findByText('budget.xlsx');

        expect(screen.queryByRole('searchbox', { name: 'Filter documents' })).toBeNull();
    });
});

it('distinguishes duplicates and searches folders beyond the first page', async () => {
    const docs = Array.from({ length: 600 }, (_, i) => ({
        ...doc(String(i), 'notes.md', 0), filepath: 'C:\\Team' + i + '\\notes.md',
    }));
    mockedApi.listDocuments.mockResolvedValue(listing(docs));
    const { container } = render(<DocumentLibrary />);
    await screen.findByText('C:\\Team0');
    expect(container.querySelectorAll('.doc-row')).toHaveLength(30);
    fireEvent.click(screen.getByText('Show 30 more'));
    expect(container.querySelectorAll('.doc-row')).toHaveLength(60);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'team599' } });
    expect(screen.getByText('C:\\Team599')).toBeVisible();
    expect(container.querySelectorAll('.doc-row')).toHaveLength(1);
    expect(screen.getByRole('button', { name: /Remove.*Team599/ })).toBeVisible();
});

it('counts only newly revealed files when failures sit beyond the first page', async () => {
    const docs = Array.from({ length: 66 }, (_, i) => doc(String(i), 'item-' + i + '.md', 0));
    for (const file of docs) delete file.indexing_status;
    docs[32].indexing_status = 'failed';
    docs[56].indexing_status = 'failed';
    mockedApi.listDocuments.mockResolvedValue(listing(docs));
    const { container } = render(<DocumentLibrary />);
    await screen.findByText('item-56.md');
    expect(container.querySelectorAll('.doc-row')).toHaveLength(32);
    fireEvent.click(screen.getByText('Show 30 more'));
    expect(container.querySelectorAll('.doc-row')).toHaveLength(62);
    fireEvent.click(screen.getByText('Show 4 more'));
    expect(container.querySelectorAll('.doc-row')).toHaveLength(66);
});
