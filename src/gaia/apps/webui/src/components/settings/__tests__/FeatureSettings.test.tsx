// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings › Abilities: Automatic, pick a mode, switch parts, reset, and the refusals. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BUSY_POLL_MS, FeatureSettings, formatSavedGb } from '../FeatureSettings';
import * as api from '../../../services/api';
import { syncModelAfterSettingChange, useModelStore } from '../../../stores/modelStore';
import { harnessParts } from '../../../test/harnessModes';
import type { ActiveModel, HarnessModeId, HarnessParts, HarnessView } from '../../../types';

vi.mock('../../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../../services/api')>();
    return { ...actual, getHarness: vi.fn(), updateHarness: vi.fn() };
});
vi.mock('../../../stores/modelStore', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../../stores/modelStore')>()),
    syncModelAfterSettingChange: vi.fn(async () => {}),
}));

const mockedApi = vi.mocked(api);

/** What the backend reports per mode: the image-reading saving counts only with a text-only build. */
const modeSaved = (textBuild: boolean): Record<HarnessModeId, number> =>
    ({ light: textBuild ? 2930 : 1870, balanced: 1090, full: 0 });

/** A mode the user chose on a 64 GB PC, unless `over` says otherwise. */
function harnessView(mode: HarnessModeId, overrides: Partial<HarnessParts> = {}, over: Partial<HarnessView> = {}): HarnessView {
    const saved = modeSaved(over.image_reading_available ?? true);
    return {
        ...harnessParts(mode, overrides),
        auto: false,
        auto_reason: null,
        recommended: 'full',
        recommended_reason: 'ram',
        ram_gb: 64,
        chat_model: 'Qwen3.5 4B',
        image_reading_available: true,
        saved_mb: saved[mode],
        mode_saved_mb: saved,
        busy: false,
        notice: false,
        ...over,
    };
}

/** GAIA picked `mode` itself. */
const autoView = (mode: HarnessModeId, over: Partial<HarnessView> = {}, overrides: Partial<HarnessParts> = {}) =>
    harnessView(mode, overrides, { auto: true, auto_reason: 'ram', recommended: mode, ...over });

const toggle = (name: string | RegExp) => screen.getByRole('switch', { name });
const radio = (name: RegExp) => screen.getByRole('radio', { name });
const BUSY = 'A chat is answering. Change features once it finishes.';

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getHarness.mockResolvedValue(harnessView('full'));
    useModelStore.setState({ active: { model: 'Qwen3.5-4B-GGUF' } as ActiveModel, featuresChanged: null });
});

afterEach(() => {
    vi.useRealTimers();
});

describe('FeatureSettings', () => {
    it('shows the mode in use, what each saves and every part', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light'));
        render(<FeatureSettings />);
        const light = await screen.findByRole('radio', { name: /^Light/ });
        expect(light).toHaveAttribute('aria-checked', 'true');
        expect(radio(/^Full/)).toHaveAttribute('aria-checked', 'false');
        expect(radio(/^Automatic/)).toHaveAttribute('aria-checked', 'false');
        expect(light).toHaveTextContent('Saves about 2.9 GB');
        expect(radio(/^Balanced/)).toHaveTextContent('Saves about 1.1 GB');
        expect(radio(/^Full/)).toHaveTextContent('Uses the most memory');
        expect(toggle('Memory')).not.toBeChecked();
        expect(toggle('Web')).toBeChecked();
        expect(screen.getAllByRole('switch')).toHaveLength(10);
        expect(screen.getByText(/Compared with Full, this saves about/)).toHaveTextContent('2.9 GB');
        expect(screen.getByText('Changes apply from the next message, in any chat. The agent restarts in the background.')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Reset to/ })).toBeNull();
    });

    it('choosing a mode sends it with no overrides', async () => {
        mockedApi.updateHarness.mockResolvedValue(harnessView('balanced'));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Balanced/ }));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'balanced', overrides: {} }));
        await waitFor(() => expect(radio(/^Balanced/)).toHaveAttribute('aria-checked', 'true'));
    });

    it('switching a part sends the mode in use with that part overridden', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light'));
        mockedApi.updateHarness.mockResolvedValue(harnessView('light', { memory: true }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        fireEvent.click(toggle('Memory'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'light', overrides: { memory: true } }));
        await waitFor(() => expect(toggle('Memory')).toBeChecked());
    });

    it('switching a part back to the mode drops its override', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light', { memory: true, web: false }));
        mockedApi.updateHarness.mockResolvedValue(harnessView('light', { web: false }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        fireEvent.click(toggle('Memory'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'light', overrides: { web: false } }));
    });

    it('arrow keys, Home and End only move focus between modes: nothing is saved until one is pressed', async () => {
        mockedApi.updateHarness.mockResolvedValue(harnessView('balanced'));
        render(<FeatureSettings />);
        const full = await screen.findByRole('radio', { name: /^Full/ });
        full.focus();
        for (const key of ['ArrowUp', 'ArrowUp', 'Home', 'End', 'ArrowDown', 'ArrowDown', 'ArrowDown']) {
            fireEvent.keyDown(document.activeElement!, { key });
        }
        const balanced = radio(/^Balanced/);
        expect(balanced).toHaveFocus();
        expect(mockedApi.updateHarness).not.toHaveBeenCalled();
        expect(full).toHaveAttribute('aria-checked', 'true');
        // The one Tab stop stays on the chosen mode.
        expect(full.tabIndex).toBe(0);
        // Space or Enter presses the focused card.
        fireEvent.click(balanced);
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'balanced', overrides: {} }));
        await waitFor(() => expect(balanced).toHaveAttribute('aria-checked', 'true'));
    });

    it('keeps the card enabled and focused while its change saves', async () => {
        let answer: (v: HarnessView) => void = () => {};
        mockedApi.updateHarness.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
        render(<FeatureSettings />);
        const light = await screen.findByRole('radio', { name: /^Light/ });
        light.focus();
        fireEvent.click(light);
        expect(light).toBeEnabled();
        expect(light).toHaveFocus();
        await waitFor(() => expect(light).toHaveAttribute('aria-busy', 'true'));
        answer(harnessView('light'));
        await waitFor(() => expect(light).toHaveAttribute('aria-checked', 'true'));
        expect(light).toHaveFocus();
    });

    it('selects the clicked mode at once, with a spinner on it, while the models reload', async () => {
        let answer: (v: HarnessView) => void = () => {};
        mockedApi.updateHarness.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
        render(<FeatureSettings />);
        const light = await screen.findByRole('radio', { name: /^Light/ });
        fireEvent.click(light);
        expect(light).toHaveAttribute('aria-checked', 'true');
        expect(light).toHaveClass('is-active');
        expect(light.querySelector('.spin')).not.toBeNull();
        expect(radio(/^Full/)).toHaveAttribute('aria-checked', 'false');
        expect(radio(/^Full/).querySelector('.spin')).toBeNull();
        await act(async () => { answer(harnessView('light')); });
        expect(light).toHaveAttribute('aria-checked', 'true');
        expect(light.querySelector('.spin')).toBeNull();
    });

    it('choosing Automatic marks it and the mode it would pick at once', async () => {
        let answer: (v: HarnessView) => void = () => {};
        mockedApi.getHarness.mockResolvedValue(harnessView('balanced', {}, { recommended: 'light' }));
        mockedApi.updateHarness.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
        render(<FeatureSettings />);
        const auto = await screen.findByRole('radio', { name: /^Automatic/ });
        fireEvent.click(auto);
        expect(auto).toHaveAttribute('aria-checked', 'true');
        expect(radio(/^Balanced/)).toHaveAttribute('aria-checked', 'false');
        expect(radio(/^Light/)).toHaveTextContent('In use');
        await act(async () => { answer(autoView('light')); });
        expect(auto.querySelector('.spin')).toBeNull();
    });

    it('a failed mode change goes back to what the server has', async () => {
        let fail: (e: unknown) => void = () => {};
        mockedApi.updateHarness.mockImplementation(() => new Promise((_, reject) => { fail = reject; }));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        expect(radio(/^Light/)).toHaveAttribute('aria-checked', 'true');
        await act(async () => { fail(new TypeError('Failed to fetch')); });
        await waitFor(() => expect(radio(/^Full/)).toHaveAttribute('aria-checked', 'true'));
        expect(radio(/^Light/)).toHaveAttribute('aria-checked', 'false');
    });

    it('a switched part shows its new state at once', async () => {
        let answer: (v: HarnessView) => void = () => {};
        mockedApi.getHarness.mockResolvedValue(harnessView('light'));
        mockedApi.updateHarness.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        fireEvent.click(toggle('Memory'));
        expect(toggle('Memory')).toBeChecked();
        await act(async () => { answer(harnessView('light', { memory: true })); });
        expect(toggle('Memory')).toBeChecked();
    });

    /** Automatic on a small model leaves pictures, email and helpers off. */
    const smallModelView = (overrides: Partial<HarnessParts> = {}) => autoView('balanced', {
        harness: 'gaiacpp',
        auto_reason: 'model',
        chat_model: 'Gemma 4 E4B',
        measured: false,
        model_off: ['pictures', 'email', 'helpers'],
        unreliable: { pictures: 'failed_tests', helpers: 'not_tested', email: 'failed_tests' },
    }, overrides);

    it('a part automatic left out says why, and can still be turned on', async () => {
        mockedApi.getHarness.mockResolvedValue(smallModelView());
        mockedApi.updateHarness.mockResolvedValue(smallModelView({ pictures: true }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Balanced/ });
        for (const [name, why] of [
            ['Pictures', "Automatic leaves this off for Gemma 4 E4B. You can still turn it on. Gemma 4 E4B didn't pass GAIA's tests for this."],
            ['Email', "Automatic leaves this off for Gemma 4 E4B. You can still turn it on. Gemma 4 E4B didn't pass GAIA's tests for this."],
            ['Helper agents', "Automatic leaves this off for Gemma 4 E4B. You can still turn it on. GAIA hasn't tested this on Gemma 4 E4B yet."],
            ['Full-size model server', 'Off to save memory on this PC.'],
        ]) {
            expect(toggle(name)).not.toBeChecked();
            expect(toggle(name)).toHaveAccessibleDescription(expect.stringContaining(why));
        }
        expect(toggle('Email')).toBeEnabled();
        expect(toggle('Music and speech')).toHaveAccessibleDescription(expect.stringContaining('Off to save memory on this PC.'));
        expect(radio(/^Automatic/)).toHaveTextContent("Balanced, because the chat model is Gemma 4 E4B. GAIA hasn't measured Gemma 4 E4B at this size yet, so this is a default.");

        fireEvent.click(toggle('Pictures'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'auto', overrides: { pictures: true } }));
        await waitFor(() => expect(toggle('Pictures')).toBeChecked());
        expect(toggle('Pictures')).toHaveAccessibleDescription(expect.stringContaining("Not reliable on Gemma 4 E4B. Gemma 4 E4B didn't pass GAIA's tests for this."));
    });

    it('every part that automatic leaves off has a message, in every size', async () => {
        for (const mode of ['light', 'balanced', 'full'] as const) {
            mockedApi.getHarness.mockResolvedValue(autoView(mode, { model_off: ['pictures'] }));
            const { unmount } = render(<FeatureSettings />);
            await screen.findByRole('radio', { name: /^Automatic/ });
            for (const part of document.querySelectorAll<HTMLElement>('[data-part]')) {
                if (part.querySelector<HTMLInputElement>('input')!.checked) continue;
                expect(part.querySelector('.features-part-note'), `${mode}: ${part.dataset.part}`).not.toBeNull();
            }
            unmount();
        }
    });

    it('a size chosen by hand runs everything and names what is not reliable', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { harness: 'gaiacpp', chat_model: 'Gemma 4 E4B', unreliable: { pictures: 'failed_tests' } }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(toggle('Pictures')).toBeChecked();
        expect(toggle('Pictures')).toHaveAccessibleDescription(expect.stringContaining('Not reliable on Gemma 4 E4B.'));
        expect(toggle('Web')).not.toHaveAccessibleDescription(expect.stringContaining('Not reliable'));
    });

    it('sends only the user change when Automatic adds parts to Balanced', async () => {
        const base = { ...harnessParts('balanced').base, media: true, full_model_server: true };
        const extra: Partial<HarnessView> = { base, auto_reason: 'model', model_off: ['pictures', 'email', 'helpers'] };
        useModelStore.setState({ featuresChanged: { mode: 'balanced', reason: 'model', turned_on: [], turned_off: ['email'] } });
        mockedApi.getHarness.mockResolvedValue(autoView('balanced', { ...extra, parts: base }));
        mockedApi.updateHarness.mockResolvedValue(autoView('balanced', { ...extra, parts: { ...base, email: true } }, { email: true }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Automatic/ });
        expect(toggle('Music and speech')).toBeChecked();
        expect(toggle('Full-size model server')).toBeChecked();
        fireEvent.click(toggle('Email'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'auto', overrides: { email: true } }));
        await waitFor(() => expect(useModelStore.getState().featuresChanged).toBeNull());
    });

    it('ignores a slow reply for the previous model when a new model is selected', async () => {
        let finish: (v: HarnessView) => void = () => {};
        mockedApi.getHarness
            .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }))
            .mockResolvedValue(autoView('full'));
        render(<FeatureSettings />);
        act(() => { useModelStore.setState({ active: { model: 'Qwen4-35B-A3B-GGUF' } as ActiveModel }); });
        await screen.findByRole('radio', { name: /^Automatic/ });
        expect(toggle('Pictures')).toBeChecked();
        await act(async () => { finish(smallModelView()); });
        expect(toggle('Pictures')).toBeChecked();
        expect(screen.queryByText(/Automatic leaves this off/)).toBeNull();
    });

    it('a larger chat model picked while the screen is open gives the parts back', async () => {
        mockedApi.getHarness.mockResolvedValueOnce(smallModelView()).mockResolvedValue(autoView('full', { harness: 'gaiacpp' }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(toggle('Pictures')).not.toBeChecked();
        act(() => { useModelStore.setState({ active: { model: 'Qwen4-35B-A3B-GGUF' } as ActiveModel }); });
        await waitFor(() => expect(toggle('Pictures')).toBeChecked());
        expect(screen.queryByText(/Automatic leaves this off/)).toBeNull();
    });

    it('says nothing about the model when it gets every part', async () => {
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(screen.queryByText(/Automatic leaves this off/)).toBeNull();
        expect(screen.queryByText(/Not reliable on/)).toBeNull();
    });

    it('a customized mode says so and resets to the mode', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('balanced', { media: true }));
        mockedApi.updateHarness.mockResolvedValue(harnessView('balanced'));
        render(<FeatureSettings />);
        expect(await screen.findByText('Customized from Balanced')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Reset to Balanced' }));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'balanced', overrides: {} }));
        await waitFor(() => expect(screen.queryByText('Customized from Balanced')).toBeNull());
    });

    it('a refusal while a chat answers is shown in the UI words, not the server sentence', async () => {
        mockedApi.updateHarness.mockRejectedValue(new api.ApiError(
            'server sentence', 409, 'server sentence', 'features_chat_busy', [],
            { status: 'features_chat_busy', message: 'server sentence' },
        ));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('A chat is answering, so nothing changed.');
        expect(alert).not.toHaveTextContent('server sentence');
    });

    it('a change saved but not applied says to restart GAIA, and shows what the server now has', async () => {
        mockedApi.getHarness.mockResolvedValueOnce(harnessView('full')).mockResolvedValueOnce(harnessView('light'));
        mockedApi.updateHarness.mockRejectedValue(new api.ApiError(
            'server sentence', 500, 'server sentence', 'features_restart_failed', [],
            { status: 'features_restart_failed', message: 'server sentence' },
        ));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent("Your change was saved, but the agent couldn't be restarted. Restart GAIA for it to take effect.");
        expect(alert).not.toHaveTextContent('server sentence');
        await waitFor(() => expect(radio(/^Light/)).toHaveAttribute('aria-checked', 'true'));
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(2);
        // The change was saved, so the chat model may have moved with it.
        await waitFor(() => expect(syncModelAfterSettingChange).toHaveBeenCalledExactlyOnceWith('Qwen3.5-4B-GGUF'));
    });

    it('a change that never reached GAIA says so, and reads the features again', async () => {
        mockedApi.updateHarness.mockRejectedValue(new TypeError('Failed to fetch'));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent("GAIA can't be reached right now.");
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalledTimes(2));
        expect(radio(/^Full/)).toHaveAttribute('aria-checked', 'true');
    });

    it('a refusal during setup, and any other refusal, are translated too', async () => {
        mockedApi.updateHarness.mockRejectedValueOnce(new api.ApiError('x', 409, 'x', 'features_setup_busy'));
        mockedApi.updateHarness.mockRejectedValueOnce(new api.ApiError('bad mode', 422, 'bad mode', 'features_invalid'));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        expect(await screen.findByRole('alert')).toHaveTextContent('GAIA is still setting up');
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalledTimes(2));
        fireEvent.click(radio(/^Balanced/));
        await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent("Couldn't change features. Try again."));
        expect(screen.getByRole('alert')).not.toHaveTextContent('bad mode');
        // Each failure reads the features again.
        await waitFor(() => expect(mockedApi.getHarness).toHaveBeenCalledTimes(3));
    });

    it('while a chat answers, every control waits and says why', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { busy: true }));
        render(<FeatureSettings />);
        expect(await screen.findByText(BUSY)).toBeInTheDocument();
        for (const r of screen.getAllByRole('radio')) expect(r).toBeDisabled();
        for (const s of screen.getAllByRole('switch')) expect(s).toBeDisabled();
    });

    it('unlocks once the chat finishes, by asking again while it answers', async () => {
        vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
        mockedApi.getHarness
            .mockResolvedValueOnce(harnessView('full', {}, { busy: true }))
            .mockResolvedValueOnce(harnessView('full', {}, { busy: true }))
            .mockResolvedValue(harnessView('full'));
        render(<FeatureSettings />);
        expect(await screen.findByText(BUSY)).toBeInTheDocument();
        await act(async () => { await vi.advanceTimersByTimeAsync(BUSY_POLL_MS - 1); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(1);
        await act(async () => { await vi.advanceTimersByTimeAsync(1); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(2);
        expect(radio(/^Light/)).toBeDisabled();
        await act(async () => { await vi.advanceTimersByTimeAsync(BUSY_POLL_MS); });
        expect(screen.queryByText(BUSY)).toBeNull();
        expect(radio(/^Light/)).toBeEnabled();
        expect(toggle('Memory')).toBeEnabled();
        // Not busy: no more asking.
        await act(async () => { await vi.advanceTimersByTimeAsync(10 * BUSY_POLL_MS); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(3);
    });

    it('keeps one busy poll in flight and discards it when the model changes', async () => {
        vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
        let finish: (v: HarnessView) => void = () => {};
        mockedApi.getHarness
            .mockResolvedValueOnce(harnessView('full', {}, { busy: true }))
            .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }))
            .mockResolvedValue(smallModelView());
        render(<FeatureSettings />);
        await screen.findByText(BUSY);
        await act(async () => { await vi.advanceTimersByTimeAsync(3 * BUSY_POLL_MS); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(2);
        act(() => { useModelStore.setState({ active: { model: 'Gemma-4-E4B-it-GGUF' } as ActiveModel }); });
        await screen.findByRole('radio', { name: /^Automatic/ });
        await act(async () => { finish(harnessView('full', {}, { busy: true })); });
        expect(screen.queryByText(BUSY)).toBeNull();
        expect(toggle('Pictures')).not.toBeChecked();
        await act(async () => { await vi.advanceTimersByTimeAsync(3 * BUSY_POLL_MS); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(3);
    });

    it('stops asking when the pane closes', async () => {
        vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { busy: true }));
        const { unmount } = render(<FeatureSettings />);
        await screen.findByText(BUSY);
        unmount();
        await act(async () => { await vi.advanceTimersByTimeAsync(10 * BUSY_POLL_MS); });
        expect(mockedApi.getHarness).toHaveBeenCalledTimes(1);
    });

    it('uses the search model for documents independently of native memory', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { harness: 'gaiacpp' }));
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(container.querySelector('[data-part="memory"]')).not.toHaveTextContent('frees the search model');
        const docs = container.querySelector('[data-part="document_search"]');
        expect(docs).toHaveTextContent('by meaning');
        expect(docs).toHaveTextContent('frees the search model');
    });

    it('on a legacy Full-featured response, Helper agents is the part that does nothing', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { harness: 'gaiapy' }));
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        const noted = [...container.querySelectorAll('[data-part]')]
            .filter((row) => row.textContent?.includes('Does nothing for Full-featured'))
            .map((row) => row.getAttribute('data-part'));
        expect(noted).toEqual(['helpers']);
        expect(container.querySelector('[data-part="memory"]')).toHaveTextContent('With Document search off too, this frees the search model: 0.8 GB');
    });

    // #10120: the expected set comes from the backend's own capability data
    // (applies_to), so a new part or a changed agent list is covered without
    // editing this test. Cover both native and legacy responses.
    it.each(['gaiapy', 'gaiacpp'] as const)(
        'marks exactly the parts %s cannot do, as its capability data says',
        async (agent) => {
            const view = harnessView('full', {}, { harness: agent });
            mockedApi.getHarness.mockResolvedValue(view);
            const { container } = render(<FeatureSettings />);
            await screen.findByRole('radio', { name: /^Full/ });
            const expected = Object.entries(view.applies_to)
                .filter(([, agents]) => !agents.includes(agent))
                .map(([part]) => part)
                .sort();
            const noted = [...container.querySelectorAll('[data-part]')]
                .filter((row) => row.textContent?.includes('Does nothing for'))
                .map((row) => row.getAttribute('data-part') as string)
                .sort();
            expect(noted).toEqual(expected);
        },
    );

    it.each([
        ['Pictures', 'pictures'],
        ['Music and speech', 'media'],
        ['Email', 'email'],
        ['Helper agents', 'helpers'],
    ] as const)('lets the native agent use %s independently of the other parts', async (name, part) => {
        mockedApi.getHarness.mockResolvedValue(harnessView('balanced'));
        mockedApi.updateHarness.mockResolvedValue(harnessView('balanced', { [part]: true }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Balanced/ });
        const control = toggle(name);
        expect(control).not.toBeChecked();
        expect(control).toBeEnabled();
        fireEvent.click(control);
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'balanced', overrides: { [part]: true } }));
        await waitFor(() => expect(control).toBeChecked());
    });

    it('explains that Email has read-only access and needs Web and a connector grant', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', { web: false }));
        render(<FeatureSettings />);
        const email = await screen.findByRole('switch', { name: 'Email' });
        expect(email).toBeChecked();
        expect(toggle('Web')).not.toBeChecked();
        expect(email).toHaveAccessibleDescription('Read email only. Turn on Web and grant GAIA access to your mail connector.');
    });

    it('says when some memory waits for a restart, without the server sentences', async () => {
        mockedApi.updateHarness.mockResolvedValue({ ...harnessView('light'), not_freed: ['Gemma-4 could not be unloaded'] });
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        expect(await screen.findByText('Some memory will be freed after GAIA restarts.')).toBeInTheDocument();
        expect(screen.queryByText(/could not be unloaded/)).toBeNull();
    });

    it('says which pane is loading before the features arrive', async () => {
        mockedApi.getHarness.mockImplementation(() => new Promise(() => {}));
        render(<FeatureSettings />);
        expect(screen.getByRole('heading', { name: 'Features' })).toBeInTheDocument();
        expect(screen.getByText(/Loading/)).toBeInTheDocument();
    });

    it('a failed load offers to try again', async () => {
        mockedApi.getHarness.mockRejectedValueOnce(new api.ApiError('down', 500, 'down', null));
        render(<FeatureSettings />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load features");
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('radio', { name: /^Full/ })).toBeInTheDocument();
    });
});

describe('FeatureSettings: Automatic', () => {
    it('picked by GAIA on a 16 GB PC: Automatic is chosen, says Light and why, and Light is marked in use', async () => {
        mockedApi.getHarness.mockResolvedValue(autoView('light', { ram_gb: 15.6 }));
        const { container } = render(<FeatureSettings />);
        const auto = await screen.findByRole('radio', { name: /^Automatic/ });
        expect(auto).toHaveAttribute('aria-checked', 'true');
        expect(auto).toHaveTextContent('Light on this PC, which has 16 GB of memory.');
        expect(auto.querySelector('bdi[dir="ltr"]')).toHaveTextContent('16 GB');
        const light = radio(/^Light/);
        expect(light).toHaveAttribute('aria-checked', 'false');
        expect(light).toHaveTextContent('In use');
        // In use, and recommended: the tag says what the pick is based on.
        expect(container.querySelectorAll('.features-tag')).toHaveLength(2);
        expect(light.querySelector('.features-tag.is-recommended')).toHaveTextContent(/^Recommended for this PC \(\d+ GB\)$/);
        // One group: Automatic and the three modes.
        expect(screen.getByRole('radiogroup').querySelectorAll('[role="radio"]')).toHaveLength(4);
    });

    it('says when the chat model chose it, and when the memory could not be read', async () => {
        mockedApi.getHarness.mockResolvedValueOnce(autoView('light', { auto_reason: 'model', chat_model: 'Qwen3.5 2B' }));
        const first = render(<FeatureSettings />);
        expect(await screen.findByRole('radio', { name: /^Automatic/ })).toHaveTextContent('Light, because the chat model is Qwen3.5 2B.');
        first.unmount();
        mockedApi.getHarness.mockResolvedValueOnce(autoView('full', { auto_reason: 'unknown_ram', ram_gb: null }));
        render(<FeatureSettings />);
        expect(await screen.findByRole('radio', { name: /^Automatic/ })).toHaveTextContent("Full, because GAIA couldn't read this PC's memory.");
    });

    it('says the recommendation follows the chat model when it does', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { recommended: 'light', recommended_reason: 'model', chat_model: 'Qwen3.5 2B' }));
        render(<FeatureSettings />);
        expect(await screen.findByRole('radio', { name: /^Light/ })).toHaveTextContent('Recommended with Qwen3.5 2B');
    });

    it('recommends without a reason when the memory could not be read', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light', {}, { recommended: 'full', recommended_reason: 'unknown_ram', ram_gb: null }));
        render(<FeatureSettings />);
        expect((await screen.findByRole('radio', { name: /^Full/ })).querySelector('.features-tag.is-recommended')).toHaveTextContent(/^Recommended for this PC$/);
    });

    it('says a cloud chat model is why it kept Balanced', async () => {
        mockedApi.getHarness.mockResolvedValue(autoView('balanced', { auto_reason: 'cloud', recommended_reason: 'cloud', ram_gb: 8, chat_model: 'DeepSeek V4' }));
        render(<FeatureSettings />);
        expect(await screen.findByRole('radio', { name: /^Automatic/ })).toHaveTextContent('Balanced, because your chat model runs in the cloud.');
        // Not the PC's memory, though GAIA read it.
        const tag = screen.getByRole('radio', { name: /^Balanced/ }).querySelector('.features-tag.is-recommended');
        expect(tag).toHaveTextContent(/^Recommended with a cloud chat model$/);
        expect(tag?.querySelector('bdi')).toBeNull();
    });

    it('a chosen mode tags the one Automatic would pick, and choosing Automatic sends auto', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { recommended: 'balanced', ram_gb: 32 }));
        mockedApi.updateHarness.mockResolvedValue(autoView('balanced', { ram_gb: 32 }));
        render(<FeatureSettings />);
        const auto = await screen.findByRole('radio', { name: /^Automatic/ });
        expect(auto).toHaveAttribute('aria-checked', 'false');
        expect(auto).toHaveTextContent('Let GAIA choose for this PC and chat model. It would pick Balanced.');
        expect(radio(/^Balanced/)).toHaveTextContent('Recommended for this PC (32 GB)');
        expect(radio(/^Balanced/).querySelector('.features-tag.is-recommended bdi')).toHaveAttribute('dir', 'ltr');
        expect(radio(/^Full/)).not.toHaveTextContent('Recommended');
        fireEvent.click(auto);
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'auto', overrides: {} }));
        await waitFor(() => expect(auto).toHaveAttribute('aria-checked', 'true'));
        expect(radio(/^Balanced/)).toHaveTextContent('In use');
    });

    it('choosing Automatic again while it is already chosen sends nothing', async () => {
        mockedApi.getHarness.mockResolvedValue(autoView('full'));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Automatic/ }));
        expect(mockedApi.updateHarness).not.toHaveBeenCalled();
    });

    it('choosing the mode in use while automatic makes it the user\'s choice', async () => {
        mockedApi.getHarness.mockResolvedValue(autoView('light'));
        mockedApi.updateHarness.mockResolvedValue(harnessView('light'));
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'light', overrides: {} }));
    });

    it('switching a part while automatic stays automatic, relative to the mode it picked', async () => {
        mockedApi.getHarness.mockResolvedValue(autoView('light'));
        mockedApi.updateHarness.mockResolvedValue(autoView('light', {}, { memory: true }));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Automatic/ });
        fireEvent.click(toggle('Memory'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'auto', overrides: { memory: true } }));
        expect(await screen.findByText('Customized from Automatic')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Reset to Automatic' }));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenLastCalledWith({ mode: 'auto', overrides: {} }));
    });
});

describe('FeatureSettings: Image reading and Document search', () => {
    const NO_TEXT_BUILD = 'Gemma 4 E4B has no text-only build, so turning this off saves no memory. It still stops GAIA reading images.';

    it('Image reading says what it does and what turning it off saves', async () => {
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        const row = container.querySelector('[data-part="image_reading"]')!;
        expect(row).toHaveTextContent('Let the model read pictures and scans. Off: GAIA uses the text-only build of your chat model, about 1 GB less memory');
        expect(toggle('Image reading')).toBeEnabled();
        expect(toggle('Image reading')).toBeChecked();
    });

    it('a chat model with no text-only build: the switch still works, and says off saves no memory', async () => {
        const over = { chat_model: 'Gemma 4 E4B', image_reading_available: false };
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, over));
        mockedApi.updateHarness.mockResolvedValue(harnessView('full', { image_reading: false }, over));
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(toggle('Image reading')).toBeEnabled();
        expect(toggle('Image reading')).toHaveAccessibleDescription(`Let the model read pictures and scans ${NO_TEXT_BUILD}`);
        // No promise of a text-only build or of memory saved.
        expect(container.querySelector('[data-part="image_reading"]')).not.toHaveTextContent('less memory');
        fireEvent.click(toggle('Image reading'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'full', overrides: { image_reading: false } }));
    });

    it('with no text-only build and image reading off, it can be turned back on and keeps the note', async () => {
        const over = { chat_model: 'Gemma 4 E4B', image_reading_available: false };
        mockedApi.getHarness.mockResolvedValue(harnessView('light', {}, over));
        mockedApi.updateHarness.mockResolvedValue(harnessView('light', { image_reading: true }, over));
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        expect(toggle('Image reading')).not.toBeChecked();
        expect(toggle('Image reading')).toBeEnabled();
        expect(screen.getByText(NO_TEXT_BUILD)).toBeInTheDocument();
        // The saving the server reports leaves the text-only build out.
        expect(radio(/^Light/)).toHaveTextContent('Saves about 1.8 GB');
        fireEvent.click(toggle('Image reading'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'light', overrides: { image_reading: true } }));
        await waitFor(() => expect(toggle('Image reading')).toBeChecked());
        expect(screen.getByText(NO_TEXT_BUILD)).toBeInTheDocument();
    });

    it('with no chat model name it still says why', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('full', {}, { chat_model: null, image_reading_available: false }));
        render(<FeatureSettings />);
        expect(await screen.findByText('This chat model has no text-only build, so turning this off saves no memory. It still stops GAIA reading images.')).toBeInTheDocument();
    });

    it('after the chat model swaps for its text-only build, one line names it and the app reads the model again', async () => {
        mockedApi.updateHarness.mockResolvedValue({
            ...harnessView('full', { image_reading: false }),
            chat_model_changed: { from: 'Qwen3.5 4B', to: 'Qwen3.5 4B Text' },
        });
        render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        expect(screen.queryByText(/Chat model is now/)).toBeNull();
        fireEvent.click(toggle('Image reading'));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalledExactlyOnceWith({ mode: 'full', overrides: { image_reading: false } }));
        expect(await screen.findByText('Chat model is now Qwen3.5 4B Text.')).toBeInTheDocument();
        // The model chip and pickers re-read it, as after a switch in Settings › Models › Model provider.
        expect(syncModelAfterSettingChange).toHaveBeenCalledExactlyOnceWith('Qwen3.5-4B-GGUF');
    });

    it('no line when the change left the chat model alone', async () => {
        mockedApi.updateHarness.mockResolvedValue({ ...harnessView('light'), chat_model_changed: null });
        render(<FeatureSettings />);
        fireEvent.click(await screen.findByRole('radio', { name: /^Light/ }));
        await waitFor(() => expect(mockedApi.updateHarness).toHaveBeenCalled());
        expect(screen.queryByText(/Chat model is now/)).toBeNull();
        expect(syncModelAfterSettingChange).not.toHaveBeenCalled();
    });

    it('Document search says what off does, and with Memory off what it frees, at the size the server reports', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light', { document_search: true }, { embedder_mb: 1536 }));
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        const row = container.querySelector('[data-part="document_search"]')!;
        expect(row).toHaveTextContent("Add documents to your library and search them by meaning. Off: no document library, and GAIA can't search the documents you added");
        expect(row).toHaveTextContent('Turning it off frees the search model: 1.5 GB');
        expect(row.querySelector('bdi[dir="ltr"]')).toHaveTextContent('1.5 GB');
    });

    it('on a legacy Full-featured response with Memory on, Document search claims to free nothing', async () => {
        mockedApi.getHarness.mockResolvedValue(harnessView('light', { memory: true }, { harness: 'gaiapy' }));
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Light/ });
        const row = container.querySelector('[data-part="document_search"]')!;
        expect(toggle('Document search')).not.toBeChecked();
        expect(row).toHaveTextContent('Off: no document library');
        expect(row).not.toHaveTextContent('frees');
        expect(row.querySelector('bdi')).toBeNull();
        expect(container.querySelector('[data-part="memory"]')).toHaveTextContent('With Document search off too, this frees the search model: 0.8 GB');
    });

    it('Full-size model server says what off does, without promising a window when on', async () => {
        const { container } = render(<FeatureSettings />);
        await screen.findByRole('radio', { name: /^Full/ });
        const row = container.querySelector('[data-part="full_model_server"]')!;
        expect(row).toHaveTextContent('Off: a smaller model server with a 32K window that uses less memory');
        expect(row).not.toHaveTextContent('64K');
    });
});

describe('formatSavedGb', () => {
    it('counts 1,024 MB to a GB, to one decimal', () => {
        expect(formatSavedGb(780)).toBe('0.8 GB');
        expect(formatSavedGb(1090)).toBe('1.1 GB');
        expect(formatSavedGb(1024)).toBe('1.0 GB');
        expect(formatSavedGb(2930)).toBe('2.9 GB');
    });
});
