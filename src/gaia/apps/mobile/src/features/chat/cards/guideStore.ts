// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import AsyncStorage from '@react-native-async-storage/async-storage';

const ticksKey = (guideKey: string) => `gaia.guide.${guideKey}`;

/** Ticks stay on this phone only; they don't sync with the PC. */
export async function loadTicks(guideKey: string): Promise<Set<number>> {
    try {
        const raw = await AsyncStorage.getItem(ticksKey(guideKey));
        const parsed: unknown = raw ? JSON.parse(raw) : [];
        return new Set(Array.isArray(parsed) ? parsed.filter((n): n is number => Number.isInteger(n)) : []);
    } catch (err) {
        console.warn('[guide] could not read saved ticks; starting unticked', err);
        return new Set();
    }
}

export function saveTicks(guideKey: string, ticks: ReadonlySet<number>): void {
    const write = ticks.size ? AsyncStorage.setItem(ticksKey(guideKey), JSON.stringify([...ticks])) : AsyncStorage.removeItem(ticksKey(guideKey));
    write.catch((err: unknown) => console.warn('[guide] could not save ticks; they hold until the app closes', err));
}
