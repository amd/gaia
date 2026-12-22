// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BUSY_RETRY_MS, FIRST_CHECK_MS, UsageCountsCard } from '../UsageCountsCard';
import { ApiError } from '../../services/api';
import * as service from '../../services/usageCountsApi';
import { useChatStore } from '../../stores/chatStore';
import { useUsageCountsStore } from '../../stores/usageCountsStore';
import type { UsageCounts } from '../../types/usageCounts';

vi.mock('../../services/usageCountsApi', () => ({
    getUsageCounts: vi.fn(), setUsageCounts: vi.fn(), markUsageCountsAsked: vi.fn(),
}));
const mocked = vi.mocked(service);

const UNASKED: UsageCounts = {
    enabled: null,
    blocked_by: null,
    example: { v: 1, app: 'desktop', version: '0.28.2', os: 'windows', first: ['day', 'week', 'month'], age: 'new' },
    last_payload: null,
    last_sent: null,
    error: null,
};
const card = () => screen.queryByRole('region', { name: 'Count this install?' });

async function advance(ms: number) {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    mocked.getUsageCounts.mockResolvedValue(UNASKED);
    mocked.markUsageCountsAsked.mockResolvedValue({ asked: true });
    mocked.setUsageCounts.mockResolvedValue({ ...UNASKED, enabled: true });
    useUsageCountsStore.setState({ asking: null });
    useChatStore.setState({ runningSessionIds: [], settingsSection: null, locale: 'en' });
});

afterEach(() => {
    vi.useRealTimers();
});

describe('UsageCountsCard', () => {
    it('waits for setup, then asks once with no answer picked', async () => {
        const view = render(<UsageCountsCard ready={false} />);
        await advance(FIRST_CHECK_MS * 3);
        expect(mocked.getUsageCounts).not.toHaveBeenCalled();

        view.rerender(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS);
        expect(card()).toBeInTheDocument();
        expect(mocked.markUsageCountsAsked).toHaveBeenCalledTimes(1);
        expect(mocked.setUsageCounts).not.toHaveBeenCalled();
        const yes = screen.getByRole('button', { name: 'Yes, count this install' });
        const no = screen.getByRole('button', { name: 'No thanks' });
        expect(yes.className).toBe(no.className);
        expect(document.activeElement).toBe(document.body);
    });

    it('turns counting on only for Yes', async () => {
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS);
        fireEvent.click(screen.getByRole('button', { name: 'Yes, count this install' }));
        await advance(0);
        expect(mocked.setUsageCounts).toHaveBeenCalledWith(true);
        expect(card()).toBeNull();
    });

    it.each(['No thanks', 'Close without counting this install'])('"%s" sends no yes and goes away', async (name) => {
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS);
        fireEvent.click(screen.getByRole('button', { name }));
        expect(card()).toBeNull();
        expect(mocked.setUsageCounts).not.toHaveBeenCalled();
    });

    it.each<[string, Partial<UsageCounts>]>([
        ['after a yes', { enabled: true }],
        ['after a no', { enabled: false }],
        ['when a variable blocks counting', { blocked_by: { kind: 'env', name: 'DO_NOT_TRACK' } }],
        ['on a development build', { blocked_by: { kind: 'dev_build' } }],
    ])('does not ask %s', async (_when, over) => {
        mocked.getUsageCounts.mockResolvedValue({ ...UNASKED, ...over });
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS * 5);
        expect(card()).toBeNull();
        expect(mocked.markUsageCountsAsked).not.toHaveBeenCalled();
    });

    it.each([409, 403, 500])('stays away when the question cannot be recorded (%i)', async (status) => {
        mocked.markUsageCountsAsked.mockRejectedValue(new ApiError('no', status, 'no', null));
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS * 5);
        expect(card()).toBeNull();
    });

    it('waits while a reply is running', async () => {
        useChatStore.setState({ runningSessionIds: ['a'] });
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS);
        expect(mocked.markUsageCountsAsked).not.toHaveBeenCalled();
        useChatStore.setState({ runningSessionIds: [] });
        await advance(BUSY_RETRY_MS);
        expect(card()).toBeInTheDocument();
    });

    it('keeps the question and says why when a yes cannot be saved', async () => {
        mocked.setUsageCounts.mockRejectedValue(new ApiError('disk full', 500, 'disk full', null));
        render(<UsageCountsCard ready />);
        await advance(FIRST_CHECK_MS);
        fireEvent.click(screen.getByRole('button', { name: 'Yes, count this install' }));
        await advance(0);
        expect(screen.getByRole('alert')).toHaveTextContent('disk full');
        expect(card()).toBeInTheDocument();
    });
});
