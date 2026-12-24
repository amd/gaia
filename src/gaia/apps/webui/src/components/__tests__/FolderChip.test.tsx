// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SessionFolderChip, useDraftFolder } from '../FolderChip';
import * as gitApi from '../../services/gitApi';
import { useChatStore } from '../../stores/chatStore';
import { useSessionEnvironment } from '../../hooks/useSessionEnvironment';
import type { SessionEnvironment } from '../../types/sessionPanel';

vi.mock('../../hooks/useSessionEnvironment');
vi.mock('../../services/gitApi');

function withEnv(env: SessionEnvironment | null): void {
    vi.mocked(useSessionEnvironment).mockReturnValue({ env, error: null, refresh: vi.fn(), change: vi.fn() } as never);
}

const ENV: SessionEnvironment = {
    session_id: 's1',
    folders: [
        { path: 'C:\\Users\\k\\.gaia\\documents', kind: 'folder', source: 'gaia_documents', removable: false },
        { path: 'C:\\Users\\k\\Work\\gaia', kind: 'folder', source: 'working_folder', removable: false },
    ],
    removed: [],
    internet: true,
    internet_enforced: true,
    enforced: true,
};

beforeEach(() => vi.clearAllMocks());

describe('SessionFolderChip', () => {
    it("shows the chat's working folder by name, on Windows paths too", () => {
        withEnv(ENV);
        render(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        expect(screen.getByRole('button', { name: /Working folder gaia/ })).toHaveAttribute('title', 'GAIA works in C:\\Users\\k\\Work\\gaia');
    });

    it('opens where the folder can be changed', () => {
        withEnv(ENV);
        const onOpen = vi.fn();
        render(<SessionFolderChip sessionId="s1" onOpen={onOpen} />);
        fireEvent.click(screen.getByRole('button', { name: /Working folder gaia/ }));
        expect(onOpen).toHaveBeenCalledOnce();
    });

    it('shows nothing until the environment is known, or when the chat has no working folder', () => {
        withEnv(null);
        const { container, rerender } = render(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        expect(container).toBeEmptyDOMElement();
        withEnv({ ...ENV, folders: ENV.folders.slice(0, 1) });
        rerender(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        expect(container).toBeEmptyDOMElement();
    });
});

describe('a new chat in its own worktree', () => {
    function Draft({ path }: { path: string }) {
        return <>{useDraftFolder({ path, name: path.slice(1), gaia_folder: false, choosable: true } as never).chips}</>;
    }

    it('forgets the choice when GAIA moves to another folder', async () => {
        vi.mocked(gitApi.inspectFolder).mockImplementation(async (path) => ({
            repo: { root: path, name: path.slice(1), main_root: path, branch: 'main', detached: false, linked: false },
        }));
        const { rerender } = render(<Draft path="/one" />);
        fireEvent.click(await screen.findByRole('checkbox'));
        expect(useChatStore.getState().draftWorktree?.repo).toBe('/one');
        rerender(<Draft path="/two" />);
        await waitFor(() => expect(useChatStore.getState().draftWorktree).toBeNull());
        expect(await screen.findByRole('checkbox')).not.toBeChecked();
    });
});
