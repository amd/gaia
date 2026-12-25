// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The backend's full-disk sentences (`gaia/disk_full.py`) in the app's language; a test pins the English. */

import { ref, type MessageKey, type MessageRef } from '../i18n/registry';
import type { Translate } from '../i18n/translator';

/** The error kind a document or a turn carries when the disk was full. */
export const DISK_FULL = 'disk_full';

const SENTENCES: ReadonlyArray<readonly [RegExp, MessageKey]> = [
    [/The disk is full \((.+?)\), so GAIA couldn't save this; free some space on it and you can carry on\./, 'diskFull.message'],
    [/The disk is full \((.+?)\), so GAIA couldn't save this answer; copy it if you need it, then free some space and you can carry on\./, 'diskFull.answerNotSaved'],
];

function find(text: string): { said: string; message: MessageRef } | null {
    for (const [re, key] of SENTENCES) {
        const hit = re.exec(text);
        if (hit) return { said: hit[0], message: ref(key, { drive: hit[1] }) };
    }
    return null;
}

/** The full-disk message *text* holds, or null when it reports something else. */
export function diskFullRef(text: string): MessageRef | null {
    return find(text)?.message ?? null;
}

/** *text* with its full-disk sentence in the app's language; any other text comes back as written. */
export function localizeDiskFull(t: Translate, text: string): string {
    const hit = find(text);
    return hit ? text.replace(hit.said, () => t(hit.message.ref, hit.message.params)) : text;
}
