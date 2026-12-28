// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it, vi } from 'vitest';
import { dropRead, dropReads, keepRead, lastRead, setRead } from '../keptReads';

function later<T>() {
    let resolve!: (v: T) => void;
    let reject!: (e: Error) => void;
    const promise = new Promise<T>((a, b) => { resolve = a; reject = b; });
    return { promise, resolve, reject };
}

describe('keptReads', () => {
    it('keeps the last answer and shares a read under way only when asked to join', async () => {
        const first = later<string>();
        const send = vi.fn(() => first.promise);
        const a = keepRead('k', send);
        const b = keepRead('k', send, true);
        expect(send).toHaveBeenCalledTimes(1);
        // After a change the read under way may be out of date, so a plain read asks again.
        void keepRead('k', async () => 'newer');
        first.resolve('older');
        expect(await a).toBe('older');
        expect(await b).toBe('older');
        expect(lastRead('k')).toBe('newer');
    });

    it('drops the answer when a later read fails, so an error is not hidden by an old value', async () => {
        await keepRead('k', async () => 'old');
        await expect(keepRead('k', async () => { throw new Error('down'); })).rejects.toThrow('down');
        expect(lastRead('k')).toBeUndefined();
    });

    it('lets no read already under way undo a change', async () => {
        const slow = later<string>();
        const read = keepRead('k', () => slow.promise);
        setRead('k', 'changed');
        slow.resolve('before the change');
        await read;
        expect(lastRead('k')).toBe('changed');
        const again = later<string>();
        const second = keepRead('k', () => again.promise);
        dropRead('k');
        again.resolve('of the old key');
        await second;
        expect(lastRead('k')).toBeUndefined();
    });

    it('shares no read that was under way when the answer was dropped', async () => {
        const before = later<string>();
        const old = keepRead('models:cloud', () => before.promise);
        await keepRead('run-modes', async () => 'kept');
        dropReads((key) => key.startsWith('models:'));
        expect(await keepRead('models:cloud', async () => 'after', true)).toBe('after');
        before.resolve('before');
        await old;
        expect(lastRead('models:cloud')).toBe('after');
        expect(lastRead('run-modes')).toBe('kept');
    });
});
