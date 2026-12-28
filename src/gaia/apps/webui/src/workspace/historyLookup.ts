// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import * as api from '../services/api';
import { getOutputs } from '../services/sessionPanelApi';
import type { WorkCreation } from '../types/api.gen';
import type { OutputItem } from '../types/sessionPanel';
import { fileKey } from '../utils/windowsPaths';

type Availability = Pick<OutputItem, 'state' | 'change' | 'openable' | 'revealable' | 'observed_only'>
    & { target?: string };

/** One recent session per lookup, local to the open list. Keep metadata only
 * for rows in that list. Never cache previews, diffs, or actual open actions. */
function recent<T>(load: (session: string) => Promise<T>) {
    let last: { session: string; revision: string; result: Promise<T>; at: number } | undefined;
    return (session: string, revision: string) => {
        const at = performance.now();
        if (last?.session === session && last.revision === revision && at - last.at < 10_000) return last.result;
        const result = load(session).catch((err) => {
            if (last?.result === result) last = undefined;
            throw err;
        });
        last = { session, revision, result, at };
        return result;
    };
}

export function historyLookup(items: WorkCreation[]) {
    const outputs = recent(async (session) => {
        const wanted = new Set(items.filter(i => i.session_id === session).map(i => fileKey(i.path)));
        const rows = new Map<string, Availability>();
        for (const { path, state, change, openable, revealable, observed_only, aliases } of (await getOutputs(session)).items) {
            if (!path) continue;
            const availability = { state, change, openable, revealable, observed_only };
            const key = fileKey(path);
            if (wanted.has(key) && !rows.has(key)) rows.set(key, availability);
            for (const alias of aliases ?? []) {
                const name = fileKey(alias);
                if (wanted.has(name) && !rows.has(name)) rows.set(name, { ...availability, target: path });
            }
        }
        return rows;
    });
    const changes = recent(async (session) => {
        const wanted = new Set(items.filter(i => i.session_id === session).map(i => i.message_id + ':' + fileKey(i.path)));
        const rows = new Map<string, { id: string; path: string }>();
        for (const turn of (await api.listTurnChanges(session)).turns) {
            if (turn.session_id && turn.session_id !== session) continue;
            const remember = (name: string, path: string) => {
                const key = turn.message_id + ':' + fileKey(name);
                if (wanted.has(key) && !rows.has(key)) rows.set(key, { id: turn.turn_id, path });
            };
            for (const file of turn.files) remember(file.path, file.path);
            // The newest file at this location may belong to another answer.
            // Only use an alias that this turn ties to a recorded change.
            if (turn.aliases) {
                const paths = new Set(turn.files.map(file => file.path));
                for (const [name, target] of Object.entries(turn.aliases)) {
                    if (paths.has(target)) remember(name, target);
                }
            }
        }
        return rows;
    });
    return {
        output: async (item: WorkCreation, revision = '') => (await outputs(item.session_id, revision)).get(fileKey(item.path)) ?? null,
        turn: async (item: WorkCreation, revision = '') => (await changes(item.session_id, revision)).get(item.message_id + ':' + fileKey(item.path)),
    };
}
