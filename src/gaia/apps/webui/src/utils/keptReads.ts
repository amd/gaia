// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The last answer to each backend read, so a page can draw it at once while it
 * reads again. A failed read drops the answer: an error is never hidden behind
 * an old value.
 */

const kept = new Map<string, unknown>();
const inFlight = new Map<string, Promise<unknown>>();
const landed = new Map<string, number>();
let started = 0;

export function lastRead<T>(key: string): T | undefined {
    return kept.get(key) as T | undefined;
}

/**
 * Read *key* and keep the answer. `join` shares a read already under way, for a
 * page opening; leave it off after a change, which that read may predate.
 */
export function keepRead<T>(key: string, send: () => Promise<T>, join = false): Promise<T> {
    const shared = join ? inFlight.get(key) : undefined;
    if (shared) return shared as Promise<T>;
    const mine = ++started;
    // An older read answering last must not replace a newer answer.
    const lands = () => {
        if (mine < (landed.get(key) ?? 0)) return false;
        landed.set(key, mine);
        return true;
    };
    const read = (async () => {
        try {
            const value = await send();
            if (lands()) kept.set(key, value);
            return value;
        } catch (err) {
            if (lands()) kept.delete(key);
            throw err;
        }
    })();
    inFlight.set(key, read);
    const done = () => { if (inFlight.get(key) === read) inFlight.delete(key); };
    read.then(done, done);
    return read;
}

/** Keep *value*, the backend's answer to a change; a read already under way can't undo it. */
export function setRead<T>(key: string, value: T): void {
    landed.set(key, ++started);
    kept.set(key, value);
}

export function dropRead(key: string): void {
    landed.set(key, ++started);
    kept.delete(key);
}

export function resetReadsForTests(): void {
    kept.clear();
    inFlight.clear();
    landed.clear();
}
