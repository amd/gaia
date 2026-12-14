// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Changes (#5278): totals, review, Undo all and git, with nothing run unconfirmed. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChangesSection, totalText } from '../ChangesSection';
import { isolate, stripIsolates } from '../../../i18n/registry';
import { translator } from '../../../i18n/translator';
import { tEn } from '../../../i18n/useT';
import { useChatStore } from '../../../stores/chatStore';
import type { ChatFileChange, GitRepo, SessionChanges } from '../../../types/sessionPanel';
import { undoneText } from '../../../utils/undoneText';
import { untrackedWarning } from '../../../utils/untrackedWork';
import { readsAs } from '../../../test/readsAs';
import { NO_CHANGES, resetPanelState, SID, stubPanelApi } from './testUtils';

import { announce } from '../../../test/announcerMock';
vi.mock('../../../components/LiveAnnouncer', () => import('../../../test/announcerMock'));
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

const REPO: GitRepo = {
    root: 'C:\\repo',
    branch: 'feature/totals',
    remote: 'origin',
    default_branch: 'main',
    gh: true,
    files: ['app.py', 'util.py', 'old.txt'],
    uncommitted: ['app.py', 'util.py', 'old.txt'],
    ignored: [],
    draft: { title: 'Add a helper for the totals', body: 'Files:\n- app.py\n- util.py\n- old.txt' },
    pr_blocked: null,
};

const escapeRe = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function conflictError(detail: string) {
    // The real ApiError is mocked away; the section only reads these fields.
    return Object.assign(new Error(detail), { detail, reason: 'conflict', httpStatus: 409 });
}

beforeEach(() => {

    announce.mockClear();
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
        expect(await screen.findByText(new RegExp(escapeRe(tEn('chg.error', { error: tEn('request.gaiaUnreachable') }))))).toBeInTheDocument();
        expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument();
    });

    it('totals the chat and lists each file with its lines and turns', async () => {
        renderSection();
        expect(await screen.findByText(totalText(CHANGES, tEn))).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Changes/ })).toHaveTextContent(tEn('chg.summary', { files: tEn('chg.files.other', { n: 3 }), counts: isolate('+13 \u22124', 'ltr') }));
        expect(screen.getByText('app.py').closest('li')).toHaveTextContent(`${tEn('chg.edited')} · +1 −1 · ${tEn('chg.turns', { n: 2 })}`);
        expect(screen.getByText('util.py').closest('li')).toHaveTextContent(tEn('chg.created'));
        expect(screen.getByText('old.txt').closest('li')).toHaveTextContent(tEn('chg.deleted'));
    });

    it('jumps to the last turn that changed a file', async () => {
        const jump = vi.fn(() => true);
        renderSection(jump);
        fireEvent.click(await screen.findByRole('button', { name: tEn('chg.goToLast', { name: 'app.py' }) }));
        expect(jump).toHaveBeenCalledWith(4);
    });

    it('flags a file changed outside GAIA since', async () => {
        mocked.getSessionChanges.mockResolvedValue({
            ...CHANGES,
            files: [file({ changed_since: 'changed after this turn' })],
        });
        renderSection();
        expect(await screen.findByText(tEn('chg.outside', { when: 'changed after this turn' }), { exact: false })).toBeInTheDocument();
    });

    it('reviews every file as one diff across turns', async () => {
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('chg.review') }));
        const dialog = screen.getByRole('dialog', { name: tEn('mobileApp.changes.chat.reviewTitle') });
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
        fireEvent.click(await screen.findByRole('button', { name: tEn('chg.undoAll') }));
        expect(mocked.undoAllChanges).not.toHaveBeenCalled();
        const confirm = screen.getByRole('group', { name: tEn('chg.confirmLabel') });
        expect(confirm).toHaveTextContent(tEn('chg.confirm.other', { files: tEn('chg.files.other', { n: 3 }) }));
        fireEvent.click(within(confirm).getByRole('button', { name: tEn('chg.undoAll') }));
        await waitFor(() => expect(mocked.undoAllChanges).toHaveBeenCalledWith(SID, false));
        expect(await screen.findByRole('status')).toHaveTextContent(undoneText({ restored: ['a', 'b'], removed: ['c'], kept_folders: [] }, tEn));
        expect(undone).toEqual([SID]);
        expect(mocked.listTurnChanges).toHaveBeenCalledWith(SID);
        window.removeEventListener('gaia:changes-undone', onUndo);
        // The list empties after Undo all; the result stays readable.
        mocked.getSessionChanges.mockResolvedValue(NO_CHANGES);
        act(() => { window.dispatchEvent(new CustomEvent('gaia:changes-undone', { detail: SID })); });
        await waitFor(() => expect(screen.queryByText('app.py')).not.toBeInTheDocument());
        expect(announce).toHaveBeenCalledWith(expect.stringContaining(tEn('mobileApp.changes.done.restored.other', { n: 2 })));
    });

    it('cancelling Undo all runs nothing', async () => {
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('chg.undoAll') }));
        fireEvent.click(screen.getByRole('button', { name: tEn('sp.cancel') }));
        expect(mocked.undoAllChanges).not.toHaveBeenCalled();
    });

    it('on a conflict, offers to undo anyway and only then forces', async () => {
        mocked.undoAllChanges
            .mockRejectedValueOnce(conflictError('1 file(s) changed after this chat last changed them: app.py.'))
            .mockResolvedValueOnce({ turn_ids: [], restored: ['app.py'], removed: [], kept_folders: [], untracked: [], incomplete: false });
        mocked.listTurnChanges.mockResolvedValue({ turns: [] });
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('chg.undoAll') }));
        fireEvent.click(within(screen.getByRole('group', { name: tEn('chg.confirmLabel') })).getByRole('button', { name: tEn('chg.undoAll') }));
        expect(await screen.findByRole('alert')).toHaveTextContent('changed after this chat last changed them');
        expect(mocked.undoAllChanges).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole('button', { name: tEn('chg.undoAnyway') }));
        await waitFor(() => expect(mocked.undoAllChanges).toHaveBeenLastCalledWith(SID, true));
    });

    it("can't undo while a reply is running", async () => {
        renderSection(vi.fn(() => true), true);
        expect(await screen.findByRole('button', { name: tEn('chg.undoAll') })).toBeDisabled();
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
        expect(await screen.findByRole('note')).toHaveTextContent(
            untrackedWarning([
                { kind: 'run_python', detail: 'save totals', paths: [] },
                { kind: 'shell', detail: 'npm run build', paths: [] },
                { kind: 'run_python', detail: 'write the chart', paths: [] },
            ], { inChat: true }, tEn),
        );
    });

    it('re-reads totals when a reply ends', async () => {
        const { rerender } = renderSection();
        await waitFor(() => expect(mocked.getSessionChanges).toHaveBeenCalledTimes(1));
        rerender(<ChangesSection sessionId={SID} busy onJumpToMessage={() => true} />);
        rerender(<ChangesSection sessionId={SID} busy={false} onJumpToMessage={() => true} />);
        await waitFor(() => expect(mocked.getSessionChanges).toHaveBeenCalledTimes(2));
    });
});

describe('ChangesSection git', () => {
    beforeEach(() => {
        mocked.getSessionGit.mockResolvedValue({ available: true, repos: [REPO] });
    });

    it('commits only after the drafted message is shown and confirmed, with the user’s edits', async () => {
        mocked.commitChanges.mockResolvedValue({ root: REPO.root, commit: 'abc1234', files: ['app.py', 'util.py', 'old.txt'], ignored: [] });
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.commit') }));
        expect(mocked.commitChanges).not.toHaveBeenCalled();
        const dialog = screen.getByRole('dialog', { name: tEn('mobileApp.changes.git.commitTitle') });
        const summary = within(dialog).getByLabelText(tEn('mobileApp.changes.git.summary'));
        expect(summary).toHaveValue('Add a helper for the totals');
        fireEvent.change(summary, { target: { value: 'Add totals helper' } });
        fireEvent.click(within(dialog).getByRole('button', { name: tEn('mobileApp.changes.git.commitGo.other', { n: 3 }) }));
        await waitFor(() => expect(mocked.commitChanges).toHaveBeenCalledWith(
            SID, 'C:\\repo', 'Add totals helper\n\nFiles:\n- app.py\n- util.py\n- old.txt',
        ));
        expect(await screen.findByText(tEn('mobileApp.changes.git.committedAs.other', { n: 3, hash: isolate('abc1234', 'ltr') }), { exact: false })).toBeInTheDocument();
    });

    it('names the files git ignores as left out of the commit', async () => {
        mocked.getSessionGit.mockResolvedValue({
            available: true,
            repos: [{ ...REPO, files: ['app.py'], uncommitted: ['app.py'], ignored: ['out/summary.csv'] }],
        });
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.commit') }));
        const dialog = screen.getByRole('dialog', { name: tEn('mobileApp.changes.git.commitTitle') });
        expect(within(dialog).getByText(tEn('mobileApp.changes.git.ignored.one'))).toBeInTheDocument();
        expect(within(dialog).getByText('out/summary.csv')).toBeInTheDocument();
        expect(within(dialog).getByRole('button', { name: tEn('mobileApp.changes.git.commitGo.one', { n: 1 }) })).toBeInTheDocument();
    });

    it('a repo whose only changes are ignored is not shown as committed', async () => {
        mocked.getSessionGit.mockResolvedValue({
            available: true,
            repos: [{ ...REPO, files: [], uncommitted: [], ignored: ['build/a.bin'] }],
        });
        renderSection();
        expect(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.commit') })).toBeDisabled();
        expect(screen.queryByText(new RegExp(`· ${tEn('mobileApp.changes.git.committed')}`))).not.toBeInTheDocument();
    });

    it('closing the commit dialog runs nothing', async () => {
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.commit') }));
        fireEvent.click(within(screen.getByRole('dialog', { name: tEn('mobileApp.changes.git.commitTitle') })).getByRole('button', { name: tEn('sp.cancel') }));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(mocked.commitChanges).not.toHaveBeenCalled();
    });

    it('opens a pull request only after confirmation, and shows where', async () => {
        mocked.createPullRequest.mockResolvedValue({ root: REPO.root, url: 'https://github.com/o/r/pull/7' });
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.pr') }));
        const dialog = screen.getByRole('dialog', { name: tEn('mobileApp.changes.git.prTitle') });
        expect(dialog).toHaveTextContent(tEn('chg.git.prNote', { branch: isolate('feature/totals', 'ltr'), remote: isolate('origin', 'ltr') }));
        expect(mocked.createPullRequest).not.toHaveBeenCalled();
        fireEvent.click(within(dialog).getByRole('button', { name: tEn('mobileApp.changes.git.prGo') }));
        await waitFor(() => expect(mocked.createPullRequest).toHaveBeenCalledWith(SID, 'C:\\repo', REPO.draft.title, REPO.draft.body));
        expect(await screen.findByText(tEn('mobileApp.changes.git.opened', { url: isolate('https://github.com/o/r/pull/7', 'ltr') }), { exact: false })).toBeInTheDocument();
    });

    it('explains why a PR cannot be opened from here', async () => {
        mocked.getSessionGit.mockResolvedValue({
            available: true,
            repos: [{ ...REPO, branch: 'main', pr_blocked: "You're on main. Switch to a new branch to open a pull request." }],
        });
        renderSection();
        expect(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.pr') })).toBeDisabled();
        expect(screen.getByText(/Switch to a new branch/)).toBeInTheDocument();
    });

    it('says why it did not check a repo whose config names programs, and still offers the commit', async () => {
        const why = "This repository's git settings name programs that `git status` would run, so GAIA didn't check which of these files are committed.";
        mocked.getSessionGit.mockResolvedValue({
            available: true,
            repos: [{ ...REPO, uncommitted: [], status_unchecked: why }],
        });
        renderSection();
        const commit = await screen.findByRole('button', { name: /Commit…/ });
        expect(screen.getByText(tEn('mobileApp.changes.git.statusUnchecked'))).toBeInTheDocument();
        expect(screen.queryByText(why)).not.toBeInTheDocument();
        expect(screen.queryByText(/· committed/)).not.toBeInTheDocument();
        expect(commit).toBeEnabled();
        fireEvent.click(commit);
        const dialog = screen.getByRole('dialog', { name: 'Commit this chat’s changes' });
        expect(within(dialog).getByRole('button', { name: 'Commit 3 files' })).toBeInTheDocument();
        expect(mocked.commitChanges).not.toHaveBeenCalled();
    });

    it('shows a refused commit in the dialog and keeps it open', async () => {
        mocked.commitChanges.mockRejectedValue(new Error('`git commit -F` failed: pre-commit hook failed'));
        renderSection();
        fireEvent.click(await screen.findByRole('button', { name: tEn('mobileApp.changes.git.commit') }));
        const dialog = screen.getByRole('dialog', { name: tEn('mobileApp.changes.git.commitTitle') });
        await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: tEn('mobileApp.changes.git.commitGo.other', { n: 3 }) })); });
        expect(within(dialog).getByRole('alert')).toHaveTextContent('pre-commit hook failed');
    });

    it('offers nothing when the changed files are not in a git repository', async () => {
        mocked.getSessionGit.mockResolvedValue({ available: true, repos: [] });
        renderSection();
        await screen.findByText(readsAs('3 files changed, +13 −4'));
        expect(screen.queryByRole('button', { name: tEn('mobileApp.changes.git.commit') })).not.toBeInTheDocument();
    });
});

describe('ChangesSection in Arabic', () => {
    it('renders the section, its git row and the commit dialog in Arabic', async () => {
        mocked.getSessionGit.mockResolvedValue({ available: true, repos: [REPO] });
        useChatStore.setState({ locale: 'ar' });
        try {
            const ar = translator('ar');
            renderSection();
            fireEvent.click(await screen.findByRole('button', { name: ar('mobileApp.changes.git.commit') }));
            const dialog = screen.getByRole('dialog', { name: ar('mobileApp.changes.git.commitTitle') });
            expect(dialog).toHaveTextContent(ar('chg.git.commitNote', { root: isolate(REPO.root, 'ltr'), branch: isolate(REPO.branch, 'ltr') }));
            expect(within(dialog).getByRole('button', { name: ar.plural('mobileApp.changes.git.commitGo', 3) })).toBeInTheDocument();
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });
});

describe('totalText', () => {
    it('keeps the signed counts as one left-to-right value in Arabic', () => {
        expect(totalText(CHANGES, translator('ar'))).toContain(isolate('+13 \u22124', 'ltr'));
    });

    it('reads like a sentence', () => {
        expect(stripIsolates(totalText(CHANGES))).toBe('3 files changed, +13 \u22124');
        expect(stripIsolates(totalText({ ...CHANGES, totals: { files: 1, additions: 0, deletions: 2, uncounted: 0 } }))).toBe('1 file changed, +0 \u22122');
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

describe('ChangesSection git line marks hidden characters', () => {
    it('shows an override in the repository folder and branch as a code', async () => {
        const rlo = String.fromCodePoint(0x202e);
        mocked.getSessionGit.mockResolvedValue({
            available: true, repos: [{ ...REPO, root: `C:\\repo${rlo}x`, branch: `fix${rlo}y` }],
        });
        renderSection();
        const line = await waitFor(() => {
            const found = document.querySelector('.sp-git-repo .sp-meta');
            expect(found).not.toBeNull();
            return found!;
        });
        expect(line.textContent).toContain('repo[U+202E]x · fix[U+202E]y');
        expect(line.getAttribute('title')).toBe('C:\\repo[U+202E]x');
        fireEvent.click(screen.getByRole('button', { name: /Commit…/ }));
        expect(screen.getByRole('dialog').textContent!.replace(/[\u2066-\u2069]/g, '')).toContain('In C:\\repo[U+202E]x on fix[U+202E]y.');
        expect(document.body.innerHTML).not.toContain(rlo);
    });
});
