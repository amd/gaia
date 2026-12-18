// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Changes (#5278): totals, review and Undo all, with nothing run unconfirmed. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChangesSection, totalText } from '../ChangesSection';
import type { ChatFileChange, SessionChanges } from '../../../types/sessionPanel';
import { NO_CHANGES, resetPanelState, SID, stubPanelApi } from './testUtils';

vi.mock('../../../services/api');

let mocked: ReturnType<typeof stubPanelApi>;

function file(over: Partial<ChatFileChange>): ChatFileChange {
    return {
        path: 'C:\\repo\\app.py',
        change: 'edited',
        unified: '--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n',
        binary: false,
        too_large: false,
        truncated: false,
        additions: 1,
        deletions: 1,
        before_size: 6,
        after_size: 6,
        message_ids: [2, 4],
        changed_since: null,
        ...over,
    };
}

const CHANGES: SessionChanges = {
    files: [
        file({}),
        file({ path: 'C:\\repo\\util.py', change: 'created', additions: 12, deletions: 0, message_ids: [4] }),
        file({ path: 'C:\\repo\\old.txt', change: 'deleted', additions: 0, deletions: 3, message_ids: [2] }),
    ],
    totals: { files: 3, additions: 13, deletions: 4, uncounted: 0 },
    turns: 2,
    pending: false,
    untracked: [],
    incomplete: false,
};

function conflictError(detail: string) {
    // The real ApiError is mocked away; the section only reads these fields.
    return Object.assign(new Error(detail), { detail, reason: 'conflict', httpStatus: 409 });
}

beforeEach(() => {
    vi.clearAllMocks();
    mocked = stubPanelApi();
    resetPanelState();
    mocked.getSessionChanges.mockResolvedValue(CHANGES);
});

function renderSection(onJump = vi.fn(() => true), busy = false) {
    return render(<ChangesSection sessionId={SID} busy={busy} onJumpToMessage={onJump} />);
}

describe('ChangesSection', () => {
    it('shows nothing for a chat that changed no files', async () => {
        mocked.getSessionChanges.mockResolvedValue(NO_CHANGES);
        const { container } = renderSection();
        await waitFor(() => expect(mocked.getSessionChanges).toHaveBeenCalled());
        expect(container).toBeEmptyDOMElement();
    });

    it('says GAIA cannot be reached instead of the raw "Failed to fetch" (#6588)', async () => {
        mocked.getSessionChanges.mockRejectedValue(new TypeError('Failed to fetch'));
        renderSection();
        expect(await screen.findByText(/Couldn't total this chat's changes: GAIA can't be reached right now/)).toBeInTheDocument();
        expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument();
    });

    it('totals the chat and lists each file with its lines and turns', async () => {
        renderSection();
        expect(await screen.findByText('3 files changed, +13 −4')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Changes/ })).toHaveTextContent('3 files · +13 −4');
        expect(screen.getByText('app.py').closest('li')).toHaveTextContent('Edited · +1 −1 · 2 turns');
        expect(screen.getByText('util.py').closest('li')).toHaveTextContent('Created');
        expect(screen.getByText('old.txt').closest('li')).toHaveTextContent('Deleted');
    });

    it('jumps to the last turn that changed a file', async () => {
        const jump = vi.fn(() => true);
        renderSection(jump);
        fireEvent.click(await screen.findByRole('button', { name: 'Go to the last turn that changed app.py' }));
        expect(jump).toHaveBeenCalledWith(4);
    });

    it('flags a file changed outside GAIA since', async () => {
        mocked.getSessionChanges.mockResolvedValue({
            ...CHANGES,
            files: [file({ changed_since: 'changed after this turn' })],
        });
        renderSection();
        expect(await screen.findByText(/Changed outside GAIA: changed after this turn/)).toBeInTheDocument();
    });

    it('reviews every file as one diff across turns', async () => {
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: /Review changes/ }));
        const dialog = screen.getByRole('dialog', { name: "Review this chat's changes" });
        expect(dialog).toHaveTextContent('C:\\repo\\app.py');
        expect(dialog).toHaveTextContent('x = 2');
        expect(dialog).toHaveTextContent('C:\\repo\\util.py');
    });

    it('undoes everything only after confirmation', async () => {
        mocked.undoAllChanges.mockResolvedValue({
            turn_ids: ['t1', 't2'], restored: ['a', 'b'], removed: ['c'], kept_folders: [], untracked: [], incomplete: false,
        });
        mocked.listTurnChanges.mockResolvedValue({ turns: [] });
        const undone: string[] = [];
        const onUndo = (e: Event) => undone.push((e as CustomEvent<string>).detail);
        window.addEventListener('gaia:changes-undone', onUndo);
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: /Undo all/ }));
        expect(mocked.undoAllChanges).not.toHaveBeenCalled();
        const confirm = screen.getByRole('group', { name: 'Confirm undo all' });
        expect(confirm).toHaveTextContent('Put 3 files back');
        fireEvent.click(within(confirm).getByRole('button', { name: 'Undo all' }));
        await waitFor(() => expect(mocked.undoAllChanges).toHaveBeenCalledWith(SID, false));
        expect(await screen.findByRole('status')).toHaveTextContent('Undone: restored 2 files, removed 1 new file.');
        expect(undone).toEqual([SID]);
        expect(mocked.listTurnChanges).toHaveBeenCalledWith(SID);
        window.removeEventListener('gaia:changes-undone', onUndo);
        // The list empties after Undo all; the result stays readable.
        mocked.getSessionChanges.mockResolvedValue(NO_CHANGES);
        act(() => { window.dispatchEvent(new CustomEvent('gaia:changes-undone', { detail: SID })); });
        await waitFor(() => expect(screen.queryByText('app.py')).not.toBeInTheDocument());
        expect(screen.getByRole('status')).toHaveTextContent('Undone: restored 2 files');
    });

    it('cancelling Undo all runs nothing', async () => {
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: /Undo all/ }));
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(mocked.undoAllChanges).not.toHaveBeenCalled();
    });

    it('on a conflict, offers to undo anyway and only then forces', async () => {
        mocked.undoAllChanges
            .mockRejectedValueOnce(conflictError('1 file(s) changed after this chat last changed them: app.py.'))
            .mockResolvedValueOnce({ turn_ids: [], restored: ['app.py'], removed: [], kept_folders: [], untracked: [], incomplete: false });
        mocked.listTurnChanges.mockResolvedValue({ turns: [] });
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: /Undo all/ }));
        fireEvent.click(within(screen.getByRole('group', { name: 'Confirm undo all' })).getByRole('button', { name: 'Undo all' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('changed after this chat last changed them');
        expect(mocked.undoAllChanges).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole('button', { name: 'Undo anyway and lose those changes' }));
        await waitFor(() => expect(mocked.undoAllChanges).toHaveBeenLastCalledWith(SID, true));
    });

    it("can't undo while a reply is running", async () => {
        renderSection(vi.fn(() => true), true);
        expect(await screen.findByRole('button', { name: /Undo all/ })).toBeDisabled();
    });

    it('notes commands that may have changed files it cannot see', async () => {
        mocked.getSessionChanges.mockResolvedValue({
            ...CHANGES,
            incomplete: true,
            untracked: [
                { kind: 'run_python', detail: 'save totals', paths: [] },
                { kind: 'shell', detail: 'npm run build', paths: [] },
                { kind: 'run_python', detail: 'write the chart', paths: [] },
            ],
        });
        renderSection();
        const note = await screen.findByRole('note');
        expect(note).toHaveTextContent("In this chat, GAIA ran 2 Python snippets and 1 command. Undo all can't reverse their effects.");
        // A standing caveat, not an alert: read out, shown only in its ⓘ bubble, never orange.
        expect(note).toHaveClass('visually-hidden');
        expect(document.querySelector('.sp-warn-text')).toBeNull();
        const icon = screen.getByRole('button', { name: "What Undo can't restore" });
        expect(icon).not.toHaveClass('is-warning');
        fireEvent.mouseEnter(icon);
        expect(screen.getByRole('tooltip')).toHaveTextContent('Undo all can');
    });

    it('re-reads totals when a reply ends', async () => {
        const { rerender } = renderSection();
        await waitFor(() => expect(mocked.getSessionChanges).toHaveBeenCalledTimes(1));
        rerender(<ChangesSection sessionId={SID} busy onJumpToMessage={() => true} />);
        rerender(<ChangesSection sessionId={SID} busy={false} onJumpToMessage={() => true} />);
        await waitFor(() => expect(mocked.getSessionChanges).toHaveBeenCalledTimes(2));
    });
});

describe('totalText', () => {
    it('reads like a sentence', () => {
        expect(totalText(CHANGES)).toBe('3 files changed, +13 −4');
        expect(totalText({ ...CHANGES, totals: { files: 1, additions: 0, deletions: 2, uncounted: 0 } })).toBe('1 file changed, +0 −2');
    });
});

describe('ChangesSection marks hidden characters in names', () => {
    it('shows a right-to-left override as a code in the list and in the review', async () => {
        mocked.getSessionChanges.mockResolvedValue({
            ...CHANGES,
            files: [file({ path: 'C:\\repo\\invoice\u202Etxt.md', message_ids: [2] })],
            totals: { files: 1, additions: 1, deletions: 1, uncounted: 0 },
        });
        renderSection();
        const name = await waitFor(() => {
            const found = document.querySelector('.sp-change .sp-item-name');
            expect(found).not.toBeNull();
            return found!;
        });
        expect(name.textContent).toBe('invoice[U+202E]txt.md');
        expect(name.getAttribute('title')).toBe('C:\\repo\\invoice[U+202E]txt.md');

        fireEvent.click(screen.getByRole('button', { name: /Review changes/ }));
        const dialog = screen.getByRole('dialog', { name: "Review this chat's changes" });
        expect(dialog).toHaveTextContent('C:\\repo\\invoice[U+202E]txt.md');
        expect(document.body.textContent).not.toContain('\u202E');
    });
});
