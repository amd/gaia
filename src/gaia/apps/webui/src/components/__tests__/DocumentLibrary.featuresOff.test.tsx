// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The document library while Document search is off under Settings › Abilities. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentLibrary } from '../DocumentLibrary';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { ensureModel } from '../../stores/modelNeededStore';
import type { HarnessView } from '../../types';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => true) }));

const mockedApi = vi.mocked(api);
const NOTICE = 'The document library is turned off under Settings › Abilities › Features.';

const features = (documentSearch: boolean) =>
    ({ parts: { document_search: documentSearch } }) as unknown as HarnessView;

const DOC = {
    id: 'd1', filename: 'notes.txt', filepath: 'C:/docs/notes.txt', file_size: 10, chunk_count: 1,
    indexing_status: 'complete', indexed_at: null, last_accessed_at: null, sessions_using: 0,
};

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ currentSessionId: null, sessions: [], showDocLibrary: true, draftDocumentIds: [], documents: [], settingsSection: null });
    mockedApi.listDocuments.mockResolvedValue({ documents: [DOC], total: 1, total_size_bytes: 10, total_chunks: 1 } as never);
});

describe('document library with Document search off', () => {
    it('says so first, and turns off every way to add', async () => {
        mockedApi.getHarness.mockResolvedValue(features(false));
        render(<DocumentLibrary />);
        const notice = (await screen.findByText(NOTICE)).closest('.doc-features-off')!;
        expect(notice.parentElement!.firstElementChild).toBe(notice);
        expect(screen.getByRole('button', { name: 'Drop files here to add them' })).toHaveAttribute('aria-disabled', 'true');
        expect(screen.getByRole('textbox')).toBeDisabled();
        expect(screen.getByRole('button', { name: /Browse files/ })).toBeDisabled();
        expect(await screen.findByRole('button', { name: /^Add notes\.txt/ })).toBeDisabled();
        // Removing a document still works.
        expect(screen.getByRole('button', { name: /Remove notes\.txt/ })).toBeEnabled();
    });

    it('clicking the drop zone opens no file picker', async () => {
        mockedApi.getHarness.mockResolvedValue(features(false));
        render(<DocumentLibrary />);
        await screen.findByText(NOTICE);
        const picker = document.querySelector('.modal-overlay input[type="file"]') as HTMLInputElement;
        const click = vi.spyOn(picker, 'click');
        fireEvent.click(screen.getByRole('button', { name: 'Drop files here to add them' }));
        expect(click).not.toHaveBeenCalled();
    });

    it('its button opens Settings › Abilities and closes the library', async () => {
        mockedApi.getHarness.mockResolvedValue(features(false));
        render(<DocumentLibrary />);
        await screen.findByText(NOTICE);
        fireEvent.click(screen.getByRole('button', { name: 'Open Features' }));
        expect(useChatStore.getState().settingsSection).toBe('features');
        expect(useChatStore.getState().showDocLibrary).toBe(false);
    });

    it('with Document search on, nothing changes', async () => {
        mockedApi.getHarness.mockResolvedValue(features(true));
        render(<DocumentLibrary />);
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalled());
        expect(await screen.findByRole('button', { name: /Browse files/ })).toBeEnabled();
        expect(screen.queryByText(NOTICE)).toBeNull();
    });

    it("when Features can't be read, the library still works", async () => {
        mockedApi.getHarness.mockRejectedValue(new Error('down'));
        render(<DocumentLibrary />);
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalled());
        expect(screen.getByRole('textbox')).toBeEnabled();
        expect(screen.queryByText(NOTICE)).toBeNull();
    });

    it('an upload the server refuses because Document search is off says so in the UI words', async () => {
        mockedApi.getHarness.mockResolvedValue(features(true));
        mockedApi.uploadDocumentBlob.mockRejectedValue(Object.assign(new Error('Server sentence'), {
            httpStatus: 409, reason: 'features_documents_off', body: { status: 'features_documents_off' },
        }));
        render(<DocumentLibrary />);
        const input = document.querySelector('.modal-overlay input[type="file"]') as HTMLInputElement;
        fireEvent.change(input, { target: { files: [new File(['x'], 'notes.txt', { type: 'text/plain' })] } });
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent(NOTICE);
        expect(alert).not.toHaveTextContent('Server sentence');
        expect(screen.queryByRole('link', { name: /report this issue/i })).toBeNull();
    });

    it('an add while Document search is off never asks to download the search model, and says why it was refused', async () => {
        mockedApi.getHarness.mockResolvedValue(features(false));
        mockedApi.uploadDocumentBlob.mockRejectedValue(Object.assign(new Error('Server sentence'), {
            httpStatus: 409, reason: 'features_documents_off',
        }));
        render(<DocumentLibrary />);
        await screen.findByText(NOTICE);
        const input = document.querySelector('.modal-overlay input[type="file"]') as HTMLInputElement;
        fireEvent.change(input, { target: { files: [new File(['x'], 'notes.txt', { type: 'text/plain' })] } });
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent(NOTICE);
        expect(alert).not.toHaveTextContent('Server sentence');
        expect(mockedApi.uploadDocumentBlob).toHaveBeenCalledTimes(1);
        expect(ensureModel).not.toHaveBeenCalled();
    });

    it('a folder the server refuses for the same reason says the same', async () => {
        mockedApi.getHarness.mockResolvedValue(features(true));
        mockedApi.uploadDocumentByPath.mockRejectedValue(Object.assign(new Error('is a folder'), { httpStatus: 400, reason: 'is_folder' }));
        mockedApi.indexFolder.mockRejectedValue(Object.assign(new Error('Server sentence'), { httpStatus: 409, reason: 'features_documents_off' }));
        render(<DocumentLibrary />);
        fireEvent.change(screen.getByRole('textbox'), { target: { value: 'C:/docs/reports' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add' }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent(NOTICE);
        expect(alert).not.toHaveTextContent('Server sentence');
    });
});
