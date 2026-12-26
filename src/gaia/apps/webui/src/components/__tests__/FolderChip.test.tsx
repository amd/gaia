// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SessionFolderChip } from '../FolderChip';
import { useSessionEnvironment } from '../../hooks/useSessionEnvironment';
import type { SessionEnvironment } from '../../types/sessionPanel';

vi.mock('../../hooks/useSessionEnvironment');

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
        expect(screen.getByRole('button', { name: /Folder gaia\./ })).toHaveAttribute('title', 'GAIA works in C:\\Users\\k\\Work\\gaia.');
    });

    it('opens where the folder can be changed', () => {
        withEnv(ENV);
        const onOpen = vi.fn();
        render(<SessionFolderChip sessionId="s1" onOpen={onOpen} />);
        fireEvent.click(screen.getByRole('button', { name: /Folder gaia\./ }));
        expect(onOpen).toHaveBeenCalledOnce();
    });

    it('still shows the folder picked in New chat once the chat has started', () => {
        const added = { path: 'C:\\Users\\k\\Documents\\Harbor Coffee', kind: 'folder', source: 'added', removable: true } as const;
        withEnv({ ...ENV, folders: [ENV.folders[0], added] });
        const { rerender } = render(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        const chip = screen.getByRole('button', { name: /Folder Harbor Coffee\./ });
        expect(chip).toHaveTextContent(/^Harbor Coffee$/);
        expect(chip).toHaveAttribute('title', 'This chat can read and write C:\\Users\\k\\Documents\\Harbor Coffee.');
        withEnv({ ...ENV, folders: [...ENV.folders, added] });
        rerender(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        expect(screen.getByRole('button', { name: /Harbor Coffee, gaia/ })).toHaveTextContent('Harbor Coffee+1');
    });

    it('leaves out folders and files the user did not pick', () => {
        withEnv({ ...ENV, folders: [
            ENV.folders[0],
            { path: 'C:\\Users\\k\\Downloads', kind: 'folder', source: 'approved', removable: true },
            { path: 'C:\\Users\\k\\a.pdf', kind: 'file', source: 'added', removable: true },
        ] });
        const { container } = render(<SessionFolderChip sessionId="s1" onOpen={vi.fn()} />);
        expect(container).toBeEmptyDOMElement();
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
