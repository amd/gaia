// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Outputs (#5277): everything the chat produced, newest first, with safe actions and undo states. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FILE_RECHECK_MS, OutputsSection, OUTPUTS_SHOWN, useOutputs, whenText } from '../OutputsSection';
import { announceUndo } from '../../../utils/undoEvents';
import type { OutputItem } from '../../../types/sessionPanel';
import { resetPanelState, SID, stubPanelApi } from './testUtils';
import { stripIsolates } from '../../../i18n/registry';
import { translator } from '../../../i18n/useT';
import { ARABIC_MONTH, ENGLISH_MONTH, resetUiLocale, setUiLocale } from '../../../test/dates';

vi.mock('../../../services/api');

let mocked: ReturnType<typeof stubPanelApi>;

function item(over: Partial<OutputItem>): OutputItem {
    return {
        id: over.name ?? 'x',
        kind: 'file',
        name: 'x',
        path: `C:\\work\\${over.name ?? 'x'}`,
        detail: null,
        message_id: 2,
        created_at: '2026-10-16 20:00:00',
        change: null,
        state: 'present',
        openable: true,
        revealable: true,
        ...over,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mocked = stubPanelApi();
    resetPanelState();
    mocked.openFileInApp.mockResolvedValue({ status: 'ok', path: '' });
    mocked.openFileOrFolder.mockResolvedValue({ status: 'ok', path: '' });
});

function Section({ busy = false, onJump = () => true, latestFiles }: {
    busy?: boolean; onJump?: (id: number) => boolean; latestFiles?: Array<{ name: string; path: string; mtime: number }>;
}) {
    const outputs = useOutputs(SID, busy);
    return <OutputsSection sessionId={SID} outputs={outputs} latestFiles={latestFiles} latestMessageId={2} onJumpToMessage={onJump} />;
}

function rows() {
    return within(screen.getByRole('list', { name: 'What this chat produced' })).getAllByRole('listitem');
}

describe('OutputsSection', () => {
    it('distinguishes a file seen during a command from one the chat created', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [
                item({ name: 'other.md', observed_only: true }),
                item({ name: 'chart.png', kind: 'image', observed_only: true }),
                item({ name: 'report.md', change: 'created' }),
            ],
        });
        render(<Section />);
        const list = await screen.findByRole('list', { name: 'Chat outputs and files seen during commands' });
        const [other, chart, report] = within(list).getAllByRole('listitem');
        for (const row of [other, chart]) {
            expect(row).toHaveTextContent('Another app may have saved this file.');
            expect(row).toHaveTextContent('Undo leaves it in place.');
            expect(within(row).queryByRole('button', { name: 'Open here' })).not.toBeInTheDocument();
            expect(within(row).getByRole('button', { name: /Go to the turn when/ })).toBeInTheDocument();
        }
        expect(within(chart).getByRole('button', { name: 'Open' })).toBeInTheDocument();
        expect(report).not.toHaveTextContent('Another app');
        expect(within(report).getByRole('button', { name: 'Open here' })).toBeInTheDocument();
    });

    it('lists each kind with its type and turn, in the order the server sent (newest first)', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [
                item({ name: 'summary.csv', kind: 'export', change: 'created', message_id: 6 }),
                item({ name: 'cat.png', kind: 'image', message_id: 6 }),
                item({ name: 'Likes tea', kind: 'memory', path: null, openable: false, revealable: false, message_id: 4 }),
                item({ name: 'Morning brief', kind: 'schedule', path: null, openable: false, revealable: false, message_id: 4 }),
                item({ name: 'manual.pdf', kind: 'document', message_id: 3 }),
            ],
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(5));
        const r = rows();
        expect(r[0]).toHaveTextContent('summary.csv');
        expect(r[0]).toHaveTextContent('Export created');
        expect(r[1]).toHaveTextContent('Image');
        expect(r[2]).toHaveTextContent('Memory saved');
        expect(r[3]).toHaveTextContent('Scheduled task');
        expect(r[4]).toHaveTextContent('Added document');
        expect(within(r[4]).getByRole('button', { name: /Go to the turn/ })).toBeInTheDocument();
    });

    it('says what a picture or a recording was made from, and nothing internal for other kinds', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [
                item({ name: 'dictation_notes_20261129_210756_42e510.mp3', kind: 'audio', detail: 'notes.md' }),
                item({ name: 'music_1.wav', kind: 'audio', detail: 'lo-fi piano' }),
                item({ name: 'cat.png', kind: 'image', detail: 'a cat on a mat' }),
                item({ name: 'Likes tea', kind: 'memory', detail: 'preference', path: null }),
                item({ name: 'Nightly', kind: 'schedule', detail: 'gaia schedule add --name Nightly', path: null }),
            ],
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(5));
        const [dictation, music, image, memory, schedule] = rows();
        expect(dictation).toHaveTextContent('notes.md');
        expect(music).toHaveTextContent('lo-fi piano');
        expect(image).toHaveTextContent('a cat on a mat');
        // A category token and a shell command are not for reading.
        expect(memory).not.toHaveTextContent('preference');
        expect(schedule).not.toHaveTextContent('gaia schedule add');
    });

    it('opens documents, but only shows scripts and web pages in their folder', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [
                item({ name: 'notes.md' }),
                item({ name: 'build.py', openable: false }),
                item({ name: 'page.html', openable: false }),
            ],
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(3));
        const [md, py, html] = rows();
        expect(within(py).queryByRole('button', { name: 'Open' })).not.toBeInTheDocument();
        expect(within(html).queryByRole('button', { name: 'Open' })).not.toBeInTheDocument();
        fireEvent.click(within(md).getByRole('button', { name: 'Open' }));
        expect(mocked.openFileInApp).toHaveBeenCalledWith('C:\\work\\notes.md', 'session-1');
        fireEvent.click(within(py).getByRole('button', { name: /Show in folder/ }));
        expect(mocked.openFileOrFolder).toHaveBeenCalledWith('C:\\work\\build.py', true, 'session-1');
    });

    it('shows undone and deleted-outside-GAIA items without actions', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [
                item({ name: 'a.md', state: 'undone', change: 'created', openable: false, revealable: false }),
                item({ name: 'b.md', state: 'gone', openable: false, revealable: false }),
            ],
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(2));
        const [a, b] = rows();
        expect(a).toHaveTextContent('Undone');
        expect(b).toHaveTextContent('No longer on disk');
        for (const r of [a, b]) {
            expect(within(r).queryByRole('button', { name: 'Open' })).not.toBeInTheDocument();
            expect(within(r).queryByRole('button', { name: /Show in folder/ })).not.toBeInTheDocument();
            expect(r).toHaveClass('is-inactive');
        }
    });

    it('jumps to the turn, and says so when that turn is not loaded', async () => {
        mocked.getOutputs.mockResolvedValue({ session_id: SID, items: [item({ name: 'r.md', message_id: 12 })] });
        const jump = vi.fn().mockReturnValueOnce(true).mockReturnValueOnce(false);
        render(<Section onJump={jump} />);
        const go = await screen.findByRole('button', { name: 'Go to the turn that made r.md' });
        fireEvent.click(go);
        expect(jump).toHaveBeenCalledWith(12);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        fireEvent.click(go);
        expect(screen.getByRole('alert')).toHaveTextContent("isn't loaded");
    });

    it(`shows the first ${OUTPUTS_SHOWN}, then the rest on request`, async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: Array.from({ length: 8 }, (_, i) => item({ name: `f${i}.md` })),
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(OUTPUTS_SHOWN));
        fireEvent.click(screen.getByRole('button', { name: 'Show 3 more' }));
        expect(rows()).toHaveLength(8);
        fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
        expect(rows()).toHaveLength(OUTPUTS_SHOWN);
    });

    it('keeps the newest read when an older one answers after it', async () => {
        const item = (name: string) => ({
            id: name, kind: 'file' as const, name, path: `C:\\out\\${name}`, detail: null, message_id: 2, created_at: null,
            change: 'created' as const, state: 'present' as const, openable: true, revealable: true,
        });
        let answerOld: (v: { session_id: string; items: ReturnType<typeof item>[] }) => void = () => {};
        mocked.getOutputs.mockResolvedValueOnce({ session_id: SID, items: [item('first.md')] });
        render(<Section />);
        await screen.findByText('first.md');

        // An undo starts a read that is slow; a second undo's read answers first.
        mocked.getOutputs.mockReturnValueOnce(new Promise((resolve) => { answerOld = resolve; }));
        act(() => announceUndo(SID));
        mocked.getOutputs.mockResolvedValueOnce({ session_id: SID, items: [item('newest.md')] });
        act(() => announceUndo(SID));
        await screen.findByText('newest.md');

        await act(async () => { answerOld({ session_id: SID, items: [item('stale.md')] }); });
        expect(screen.getByText('newest.md')).toBeInTheDocument();
        expect(screen.queryByText('stale.md')).not.toBeInTheDocument();
    });

    it('re-reads after a reply ends and after an Undo', async () => {
        const { rerender } = render(<Section />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(1));
        rerender(<Section busy />);
        rerender(<Section />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(2));
        act(() => announceUndo('another-chat'));
        expect(mocked.getOutputs).toHaveBeenCalledTimes(2);
        act(() => announceUndo(SID));
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(3));
    });

    it('shows no section until the chat has produced something', async () => {
        render(<Section />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalled());
        await act(async () => {});
        expect(screen.queryByRole('button', { name: /^Outputs/ })).not.toBeInTheDocument();
    });

    it('reports a failed read instead of claiming nothing was produced', async () => {
        mocked.getOutputs.mockRejectedValue(new Error('disk unreadable'));
        render(<Section />);
        expect(await screen.findByText(/Couldn't list what this chat produced: disk unreadable/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Outputs/ })).toBeInTheDocument();
    });

    it('says GAIA cannot be reached instead of the raw "Failed to fetch" (#6588)', async () => {
        mocked.getOutputs.mockRejectedValue(new TypeError('Failed to fetch'));
        render(<Section />);
        expect(await screen.findByText(/Couldn't list what this chat produced: GAIA can't be reached right now/)).toBeInTheDocument();
        expect(screen.queryByText(/Failed to fetch/)).not.toBeInTheDocument();
    });
});

describe('latest files in Outputs', () => {
    const path = 'C:\\work\\report.md';
    const files = [{ name: 'report.md', path, mtime: 100 }];

    beforeEach(() => {
        mocked.getOutputs.mockResolvedValue({ session_id: SID, items: [item(files[0])] });
    });
    afterEach(() => vi.useRealTimers());

    it('removes file actions if the file disappears after the turn', async () => {
        vi.useFakeTimers();
        mocked.getFileStatus.mockResolvedValue({ files: [{ path, exists: true, mtime: 100 }] });
        render(<Section latestFiles={files} />);
        await act(async () => {});
        expect(screen.getByRole('button', { name: 'Open' })).toBeInTheDocument();
        mocked.getFileStatus.mockResolvedValue({ files: [{ path, exists: false }] });
        await act(async () => { await vi.advanceTimersByTimeAsync(FILE_RECHECK_MS); });
        expect(rows()[0]).toHaveTextContent('No longer on disk');
        for (const name of ['Open', 'Open here', 'Show in folder']) {
            expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
        }
    });

    it('marks a file edited after the turn as changed', async () => {
        mocked.getFileStatus.mockResolvedValue({ files: [{ path, exists: true, mtime: 250 }] });
        render(<Section latestFiles={files} />);
        expect(await screen.findByText(/Changed since this turn/)).toBeInTheDocument();
        expect(mocked.getFileStatus).toHaveBeenCalledWith([path]);
    });

    it('does not compare a restored file to the timestamp of its undone edit', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID, items: [item({ ...files[0], message_id: 1, change: 'created' })],
        });
        mocked.getFileStatus.mockResolvedValue({ files: [{ path, exists: true, mtime: 250 }] });
        render(<Section latestFiles={files} />);
        await waitFor(() => expect(mocked.getFileStatus).toHaveBeenCalledWith([path]));
        expect(rows()[0]).not.toHaveTextContent('Changed since this turn');
        expect(within(rows()[0]).getByRole('button', { name: 'Open here' })).toBeInTheDocument();
    });

    it('says so when the files cannot be re-checked', async () => {
        mocked.getFileStatus.mockRejectedValue(new Error('server down'));
        render(<Section latestFiles={files} />);
        expect(await screen.findByText(/Couldn't check whether these files changed: server down/)).toBeInTheDocument();
    });

    it('says so when a file cannot be opened', async () => {
        mocked.openFileInApp.mockRejectedValue(new Error('Path not found'));
        render(<Section />);
        fireEvent.click(await screen.findByRole('button', { name: 'Open' }));
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't open report.md: Path not found");
    });
});

describe('whenText', () => {
    const now = Date.parse('2026-10-16T20:10:00Z');
    it('reads UTC times relative to now', () => {
        expect(whenText('2026-10-16 20:09:40', now)).toBe('just now');
        expect(whenText('2026-10-16 20:00:00', now)).toBe('10 min ago');
        expect(whenText('2026-10-16 17:00:00', now)).toBe('3 h ago');
        expect(whenText(null, now)).toBe('');
        expect(whenText('garbage', now)).toBe('');
    });
});

describe('Outputs dates follow the interface language', () => {
    afterEach(resetUiLocale);

    it('dates an item older than a day in Arabic', () => {
        const text = stripIsolates(whenText('2026-03-14 10:00:00', Date.parse('2026-10-16T20:10:00Z'), translator('ar')));
        expect(text).toMatch(ARABIC_MONTH);
        expect(text).not.toMatch(ENGLISH_MONTH);
    });

    it('shows an older item date in Arabic in an Arabic UI', async () => {
        setUiLocale('ar');
        mocked.getOutputs.mockResolvedValue({ session_id: SID, items: [item({ name: 'old.csv', created_at: '2025-03-14 10:00:00' })] });
        const { container } = render(<Section />);
        await screen.findByText('old.csv');
        const list = stripIsolates(container.querySelector('.sp-list')!.textContent ?? '');
        expect(list).toMatch(ARABIC_MONTH);
        expect(list).not.toMatch(ENGLISH_MONTH);
    });
});

describe('OutputsSection marks hidden characters in names', () => {
    it('shows a right-to-left override in an output name as a code, and opens the real path', async () => {
        mocked.getOutputs.mockResolvedValue({
            session_id: SID,
            items: [item({ name: 'invoice\u202Etxt.md', path: 'C:\\work\\invoice\u202Etxt.md' })],
        });
        render(<Section />);
        await waitFor(() => expect(rows()).toHaveLength(1));
        const name = rows()[0].querySelector('.sp-item-name')!;
        expect(name.textContent).toBe('invoice[U+202E]txt.md');
        expect(name.getAttribute('title')).toBe('C:\\work\\invoice[U+202E]txt.md');
        expect(rows()[0].textContent).not.toContain('\u202E');
        expect(screen.getByRole('button', { name: /invoice\[U\+202E\]txt\.md/ })).toBeInTheDocument();

        fireEvent.click(within(rows()[0]).getByRole('button', { name: 'Open' }));
        expect(mocked.openFileInApp).toHaveBeenCalledWith('C:\\work\\invoice\u202Etxt.md', 'session-1');
    });
});
