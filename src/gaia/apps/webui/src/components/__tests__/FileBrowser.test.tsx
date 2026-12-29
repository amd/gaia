// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen, within, fireEvent, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FileBrowser } from '../FileBrowser';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import type { BrowseResponse } from '../../types';
import { stripIsolates } from '../../i18n/registry';
import { ARABIC_MONTH, ENGLISH_MONTH, resetUiLocale, setUiLocale } from '../../test/dates';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const BROWSE_RESPONSE: BrowseResponse = {
    current_path: '/home/user/docs',
    parent_path: '/home/user',
    entries: [
        { name: 'report.pdf', path: '/home/user/docs/report.pdf', type: 'file', size: 1024, extension: '.pdf', modified: '' },
        { name: 'notes.txt', path: '/home/user/docs/notes.txt', type: 'file', size: 512, extension: '.txt', modified: '' },
    ],
    quick_links: [],
};

const FILE_PREVIEW = {
    path: '/home/user/docs/report.pdf',
    name: 'report.pdf',
    size: 1024,
    size_display: '1 KB',
    extension: '.pdf',
    modified: '',
    is_text: true,
    preview_lines: ['line 1', 'line 2'],
    total_lines: 2,
    columns: null,
    row_count: null,
};

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.browseFiles.mockResolvedValue(BROWSE_RESPONSE);
    mockedApi.previewFile.mockResolvedValue(FILE_PREVIEW);

    useChatStore.setState({
        currentSessionId: 'session-1',
        sessions: [],
        showFileBrowser: true,
    });
});

it('closes on Escape', async () => {
    render(<FileBrowser onStartChat={vi.fn()} />);
    await screen.findByText('report.pdf');

    fireEvent.keyDown(document, { key: 'Escape' });

    expect(useChatStore.getState().showFileBrowser).toBe(false);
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
    const { unmount } = render(<FileBrowser onStartChat={vi.fn()} />);
    await screen.findByText('report.pdf');

    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
    unmount();
    expect(trigger).toHaveFocus();
    trigger.remove();
});

describe('FileBrowser row selection', () => {
    it('clicking a file row selects it and enables Index Selected and Ask Agent', async () => {
        render(<FileBrowser onStartChat={vi.fn()} />);

        // Wait for the directory listing to load
        const fileName = await screen.findByText('report.pdf');
        const row = fileName.closest('.fb-entry') as HTMLElement;
        expect(row).toBeTruthy();

        const indexBtn = screen.getByRole('button', { name: /Add to library/i });
        const askBtn = screen.getByRole('button', { name: /Ask GAIA about these/i });

        // Both buttons disabled before selection
        expect(indexBtn).toBeDisabled();
        expect(askBtn).toBeDisabled();

        // Click the row to select
        fireEvent.click(row);

        // After clicking the row the file should be selected
        await waitFor(() => {
            expect(indexBtn).not.toBeDisabled();
            expect(askBtn).not.toBeDisabled();
        });

        // The checkbox inside the row should now be checked
        const checkbox = within(row).getByRole('checkbox');
        expect(checkbox).toBeChecked();
    });

    it('clicking the preview icon previews without selecting the file', async () => {
        render(<FileBrowser onStartChat={vi.fn()} />);

        const fileName = await screen.findByText('report.pdf');
        const row = fileName.closest('.fb-entry') as HTMLElement;
        expect(row).toBeTruthy();

        const indexBtn = screen.getByRole('button', { name: /Add to library/i });
        const askBtn = screen.getByRole('button', { name: /Ask GAIA about these/i });

        // Click the preview button inside the row
        const previewBtn = within(row).getByRole('button', { name: /Preview/i });
        fireEvent.click(previewBtn);

        // Names the chat: away from the PC, previews read only that chat's folders.
        await waitFor(() => {
            expect(mockedApi.previewFile).toHaveBeenCalledWith('/home/user/docs/report.pdf', undefined, 'session-1');
        });

        // Checkbox should stay unchecked
        const checkbox = within(row).getByRole('checkbox');
        expect(checkbox).not.toBeChecked();

        // Buttons should still be disabled (no selection happened)
        expect(indexBtn).toBeDisabled();
        expect(askBtn).toBeDisabled();
    });

    it('checkbox toggles selection on and off (regression guard)', async () => {
        render(<FileBrowser onStartChat={vi.fn()} />);

        const fileName = await screen.findByText('notes.txt');
        const row = fileName.closest('.fb-entry') as HTMLElement;
        expect(row).toBeTruthy();

        const indexBtn = screen.getByRole('button', { name: /Add to library/i });
        const askBtn = screen.getByRole('button', { name: /Ask GAIA about these/i });

        const checkbox = within(row).getByRole('checkbox');

        // Initially unchecked, buttons disabled
        expect(checkbox).not.toBeChecked();
        expect(indexBtn).toBeDisabled();
        expect(askBtn).toBeDisabled();

        // Click checkbox to select
        fireEvent.click(checkbox);

        await waitFor(() => {
            expect(checkbox).toBeChecked();
            expect(indexBtn).not.toBeDisabled();
            expect(askBtn).not.toBeDisabled();
        });

        // Click checkbox again to deselect
        fireEvent.click(checkbox);

        await waitFor(() => {
            expect(checkbox).not.toBeChecked();
            expect(indexBtn).toBeDisabled();
            expect(askBtn).toBeDisabled();
        });
    });
});

describe('FileBrowser search truncation', () => {
    const runSearch = async (truncated: boolean) => {
        mockedApi.searchFiles.mockResolvedValue({
            results: [
                { name: 'report.pdf', path: '/home/user/docs/report.pdf', size: 1024, size_display: '1 KB', extension: '.pdf', modified: '', directory: '/home/user/docs' },
            ],
            total: 1,
            query: 'report',
            searched_locations: ['/home/user/Documents'],
            truncated,
        });
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('report.pdf');
        const input = screen.getByPlaceholderText('Search files on your PC...');
        fireEvent.change(input, { target: { value: 'report' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await screen.findByText(/Found 1 result/);
    };

    it('says the search stopped early when the backend truncated the walk', async () => {
        await runSearch(true);
        expect(screen.getByText(/Search stopped early/)).toBeInTheDocument();
    });

    it('shows no truncation note for a complete search', async () => {
        await runSearch(false);
        expect(screen.queryByText(/Search stopped early/)).not.toBeInTheDocument();
    });
});

describe('FileBrowser Index Selected', () => {
    const DOC = {
        id: 'doc-1', filename: 'notes.txt', filepath: '/home/user/docs/notes.txt', file_size: 512,
        chunk_count: 1, indexed_at: '', last_accessed_at: null, sessions_using: 1, indexing_status: 'complete',
    };

    beforeEach(() => {
        useChatStore.setState({
            sessions: [{ id: 'session-1', title: 'Chat', document_ids: [] } as never],
            documents: [],
        });
        mockedApi.uploadDocumentByPath.mockResolvedValue(DOC as never);
        mockedApi.listDocuments.mockResolvedValue({
            documents: [DOC] as never, total: 1, total_size_bytes: 512, total_chunks: 1,
        });
    });

    async function indexNotes() {
        render(<FileBrowser onStartChat={vi.fn()} />);
        const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Add to library/i }));
        await waitFor(() => expect(mockedApi.uploadDocumentByPath).toHaveBeenCalled());
    }

    it('refreshes the document list so the chat bar shows the new document', async () => {
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        await indexNotes();
        await waitFor(() => expect(useChatStore.getState().documents.map((d) => d.id)).toEqual(['doc-1']));
        expect(useChatStore.getState().sessions[0].document_ids).toEqual(['doc-1']);
    });

    it('adds an indexing file to the library without waiting for it', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue({ ...DOC, indexing_status: 'indexing', chunk_count: 0 });
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        await indexNotes();
        expect(await screen.findByText('Added 1 file')).toBeInTheDocument();
        expect(mockedApi.getDocumentStatus).not.toHaveBeenCalled();
    });

    it('does not list a document on the chat when attaching it failed', async () => {
        mockedApi.attachDocument.mockRejectedValue(new Error('API 500'));
        await indexNotes();
        await waitFor(() => expect(mockedApi.attachDocument).toHaveBeenCalled());
        await waitFor(() => expect(screen.queryByText(/Adding 1 file/)).not.toBeInTheDocument());
        expect(useChatStore.getState().sessions[0].document_ids).toEqual([]);
        expect(document.querySelector('.upload-error-toast')?.textContent?.replace(/[\u2066-\u2069]/g, ''))
            .toBe("Couldn't attach notes.txt to “New chat”: API 500");
        expect(screen.queryByText('Added 1 file')).toBeNull();
    });

    it('says the file was added, not indexed', async () => {
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        await indexNotes();
        expect(await screen.findByText('Added 1 file')).toBeInTheDocument();
        expect(screen.queryByText(/indexed/i)).not.toBeInTheDocument();
    });

    it('blames the model server, not the file, without the connection error', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValue({
            ...DOC, indexing_status: 'failed', error_kind: 'model_server_down',
            last_error: "Lemonade Server is not reachable: HTTPConnectionPool(host='127.0.0.1') [WinError 10061]",
        } as never);
        await indexNotes();
        await waitFor(() => expect(document.querySelector('.upload-error-toast')).not.toBeNull());
        const toast = document.querySelector('.upload-error-toast')!;
        expect(toast).toHaveTextContent("GAIA's model server isn't answering");
        expect(toast.textContent).not.toMatch(/HTTPConnectionPool|WinError/);
    });
});

describe('FileBrowser Ask Agent', () => {
    const DOC = {
        id: 'doc-1', filename: 'notes.txt', filepath: '/home/user/docs/notes.txt', file_size: 512,
        chunk_count: 1, indexed_at: '', last_accessed_at: null, sessions_using: 0, indexing_status: 'complete' as const,
    };

    beforeEach(() => {
        useChatStore.setState({ sessions: [], documents: [], draftDocumentIds: [], pendingPrompt: null });
        mockedApi.uploadDocumentByPath.mockResolvedValue(DOC as never);
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        mockedApi.listDocuments.mockResolvedValue({
            documents: [DOC] as never, total: 1, total_size_bytes: 512, total_chunks: 1,
        });
    });

    async function askAboutNotes(onStartChat = vi.fn().mockResolvedValue(true)) {
        render(<FileBrowser onStartChat={onStartChat} />);
        const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i }));
        await waitFor(() => expect(useChatStore.getState().showFileBrowser).toBe(false));
        return onStartChat;
    }

    describe('asking about a large file', () => {
        const active = { id: DOC.id, indexing_status: 'indexing', is_active: true, chunk_count: 0, progress: null };

        async function start() {
            const onStartChat = vi.fn().mockResolvedValue(true);
            mockedApi.uploadDocumentByPath.mockResolvedValue({ ...DOC, indexing_status: 'indexing', chunk_count: 0 });
            render(<FileBrowser onStartChat={onStartChat} />);
            const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
            fireEvent.click(within(row).getByRole('checkbox'));
            vi.useFakeTimers();
            await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i })); });
            return onStartChat;
        }

        const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        afterEach(() => { vi.useRealTimers(); });

        it.each(['session-1', null])('waits before asking in chat %s', async (currentSessionId) => {
            useChatStore.setState({ currentSessionId });
            mockedApi.getDocumentStatus.mockResolvedValueOnce(active)
                .mockResolvedValue({ ...active, indexing_status: 'complete', is_active: false, chunk_count: 9 });
            const onStartChat = await start();
            expect(onStartChat).not.toHaveBeenCalled();
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(useChatStore.getState().showFileBrowser).toBe(true);

            await tick();
            await tick();
            const text = 'Please analyze this document for me: notes.txt';
            if (currentSessionId) {
                expect(useChatStore.getState().pendingPrompt).toEqual({ sessionId: currentSessionId, text });
                expect(mockedApi.attachDocument).toHaveBeenCalledOnce();
            } else {
                expect(onStartChat).toHaveBeenCalledWith(text, [DOC.id]);
                expect(useChatStore.getState().draftDocumentIds).toEqual([]);
            }
        });

        it.each(['cancelled', 'failed', 'missing'])('does not ask about a %s file', async (indexing_status) => {
            mockedApi.getDocumentStatus.mockResolvedValue({ ...active, indexing_status, is_active: false });
            const onStartChat = await start();
            await tick();
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(onStartChat).not.toHaveBeenCalled();
            expect(mockedApi.attachDocument).not.toHaveBeenCalled();
            expect(screen.getByRole('alert')).toBeInTheDocument();
        });

        it('explains a model outage using the failed library row', async () => {
            mockedApi.getDocumentStatus.mockResolvedValue({ ...active, indexing_status: 'failed', is_active: false });
            mockedApi.listDocuments.mockResolvedValue({
                documents: [{ ...DOC, indexing_status: 'failed', chunk_count: 0, error_kind: 'model_server_down' }],
                total: 1, total_size_bytes: 512, total_chunks: 0,
            });
            await start();
            await tick();
            expect(screen.getByRole('alert')).toHaveTextContent("GAIA's model server isn't answering");
            expect(useChatStore.getState().pendingPrompt).toBeNull();
        });

        it.each(['Escape', 'switch chat'])('leaves the draft alone on %s during a refresh', async (action) => {
            useChatStore.setState({ currentSessionId: null, draftDocumentIds: ['existing'] });
            mockedApi.getDocumentStatus.mockResolvedValue({ ...active, indexing_status: 'complete', is_active: false });
            let finish!: () => void;
            mockedApi.listDocuments.mockImplementationOnce(() => new Promise(resolve => {
                finish = () => resolve({ documents: [DOC], total: 1, total_size_bytes: 512, total_chunks: 1 });
            }));
            const onStartChat = await start();
            await tick();
            expect(mockedApi.listDocuments).toHaveBeenCalledOnce();
            if (action === 'Escape') {
                fireEvent.keyDown(document, { key: 'Escape' });
            } else {
                act(() => useChatStore.setState({ currentSessionId: 'session-2' }));
            }
            await act(async () => { finish(); });
            expect(useChatStore.getState().draftDocumentIds).toEqual(['existing']);
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(onStartChat).not.toHaveBeenCalled();
            expect(mockedApi.attachDocument).not.toHaveBeenCalled();
        });

        it('abandons the question if the user changes chats during indexing and returns', async () => {
            useChatStore.setState({ currentSessionId: null });
            mockedApi.getDocumentStatus.mockResolvedValueOnce(active)
                .mockResolvedValue({ ...active, indexing_status: 'complete', is_active: false });
            const onStartChat = await start();
            act(() => useChatStore.setState({ currentSessionId: 'session-2' }));
            act(() => useChatStore.setState({ currentSessionId: null }));
            await tick();
            expect(useChatStore.getState().draftDocumentIds).toEqual([]);
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(onStartChat).not.toHaveBeenCalled();
        });

        it('stops waiting on Escape without asking later', async () => {
            mockedApi.getDocumentStatus.mockResolvedValue(active);
            await start();
            fireEvent.keyDown(document, { key: 'Escape' });
            const calls = mockedApi.getDocumentStatus.mock.calls.length;
            await tick();
            expect(mockedApi.getDocumentStatus).toHaveBeenCalledTimes(calls);
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(mockedApi.attachDocument).not.toHaveBeenCalled();
        });

        it('keeps waiting for a long book while the page count advances', async () => {
            mockedApi.getDocumentStatus.mockResolvedValue(active);
            await start();
            await tick();
            mockedApi.getDocumentStatus.mockResolvedValue({
                ...active, progress: { phase: 'reading', done: 17, total: 69 },
            });
            vi.setSystemTime(Date.now() + 9 * 60_000);
            await tick();
            vi.setSystemTime(Date.now() + 9 * 60_000);
            await tick();
            expect(screen.queryByRole('alert')).toBeNull();
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            mockedApi.getDocumentStatus.mockResolvedValue({ ...active, indexing_status: 'complete', chunk_count: 7 });
            await tick();
            expect(useChatStore.getState().pendingPrompt?.text).toContain('notes.txt');
        });

        it('gives up on stalled progress without sending a question', async () => {
            mockedApi.getDocumentStatus.mockResolvedValue(active);
            await start();
            await tick();
            vi.setSystemTime(Date.now() + 10 * 60_000);
            await tick();
            expect(useChatStore.getState().pendingPrompt).toBeNull();
            expect(screen.getByRole('alert')).toHaveTextContent(/timed out/i);
        });
    });

    it('does not replace the browser request waiting in the chat', async () => {
        const first = { sessionId: 'session-1', text: 'Inspect this page', browser: true };
        useChatStore.setState({ pendingPrompt: first });
        render(<FileBrowser onStartChat={vi.fn()} />);
        const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        expect(screen.getByRole('button', { name: /Ask GAIA about these/i })).toBeDisabled();
        expect(screen.getByText('Wait for the chat to open, then add your files.')).toBeVisible();
        expect(useChatStore.getState().pendingPrompt).toBe(first);
        expect(mockedApi.uploadDocumentByPath).not.toHaveBeenCalled();
    });

    it('starts a new chat about the file from the new-chat screen (#5924)', async () => {
        useChatStore.setState({ currentSessionId: null });
        const onStartChat = await askAboutNotes();
        expect(onStartChat).toHaveBeenCalledWith('Please analyze this document for me: notes.txt', [DOC.id]);
        // Nothing is left waiting to fire into whichever chat opens next.
        expect(useChatStore.getState().pendingPrompt).toBeNull();
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
    });

    it('asks nothing when the file could not be attached, and says so', async () => {
        useChatStore.setState({ currentSessionId: 'session-1', sessions: [{ id: 'session-1', title: 'Chat', document_ids: [] } as never], showFileBrowser: true });
        mockedApi.attachDocument.mockRejectedValue(new Error('API 500'));
        render(<FileBrowser onStartChat={vi.fn()} />);
        const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i }));
        expect(await screen.findByText(/Couldn't attach/)).toBeInTheDocument();
        expect(useChatStore.getState().pendingPrompt).toBeNull();
        expect(useChatStore.getState().showFileBrowser).toBe(true);
        expect(within(row).getByRole('checkbox')).toBeChecked();
    });

    it('asks about the files that were attached and stays open to name the one that was not', async () => {
        useChatStore.setState({ currentSessionId: 'session-1', sessions: [{ id: 'session-1', title: 'Chat', document_ids: [] } as never], showFileBrowser: true });
        mockedApi.uploadDocumentByPath.mockImplementation(async (path) => (
            path.endsWith('.pdf') ? { ...DOC, id: 'doc-2', filename: 'report.pdf' } : DOC
        ) as never);
        mockedApi.attachDocument.mockImplementation(async (_session, id) => {
            if (id === 'doc-2') throw new Error('API 500');
        });
        render(<FileBrowser onStartChat={vi.fn()} />);
        for (const name of ['notes.txt', 'report.pdf']) {
            const row = (await screen.findByText(name)).closest('.fb-entry') as HTMLElement;
            fireEvent.click(within(row).getByRole('checkbox'));
        }
        fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i }));
        expect((await screen.findByText(/Couldn't attach/)).textContent).toContain('report.pdf');
        expect(useChatStore.getState().pendingPrompt).toEqual({ sessionId: 'session-1', text: 'Please analyze this document for me: notes.txt' });
        expect(useChatStore.getState().sessions[0].document_ids).toEqual(['doc-1']);
        expect(useChatStore.getState().showFileBrowser).toBe(true);
    });

    it('asks only about ready files and keeps a cancelled file selected for retry', async () => {
        mockedApi.uploadDocumentByPath.mockResolvedValueOnce(DOC as never).mockResolvedValueOnce({
            ...DOC, id: 'doc-2', filename: 'report.pdf', indexing_status: 'indexing', chunk_count: 0,
        });
        mockedApi.getDocumentStatus.mockResolvedValue({
            id: 'doc-2', indexing_status: 'cancelled', is_active: false, chunk_count: 0, progress: null,
        });
        render(<FileBrowser onStartChat={vi.fn()} />);
        for (const name of ['notes.txt', 'report.pdf']) {
            const row = (await screen.findByText(name)).closest('.fb-entry') as HTMLElement;
            fireEvent.click(within(row).getByRole('checkbox'));
        }
        fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent(/report.pdf.*cancelled/i);
        expect(within(alert).queryByRole('link')).toBeNull();
        expect(useChatStore.getState().pendingPrompt?.text).toBe('Please analyze this document for me: notes.txt');
        expect(useChatStore.getState().showFileBrowser).toBe(true);
        const row = screen.getByText('report.pdf').closest('.fb-entry') as HTMLElement;
        expect(within(row).getByRole('checkbox')).toBeChecked();
    });

    it('sends into the open chat and only that chat', async () => {
        const onStartChat = await askAboutNotes();
        expect(onStartChat).not.toHaveBeenCalled();
        expect(useChatStore.getState().pendingPrompt).toEqual({
            sessionId: 'session-1', text: 'Please analyze this document for me: notes.txt',
        });
    });
});

describe('FileBrowser hidden entries', () => {
    const HOME: BrowseResponse = {
        current_path: '/home/user',
        parent_path: '/home',
        entries: [
            { name: '.config', path: '/home/user/.config', type: 'folder', size: 0, extension: '', modified: '' },
            { name: '.env', path: '/home/user/.env', type: 'file', size: 10, extension: '', modified: '' },
            { name: 'Documents', path: '/home/user/Documents', type: 'folder', size: 0, extension: '', modified: '' },
        ],
        quick_links: [],
    };

    it('hides dot entries until Show hidden is turned on', async () => {
        mockedApi.browseFiles.mockResolvedValue(HOME);
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('Documents');
        expect(screen.queryByText('.config')).toBeNull();
        expect(screen.queryByText('.env')).toBeNull();

        fireEvent.click(screen.getByRole('checkbox', { name: 'Show hidden' }));

        expect(screen.getByText('.config')).toBeTruthy();
        expect(screen.getByText('.env')).toBeTruthy();
    });

    it('drops a hidden selection when Show hidden is turned off', async () => {
        mockedApi.browseFiles.mockResolvedValue(HOME);
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('Documents');
        const toggle = screen.getByRole('checkbox', { name: 'Show hidden' });
        fireEvent.click(toggle);
        fireEvent.click(screen.getByRole('checkbox', { name: 'Select .env' }));
        expect(screen.getByRole('button', { name: /Add to library/i })).toBeEnabled();

        fireEvent.click(toggle);

        expect(screen.getByRole('button', { name: /Add to library/i })).toBeDisabled();
    });

    it('explains a folder that holds only hidden items', async () => {
        mockedApi.browseFiles.mockResolvedValue({ ...HOME, entries: HOME.entries.slice(0, 2) });
        render(<FileBrowser onStartChat={vi.fn()} />);
        expect(await screen.findByText(/Only hidden items here/)).toBeTruthy();
    });
});

describe('FileBrowser hidden selections from search', () => {
    const HOME: BrowseResponse = {
        current_path: '/home/user',
        parent_path: '/home',
        entries: [
            { name: 'Documents', path: '/home/user/Documents', type: 'folder', size: 0, extension: '', modified: '' },
        ],
        quick_links: [],
    };
    const RESULTS = {
        results: [
            { name: '.env', path: '/home/user/.env', size: 10, size_display: '10 B', extension: '', modified: '', directory: '/home/user' },
            { name: 'notes.txt', path: '/home/user/notes.txt', size: 10, size_display: '10 B', extension: '.txt', modified: '', directory: '/home/user' },
        ],
        total: 2,
        query: 'e',
        searched_locations: ['/home/user'],
        truncated: false,
    };

    const searchAndTick = async (names: string[], showHidden = false) => {
        mockedApi.browseFiles.mockResolvedValue(HOME);
        mockedApi.searchFiles.mockResolvedValue(RESULTS);
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('Documents');
        if (showHidden) fireEvent.click(screen.getByRole('checkbox', { name: 'Show hidden' }));
        const input = screen.getByPlaceholderText('Search files on your PC...');
        fireEvent.change(input, { target: { value: 'e' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await screen.findByText(/Found 2 result/);
        for (const name of names) {
            fireEvent.click(screen.getByRole('checkbox', { name: `Select ${name}` }));
        }
    };

    it('keeps a hidden file ticked while its search results are on screen', async () => {
        await searchAndTick(['.env']);
        expect(screen.getByText('1 item selected')).toBeInTheDocument();
    });

    it('drops a hidden file ticked in search on Back to browsing', async () => {
        await searchAndTick(['.env', 'notes.txt']);
        fireEvent.click(screen.getByRole('button', { name: 'Back to browsing' }));
        expect(await screen.findByText('1 item selected')).toBeInTheDocument();
    });

    it('drops a hidden file ticked in search when the search is cleared', async () => {
        await searchAndTick(['.env']);
        fireEvent.click(screen.getByRole('button', { name: 'Clear search' }));
        await waitFor(() => expect(screen.getByRole('button', { name: /Add to library/i })).toBeDisabled());
    });

    it('drops a hidden file with a Windows path on Back to browsing', async () => {
        mockedApi.browseFiles.mockResolvedValue(HOME);
        mockedApi.searchFiles.mockResolvedValue({
            ...RESULTS,
            results: [{ ...RESULTS.results[0], path: 'C:' + String.fromCharCode(92) + 'Users' + String.fromCharCode(92) + '.env' }],
            total: 1,
        });
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('Documents');
        const input = screen.getByPlaceholderText('Search files on your PC...');
        fireEvent.change(input, { target: { value: 'e' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await screen.findByText(/Found 1 result/);
        fireEvent.click(screen.getByRole('checkbox', { name: 'Select .env' }));
        fireEvent.click(screen.getByRole('button', { name: 'Back to browsing' }));
        await waitFor(() => expect(screen.getByRole('button', { name: /Add to library/i })).toBeDisabled());
    });

    it('keeps a hidden file ticked in search when Show hidden is on', async () => {
        await searchAndTick(['.env'], true);
        fireEvent.click(screen.getByRole('button', { name: 'Back to browsing' }));
        expect(await screen.findByText('1 item selected')).toBeInTheDocument();
    });
});

describe('FileBrowser dates follow the interface language', () => {
    afterEach(resetUiLocale);

    it('shows an older file date in Arabic in an Arabic UI', async () => {
        setUiLocale('ar');
        mockedApi.browseFiles.mockResolvedValue({
            ...BROWSE_RESPONSE,
            entries: [{ ...BROWSE_RESPONSE.entries[0], modified: '2025-03-14T10:00:00Z' }],
        });
        render(<FileBrowser onStartChat={vi.fn()} />);
        const name = await screen.findByText('report.pdf');
        const date = stripIsolates(name.closest('.fb-entry')!.querySelector('.fb-entry-date')!.textContent ?? '');
        expect(date).toMatch(ARABIC_MONTH);
        expect(date).not.toMatch(ENGLISH_MONTH);
    });
});

it('marks a right-to-left override in entry names, paths, buttons, quick links, the path bar and the preview', async () => {
    const rlo = String.fromCodePoint(0x202e);
    const name = `report${rlo}txt.md`;
    mockedApi.browseFiles.mockResolvedValue({
        current_path: `/home/u${rlo}x`,
        parent_path: '/home',
        entries: [{ name, path: `/home/u/${name}`, type: 'file', size: 10, extension: '.md', modified: '' }],
        quick_links: [{ name: `Docs${rlo}x`, path: `/home/docs${rlo}x`, icon: 'folder' }],
    });
    mockedApi.previewFile.mockResolvedValue({ ...FILE_PREVIEW, name, path: `/home/u/${name}`, preview_lines: [`a ${rlo}b`] });
    render(<FileBrowser onStartChat={vi.fn()} />);
    const shown = await screen.findByText('report[U+202E]txt.md');
    expect(shown).toHaveAttribute('title', '/home/u/report[U+202E]txt.md');
    expect(screen.getByRole('checkbox', { name: 'Select report[U+202E]txt.md' })).toBeInTheDocument();
    expect(screen.getByText('Docs[U+202E]x').closest('button')).toHaveAttribute('title', '/home/docs[U+202E]x');
    expect(screen.getByRole('button', { name: 'u[U+202E]x' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Preview report[U+202E]txt.md' }));
    expect(await screen.findByText('a [U+202E]b')).toBeInTheDocument();
    expect(document.querySelector('.fb-preview-name')!.textContent).toBe('report[U+202E]txt.md');
    expect(document.body.innerHTML).not.toContain(rlo);
});

describe('unreadable folder', () => {
    const osDenied = () => Object.assign(new Error('Permission denied for this directory'), { httpStatus: 403, reason: 'os_denied' });

    it('clears the previous folder and names the folder that could not be opened', async () => {
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('report.pdf');

        mockedApi.browseFiles.mockRejectedValueOnce(osDenied());
        fireEvent.click(screen.getByRole('button', { name: 'docs' }));

        expect(await screen.findByText(/cannot open the folder "docs"/)).toBeTruthy();
        expect(screen.queryByText('report.pdf')).toBeNull();
        expect(screen.queryByText('This folder is empty')).toBeNull();
        expect(screen.getByRole('button', { name: 'docs' })).toBeTruthy();
    });

    it('keeps the backend text for the outside-home 403', async () => {
        render(<FileBrowser onStartChat={vi.fn()} />);
        await screen.findByText('report.pdf');

        mockedApi.browseFiles.mockRejectedValueOnce(
            Object.assign(new Error('Access restricted to files under: /home/user'), { httpStatus: 403, reason: null }),
        );
        fireEvent.click(screen.getByRole('button', { name: 'user' }));

        expect(await screen.findByText('Access restricted to files under: /home/user')).toBeTruthy();
        expect(screen.queryByText(/cannot open the folder/)).toBeNull();
        expect(screen.getByText('report.pdf')).toBeTruthy();
    });
});

describe('FileBrowser relative dates', () => {
    async function dateFor(msAgo: number): Promise<string> {
        mockedApi.browseFiles.mockResolvedValue({
            ...BROWSE_RESPONSE,
            entries: [{ ...BROWSE_RESPONSE.entries[0], modified: new Date(Date.now() - msAgo).toISOString() }],
        });
        const { unmount } = render(<FileBrowser onStartChat={vi.fn()} />);
        const name = await screen.findByText('report.pdf');
        const text = stripIsolates(name.closest('.fb-entry')!.querySelector('.fb-entry-date')!.textContent ?? '');
        unmount();
        return text;
    }

    it('counts minutes under an hour instead of saying just now', async () => {
        expect(await dateFor(20_000)).toBe('just now');
        expect(await dateFor(40 * 60_000)).toBe('40m ago');
        expect(await dateFor(3 * 3_600_000)).toBe('3h ago');
    });
});

describe('FileBrowser in Arabic', () => {
    afterEach(resetUiLocale);

    it('shows the title, quick links, search controls and empty state in Arabic', async () => {
        mockedApi.browseFiles.mockResolvedValue({
            ...BROWSE_RESPONSE,
            entries: [],
            quick_links: [
                { name: 'Home', path: '/x', icon: 'home' },
                { name: 'Desktop', path: '/x/Desktop', icon: 'desktop' },
                { name: 'Documents', path: '/x/Documents', icon: 'documents' },
                { name: 'Downloads', path: '/x/Downloads', icon: 'download' },
            ],
        });
        setUiLocale('ar');
        render(<FileBrowser onStartChat={vi.fn()} />);

        const dialog = await screen.findByRole('dialog');
        await waitFor(() => expect(stripIsolates(dialog.textContent ?? '')).toContain('هذا المجلد فارغ'));
        const text = stripIsolates(dialog.textContent ?? '');
        for (const word of ['متصفح الملفات', 'الرئيسية', 'سطح المكتب', 'المستندات', 'التنزيلات', 'إظهار المخفية']) {
            expect(text).toContain(word);
        }
        expect(within(dialog).getByPlaceholderText(/ابحث عن ملفات على جهازك/)).toBeInTheDocument();
        expect(within(dialog).getByRole('combobox', { name: /تصفية حسب نوع الملف/ })).toHaveDisplayValue(/كل الملفات/);
    });
});

describe('FileBrowser folder add', () => {
    const DOC = {
        id: 'doc-1', filename: 'report.md', filepath: '/home/user/docs/scan/report.md', file_size: 512,
        chunk_count: 1, indexed_at: '', last_accessed_at: null, sessions_using: 1, indexing_status: 'complete',
    };

    beforeEach(() => {
        useChatStore.setState({
            sessions: [{ id: 'session-1', title: 'Chat', document_ids: [] } as never],
            documents: [],
        });
        mockedApi.browseFiles.mockResolvedValue({
            ...BROWSE_RESPONSE,
            entries: [{ name: 'scan', path: '/home/user/docs/scan', type: 'folder', size: 0, extension: '', modified: '' }],
        });
        mockedApi.attachDocument.mockResolvedValue(undefined as never);
        mockedApi.listDocuments.mockResolvedValue({
            documents: [DOC] as never, total: 1, total_size_bytes: 512, total_chunks: 1,
        });
    });

    async function addScanFolder() {
        render(<FileBrowser onStartChat={vi.fn()} />);
        const row = (await screen.findByText('scan')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Add to library/i }));
        await waitFor(() => expect(mockedApi.indexFolder).toHaveBeenCalled());
    }

    it('counts the files a folder failed on and refreshes the library to show them', async () => {
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 1, skipped: 0, skipped_images: 0,
            errors: ['contract_summary.txt: the embedder was restarting'], documents: [DOC],
        } as never);

        await addScanFolder();

        expect(await screen.findByText('Done: 1 added, 1 failed')).toBeInTheDocument();
        expect(mockedApi.listDocuments).toHaveBeenCalled();
    });

    it("says how many of a folder's images were left out", async () => {
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 0, skipped_images: 2, errors: [], documents: [DOC],
        } as never);

        await addScanFolder();

        expect(await screen.findByText(
            'Added 1 file Left out 2 images: add them one at a time and GAIA will read them.',
        )).toBeInTheDocument();
    });

    it('names skipped files from a folder and why', async () => {
        mockedApi.indexFolder.mockResolvedValue({
            indexed: 1, failed: 0, skipped: 2, skipped_images: 0,
            skipped_files: [
                { file: 'program.exe', reason: 'unsupported_type' },
                { file: 'secrets.json', reason: 'credential_file' },
            ],
            skipped_files_truncated: false,
            errors: [], documents: [DOC],
        } as never);

        await addScanFolder();

        await waitFor(() => expect(document.querySelector('.fb-index-status')).not.toBeNull());
        const text = stripIsolates(document.querySelector('.fb-index-status')?.textContent ?? '');
        expect(text).toContain("Credential files GAIA won't add: secrets.json");
        expect(text).not.toContain('Showing the first 50 skipped files.');
    });
});
