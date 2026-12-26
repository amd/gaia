// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useChatStore } from '../../../stores/chatStore';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SetupRunStatus } from '../../../types';
import { DownloadProgress, downloadsActive } from '../DownloadProgress';
import { EMBED, GEMMA, QWEN, progress, runStatus } from './fixtures';

const NAMES = { [QWEN.id]: 'Qwen3.6-35B-A3B', [GEMMA.id]: 'Gemma-4-E4B-it', [EMBED.id]: 'embeddinggemma-300m' };

afterEach(() => {
    vi.useRealTimers();
});

function rowOf(name: string): HTMLElement {
    return screen.getByText(name, { selector: '.dl-name bdi' }).closest('li')!;
}

describe('DownloadProgress', () => {
    it('fills the bar of a model kept after Stop, even one that reported no byte counts', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'unchecked', bytes_done: 0, bytes_total: 0 }),
        ], { state: 'cancelled' })} names={NAMES} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');
    });

    it('offers no log while it only repeats the row: the model name, its bar, and Downloaded', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9, log: ['Downloading: Qwen3.6-35B-A3B-GGUF', '[====------] 33% (7.6 GB/23.3 GB)'] }),
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9, log: ['   Downloading: embeddinggemma-300m-GGUF', '[==========] 100% (330 MB/330 MB)', 'Downloaded'] }),
        ])} names={NAMES} />);
        expect(screen.queryByRole('button', { name: /Download log/ })).toBeNull();
    });

    it('shows a failed download its log once, under Details, with no chevron as well', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'failed', error_kind: 'lemonade', log: ['Downloading: Qwen3.6-35B-A3B-GGUF', 'Failed: boom'] }),
        ])} names={NAMES} />);
        const row = within(rowOf('Qwen3.6-35B-A3B'));
        expect(row.queryByRole('button', { name: /Download log/ })).toBeNull();
        expect(row.getByText('Details')).toBeInTheDocument();
    });

    it("opens each download's own log from a chevron on its row, closed at first", () => {
        const log = ['Downloading: Qwen3.6-35B-A3B-GGUF', 'Fetching unsloth/Qwen3.6-35B-A3B-GGUF from huggingface.co', '[====------] 33% (7.6 GB/23.3 GB)'];
        const { rerender } = render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9, log }),
            progress({ id: EMBED.id, roles: ['embedding'], state: 'queued', bytes_total: 0.3e9 }),
        ])} names={NAMES} />);
        const row = within(rowOf('Qwen3.6-35B-A3B'));
        const toggle = row.getByRole('button', { name: 'Download log for Qwen3.6-35B-A3B' });
        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        expect(row.queryByText(/33% \(7\.6 GB/)).toBeNull();
        // Nothing printed yet: no chevron to open an empty log.
        expect(within(rowOf('embeddinggemma-300m')).queryByRole('button', { name: /Download log/ })).toBeNull();

        fireEvent.click(toggle);
        expect(toggle).toHaveAttribute('aria-expanded', 'true');
        expect(row.getByText(/33% \(7\.6 GB/)).toBeInTheDocument();

        // It keeps up while the download runs.
        rerender(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 9e9, bytes_total: 23.3e9, log: [log[0], log[1], '[======----] 39% (9.0 GB/23.3 GB)'] }),
            progress({ id: EMBED.id, roles: ['embedding'], state: 'queued', bytes_total: 0.3e9 }),
        ])} names={NAMES} />);
        expect(row.getByText(/39% \(9\.0 GB/)).toBeInTheDocument();
    });

    it('shows each state as a word, with the download under way first, then what is done, then what waits', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: GEMMA.id, roles: ['vision'], state: 'queued', bytes_total: 5.97e9 }),
            progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9 }),
        ])} names={NAMES} />);
        const names = [...document.querySelectorAll('.dl-name')].map((n) => n.textContent);
        expect(names).toEqual(['Qwen3.6-35B-A3B', 'embeddinggemma-300m', 'Gemma-4-E4B-it']);
        expect(within(rowOf('embeddinggemma-300m')).getByText('Ready')).toBeInTheDocument();
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText('Downloading')).toBeInTheDocument();
        expect(within(rowOf('Gemma-4-E4B-it')).getByText('Queued')).toBeInTheDocument();
    });

    it('labels verifying, failed and cancelled with words too', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'verifying', bytes_done: 1e9, bytes_total: 1e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', error: 'boom', error_kind: 'lemonade' }),
            progress({ id: EMBED.id, roles: ['embedding'], state: 'cancelled', bytes_done: 0.1e9, bytes_total: 0.3e9 }),
        ], { state: 'failed' })} names={NAMES} onRetry={vi.fn()} onResume={vi.fn()} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText('Checking')).toBeInTheDocument();
        expect(within(rowOf('Gemma-4-E4B-it')).getByText('Failed')).toBeInTheDocument();
        expect(within(rowOf('embeddinggemma-300m')).getByText('Cancelled')).toBeInTheDocument();
        expect(within(rowOf('embeddinggemma-300m')).getByText('100 MB kept. Resume continues from there.')).toBeInTheDocument();
    });

    it('says a downloaded row waits for the load check while others download, and animates only during the check', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const rows = [
            progress({ id: EMBED.id, roles: ['embedding'], state: 'verifying', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 }),
        ];
        const { rerender } = render(<DownloadProgress status={runStatus(rows)} names={NAMES} />);
        const row = rowOf('embeddinggemma-300m');
        expect(within(row).getByText('Downloaded', { selector: '.dl-detail bdi' })).toBeInTheDocument();
        expect(row).not.toHaveClass('is-live');
        const checking = runStatus([rows[0]], { state: 'verifying' });
        rerender(<DownloadProgress status={checking} names={NAMES} />);
        expect(within(rowOf('embeddinggemma-300m')).getByText('Checking that it loads…')).toBeInTheDocument();
        expect(rowOf('embeddinggemma-300m')).toHaveClass('is-live');
        vi.setSystemTime(12_000);
        rerender(<DownloadProgress status={{ ...checking }} names={NAMES} />);
        expect(within(rowOf('embeddinggemma-300m')).getByText('Checking that it loads… 12 s')).toBeInTheDocument();
    });

    it('holds Retry on a failed row while the run still downloads the others', () => {
        render(<DownloadProgress
            status={runStatus([
                progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', error_kind: 'network', error: 'x' }),
                progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 }),
            ])}
            names={NAMES}
            onRetry={vi.fn()}
            retryLater
        />);
        const row = rowOf('Gemma-4-E4B-it');
        expect(within(row).getByText('Retry becomes available once the other downloads finish.')).toBeInTheDocument();
        expect(within(row).queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    });

    it("leaves a failed row's bytes out of the time left", () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const at = (done: number): SetupRunStatus => runStatus([
            progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', bytes_done: 2e9, bytes_total: 50e9, error_kind: 'network' }),
            progress({ id: QWEN.id, state: 'downloading', bytes_done: done, bytes_total: 1e9 + 40 * 20e6 }),
        ]);
        const { rerender } = render(<DownloadProgress status={at(1e9)} names={NAMES} />);
        for (let s = 1; s <= 21; s++) {
            vi.setSystemTime(s * 1000);
            rerender(<DownloadProgress status={at(1e9 + s * 20e6)} names={NAMES} />);
        }
        // 19 x 20 MB left at 20 MB/s: well under a minute, not the failed row's 48 GB.
        expect(screen.getByText(/about \d+ sec left/)).toBeInTheDocument();
    });

    it('keeps sizes and speeds whole inside an Arabic line', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 10.4e9, bytes_total: 23.3e9 }),
        ])} names={NAMES} />);
        const detail = rowOf('Qwen3.6-35B-A3B').querySelector('.dl-detail')!.textContent ?? '';
        // LRI ... PDI around the numbers, so the right-to-left run can't reorder them.
        expect(detail).toContain('\u206610.4 GB / 23.3 GB\u2069');
        act(() => useChatStore.getState().setLocale('en'));
    });

    it('gives each bar a spoken value, not just a number', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 7.6e9, bytes_total: 23.3e9 }),
        ])} names={NAMES} />);
        const bar = screen.getByRole('progressbar', { name: 'Qwen3.6-35B-A3B, Downloading' });
        expect(bar).toHaveAttribute('aria-valuetext', '32 percent, 7.6 GB of 23.3 GB');
        expect(screen.getByRole('progressbar', { name: 'Overall download' })).toHaveAttribute('aria-valuenow', '32');
    });

    it('says Estimating… until 20 s of data, then shows speed and ETA', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const at = (done: number): SetupRunStatus => runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: done, bytes_total: 23.3e9 })]);
        const { rerender } = render(<DownloadProgress status={at(1e9)} names={NAMES} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText(/Estimating…/)).toBeInTheDocument();
        for (let s = 1; s <= 19; s++) {
            vi.setSystemTime(s * 1000);
            rerender(<DownloadProgress status={at(1e9 + s * 18e6)} names={NAMES} />);
        }
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText(/Estimating…/)).toBeInTheDocument();
        vi.setSystemTime(20_000);
        rerender(<DownloadProgress status={at(1e9 + 20 * 18e6)} names={NAMES} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText(/18 MB\/s · about \d+ min/)).toBeInTheDocument();
    });

    it('starts speed and time left fresh after a cancel and resume', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const at = (state: 'downloading' | 'cancelled', done: number): SetupRunStatus =>
            runStatus([progress({ id: QWEN.id, state, bytes_done: done, bytes_total: 23.3e9 })]);
        const { rerender } = render(<DownloadProgress status={at('downloading', 1e9)} names={NAMES} />);
        for (let s = 1; s <= 21; s++) {
            vi.setSystemTime(s * 1000);
            rerender(<DownloadProgress status={at('downloading', 1e9 + s * 18e6)} names={NAMES} />);
        }
        expect(screen.getByText(/18 MB\/s · about/, { selector: '.dl-detail bdi' })).toBeInTheDocument();
        vi.setSystemTime(60_000);
        rerender(<DownloadProgress status={at('cancelled', 1.2e9)} names={NAMES} />);
        vi.setSystemTime(300_000);
        rerender(<DownloadProgress status={at('downloading', 1.3e9)} names={NAMES} />);
        // No speed carried over from before the pause: it estimates again.
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText(/Estimating…/)).toBeInTheDocument();
        expect(screen.getByText(/Overall .* Estimating…/)).toBeInTheDocument();
    });

    it('says when no data has come for 15 s, and offers Retry after a minute', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const onRestart = vi.fn();
        const st = runStatus([progress({ id: QWEN.id, state: 'downloading', bytes_done: 1e9, bytes_total: 23.3e9 })]);
        const { rerender } = render(<DownloadProgress status={st} names={NAMES} onRestart={onRestart} />);
        vi.setSystemTime(16_000);
        rerender(<DownloadProgress status={{ ...st, models: [...st.models!] }} names={NAMES} onRestart={onRestart} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText('No data for 15 seconds. Still trying…')).toBeInTheDocument();
        vi.setSystemTime(61_000);
        rerender(<DownloadProgress status={{ ...st, models: [...st.models!] }} names={NAMES} onRestart={onRestart} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText('The download seems stuck. Retry?')).toBeInTheDocument();
        fireEvent.click(within(rowOf('Qwen3.6-35B-A3B')).getByRole('button', { name: 'Retry' }));
        expect(onRestart).toHaveBeenCalled();
    });

    it('counts down the opted-in keep-trying wait instead of failing', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(1_000_000);
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 3e9, bytes_total: 23.3e9, retrying_until: 1_000 + 90 }),
        ])} names={NAMES} />);
        expect(within(rowOf('Qwen3.6-35B-A3B')).getByText('The connection dropped. Trying again for 90 more seconds…')).toBeInTheDocument();
        expect(within(rowOf('Qwen3.6-35B-A3B')).queryByText('Failed')).not.toBeInTheDocument();
    });

    it.each([
        ['network', 'GAIA couldn’t reach the download server for Qwen3.6-35B-A3B. Check your internet connection or proxy, then press Retry. Anything already downloaded is kept.'],
        ['disk_full', 'Ran out of disk space after 14.2 GB of Qwen3.6-35B-A3B. Free 7.1 GB and press Retry. Nothing was lost; the download continues from where it stopped.'],
        ['lemonade', 'GAIA couldn’t download Qwen3.6-35B-A3B. Details has the reason.'],
        ['path_too_long', "Windows couldn't save Qwen3.6-35B-A3B: the path to the models folder is too long. Turn on long file paths in Windows, or use a models folder with a shorter path, then press Retry."],
    ] as const)('words a %s failure with what to do, and Retry works', (kind, text) => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', bytes_done: 14.2e9, bytes_total: 23.3e9, error: 'Lemonade said: x', error_kind: kind })], { state: 'failed' })}
            names={NAMES}
            freeGb={2}
            onRetry={onRetry}
        />);
        const row = rowOf('Qwen3.6-35B-A3B');
        expect(within(row).getByText(text)).toBeInTheDocument();
        const retry = within(row).getByRole('button', { name: 'Retry' });
        expect(retry).toHaveAccessibleDescription(text);
        fireEvent.click(retry);
        expect(onRetry).toHaveBeenCalledWith(QWEN.id, kind);
        expect(within(row).getByText('Details')).toBeInTheDocument();
    });

    it("Details shows Lemonade's own message from the download's log", () => {
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', error_kind: 'lemonade', error: 'Lemonade could not download it.', log: ['Downloading', 'Failed: checkpoint not found'] })], { state: 'failed' })}
            names={NAMES}
            onRetry={vi.fn()}
        />);
        const row = rowOf('Qwen3.6-35B-A3B');
        fireEvent.click(within(row).getByText('Details'));
        expect(within(row).getByText(/Failed: checkpoint not found/)).toBeInTheDocument();
    });

    it('shows how many failed in the overall line, and offers Skip this model', () => {
        const onSkip = vi.fn();
        render(<DownloadProgress
            status={runStatus([
                progress({ id: QWEN.id, state: 'failed', error_kind: 'network', error: 'x' }),
                progress({ id: EMBED.id, roles: ['embedding'], state: 'ready', bytes_done: 1e9 }),
            ], { state: 'failed' })}
            names={NAMES}
            onRetry={vi.fn()}
            onSkip={onSkip}
        />);
        expect(screen.getByText(/Failed: 1/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Skip this model' }));
        expect(onSkip).toHaveBeenCalledWith(QWEN.id);
    });

    it('asks before cancelling once more than 1 GB is in, and keeps what finished', () => {
        const onCancel = vi.fn();
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 2e9, bytes_total: 23.3e9 }),
        ])} names={NAMES} onCancel={onCancel} />);
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        const sheet = screen.getByRole('alertdialog', { name: 'Stop downloading?' });
        expect(sheet).toHaveTextContent('Finished models stay. Partial downloads are kept so you can resume.');
        expect(within(sheet).getByRole('button', { name: 'Keep downloading' })).toHaveFocus();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Stop' }));
        expect(onCancel).toHaveBeenCalledTimes(1);
    });

    it('cancels at once under 1 GB', () => {
        const onCancel = vi.fn();
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: 0.2e9, bytes_total: 23.3e9 }),
        ])} names={NAMES} onCancel={onCancel} />);
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(onCancel).toHaveBeenCalledTimes(1);
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('offers Resume per cancelled row and Resume all once nothing runs', () => {
        const onResume = vi.fn();
        const onResumeAll = vi.fn();
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'cancelled', bytes_done: 3e9, bytes_total: 23.3e9 }),
            progress({ id: GEMMA.id, roles: ['vision'], state: 'cancelled', bytes_done: 0, bytes_total: 5.97e9 }),
        ], { state: 'cancelled' })} names={NAMES} onResume={onResume} onResumeAll={onResumeAll} />);
        fireEvent.click(within(rowOf('Qwen3.6-35B-A3B')).getByRole('button', { name: 'Resume' }));
        expect(onResume).toHaveBeenCalledWith(QWEN.id);
        fireEvent.click(screen.getByRole('button', { name: 'Resume all' }));
        expect(onResumeAll).toHaveBeenCalled();
    });

    it('announces state changes and failures, never each poll', () => {
        const st = (state: 'downloading' | 'ready' | 'failed', done: number) => runStatus([
            progress({ id: QWEN.id, state, bytes_done: done, bytes_total: 10e9, error_kind: state === 'failed' ? 'network' : null }),
        ]);
        const { rerender } = render(<DownloadProgress status={st('downloading', 1e9)} names={NAMES} />);
        const live = document.querySelector('[aria-live="polite"].visually-hidden')!;
        rerender(<DownloadProgress status={st('downloading', 1.1e9)} names={NAMES} />);
        expect(live.textContent).toBe('');
        rerender(<DownloadProgress status={st('downloading', 3e9)} names={NAMES} />);
        expect(live.textContent).toBe('Downloads 25 percent done.');
        rerender(<DownloadProgress status={st('failed', 3e9)} names={NAMES} />);
        expect(screen.getByRole('alert')).toHaveTextContent('Qwen3.6-35B-A3B failed to download.');
    });
});

describe('a run that stopped before its load check', () => {
    it('keeps the models that downloaded, with no Retry, and counts only real failures', () => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([
                progress({ id: EMBED.id, roles: ['embedding'], state: 'unchecked', bytes_done: 0.3e9, bytes_total: 0.3e9 }),
                progress({ id: QWEN.id, state: 'unchecked', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
                progress({ id: GEMMA.id, roles: ['vision'], state: 'failed', bytes_done: 1e9, bytes_total: 5.97e9, error_kind: 'network', can_retry: true }),
            ], { state: 'failed', overall: { bytes_done: 24.6e9, bytes_total: 29.57e9, speed_bps: 0, eta_s: null, percent: 83, failed: 1 } })}
            names={NAMES}
            onRetry={onRetry}
        />);
        const qwen = rowOf('Qwen3.6-35B-A3B');
        expect(within(qwen).getByText('Downloaded', { selector: '.dl-state' })).toBeInTheDocument();
        expect(within(qwen).getByText('Downloaded', { selector: '.dl-detail bdi' })).toBeInTheDocument();
        expect(within(qwen).queryByRole('button')).not.toBeInTheDocument();
        expect(screen.getByText(/Failed: 1/)).toBeInTheDocument();
        expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(1);
    });
});

describe('a model that failed its load check', () => {
    const failed = () => runStatus([
        progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error: 'would not load', error_kind: 'verify', can_retry: true }),
    ], { state: 'failed' });

    it('says it will be deleted and asks before Retry deletes it', () => {
        const onRetry = vi.fn();
        render(<DownloadProgress status={failed()} names={NAMES} onRetry={onRetry} />);
        const row = rowOf('Qwen3.6-35B-A3B');
        expect(within(row).getByText('Qwen3.6-35B-A3B downloaded but didn’t load. Retry deletes it and downloads it again.')).toBeInTheDocument();
        fireEvent.click(within(row).getByRole('button', { name: 'Retry' }));
        expect(onRetry).not.toHaveBeenCalled();
        const sheet = screen.getByRole('alertdialog', { name: 'Download Qwen3.6-35B-A3B again?' });
        expect(sheet).toHaveTextContent('GAIA deletes the copy on this PC and downloads it again (23.3 GB).');
        expect(within(sheet).getByRole('button', { name: 'Keep it' })).toHaveFocus();
        fireEvent.click(within(sheet).getByRole('button', { name: 'Keep it' }));
        expect(onRetry).not.toHaveBeenCalled();
        fireEvent.click(within(row).getByRole('button', { name: 'Retry' }));
        fireEvent.click(screen.getByRole('button', { name: 'Delete and download again' }));
        expect(onRetry).toHaveBeenCalledExactlyOnceWith(QWEN.id, 'verify');
    });

    it('retries a network failure at once, with no sheet', () => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', bytes_done: 3e9, bytes_total: 23.3e9, error_kind: 'network', can_retry: true })], { state: 'failed' })}
            names={NAMES}
            onRetry={onRetry}
        />);
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        expect(onRetry).toHaveBeenCalledWith(QWEN.id, 'network');
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });
});

describe('a model that failed its test with nothing wrong with the file', () => {
    it.each([
        ['memory', 'Qwen3.6-35B-A3B is downloaded, but this PC didn’t have enough free memory to test it. Close some apps, then press Retry to test it again. Nothing is downloaded again.'],
        ['stuck', 'Qwen3.6-35B-A3B is downloaded, but the model server didn’t answer before its test finished. Press Retry to test it again. Nothing is downloaded again.'],
        ['answer', 'Qwen3.6-35B-A3B loaded, but its test got nothing usable back. Details has what it returned. Press Retry to test it again. Nothing is downloaded again.'],
        ['window', 'Qwen3.6-35B-A3B loaded with a smaller context window than GAIA needs. Press Retry to test it again. Nothing is downloaded again.'],
    ] as const)('says why (%s) and retries with no delete sheet', (kind, text) => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error: 'x', error_kind: kind, can_retry: true })], { state: 'ready' })}
            names={NAMES}
            onRetry={onRetry}
        />);
        const row = rowOf('Qwen3.6-35B-A3B');
        expect(within(row).getByText(text)).toBeInTheDocument();
        expect(within(row).queryByText(/didn’t load|deletes it/)).not.toBeInTheDocument();
        fireEvent.click(within(row).getByRole('button', { name: 'Retry' }));
        expect(onRetry).toHaveBeenCalledExactlyOnceWith(QWEN.id, kind);
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it('shows the blocking chat and model in the row headline for memory_in_use even when a download log exists', () => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({
                id: GEMMA.id,
                roles: ['vision'],
                state: 'failed',
                bytes_done: 5.97e9,
                bytes_total: 5.97e9,
                error_kind: 'memory_in_use',
                in_use_models: ['Qwen3.6-35B-A3B'],
                in_use_chats: ['Quarterly Plan'],
                error: "Could not free enough memory to test Gemma",
                log: ['Downloaded'],
                can_retry: true,
            })], { state: 'ready' })}
            names={NAMES}
            onRetry={onRetry}
        />);
        const row = rowOf('Gemma-4-E4B-it');
        const headline = row.querySelector('.dl-error')!;
        expect(headline).toHaveTextContent("Quarterly Plan");
        expect(headline).toHaveTextContent("Qwen3.6-35B-A3B");
        expect(headline).not.toHaveTextContent("Close some apps");
        fireEvent.click(within(row).getByRole('button', { name: 'Retry' }));
        expect(onRetry).toHaveBeenCalledExactlyOnceWith(GEMMA.id, 'memory_in_use');
    });

    it('says the file is fine and names graphics memory when the model server failed the test', () => {
        render(<DownloadProgress
            status={runStatus([progress({
                id: QWEN.id,
                roles: ['chat'],
                state: 'failed',
                bytes_done: 23.3e9,
                bytes_total: 23.3e9,
                error_kind: 'stuck',
                cause: 'server_crashed',
                error: 'The model server stopped during the test',
                can_retry: true,
            })], { state: 'ready' })}
            names={NAMES}
            onRetry={vi.fn()}
        />);
        const headline = rowOf(QWEN.name).querySelector('.dl-error')!;
        expect(headline).toHaveTextContent('its file is fine');
        expect(headline).toHaveTextContent('graphics memory');
        expect(headline).toHaveTextContent('Nothing is downloaded again.');
    });

    it('counts a row being tested again as still moving', () => {
        const retesting = runStatus([progress({ id: QWEN.id, state: 'verifying', bytes_done: 23.3e9, bytes_total: 23.3e9 })], { state: 'ready' });
        expect(downloadsActive(retesting)).toBe(true);
        expect(downloadsActive(runStatus([progress({ id: QWEN.id, state: 'ready', bytes_done: 1, bytes_total: 1 })], { state: 'ready' }))).toBe(false);
    });
});

describe('speed after a resume', () => {
    afterEach(() => vi.useRealTimers());

    it('never reads the jump from 0 to the bytes already on disk as speed', () => {
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(0);
        const at = (done: number, before: number | null = null): SetupRunStatus => runStatus([
            progress({ id: QWEN.id, state: 'downloading', bytes_done: done, bytes_total: 23.3e9, downloaded_before_gb: before }),
        ]);
        // The first poll reads 0; the next jumps to 15 GB already on disk.
        const { rerender } = render(<DownloadProgress status={at(0)} names={NAMES} />);
        vi.setSystemTime(1000);
        rerender(<DownloadProgress status={at(15e9, 15)} names={NAMES} />);
        for (let s = 2; s <= 22; s++) {
            vi.setSystemTime(s * 1000);
            rerender(<DownloadProgress status={at(15e9 + (s - 1) * 150e6, 15)} names={NAMES} />);
        }
        const detail = within(rowOf('Qwen3.6-35B-A3B')).getByText(/MB\/s/);
        expect(detail).toHaveTextContent('150 MB/s');
        expect(detail.textContent).not.toMatch(/\d{4} MB\/s/);
    });

    it('does not call setup 100% done while the GAIA assistant is still downloading', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'verifying', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { components: { backend: 'done', agent: 'active' } })} names={NAMES} />);
        const line = screen.getByText(/Overall/);
        expect(line).toHaveTextContent('Waiting for GAIA assistant');
        expect(line).not.toHaveTextContent(/100%|Estimating/);
        expect(screen.getByRole('progressbar', { name: /overall/i })).toHaveAttribute('aria-valuenow', '99');
    });

    it('estimates no time left once every byte is in and only the load checks remain', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'verifying', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { components: { backend: 'done' } })} names={NAMES} />);
        const line = screen.getByText(/Overall/);
        expect(line).toHaveTextContent('100%');
        expect(line).not.toHaveTextContent(/Estimating|left/);
    });

    it('says 100% once the GAIA assistant is in too', () => {
        render(<DownloadProgress status={runStatus([
            progress({ id: QWEN.id, state: 'verifying', bytes_done: 23.3e9, bytes_total: 23.3e9 }),
        ], { components: { backend: 'done', agent: 'done' } })} names={NAMES} />);
        expect(screen.getByText(/Overall/)).toHaveTextContent('100%');
    });
});

describe("a model the server refused to start with GAIA's key (#10220)", () => {
    it('takes the admin key on its row and retries with it, deleting nothing', () => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error: 'x', error_kind: 'refused', can_retry: true })], { state: 'ready' })}
            names={NAMES}
            onRetry={onRetry}
            askKey
        />);
        expect(screen.getByText(/refused GAIA's key/)).toBeInTheDocument();
        const retry = screen.getByRole('button', { name: 'Retry' });
        expect(retry).toBeDisabled();
        fireEvent.change(screen.getByLabelText("The server's admin key"), { target: { value: 'admin-123' } });
        fireEvent.click(retry);
        expect(onRetry).toHaveBeenCalledWith(QWEN.id, 'refused', 'admin-123');
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    });

    it("asks no key on GAIA's own server, where a typed key would switch servers", () => {
        const onRetry = vi.fn();
        render(<DownloadProgress
            status={runStatus([progress({ id: QWEN.id, state: 'failed', bytes_done: 23.3e9, bytes_total: 23.3e9, error: 'x', error_kind: 'refused', can_retry: true })], { state: 'ready' })}
            names={NAMES}
            onRetry={onRetry}
        />);
        expect(screen.queryByLabelText("The server's admin key")).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        expect(onRetry).toHaveBeenCalledWith(QWEN.id, 'refused');
    });
});
