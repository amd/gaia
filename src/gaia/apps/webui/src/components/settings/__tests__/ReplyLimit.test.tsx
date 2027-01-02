// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import * as thinking from '../../../services/thinkingApi';
import { ContextCap } from '../ContextCap';
import type { ContextCap as View } from '../../../types/contextCap';

vi.mock('../../../services/api');
vi.mock('../../../services/thinkingApi');
const mocked = vi.mocked(api);
const base: View = {
    max_context_tokens: 262144, min: 8192, max: 16777216, options: [32768, 262144], note: null,
    reply_limit: null, reply_limit_locked: false,
};
const field = () => screen.findByRole('combobox', { name: 'Reply limit' });

describe('Reply limit in the active model card', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        mocked.getContextCap.mockResolvedValue(base);
    });

    it('allows explicit off only on a supported cloud route and distinguishes it from automatic', async () => {
        const model = 'fireworks.deepseek-v4p1-flash-1214';
        const choices = { model, display_name: 'Flash', options: ['none', 'low', 'high'], chosen: null, stale: null, sampling: {} };
        const t = vi.mocked(thinking);
        mocked.getContextCap.mockResolvedValue({ ...base, cloud_thinking: true });
        t.getThinkingChoice.mockResolvedValue(choices);
        t.setThinkingChoice.mockResolvedValueOnce({ ...choices, chosen: 'none' }).mockResolvedValueOnce(choices);
        const { unmount } = render(<ContextCap model={model} cloud />);
        const select = await screen.findByRole('combobox', { name: 'Thinking level' });
        expect(select).toHaveValue('auto');
        expect(screen.getByRole('option', { name: 'Off' })).toHaveValue('none');
        expect(screen.queryByText('Sampling')).not.toBeInTheDocument();
        fireEvent.change(select, { target: { value: 'none' } });
        await waitFor(() => expect(select).toHaveValue('none'));
        expect(t.setThinkingChoice).toHaveBeenLastCalledWith(model, 'none');
        fireEvent.change(select, { target: { value: 'auto' } });
        await waitFor(() => expect(t.setThinkingChoice).toHaveBeenLastCalledWith(model, null));
        await waitFor(() => expect(select).toHaveValue('auto'));
        expect(mocked.setReplyLimit).not.toHaveBeenCalled();
        unmount();
        mocked.getContextCap.mockResolvedValue(base);
        render(<ContextCap model="another.route" cloud />);
        await field();
        expect(t.getThinkingChoice).toHaveBeenCalledTimes(1);
        expect(screen.queryByLabelText('Thinking level')).toBeNull();
    });

    it('keeps hosted thinking usable without suggesting a local sampling retry', async () => {
        const model = 'fireworks.deepseek-v4p1-flash-1214';
        mocked.getContextCap.mockResolvedValue({ ...base, cloud_thinking: true });
        vi.mocked(thinking).getThinkingChoice.mockResolvedValue({
            model, display_name: 'Flash', options: ['none', 'low', 'high'], chosen: 'high', stale: null,
        });
        render(<ContextCap model={model} cloud />);
        const select = await screen.findByRole('combobox', { name: 'Thinking level' });
        expect(select).toHaveValue('high');
        expect(select).toBeEnabled();
        expect(screen.queryByText(/sampling settings/i)).toBeNull();
        expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    });

    it('saves for the shown model and restores automatic without touching the context cap', async () => {
        mocked.setReplyLimit.mockResolvedValueOnce({ ...base, reply_limit: 65536 }).mockResolvedValueOnce(base);
        render(<ContextCap model="fireworks.some-model" />);
        const limit = await field();
        expect(limit).toHaveValue('none');
        fireEvent.change(limit, { target: { value: '65536' } });
        await waitFor(() => expect(limit).toHaveValue('65536'));
        expect(mocked.setReplyLimit).toHaveBeenCalledWith('fireworks.some-model', 65536);
        expect(screen.getByRole('status')).toHaveTextContent(/next message/);
        expect(screen.getByLabelText('Context cap')).toHaveValue('262144');
        fireEvent.change(limit, { target: { value: 'none' } });
        await waitFor(() => expect(limit).toHaveValue('none'));
        expect(mocked.setReplyLimit).toHaveBeenLastCalledWith('fireworks.some-model', null);
        expect(mocked.setContextCap).not.toHaveBeenCalled();
    });

    it('shows an exact non-preset override and disables saving when locked', async () => {
        mocked.getContextCap.mockResolvedValue({ ...base, reply_limit: 5555, reply_limit_locked: true });
        render(<ContextCap model="local" />);
        const limit = await field();
        expect(limit).toBeDisabled();
        expect(limit).toHaveValue('5555');
        expect(limit).toHaveAccessibleDescription(/GAIA_MAX_TOKENS/);
    });

    it('keeps the saved selection on a failed change', async () => {
        mocked.getContextCap.mockResolvedValue({ ...base, reply_limit: 16384 });
        mocked.setReplyLimit.mockRejectedValue(new Error('Cannot save'));
        render(<ContextCap model="local" />);
        const limit = await field();
        fireEvent.change(limit, { target: { value: '32768' } });
        expect(await screen.findByRole('alert')).toHaveTextContent('Cannot save');
        expect(limit).toHaveValue('16384');
        expect(limit).toBeEnabled();
    });

    it('does not advertise the control against an older API', async () => {
        mocked.getContextCap.mockResolvedValue({ ...base, reply_limit: undefined });
        render(<ContextCap model="local" />);
        expect(await screen.findByLabelText('Context cap')).toBeEnabled();
        expect(screen.queryByLabelText('Reply limit')).toBeNull();
    });
});
