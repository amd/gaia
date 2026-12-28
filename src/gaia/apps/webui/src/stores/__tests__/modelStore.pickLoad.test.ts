// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Picking a local model starts its load; the store follows that load to the end.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../services/api');

import * as api from '../../services/api';
import { PICK_LOAD_POLL_MS, resetModelRetryForTests, syncModelAfterSettingChange, useModelStore } from '../modelStore';

const mocked = vi.mocked(api);
const QWEN = 'Qwen3.6-35B-A3B-GGUF';
const local = { provider: 'local', model: QWEN, label: 'Qwen', remote: false, is_default: false } as never;

beforeEach(() => {
    vi.useFakeTimers();
    resetModelRetryForTests();
    mocked.listSessions.mockResolvedValue({ sessions: [] } as never);
    useModelStore.setState({ active: null, pickLoad: null, featuresChanged: null });
});

afterEach(() => {
    resetModelRetryForTests();
    vi.useRealTimers();
    vi.clearAllMocks();
});

describe('picking a local model', () => {
    it('keeps the feature change for a refresh of the same pick, never for another model', async () => {
        const changed = { mode: 'full', reason: 'ram', turned_on: ['email'], turned_off: [] };
        mocked.selectModel.mockResolvedValue({ ...(local as object), features_changed: changed } as never);
        mocked.getActiveModel.mockResolvedValueOnce(local).mockResolvedValueOnce({ ...(local as object), model: 'Gemma-4-E4B-it-GGUF' } as never);
        await useModelStore.getState().select(QWEN);
        expect(useModelStore.getState().featuresChanged).toEqual(changed);
        await useModelStore.getState().refresh();
        expect(useModelStore.getState().featuresChanged).toEqual(changed);
        await useModelStore.getState().refresh();
        expect(useModelStore.getState().featuresChanged).toBeNull();
    });

    it('follows its load until it is ready', async () => {
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp
            .mockResolvedValueOnce({ state: 'warming', elapsed_seconds: 1.2, model: QWEN } as never)
            .mockResolvedValueOnce({ state: 'warming', elapsed_seconds: 2.4, model: QWEN } as never)
            .mockResolvedValue({ state: 'ready', elapsed_seconds: 30, model: QWEN } as never);
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad).toEqual({ model: QWEN, seconds: 1, error: null });
        await vi.advanceTimersByTimeAsync(PICK_LOAD_POLL_MS);
        expect(useModelStore.getState().pickLoad?.seconds).toBe(2);
        await vi.advanceTimersByTimeAsync(PICK_LOAD_POLL_MS);
        expect(useModelStore.getState().pickLoad).toBeNull();
    });

    it('keeps the reason a load failed, and can try again', async () => {
        const reason = 'Not enough free memory to load Qwen3.6-35B-A3B-GGUF.';
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockResolvedValue({ state: 'failed', elapsed_seconds: 3, model: QWEN, error: reason } as never);
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad).toEqual({ model: QWEN, seconds: 3, error: { reason } });

        mocked.requestWarmUp.mockResolvedValue({ state: 'warming' } as never);
        mocked.getWarmUp.mockResolvedValue({ state: 'warming', elapsed_seconds: 0.5, model: QWEN } as never);
        await useModelStore.getState().retryPickLoad();
        await vi.advanceTimersByTimeAsync(0);
        expect(mocked.requestWarmUp).toHaveBeenCalledWith(true);
        expect(useModelStore.getState().pickLoad).toEqual({ model: QWEN, seconds: 0, error: null });
    });

    it('names a failure the backend gave no reason for, in the chosen language', async () => {
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockResolvedValue({ state: 'failed', elapsed_seconds: 2, model: QWEN, error: null } as never);
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad?.error).toEqual({ key: 'banner.pickLoad.noReason', reason: '' });
    });

    it('words a model server that stopped mid-load itself, not with the backend text (#11028)', async () => {
        const raw = "Could not load gemma4-it-e4b-FLM before answering: Request failed: ('Connection aborted.', ConnectionResetError(10054))";
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockResolvedValue({ state: 'failed', elapsed_seconds: 9, model: QWEN, error: raw, error_cause: 'model_server_down' } as never);
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad?.error).toEqual({ key: 'banner.pickLoad.serverStopped', reason: raw });
    });

    it('says so when it loses track of the load', async () => {
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockRejectedValue(new Error('offline'));
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad?.error).toEqual({ key: 'banner.pickLoad.lostTrack', reason: 'offline' });
    });

    it('ignores an older failure of another model', async () => {
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockResolvedValue({ state: 'failed', model: 'gemma4-it-e4b-FLM', error: 'old' } as never);
        await useModelStore.getState().select(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().pickLoad).toBeNull();
    });

    it('waits on nothing for a cloud model', async () => {
        mocked.selectModel.mockResolvedValue({ provider: 'fireworks', model: 'fireworks.x', remote: true } as never);
        await useModelStore.getState().select('fireworks.x');
        await vi.advanceTimersByTimeAsync(PICK_LOAD_POLL_MS * 3);
        expect(mocked.getWarmUp).not.toHaveBeenCalled();
        expect(useModelStore.getState().pickLoad).toBeNull();
    });
});

describe('a setting that changes the model outside the picker', () => {
    it('re-reads the model and follows the load the backend started', async () => {
        mocked.getActiveModel.mockResolvedValue(local);
        mocked.listProviderModels.mockResolvedValue({ models: [] } as never);
        mocked.getWarmUp
            .mockResolvedValueOnce({ state: 'warming', elapsed_seconds: 1.2, model: QWEN } as never)
            .mockResolvedValue({ state: 'ready', elapsed_seconds: 9, model: QWEN } as never);
        await syncModelAfterSettingChange('gemma4-it-e4b-FLM');
        await vi.advanceTimersByTimeAsync(0);
        expect(useModelStore.getState().active).toEqual(local);
        expect(useModelStore.getState().pickLoad).toEqual({ model: QWEN, seconds: 1, error: null });
        expect(mocked.listSessions).toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(PICK_LOAD_POLL_MS);
        expect(useModelStore.getState().pickLoad).toBeNull();
    });

    it('shows no load, nor an old failure, when the model did not change', async () => {
        mocked.getActiveModel.mockResolvedValue(local);
        mocked.listProviderModels.mockResolvedValue({ models: [] } as never);
        mocked.getWarmUp.mockResolvedValue({ state: 'failed', elapsed_seconds: 1, model: null, error: 'down' } as never);
        await syncModelAfterSettingChange(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(mocked.getWarmUp).not.toHaveBeenCalled();
        expect(useModelStore.getState().pickLoad).toBeNull();
    });

    it('follows no load when the model is now a cloud one', async () => {
        mocked.getActiveModel.mockResolvedValue({ ...(local as object), remote: true } as never);
        mocked.listProviderModels.mockResolvedValue({ models: [] } as never);
        await syncModelAfterSettingChange();
        expect(mocked.getWarmUp).not.toHaveBeenCalled();
        expect(useModelStore.getState().pickLoad).toBeNull();
    });
});

describe('a model picked from the chip', () => {
    it('applies at once when no reply is running', async () => {
        const { useChatStore } = await import('../chatStore');
        useChatStore.setState({ isStreaming: false });
        mocked.selectModel.mockResolvedValue(local);
        mocked.getWarmUp.mockResolvedValue({ state: 'ready', elapsed_seconds: 1, model: QWEN } as never);
        useModelStore.getState().queue(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(mocked.selectModel).toHaveBeenCalledWith(QWEN);
        expect(useModelStore.getState().queued).toBeNull();
    });

    it('waits for a running reply', async () => {
        const { useChatStore } = await import('../chatStore');
        useChatStore.setState({ isStreaming: true });
        useModelStore.getState().queue(QWEN);
        await vi.advanceTimersByTimeAsync(0);
        expect(mocked.selectModel).not.toHaveBeenCalled();
        expect(useModelStore.getState().queued).toBe(QWEN);
        useChatStore.setState({ isStreaming: false });
    });
});
