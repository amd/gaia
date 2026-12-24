// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Adding a file from the file browser while Document search is off under Settings › Abilities. */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { FileBrowser } from '../FileBrowser';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { ensureModel } from '../../stores/modelNeededStore';
import type { HarnessView } from '../../types';

vi.mock('../../services/api');
vi.mock('../../stores/modelNeededStore', () => ({ ensureModel: vi.fn(async () => true) }));

const mockedApi = vi.mocked(api);

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.browseFiles.mockResolvedValue({
        current_path: '/home/user/docs',
        parent_path: '/home/user',
        entries: [{ name: 'notes.txt', path: '/home/user/docs/notes.txt', type: 'file', size: 10, extension: '.txt', modified: '' }],
        quick_links: [],
    });
    useChatStore.setState({ currentSessionId: null, sessions: [], showFileBrowser: true, draftDocumentIds: [] });
});

describe('file browser with Document search off', () => {
    it('adds without asking to download the search model, and says why the server refused', async () => {
        mockedApi.getHarness.mockResolvedValue({ parts: { document_search: false } } as unknown as HarnessView);
        mockedApi.uploadDocumentByPath.mockRejectedValue(Object.assign(new Error('Server sentence'), {
            httpStatus: 409, reason: 'features_documents_off',
        }));
        render(<FileBrowser onStartChat={vi.fn()} />);
        const row = (await screen.findByText('notes.txt')).closest('.fb-entry') as HTMLElement;
        fireEvent.click(within(row).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Add to library/ }));
        await waitFor(() => expect(mockedApi.uploadDocumentByPath).toHaveBeenCalledTimes(1));
        expect(ensureModel).not.toHaveBeenCalled();
        const toast = await screen.findByRole('alert');
        expect(toast).toHaveTextContent('The document library is turned off under Settings › Abilities › Features.');
        expect(toast).not.toHaveTextContent('Server sentence');
    });
});
