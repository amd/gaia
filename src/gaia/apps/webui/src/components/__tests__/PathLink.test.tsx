// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A path that can't be opened says so where it was clicked, in the answer and in a step's result. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { linkifyPaths } from '../AgentActivity';
import { MessageBubble } from '../MessageBubble';
import * as api from '../../services/api';

vi.mock('../../services/api');
const mockedApi = vi.mocked(api);

const PATH = 'C:\\work\\gone\\report.md';

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.openFileOrFolder.mockRejectedValue(new Error('File not found'));
});

it.each([
    ['an answer', () => <MessageBubble message={{ id: 1, session_id: 's', role: 'assistant', content: `Saved to \`${PATH}\`.`, created_at: '', rag_sources: null }} />],
    ['a step result', () => <div>{linkifyPaths(`Saved to '${PATH}'`)}</div>],
])('says why a path in %s could not be opened, until it opens', async (_where, view) => {
    render(view());
    const link = screen.getByRole('button', { name: PATH });
    fireEvent.click(link);
    expect((await screen.findByRole('alert')).textContent?.replace(/[\u2066-\u2069]/g, '')).toBe("Couldn't open report.md: File not found");

    mockedApi.openFileOrFolder.mockResolvedValue({ status: 'ok', path: PATH });
    fireEvent.keyDown(link, { key: 'Enter' });
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
});
