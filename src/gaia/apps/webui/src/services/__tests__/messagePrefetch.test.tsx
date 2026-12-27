// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api');

import * as api from '../api';
import { openMessages, prefetchMessages, prefetchOnPointer } from '../messagePrefetch';

const getMessages = vi.mocked(api.getMessages);
const answer = (n: number) => ({ messages: [], total: n });

beforeEach(async () => {
    vi.useFakeTimers();
    getMessages.mockReset();
    getMessages.mockResolvedValue(answer(0));
    await openMessages('none');
    getMessages.mockClear();
});
afterEach(() => { vi.useRealTimers(); });

const row = (id: string) => {
    render(<button type="button" {...prefetchOnPointer(id)}>{id}</button>);
    return screen.getByRole('button', { name: id });
};

describe('reading a chat ahead of the click', () => {
    it('reads once while the pointer rests on the row, and the click uses that answer', async () => {
        getMessages.mockResolvedValueOnce(answer(7));
        const button = row('a');
        fireEvent.pointerEnter(button, { pointerType: 'mouse' });
        expect(getMessages).not.toHaveBeenCalled();
        vi.advanceTimersByTime(80);
        fireEvent.pointerDown(button, { pointerType: 'mouse', button: 0 });
        expect(await openMessages('a')).toEqual(answer(7));
        expect(getMessages).toHaveBeenCalledTimes(1);
    });

    it('reads nothing for a pointer passing over, a finger, or a right click', () => {
        const button = row('b');
        fireEvent.pointerEnter(button, { pointerType: 'mouse' });
        vi.advanceTimersByTime(40);
        fireEvent.pointerLeave(button, { pointerType: 'mouse' });
        fireEvent.pointerEnter(button, { pointerType: 'touch' });
        fireEvent.pointerDown(button, { pointerType: 'touch', button: 0 });
        fireEvent.pointerDown(button, { pointerType: 'mouse', button: 2 });
        vi.advanceTimersByTime(1000);
        expect(getMessages).not.toHaveBeenCalled();
    });

    it('asks again when the answer is old, belongs to another chat, or was already used', async () => {
        prefetchMessages('a');
        await openMessages('b');
        expect(getMessages.mock.calls.map(([id]) => id)).toEqual(['a', 'b']);
        prefetchMessages('a');
        vi.advanceTimersByTime(2000);
        await openMessages('a');
        await openMessages('a');
        expect(getMessages.mock.calls.map(([id]) => id)).toEqual(['a', 'b', 'a', 'a', 'a']);
    });

    it('reads again on opening when reading ahead failed, and reports that failure', async () => {
        getMessages.mockRejectedValueOnce(new Error('blip')).mockRejectedValueOnce(new Error('down'));
        prefetchMessages('a');
        await expect(openMessages('a')).rejects.toThrow('down');
        expect(getMessages).toHaveBeenCalledTimes(2);
    });
});
