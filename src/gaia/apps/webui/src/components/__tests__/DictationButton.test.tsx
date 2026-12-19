// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { DictationButton, toPcm } from '../DictationButton';
import { dictate } from '../../services/speechApi';

vi.mock('../../services/speechApi', () => ({ dictate: vi.fn() }));
vi.mock('../../stores/readAloudStore', () => ({ useReadAloudStore: { getState: () => ({ stop: vi.fn() }) } }));

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function setup() {
    const stop = vi.fn();
    const stream = { getTracks: () => [{ stop }] };
    const getUserMedia = vi.fn().mockResolvedValue(stream);
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
    vi.stubGlobal('MediaRecorder', class {
        state = 'inactive';
        onstop?: () => void;
        start() { this.state = 'recording'; }
        stop() { this.state = 'inactive'; queueMicrotask(() => this.onstop?.()); }
    });
    return { stream, stop, getUserMedia };
}

it('limits input and clips loud audio', () => {
    expect([...toPcm(new Float32Array([-2, 0, 2]))]).toEqual([-32767, 0, 32767]);
    expect(toPcm(new Float32Array(400000))).toHaveLength(400000);
    expect(toPcm(new Float32Array(960001))).toHaveLength(960000);
});

it('keeps recording past 20 seconds and flags the draft at the one-minute limit', async () => {
    vi.useFakeTimers();
    const { stop } = setup();
    vi.stubGlobal('OfflineAudioContext', class {
        async decodeAudioData() { return { getChannelData: () => new Float32Array(960000) }; }
    });
    vi.stubGlobal('Blob', class { async arrayBuffer() { return new ArrayBuffer(2); } });
    vi.mocked(dictate).mockResolvedValueOnce("Don't book anything.");
    const onText = vi.fn();
    render(<DictationButton onText={onText} />);
    await act(async () => { fireEvent.click(screen.getByRole('button')); });
    await act(async () => { await vi.advanceTimersByTimeAsync(23000); });
    expect(screen.getByText('0:37')).toBeTruthy();
    expect(stop).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(37000); });
    expect(stop).toHaveBeenCalled();
    expect(onText).toHaveBeenCalledWith("Don't book anything.");
    expect(screen.getByRole('alert').textContent).toContain('Check');
});

it('releases a microphone that opens after leaving the chat', async () => {
    const { stop } = setup();
    const onText = vi.fn();
    const view = render(<DictationButton onText={onText} />);
    fireEvent.click(screen.getByRole('button'));
    view.unmount();
    await waitFor(() => expect(stop).toHaveBeenCalled());
    expect(onText).not.toHaveBeenCalled();
});

it('inserts a local transcript only on a successful recording', async () => {
    const { stop } = setup();
    vi.stubGlobal('OfflineAudioContext', class {
        async decodeAudioData() { return { getChannelData: () => new Float32Array(16000) }; }
    });
    vi.stubGlobal('Blob', class { async arrayBuffer() { return new ArrayBuffer(2); } });
    vi.mocked(dictate).mockResolvedValueOnce('Open Calculator.');
    const onText = vi.fn();
    render(<DictationButton onText={onText} />);
    await act(async () => { fireEvent.click(screen.getByRole('button')); });
    await act(async () => { fireEvent.click(screen.getByRole('button')); });
    expect(stop).toHaveBeenCalled();
    expect(onText).toHaveBeenCalledWith('Open Calculator.');
});
