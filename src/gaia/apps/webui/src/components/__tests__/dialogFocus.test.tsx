// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Each dialog takes focus when it opens and hands it back to its opener when it closes. */

import { useState, type ReactNode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChangesReview } from '../ChangesReview';
import { ImageViewer } from '../ImageViewer';
import { NotificationCenter } from '../NotificationCenter';
import { VersionPicker } from '../VersionPicker';
import { FolderPicker } from '../session-panel/FolderPicker';
import * as api from '../../services/api';
import type { TurnChanges } from '../../types/changes';

vi.mock('../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/api')>();
    return { ...actual, browseFiles: vi.fn(), getTurnDiff: vi.fn() };
});

const TURN = {
    turn_id: 't1', session_id: 's1', message_id: 1, started_at: '', finished_at: null,
    restored_at: null, files: [], untracked: [], incomplete: false,
} as TurnChanges;

function Opener({ children }: { children: (close: () => void) => ReactNode }) {
    const [open, setOpen] = useState(false);
    return (
        <>
            <button type="button" onClick={() => setOpen(true)}>opener</button>
            {open && children(() => setOpen(false))}
        </>
    );
}

async function openFrom(ui: (close: () => void) => ReactNode) {
    render(<Opener>{ui}</Opener>);
    const opener = screen.getByRole('button', { name: 'opener' });
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole('dialog');
    return { opener, dialog };
}

const escape = () => act(() => { fireEvent.keyDown(document, { key: 'Escape' }); });

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getTurnDiff).mockResolvedValue({ files: [] } as never);
    vi.mocked(api.browseFiles).mockResolvedValue(
        { current_path: '/h', parent_path: null, entries: [], quick_links: [] } as never,
    );
    vi.stubGlobal('gaiaUpdater', {
        getStatus: vi.fn(async () => ({ status: 'idle', version: null, progress: 0, releaseNotes: null, error: null, currentVersion: '1.0.0', pinnedVersion: null })),
        check: vi.fn(async () => ({})),
        onStatusChange: vi.fn(() => () => {}),
        listReleases: vi.fn(async () => []),
        installVersion: vi.fn(),
        resumeUpdates: vi.fn(async () => ({})),
    });
});

describe('dialog focus', () => {
    const cases: Array<[string, (close: () => void) => ReactNode]> = [
        ['ChangesReview', (close) => <ChangesReview sessionId="s1" turn={TURN} onClose={close} />],
        ['ImageViewer', (close) => <ImageViewer images={[{ src: 'a.png', name: 'a' }]} index={0} onIndex={() => {}} onClose={close} />],
        ['NotificationCenter', (close) => <NotificationCenter onClose={close} />],
        ['VersionPicker', (close) => <VersionPicker onClose={close} />],
        ['FolderPicker', (close) => <FolderPicker onPick={() => {}} onClose={close} />],
    ];

    it.each(cases)('%s takes focus on open and returns it on Escape', async (_name, ui) => {
        const { opener, dialog } = await openFrom(ui);
        await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
        escape();
        await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
        expect(document.activeElement).toBe(opener);
    });

    it('NotificationCenter starts on its close button', async () => {
        const { dialog } = await openFrom((close) => <NotificationCenter onClose={close} />);
        expect(document.activeElement).toBe(dialog.querySelector('.notification-center-close'));
    });
});
