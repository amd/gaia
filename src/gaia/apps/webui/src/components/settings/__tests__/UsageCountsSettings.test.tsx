// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RECHECK_MS, UsageCountsSettings } from '../UsageCountsSettings';
import { ApiError } from '../../../services/api';
import * as service from '../../../services/usageCountsApi';
import { useChatStore } from '../../../stores/chatStore';
import { useUsageCountsStore } from '../../../stores/usageCountsStore';
import { USAGE_COUNT_FIELDS, type UsageCounts } from '../../../types/usageCounts';

vi.mock('../../../services/usageCountsApi', () => ({ getUsageCounts: vi.fn(), setUsageCounts: vi.fn() }));
const mocked = vi.mocked(service);

const EXAMPLE = { v: 1, app: 'desktop', version: '0.28.2', os: 'windows', first: ['day', 'week', 'month'], age: 'new' };
const OFF: UsageCounts = { enabled: false, blocked_by: null, example: EXAMPLE, last_payload: null, last_sent: null, error: null };
const SENT = { ...EXAMPLE, first: ['day'], age: 'month' };

async function show(over: Partial<UsageCounts> = {}) {
    mocked.getUsageCounts.mockResolvedValue({ ...OFF, ...over });
    render(<UsageCountsSettings />);
    const toggle = screen.getByRole('switch', { name: 'Count this install' });
    await waitFor(() => expect(toggle).toBeEnabled());
    return toggle;
}

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ locale: 'en' });
});
afterEach(() => {
    vi.useRealTimers();
});

describe('UsageCountsSettings', () => {
    it('names every key of the message, and shows an example before anything is sent', async () => {
        expect(await show()).not.toBeChecked();
        const terms = [...document.querySelectorAll('.usage-counts-fields dt')].map((el) => el.textContent);
        expect(terms).toEqual([...USAGE_COUNT_FIELDS]);
        expect(Object.keys(EXAMPLE)).toEqual(terms);
        expect(screen.getByText(JSON.stringify(EXAMPLE))).toBeInTheDocument();
        expect(screen.getByText('Nothing has been sent yet.')).toBeInTheDocument();
    });

    it('shows the last message exactly as sent', async () => {
        expect(await show({ enabled: true, last_payload: SENT, last_sent: '2026-12-21' })).toBeChecked();
        expect(screen.getByText(JSON.stringify(SENT))).toBeInTheDocument();
        expect(screen.getByText(/2026-12-21/)).toBeInTheDocument();
        expect(screen.queryByText('Nothing has been sent yet.')).toBeNull();
    });

    it.each<[NonNullable<UsageCounts['blocked_by']>, RegExp]>([
        [{ kind: 'env', name: 'DO_NOT_TRACK' }, /DO_NOT_TRACK.* is set on this PC/],
        [{ kind: 'dev_build' }, /development build/],
    ])('says what blocks counting: %o', async (blocked_by, text) => {
        await show({ enabled: true, blocked_by });
        expect(screen.getByRole('note')).toHaveTextContent(text);
    });

    it('answering here takes the question down, and picks up the first message', async () => {
        useUsageCountsStore.setState({ asking: OFF });
        const toggle = await show();
        vi.useFakeTimers();
        mocked.setUsageCounts.mockResolvedValue({ ...OFF, enabled: true });
        mocked.getUsageCounts.mockResolvedValue({ ...OFF, enabled: true, last_payload: SENT, last_sent: '2026-12-22' });
        await act(async () => { fireEvent.click(toggle); });
        expect(mocked.setUsageCounts).toHaveBeenCalledWith(true);
        expect(useUsageCountsStore.getState().asking).toBeNull();
        await act(async () => { await vi.advanceTimersByTimeAsync(RECHECK_MS); });
        expect(screen.getByText(JSON.stringify(SENT))).toBeInTheDocument();
    });

    it('stays as it was and says why when saving fails', async () => {
        const toggle = await show();
        mocked.setUsageCounts.mockRejectedValue(new ApiError('disk full', 500, 'disk full', null));
        fireEvent.click(toggle);
        expect(await screen.findByRole('alert')).toHaveTextContent('disk full');
        expect(toggle).not.toBeChecked();
    });
});
