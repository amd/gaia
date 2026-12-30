// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The Usage panel: its numbers, the savings estimate, and its states. */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UsageDashboard, localSavings, niceMax, runs, spacedLabels } from '../UsageDashboard';
import { useChatStore } from '../../stores/chatStore';
import type { UsageReport, UsageTokens } from '../../types';
import { formatUsd } from '../../utils/format';

const tokens = (answers: number, tokens_in: number, tokens_cached: number, tokens_out: number, uncounted = 0, tokens_reuse_unknown = 0): UsageTokens =>
    ({ answers, tokens_in, tokens_cached, tokens_reuse_unknown, tokens_out, uncounted });

const days = Array.from({ length: 7 }, (_, i) => `2026-11-${String(24 + i).padStart(2, '0')}`);

export const REPORT: UsageReport = {
    days: 7,
    since: days[0],
    by_day: days.map((date, i) => ({
        date,
        local: i === 6 ? tokens(3, 60000, 45000, 1200) : tokens(0, 0, 0, 0),
        cloud: i === 5 ? tokens(1, 20000, 5000, 300) : tokens(0, 0, 0, 0),
    })),
    totals: {
        local: tokens(3, 60000, 45000, 1200),
        cloud: { ...tokens(1, 20000, 5000, 300), usd: 0.0123, unpriced: 0 },
    },
    models: [
        { model: 'Qwen3.6-35B-A3B-GGUF', local: true, place: 'on your GPU', ...tokens(3, 60000, 45000, 1200), tokens_per_second: 48.6, first_token_seconds: 1.4, usd: null, unpriced: 0, time: { answers: 3, loading: 1.0, model: 6.0, tools: 2.0, other: 0.5 } },
        { model: 'glm-5p3-flash', local: false, place: 'via Fireworks AI', ...tokens(1, 20000, 5000, 300), tokens_per_second: 130.2, first_token_seconds: 0.6, usd: 0.0123, unpriced: 0, time: { answers: 1, loading: 0, model: 3.1, tools: 0, other: 0.4 } },
    ],
    speed_by_day: [{ model: 'Qwen3.6-35B-A3B-GGUF', prompt_band: 'medium', days: [{ date: days[6], tokens_per_second: 48.6, answers: 3, slower: false }] }],
    rate_cards: [
        { model: 'glm-5p3-flash', input: 0.15, cached: 0.03, output: 0.5 },
        { model: 'kimi-k3', input: 3.0, cached: 0.3, output: 15.0 },
    ],
    price_source: 'Fireworks AI list price, checked 2026-09-19',
};

let report: UsageReport;
const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://localhost');
    if (url.pathname === '/api/usage' && (init?.method ?? 'GET') === 'DELETE') {
        report = { ...report, totals: { local: tokens(0, 0, 0, 0), cloud: { ...tokens(0, 0, 0, 0), usd: 0, unpriced: 0 } }, models: [], speed_by_day: [] };
        return new Response(JSON.stringify({ cleared: 4 }), { headers: { 'content-type': 'application/json' } });
    }
    if (url.pathname === '/api/usage') {
        return new Response(JSON.stringify({ ...report, days: Number(url.searchParams.get('days')) }), { headers: { 'content-type': 'application/json' } });
    }
    throw new Error(`unexpected ${url}`);
});

beforeEach(() => {
    report = REPORT;
    fetchMock.mockClear();
    vi.stubGlobal('fetch', fetchMock);
    useChatStore.setState({ showUsageDashboard: true });
});

afterEach(() => {
    localStorage.removeItem('gaia-usage-price-as');
    vi.unstubAllGlobals();
});

function kpi(label: string): HTMLElement {
    return screen.getByText(label, { selector: '.usage-kpi-label' }).closest('.usage-kpi') as HTMLElement;
}

function priceAs(model: string) {
    fireEvent.change(screen.getByRole('combobox'), { target: { value: model } });
}

/** A period with this cloud work; no answers means only this PC worked. */
function withCloud(answers: number, usd: number, unpriced = 0): UsageReport {
    const cloud = { ...tokens(answers, answers * 20000, 0, answers * 300), usd, unpriced };
    return { ...REPORT, totals: { ...REPORT.totals, cloud }, models: REPORT.models.filter((m) => m.local || answers > 0) };
}

describe('UsageDashboard', () => {
    it.each([['only this PC worked', 0], ['a free cloud model answered', 1]])('shows no dollar sign anywhere while %s', async (_, answers) => {
        report = withCloud(answers, 0);
        const { container } = render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(container.textContent).not.toContain('$');
        expect(screen.queryByText('Cloud spend')).toBeNull();
        expect(screen.queryByRole('columnheader', { name: 'Cost' })).toBeNull();
        // Pricing stays one click away, and turning it on brings the figures back.
        priceAs('kimi-k3');
        expect(kpi('Saved by running local')).toHaveTextContent('$');
        expect(kpi('Cloud spend')).toHaveTextContent('$0.00');
        expect(screen.getByRole('columnheader', { name: 'Cost' })).toBeInTheDocument();
        priceAs('');
        expect(container.textContent).not.toContain('$');
    });

    it.each([['has a price', 0.0123, 0], ['has no known price', 0, 1]])('shows cloud spend once paid work %s', async (_, usd, unpriced) => {
        report = withCloud(1, usd, unpriced);
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(kpi('Cloud spend')).toHaveTextContent('$');
        expect(screen.getByRole('columnheader', { name: 'Cost' })).toBeInTheDocument();
    });

    it('puts no dollars on local work until you pick a price, and keeps the pick', async () => {
        const { unmount } = render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(screen.getByRole('combobox')).toHaveDisplayValue("Don't price local work");
        expect(kpi('Run on this PC')).toHaveTextContent('61.2K');
        expect(kpi('Run on this PC')).toHaveTextContent('75% of all tokens');
        expect(screen.queryByText('Saved by running local')).toBeNull();
        expect(screen.queryByText(/^saved \$/)).toBeNull();
        expect(document.querySelector('.usage-math')).toBeNull();
        priceAs('kimi-k3');
        expect(kpi('Saved by running local')).toBeInTheDocument();
        unmount();
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(screen.getByRole('combobox')).toHaveValue('kimi-k3');
        expect(kpi('Saved by running local')).toBeInTheDocument();
    });

    it('totals answers, tokens and cloud spend', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(within(kpi('Answers')).getByText('4')).toBeInTheDocument();
        expect(kpi('Answers')).toHaveTextContent('75% on this PC');
        // 60K + 1.2K local and 20K + 300 cloud.
        expect(kpi('Tokens')).toHaveTextContent('81.5K');
        expect(kpi('Tokens')).toHaveTextContent('80K read · 1.5K written');
        expect(kpi('Cloud spend')).toHaveTextContent('$0.01');
        expect(kpi('Cloud spend')).toHaveTextContent(/1 cloud answer$/);
    });

    it('counts unpriced and uncounted answers in the right number', async () => {
        report = {
            ...REPORT,
            totals: { local: tokens(3, 60000, 45000, 1200, 2), cloud: { ...tokens(3, 20000, 5000, 300), usd: 0.0123, unpriced: 1 } },
        };
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(kpi('Cloud spend')).toHaveTextContent('3 cloud answers · 1 with incomplete cost data');
        expect(screen.getByText('2 answers have incomplete token counts. Totals include only reported tokens.')).toBeInTheDocument();
    });

    it('shows the measured minimum in the total and the model row even when every cloud answer was partial', async () => {
        report = withCloud(1, 0.005178, 1);
        const cloud = { ...tokens(1, 54000, 26000, 1499, 1), usd: 0.005178, unpriced: 1 };
        report.totals = { local: tokens(0, 0, 0, 0), cloud };
        report.models = report.models.filter(m => !m.local).map(m => ({ ...m, ...cloud }));
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(kpi('Cloud spend')).toHaveTextContent('≥ $0.0051');
        expect(kpi('Cloud spend')).toHaveTextContent('1 with incomplete cost data');
        expect(screen.getAllByText('≥ $0.0051')).toHaveLength(2);
        expect(kpi('Tokens')).toHaveTextContent('≥ 55,499');
        expect(kpi('Tokens')).toHaveTextContent('≥ 54,000 read · ≥ 1,499 written');
        expect(screen.getByRole('table')).toHaveTextContent('≥ 54,000');
        expect(screen.getByRole('table')).toHaveTextContent('≥ 1,499');
        expect(screen.queryByText(/of all tokens/)).toBeNull();
    });

    it('prices local work the way a cloud bill is, at the price you pick', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        priceAs('glm-5p3-flash');
        // 15K new × $0.15 + 45K reused × $0.03 + 1.2K written × $0.50, per million.
        const expected = (15000 * 0.15 + 45000 * 0.03 + 1200 * 0.5) / 1e6;
        expect(kpi('Saved by running local')).toHaveTextContent(formatUsd(expected));
        expect(kpi('Saved by running local')).toHaveTextContent('estimate at glm-5p3-flash price');
        const math = document.querySelector('.usage-math')!;
        expect(math).toHaveTextContent('15K × $0.15/M = $0.0022');
        expect(math).toHaveTextContent('saved$0.0042');
        expect(math).toHaveTextContent('45K × $0.03/M = $0.0014');
        expect(math).toHaveTextContent('1.2K × $0.50/M = $0.0006');
    });

    it('keeps each price pair in the dropdown as one left-to-right run, so Arabic does not flip it', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        const options = Array.from(document.querySelectorAll('.usage-price-pick option')).map((o) => o.textContent).slice(1);
        expect(options[0]).toContain('\u2066$0.15 / $0.50\u2069');
        for (const text of options) expect(text).toMatch(/\u2066\$[\d.]+ \/ \$[\d.]+\u2069$/);
    });

    it('keeps measured tokens and marks the saving as a minimum for partial local work', async () => {
        const local = tokens(1, 54000, 26000, 1500, 1);
        report = withCloud(0, 0);
        report.totals = { ...report.totals, local };
        report.models = report.models.map(m => ({ ...m, ...local }));
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        expect(kpi('Run on this PC')).toHaveTextContent('≥ 55,500');
        expect(screen.getByText(/1 answer has incomplete token counts/)).toBeInTheDocument();
        priceAs('glm-5p3-flash');
        expect(kpi('Saved by running local')).toHaveTextContent('≥ $0.0057');
        expect(screen.getByRole('table')).toHaveTextContent('≥ $0.0057');
    });

    it('prices input with unreported reuse as reused, and says the saving is a floor', async () => {
        report = { ...REPORT, totals: { ...REPORT.totals, local: tokens(3, 60000, 30000, 1200, 0, 20000) } };
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        priceAs('glm-5p3-flash');
        // 10K new, 30K + 20K reused, 1.2K written.
        const expected = (10000 * 0.15 + 50000 * 0.03 + 1200 * 0.5) / 1e6;
        expect(kpi('Saved by running local')).toHaveTextContent(`≥ ${formatUsd(expected)}`);
        expect(screen.getByText(/saving is at least this/)).toBeInTheDocument();
    });

    it('shows the newest range even when an older request answers last', async () => {
        let answerSlow: (r: Response) => void = () => {};
        fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => { answerSlow = resolve; }));
        render(<UsageDashboard />);
        fireEvent.click(screen.getByRole('radio', { name: '7 days' }));
        await screen.findByText('Tokens per day');
        answerSlow(new Response(JSON.stringify({ ...REPORT, days: 30, totals: { local: tokens(9, 1, 0, 1), cloud: { ...tokens(0, 0, 0, 0), usd: 0, unpriced: 0 } } }), { headers: { 'content-type': 'application/json' } }));
        await new Promise((r) => setTimeout(r, 20));
        expect(within(kpi('Answers')).getByText('4')).toBeInTheDocument();
    });

    it('keeps the report and offers to try the clear again when it fails', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        fetchMock.mockImplementationOnce(async () => new Response(JSON.stringify({ detail: 'database locked' }), { status: 500, headers: { 'content-type': 'application/json' } }));
        fireEvent.click(screen.getByRole('button', { name: 'Clear usage history' }));
        fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't clear the usage history");
        expect(screen.getByText('Tokens per day')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Clear' })).toBeEnabled();
    });

    it('recomputes savings at the price you pick', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        fireEvent.change(screen.getByRole('combobox'), { target: { value: 'kimi-k3' } });
        const expected = (15000 * 3 + 45000 * 0.3 + 1200 * 15) / 1e6;
        expect(kpi('Saved by running local')).toHaveTextContent(formatUsd(expected));
        expect(screen.getByText(/saved \$0\.08/)).toBeInTheDocument();
    });

    it('reads another window when you change the range', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        fireEvent.click(screen.getByRole('radio', { name: '90 days' }));
        await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(expect.stringContaining('/api/usage?days=90'), expect.anything()));
        expect(screen.getByRole('radio', { name: '90 days' })).toHaveAttribute('aria-checked', 'true');
    });

    it('lists each model with where it runs and its cost or saving', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        const rows = screen.getAllByRole('row').slice(1);
        expect(rows[0]).toHaveTextContent('This PC');
        expect(rows[0]).toHaveTextContent('48.6 tok/s');
        expect(rows[1]).toHaveTextContent('Cloud');
        expect(rows[1]).toHaveTextContent('$0.01');
    });

    it('says when there is nothing yet, rather than drawing empty charts', async () => {
        report = { ...REPORT, totals: { local: tokens(0, 0, 0, 0), cloud: { ...tokens(0, 0, 0, 0), usd: 0, unpriced: 0 } }, models: [], speed_by_day: [] };
        render(<UsageDashboard />);
        expect(await screen.findByText(/No answers in the last 30 days/)).toBeInTheDocument();
        expect(document.querySelector('.usage-chart')).toBeNull();
    });

    it('says why it could not read usage, and tries again', async () => {
        fetchMock.mockImplementationOnce(async () => new Response(JSON.stringify({ detail: 'database locked' }), { status: 500, headers: { 'content-type': 'application/json' } }));
        render(<UsageDashboard />);
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent("Couldn't read your usage");
        fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
        expect(await screen.findByText('Tokens per day')).toBeInTheDocument();
    });

    it('clears the history only after you confirm', async () => {
        render(<UsageDashboard />);
        await screen.findByText('Tokens per day');
        fireEvent.click(screen.getByRole('button', { name: 'Clear usage history' }));
        expect(screen.getByText('Forget the usage history? Your chats stay.')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
        expect(await screen.findByText(/No answers in the last 30 days/)).toBeInTheDocument();
        expect(fetchMock.mock.calls.some(([, init]) => (init as RequestInit | undefined)?.method === 'DELETE')).toBe(true);
    });

    it('closes from its button', async () => {
        render(<UsageDashboard />);
        fireEvent.click(screen.getByRole('button', { name: 'Close usage' }));
        expect(useChatStore.getState().showUsageDashboard).toBe(false);
    });
});

describe('usage formatting', () => {
    it('words money', () => {
        expect(formatUsd(0.0023)).toBe('$0.0023');
        expect(formatUsd(1.5)).toBe('$1.50');
    });

    it('never counts reused tokens as new ones', () => {
        const s = localSavings(tokens(1, 1000, 1200, 0), { model: 'm', input: 1, cached: 0.1, output: 1 });
        expect(s.fresh).toBe(0);
        expect(s.reused).toBe(1200);
    });

    it('rounds a chart top up to the next round step', () => {
        expect(niceMax(0)).toBe(1);
        expect(niceMax(3.2)).toBe(4);
        expect(niceMax(58.3)).toBe(60);
        expect(niceMax(81500)).toBe(100000);
        expect(niceMax(21000)).toBe(25000);
    });

    it('joins consecutive slower days into one stretch', () => {
        const all = ['d1', 'd2', 'd3', 'd4', 'd5', 'd6'];
        expect(runs(['d2', 'd3', 'd4', 'd6'], all)).toEqual([['d2', 'd3', 'd4'], ['d6']]);
        expect(runs([], all)).toEqual([]);
    });

    it('labels only the slower stretches whose labels have room', () => {
        // Width 30: 100 fits, 110 would overlap it, 140 fits, 20 covers the unit, 410 runs off the chart.
        expect(spacedLabels([20, 100, 110, 140, 410], 30, 60, 420)).toEqual([1, 3]);
        expect(spacedLabels([], 30, 60, 420)).toEqual([]);
    });
});

describe('opening Usage', () => {
    it('closes Memory, and opening a chat leaves it', () => {
        useChatStore.getState().setShowMemoryDashboard(true);
        useChatStore.getState().setShowUsageDashboard(true);
        expect(useChatStore.getState().showMemoryDashboard).toBe(false);
        useChatStore.getState().setCurrentSession('chat-1');
        expect(useChatStore.getState().showUsageDashboard).toBe(false);
    });
});
