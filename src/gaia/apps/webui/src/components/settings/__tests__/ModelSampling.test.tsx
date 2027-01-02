// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useModelStore } from '../../../stores/modelStore';
import { ModelInUse } from '../ModelInUse';

vi.mock('../ContextCap', () => ({ ContextCap: () => null }));
vi.mock('../ModelContextSize', () => ({ ModelContextSize: () => null }));

const model = 'user.Qwen4 35B Gufo';
const active = {
    provider: 'local', model, display_name: 'Qwen4 35B Gufo', label: 'Qwen', remote: false,
    is_default: true, downloaded: true,
};
const view = { model, display_name: active.display_name, chosen: null, options: [], sampling: {}, defaults: { temperature: 0.6 } };
const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json' } });
const fetchMock = vi.fn();
const body = (index: number) => JSON.parse(fetchMock.mock.calls[index][1].body);
const open = () => render(<ModelInUse row={null} providerName={null} />);

beforeEach(() => {
    useModelStore.setState({ active, error: null });
    vi.stubGlobal('fetch', fetchMock.mockReset());
});
afterEach(() => {
    vi.unstubAllGlobals();
    useModelStore.setState({ active: null });
});

describe('sampling in Model in use', () => {
    it('keeps Gufo thinking usable on an older server and recovers sampling without a write', async () => {
        const legacy = { ...view, chosen: 'medium', options: ['low', 'medium'], sampling: undefined };
        fetchMock.mockResolvedValueOnce(json(legacy)).mockResolvedValueOnce(json({ ...legacy, sampling: {} }));
        open();
        expect(await screen.findByLabelText('Thinking level')).toHaveValue('medium');
        expect(screen.getByText(/did not return sampling settings/)).toBeVisible();
        expect(screen.queryByText('Save sampling')).toBeNull();
        fireEvent.click(screen.getByText('Try again'));
        expect(await screen.findByLabelText('Temperature')).toBeVisible();
        expect(screen.queryByText(/did not return sampling settings/)).toBeNull();
        expect(fetchMock.mock.calls.map(([, init]) => init.method)).toEqual(['GET', 'GET']);
    });

    it('keeps working choices visible across a failed retry and a later recovery', async () => {
        const legacy = { ...view, chosen: 'medium', options: ['low', 'medium'], sampling: undefined };
        let finish!: (response: Response) => void;
        fetchMock.mockResolvedValueOnce(json(legacy))
            .mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve; }))
            .mockResolvedValueOnce(json({ ...legacy, sampling: {} }));
        open();
        const select = await screen.findByLabelText('Thinking level');
        fireEvent.click(screen.getByText('Try again'));
        expect(select).toBeVisible();
        expect(select).toBeDisabled();
        expect(screen.getByText('Try again')).toBeDisabled();
        await act(async () => finish(json({ detail: 'Connection refused' }, 503)));
        expect(await screen.findByRole('alert')).toBeVisible();
        expect(select).toHaveValue('medium');
        expect(select).toBeEnabled();
        fireEvent.click(screen.getByText('Try again'));
        expect(await screen.findByLabelText('Temperature')).toBeVisible();
        expect(screen.queryByRole('alert')).toBeNull();
        expect(select).toHaveValue('medium');
        expect(fetchMock.mock.calls.map(([, init]) => init.method)).toEqual(['GET', 'GET', 'GET']);
    });

    it('confirms a thinking change even if sampling disappears and offers a read-only retry', async () => {
        const current = { ...view, options: ['low', 'medium'], chosen: 'low', sampling: { temperature: 0.7 } };
        const legacy = { ...current, chosen: 'medium', sampling: undefined };
        fetchMock.mockResolvedValueOnce(json(current)).mockResolvedValueOnce(json(legacy))
            .mockResolvedValueOnce(json({ ...legacy, sampling: { temperature: 0.2 } }));
        open();
        const select = await screen.findByLabelText('Thinking level');
        fireEvent.change(select, { target: { value: 'medium' } });
        expect(await screen.findByText('Saved. It applies from your next message.')).toBeVisible();
        expect(select).toHaveValue('medium');
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.queryByLabelText('Temperature')).toBeNull();
        fireEvent.click(screen.getByText('Try again'));
        expect(await screen.findByLabelText('Temperature')).toHaveValue(0.2);
        expect(body(1)).toEqual({ model, level: 'medium' });
        expect(fetchMock.mock.calls.map(([, init]) => init.method)).toEqual(['GET', 'PUT', 'GET']);
    });

    it('keeps only the draft during a downgrade and restores fresh defaults on retry', async () => {
        const current = { ...view, options: ['low', 'medium'], chosen: 'low', sampling: { temperature: 0.7 } };
        const legacy = { ...current, chosen: 'medium', sampling: undefined, defaults: undefined };
        fetchMock.mockResolvedValueOnce(json(current)).mockResolvedValueOnce(json(legacy))
            .mockResolvedValueOnce(json(legacy))
            .mockResolvedValueOnce(json({ ...legacy, sampling: { temperature: 0.2 }, defaults: { top_k: 11 } }));
        open();
        fireEvent.change(await screen.findByLabelText('Top-p'), { target: { value: '0' } });
        fireEvent.change(screen.getByLabelText('Thinking level'), { target: { value: 'medium' } });
        await screen.findByText(/did not return sampling settings/);
        expect(screen.getByLabelText('Top-p')).toHaveValue(0);
        expect(screen.getByLabelText('Temperature')).toHaveValue(null);
        expect(screen.getByText('Save sampling')).toBeDisabled();
        expect(screen.getByText('Reset to defaults')).toBeDisabled();
        fireEvent.click(screen.getByText('Try again'));
        await waitFor(() => expect(screen.getByText('Try again')).toBeEnabled());
        expect(screen.getByLabelText('Top-p')).toHaveValue(0);
        fireEvent.click(screen.getByText('Try again'));
        await waitFor(() => expect(screen.getByText('Save sampling')).toBeEnabled());
        expect(screen.getByLabelText('Temperature')).toHaveValue(0.2);
        expect(screen.getByLabelText('Top-k')).toHaveAttribute('placeholder', '11');
        expect(screen.getByLabelText('Top-p')).toHaveValue(0);
        expect(fetchMock.mock.calls.map(([, init]) => init.method)).toEqual(['GET', 'PUT', 'GET', 'GET']);
    });

    it('offers recovery when the initial model settings request fails', async () => {
        fetchMock.mockResolvedValueOnce(json({ detail: 'Connection refused' }, 503))
            .mockResolvedValueOnce(json(view));
        open();
        fireEvent.click(await screen.findByText('Try again'));
        expect(await screen.findByLabelText('Temperature')).toBeVisible();
    });

    it.each(['Save sampling', 'Reset to defaults'])('blocks %s if a legacy server takes over', async action => {
        const choice = { ...view, chosen: 'medium', options: ['medium'] };
        fetchMock.mockResolvedValueOnce(json(choice)).mockResolvedValueOnce(json({ ...choice, sampling: undefined }));
        open();
        fireEvent.change(await screen.findByLabelText('Temperature'), { target: { value: '0' } });
        fireEvent.click(screen.getByText(action));
        expect(await screen.findByRole('alert')).toHaveTextContent(/did not return sampling settings/);
        expect(fetchMock.mock.calls.map(([, init]) => init.method)).toEqual(['GET', 'GET']);
        expect(screen.getByLabelText('Temperature')).toHaveValue(0);
        expect(screen.getByLabelText('Thinking level')).toHaveValue('medium');
    });

    it('does not report success or lose a draft when a server stops returning sampling', async () => {
        fetchMock.mockResolvedValueOnce(json(view)).mockResolvedValueOnce(json(view))
            .mockResolvedValueOnce(json({ ...view, sampling: undefined }));
        open();
        fireEvent.change(await screen.findByLabelText('Temperature'), { target: { value: '0.3' } });
        fireEvent.click(screen.getByText('Save sampling'));
        expect(await screen.findByRole('alert')).toHaveTextContent(/did not return sampling settings/);
        expect(screen.getByLabelText('Temperature')).toHaveValue(0.3);
        expect(screen.queryByText(/Saved\./)).toBeNull();
    });

    it('saves only overrides, including zero, even without thinking levels', async () => {
        const saved = { temperature: 0, top_p: 0.92, top_k: 0, min_p: 0.05, repeat_penalty: 1.08 };
        fetchMock.mockResolvedValueOnce(json(view)).mockResolvedValueOnce(json(view))
            .mockResolvedValueOnce(json({ ...view, sampling: saved }))
            .mockResolvedValueOnce(json({ ...view, sampling: saved })).mockResolvedValueOnce(json(view));
        open();
        const form = within(await screen.findByRole('form', { name: 'Sampling' }));
        expect(fetchMock.mock.calls[0][0]).toContain('/providers/local/thinking?model=user.Qwen4%2035B%20Gufo');
        expect(screen.queryByLabelText('Thinking level')).toBeNull();
        const temperature = form.getByLabelText('Temperature');
        expect(temperature).toHaveValue(null);
        expect(temperature).toHaveAttribute('placeholder', '0.6');
        for (const input of form.getAllByRole('spinbutton') as HTMLInputElement[]) {
            fireEvent.change(input, { target: { value: String(saved[input.name as keyof typeof saved]) } });
        }
        fireEvent.click(form.getByText('Save sampling'));
        await screen.findByText('Saved. It applies from your next message.');
        expect(body(2)).toEqual({ model, sampling: saved });
        expect(temperature).toHaveValue(0);
        fireEvent.click(form.getByText('Reset to defaults'));
        await waitFor(() => expect(temperature).toHaveValue(null));
        expect(body(4)).toEqual({ model, reset: true });
        expect(form.getByText('Reset to defaults')).toBeDisabled();
    });

    it('resets thinking and sampling together, including a pending edit', async () => {
        const choice = { ...view, options: ['off', 'on'] };
        fetchMock.mockResolvedValueOnce(json({ ...choice, chosen: 'off', sampling: { temperature: 0.3 } }))
            .mockResolvedValueOnce(json(choice)).mockResolvedValueOnce(json(choice));
        open();
        const select = await screen.findByLabelText('Thinking level');
        expect(select).toHaveValue('off');
        fireEvent.change(screen.getByLabelText('Top-p'), { target: { value: '0.9' } });
        fireEvent.click(screen.getByText('Reset to defaults'));
        await waitFor(() => expect(select).toHaveValue('auto'));
        expect(body(2)).toEqual({ model, reset: true });
        for (const input of screen.getAllByRole('spinbutton')) expect(input).toHaveValue(null);
        expect(screen.getByText('Reset to defaults')).toBeDisabled();
    });

    it('enables reset with only a saved thinking level', async () => {
        fetchMock.mockResolvedValueOnce(json({ ...view, options: ['low'], chosen: 'low' }));
        open();
        expect(await screen.findByText('Reset to defaults')).toBeEnabled();
    });

    it('preserves edits across thinking changes, validation and failed saves', async () => {
        const choice = { ...view, options: ['off', 'on', 'none', 'minimal', 'max', 'custom'], sampling: { temperature: 1, top_k: 12 } };
        fetchMock.mockResolvedValueOnce(json(choice)).mockResolvedValueOnce(json({ ...choice, chosen: 'off' }))
            .mockResolvedValueOnce(json(choice))
            .mockResolvedValueOnce(json({ detail: 'Unsupported sampling' }, 422));
        open();
        const select = await screen.findByLabelText('Thinking level') as HTMLSelectElement;
        expect(Array.from(select.options, (o) => o.text)).toEqual(['Automatic', 'Off', 'On', 'None', 'Minimal', 'Maximum', 'custom']);
        const input = screen.getByLabelText('Top-k');
        fireEvent.change(input, { target: { value: '1.5' } });
        fireEvent.click(screen.getByText('Save sampling'));
        expect(input).toBeInvalid();
        expect(fetchMock).toHaveBeenCalledTimes(1);
        fireEvent.change(input, { target: { value: '20' } });
        fireEvent.change(screen.getByLabelText('Temperature'), { target: { value: '' } });
        fireEvent.change(select, { target: { value: 'off' } });
        await waitFor(() => expect(select).toHaveValue('off'));
        expect(body(1)).toEqual({ model, level: 'off' });
        // Only the thinking change was saved. The sampling draft still awaits its own save.
        const status = screen.getByRole('status');
        const form = screen.getByRole('form', { name: 'Sampling' });
        expect(select.compareDocumentPosition(status)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
        expect(status.compareDocumentPosition(form)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
        expect(screen.getByText('Save sampling')).toBeEnabled();
        fireEvent.click(screen.getByText('Save sampling'));
        expect(await screen.findByRole('alert')).toHaveTextContent('Unsupported sampling');
        expect(body(3)).toEqual({ model, sampling: { top_k: 20 } });
        expect(input).toHaveValue(20);
    });

    it('ignores late model data and keeps cloud settings separate', async () => {
        let resolve!: (value: Response) => void;
        fetchMock.mockReturnValueOnce(new Promise<Response>((done) => { resolve = done; }))
            .mockResolvedValueOnce(json({ ...view, model: 'other', sampling: { temperature: 1.2 } }));
        open();
        act(() => useModelStore.setState({ active: { ...active, model: 'other' } }));
        const input = await screen.findByLabelText('Temperature');
        await act(async () => resolve(json(view)));
        expect(input).toHaveValue(1.2);
        act(() => useModelStore.setState({ active: { ...active, remote: true } }));
        expect(screen.queryByLabelText('Temperature')).toBeNull();
        expect(fetchMock).toHaveBeenCalledTimes(2);
    });
});
