// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The chat's context size: growing applies at once, shrinking below the history asks first. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatContextSize } from '../ChatContextSize';
import { RELOAD_POLL_MS, RELOAD_POLLS } from '../../settings/useContextChoice';
import { tEn } from '../../../i18n/useT';
import type { ContextChoice, ContextFit } from '../../../types';
import { SID, stubPanelApi } from './testUtils';

vi.mock('../../../services/api');

let mocked: ReturnType<typeof stubPanelApi>;

const MODEL = 'Gemma-4-E4B-it-GGUF';
const MiB = 1024 * 1024;

const CHOICE: ContextChoice = {
    model: MODEL, display_name: 'Gemma 4 E4B', chosen: 131072, automatic: 65536, min: 32768,
    max_fit: MiB, options: [32768, 65536, 131072, 262144, 524288, MiB], loaded_ctx: 131072,
    memory_source: 'GPU memory', note: null,
};

function chatFit(over: Partial<Extract<ContextFit, { local: true }>> = {}): ContextFit {
    return {
        model: MODEL, local: true, window: 131072, turns: 40, history_tokens: 52_000, history_budget: 65_536,
        overhead_measured: true, summaries: { available: true, blocker: null }, ...over,
    };
}

const TOO_SMALL = { ctx_size: 32768, history_budget: 12_000, fits: false, turns_hidden: 31 };

function saved(chosen: number | null): ContextChoice {
    return { ...CHOICE, chosen, loaded_ctx: chosen ?? CHOICE.automatic, reload: { started: true, reason: null } };
}

async function renderReady() {
    render(<ChatContextSize sessionId={SID} busy={false} />);
    return screen.findByLabelText(tEn('settings.ctx.label'));
}

beforeEach(() => {
    vi.clearAllMocks();
    mocked = stubPanelApi();
    mocked.getContextChoice.mockResolvedValue(CHOICE);
    mocked.getContextFit.mockImplementation(async (_sid: string, size?: number) =>
        size == null ? chatFit() : chatFit({ fit: { ...TOO_SMALL, ctx_size: size } }));
    mocked.setContextChoice.mockImplementation(async (_model: string, size: number | null) => saved(size));
});

describe('ChatContextSize', () => {
    it("offers every size that fits, up to 1M, with the chat's history", async () => {
        const select = await renderReady();
        expect(mocked.getContextFit).toHaveBeenCalledWith(SID);
        expect(mocked.getContextChoice).toHaveBeenCalledWith(MODEL);
        const labels = Array.from((select as HTMLSelectElement).options).map((o) => o.textContent);
        expect(labels).toContain(tEn.bare('settings.ctx.tokens', { size: '1M' }));
        expect(labels[0]).toBe(tEn.bare('settings.ctx.automaticAt', { size: '64K' }));
        expect(select).toHaveValue('131072');
        expect(screen.getByText(/This chat's history is 52K tokens/)).toBeInTheDocument();
    });

    it('applies a larger size at once, without a fit check', async () => {
        const select = await renderReady();
        fireEvent.change(select, { target: { value: String(MiB) } });
        await waitFor(() => expect(mocked.setContextChoice).toHaveBeenCalledWith(MODEL, MiB));
        expect(mocked.getContextFit).not.toHaveBeenCalledWith(SID, MiB);
        expect(await screen.findByText(/Reloading Gemma 4 E4B/)).toBeInTheDocument();
    });

    it('keeps the success style on a Saved notice', async () => {
        mocked.setContextChoice.mockResolvedValue({ ...CHOICE, chosen: MiB, reload: null });
        const select = await renderReady();
        fireEvent.change(select, { target: { value: String(MiB) } });
        expect(await screen.findByText(/^Saved\./)).toHaveClass('cs-ok');
    });

    describe('after a reload starts', () => {
        const reloading: ContextChoice = { ...CHOICE, chosen: MiB, loaded_ctx: 131072, reload: { started: true, reason: null } };
        const back: ContextChoice = { ...CHOICE, chosen: MiB, loaded_ctx: MiB };
        const loaded = (size: string) => new RegExp(`Loaded now at [^0-9]*${size}`);

        afterEach(() => vi.useRealTimers());

        it('clears the reload note and shows the new size once the model is back', async () => {
            vi.useFakeTimers({ shouldAdvanceTime: true });
            mocked.setContextChoice.mockResolvedValue(reloading);
            mocked.getContextChoice
                .mockResolvedValueOnce(CHOICE)
                .mockResolvedValueOnce({ ...back, loaded_ctx: null })
                .mockResolvedValue(back);
            const select = await renderReady();
            fireEvent.change(select, { target: { value: String(MiB) } });
            expect(await screen.findByText(/Reloading Gemma 4 E4B/)).toBeInTheDocument();
            expect(screen.getByText(/Reloading Gemma 4 E4B/)).not.toHaveClass('cs-ok');
            expect(screen.getByText(/Reloading Gemma 4 E4B/)).toHaveAttribute('role', 'status');

            await act(() => vi.advanceTimersByTimeAsync(RELOAD_POLL_MS));
            expect(screen.getByText(/Reloading Gemma 4 E4B/)).toBeInTheDocument();
            await act(() => vi.advanceTimersByTimeAsync(RELOAD_POLL_MS));
            expect(screen.queryByText(/Reloading Gemma 4 E4B/)).not.toBeInTheDocument();
            expect(screen.getByText(loaded('1M'))).toBeInTheDocument();
            const calls = mocked.getContextChoice.mock.calls.length;
            await act(() => vi.advanceTimersByTimeAsync(RELOAD_POLL_MS * 3));
            expect(mocked.getContextChoice).toHaveBeenCalledTimes(calls);
        });

        it('stops checking after a bounded number of tries and says the size is unconfirmed', async () => {
            vi.useFakeTimers({ shouldAdvanceTime: true });
            mocked.setContextChoice.mockResolvedValue(reloading);
            mocked.getContextChoice.mockResolvedValueOnce(CHOICE).mockResolvedValue({ ...reloading, reload: undefined });
            const select = await renderReady();
            fireEvent.change(select, { target: { value: String(MiB) } });
            await screen.findByText(/Reloading Gemma 4 E4B/);
            await act(() => vi.advanceTimersByTimeAsync(RELOAD_POLL_MS * (RELOAD_POLLS + 5)));
            expect(mocked.getContextChoice).toHaveBeenCalledTimes(1 + RELOAD_POLLS);
            expect(screen.queryByText(/Reloading Gemma 4 E4B/)).not.toBeInTheDocument();
            expect(screen.getByText(/reported back at [^0-9]*1M/)).toBeInTheDocument();
            expect(screen.getByText(/reported back at [^0-9]*1M/)).not.toHaveClass('cs-ok');
            expect(screen.getByText(loaded('128K'))).toBeInTheDocument();
        });

        it('reads the size again when a reply ends', async () => {
            mocked.setContextChoice.mockResolvedValue(reloading);
            mocked.getContextChoice.mockResolvedValueOnce(CHOICE).mockResolvedValue(back);
            const { rerender } = render(<ChatContextSize sessionId={SID} busy={false} />);
            const select = await screen.findByLabelText(tEn('settings.ctx.label'));
            fireEvent.change(select, { target: { value: String(MiB) } });
            await screen.findByText(/Reloading Gemma 4 E4B/);
            rerender(<ChatContextSize sessionId={SID} busy />);
            rerender(<ChatContextSize sessionId={SID} busy={false} />);
            await waitFor(() => expect(screen.queryByText(/Reloading Gemma 4 E4B/)).not.toBeInTheDocument());
            expect(screen.getByText(loaded('1M'))).toBeInTheDocument();
        });
    });

    it('applies a smaller size the history still fits', async () => {
        mocked.getContextFit.mockImplementation(async (_sid: string, size?: number) =>
            size == null ? chatFit() : chatFit({ fit: { ctx_size: size, history_budget: 60_000, fits: true, turns_hidden: 0 } }));
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '65536' } });
        await waitFor(() => expect(mocked.setContextChoice).toHaveBeenCalledWith(MODEL, 65536));
        expect(mocked.getContextFit).toHaveBeenCalledWith(SID, 65536);
        expect(screen.queryByRole('button', { name: tEn('ctx.size.summarizeFirst') })).not.toBeInTheDocument();
    });

    it('warns instead of shrinking below what the history needs', async () => {
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        const warning = await screen.findByText(/but at 32K the model keeps only 12K in view/);
        expect(warning).toBeInTheDocument();
        expect(screen.getByRole('button', { name: tEn('ctx.size.summarizeFirst') })).toBeEnabled();
        expect(mocked.setContextChoice).not.toHaveBeenCalled();
        expect(select).toHaveValue('131072');

        fireEvent.click(screen.getByRole('button', { name: tEn('sp.cancel') }));
        expect(screen.queryByRole('button', { name: tEn('ctx.size.summarizeFirst') })).not.toBeInTheDocument();
        expect(mocked.setContextChoice).not.toHaveBeenCalled();
    });

    it('summarizes older turns, then switches', async () => {
        mocked.compactChat.mockResolvedValue({
            ctx_size: 32768, history_budget: 12_000, turns_folded: 31, tokens_before: 52_000, tokens_after: 5_800,
            summary_tokens: 900, fits: true,
        });
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        fireEvent.click(await screen.findByRole('button', { name: tEn('ctx.size.summarizeFirst') }));
        await waitFor(() => expect(mocked.setContextChoice).toHaveBeenCalledWith(MODEL, 32768));
        expect(mocked.compactChat).toHaveBeenCalledWith(SID, 32768);
        expect(mocked.compactChat.mock.invocationCallOrder[0])
            .toBeLessThan(mocked.setContextChoice.mock.invocationCallOrder[0]);
        expect(await screen.findByText(/Summarized 31 older turns: the history went from 52K to 5.8K tokens/)).toBeInTheDocument();
    });

    it('keeps the size when the summary fails, and says why', async () => {
        mocked.compactChat.mockRejectedValue(new Error("Couldn't summarize this chat's older turns: connection refused."));
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        fireEvent.click(await screen.findByRole('button', { name: tEn('ctx.size.summarizeFirst') }));
        expect(await screen.findByText(/connection refused/)).toBeInTheDocument();
        expect(mocked.setContextChoice).not.toHaveBeenCalled();
        expect(select).toHaveValue('131072');
    });

    it('never switches when even the summary leaves too much', async () => {
        mocked.compactChat.mockResolvedValue({
            ctx_size: 32768, history_budget: 12_000, turns_folded: 30, tokens_before: 52_000, tokens_after: 14_000,
            summary_tokens: 900, fits: false,
        });
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        fireEvent.click(await screen.findByRole('button', { name: tEn('ctx.size.summarizeFirst') }));
        expect(await screen.findByText(tEn('ctx.size.stillTooBig', { size: '32K' }))).toBeInTheDocument();
        expect(mocked.setContextChoice).not.toHaveBeenCalled();
    });

    it('states the loss where summaries are off, and offers to turn them on', async () => {
        const off = { available: false, blocker: 'off' as const };
        mocked.getContextFit.mockImplementation(async (_sid: string, size?: number) =>
            size == null ? chatFit({ summaries: off }) : chatFit({ summaries: off, fit: { ...TOO_SMALL, ctx_size: size } }));
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        expect(await screen.findByText(/hides the oldest 31 turns from the model/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: tEn('ctx.size.summarizeFirst') })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: tEn('ctx.size.turnOn') })).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: tEn('ctx.size.switchAnyway') }));
        await waitFor(() => expect(mocked.setContextChoice).toHaveBeenCalledWith(MODEL, 32768));
        expect(mocked.compactChat).not.toHaveBeenCalled();
    });

    it('says Fast and light summarizes the turns itself, and hides none', async () => {
        const harness = { available: false, blocker: 'harness' as const };
        mocked.getContextFit.mockImplementation(async (_sid: string, size?: number) =>
            size == null ? chatFit({ summaries: harness }) : chatFit({ summaries: harness, fit: { ...TOO_SMALL, ctx_size: size } }));
        const select = await renderReady();
        fireEvent.change(select, { target: { value: '32768' } });
        expect(await screen.findByText(tEn('ctx.size.blocked.harness'))).toBeInTheDocument();
        expect(screen.queryByText(/hides the oldest/)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: tEn('ctx.size.turnOn') })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: tEn('ctx.size.switchAnyway') })).toBeInTheDocument();
    });

    it('shows only a note for a cloud model', async () => {
        mocked.getContextFit.mockResolvedValue({ model: 'fireworks.deepseek-v4', local: false, summaries: { available: true, blocker: null } });
        render(<ChatContextSize sessionId={SID} busy={false} />);
        expect(await screen.findByText(tEn('ctx.size.cloud'))).toBeInTheDocument();
        expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
        expect(mocked.getContextChoice).not.toHaveBeenCalled();
    });
});
