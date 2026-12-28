// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../services/api';
import { getOutputs } from '../../services/sessionPanelApi';
import { historyLookup } from '../historyLookup';

vi.mock('../../services/api', () => ({ listTurnChanges: vi.fn() }));
vi.mock('../../services/sessionPanelApi', () => ({ getOutputs: vi.fn() }));

const deck = { path: 'C:/Board/Q3.pdf', key: 'a', session_id: 'board', message_id: 82, created_at: '' };
const notes = { ...deck, path: 'C:/Board/Minutes.md', key: 'b', message_id: 83 };
const item = { ...deck, state: 'present', change: 'created', openable: true, revealable: true };
const outputs = { items: [{ ...item, detail: 'not retained' }, { ...item, path: notes.path }] };

describe('file history metadata', () => {
    afterEach(() => {
        vi.restoreAllMocks();
        vi.resetAllMocks();
    });

    it('invalidates the selected history as soon as its source revision changes', async () => {
        vi.mocked(getOutputs).mockResolvedValue(outputs as never);
        const lookup = historyLookup([deck]);
        await lookup.output(deck, 'board/1');
        await lookup.output(deck, 'board/1');
        vi.mocked(getOutputs).mockResolvedValueOnce({ items: [] } as never);
        expect(await lookup.output(deck, 'board/2')).toBeNull();
        expect(getOutputs).toHaveBeenCalledTimes(2);
    });

    it('shares one read across a session, only keeps visible rows and expires it', async () => {
        const clock = vi.spyOn(performance, 'now').mockReturnValue(42);
        vi.mocked(getOutputs).mockResolvedValue(outputs as never);
        const index = historyLookup([deck, notes]);
        const [a, b] = await Promise.all([index.output(deck), index.output(notes)]);
        expect(a).toEqual({ state: 'present', change: 'created', openable: true, revealable: true });
        expect(b).toEqual(a);
        expect(getOutputs).toHaveBeenCalledTimes(1);
        await index.output(deck);
        expect(getOutputs).toHaveBeenCalledTimes(1);
        clock.mockReturnValue(10_043);
        await index.output(deck);
        expect(getOutputs).toHaveBeenCalledTimes(2);
        expect(await historyLookup([deck]).output(notes)).toBeNull();
        expect(getOutputs).toHaveBeenCalledTimes(3);
    });

    it('does not reuse failures, other sessions or unrelated turns', async () => {
        const other = { ...deck, session_id: 'staff', message_id: 84 };
        const index = historyLookup([deck, notes, other]);
        vi.mocked(getOutputs).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(outputs as never);
        await expect(index.output(deck)).rejects.toThrow('offline');
        await index.output(deck);
        await index.output(other);
        expect(getOutputs).toHaveBeenCalledTimes(3);
        vi.mocked(api.listTurnChanges).mockResolvedValue({ turns: [
            { turn_id: 'wrong', message_id: deck.message_id, files: [{ path: notes.path }] },
            { turn_id: 'right', message_id: deck.message_id, files: [{ path: deck.path }] },
        ] } as never);
        expect(await index.turn(deck)).toBe('right');
        expect(await index.turn(notes)).toBeUndefined();
        expect(api.listTurnChanges).toHaveBeenCalledOnce();
        expect(await index.turn(other)).toBeUndefined();
        expect(api.listTurnChanges).toHaveBeenCalledTimes(2);
    });
});
