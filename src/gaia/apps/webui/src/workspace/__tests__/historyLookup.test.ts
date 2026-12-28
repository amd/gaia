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

    it('uses the target of the recorded link without matching a similar filename', async () => {
        const copy = { ...deck, path: 'C:/Archive/Q3.pdf' };
        const target = 'C:/Reports/Q3.pdf';
        vi.mocked(getOutputs).mockResolvedValueOnce({
            items: [{ ...item, path: target, aliases: [deck.path] }],
        } as never);
        const index = historyLookup([deck, copy]);
        expect(await index.output(deck)).toMatchObject({ state: 'present', target });
        expect(await index.output(copy)).toBeNull();
        expect(getOutputs).toHaveBeenCalledOnce();
    });

    it('finds a linked diff only from the recorded spelling of this exact answer', async () => {
        const linked = 'C:/Reports/Q3.pdf';
        const old = { ...deck, message_id: 1 };
        const dangling = { ...deck, message_id: 2 };
        const other = { ...deck, session_id: 'other' };
        const row = { turn_id: 'linked', session_id: deck.session_id, message_id: deck.message_id,
            files: [{ path: linked }], aliases: { [deck.path]: linked } };
        vi.mocked(api.listTurnChanges).mockResolvedValue({ turns: [
            row,
            { ...row, message_id: old.message_id, aliases: {} },
            { ...row, message_id: dangling.message_id, files: [{ path: 'D:/Reports/Q3.pdf' }] },
        ] } as never);
        const index = historyLookup([deck, old, dangling, other]);
        expect(await index.turn(deck)).toEqual({ id: 'linked', path: linked });
        expect(await index.turn(old)).toBeUndefined();
        expect(await index.turn(dangling)).toBeUndefined();
        expect(await index.turn(other)).toBeUndefined();
        expect(getOutputs).not.toHaveBeenCalled();
    });

    it('distinguishes a replacement seen by a command from a recorded write', async () => {
        vi.mocked(getOutputs).mockResolvedValueOnce({
            items: [{ ...item, path: 'c:\\BOARD\\q3.pdf', change: null, observed_only: true }, { ...item, path: notes.path }],
        } as never);
        const index = historyLookup([deck, notes]);
        expect(await index.output(deck)).toMatchObject({ observed_only: true, change: null });
        expect(await index.output(notes)).not.toMatchObject({ observed_only: true });
    });

    it('matches Windows spelling variants but keeps case-sensitive report paths apart', async () => {
        const original = { ...deck, path: '/work/Q3.pdf' };
        const other = { ...deck, path: '/work/q3.pdf' };
        const index = historyLookup([deck, original, other]);
        vi.mocked(getOutputs).mockResolvedValue({ items: [{ ...item, path: other.path }] } as never);
        vi.mocked(api.listTurnChanges).mockResolvedValue({ turns: [
            { turn_id: 'win', message_id: deck.message_id, files: [{ path: 'c:\\board\\Q3.PDF' }] },
            { turn_id: 'unix', message_id: other.message_id, files: [{ path: other.path }] },
        ] } as never);
        expect(await index.output(original)).toBeNull();
        expect(await index.output(other)).toMatchObject({ change: 'created' });
        expect(await index.turn(deck)).toEqual({ id: 'win', path: 'c:\\board\\Q3.PDF' });
        expect(await index.turn(original)).toBeUndefined();
        expect(await index.turn(other)).toEqual({ id: 'unix', path: other.path });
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
        expect(await index.turn(deck)).toEqual({ id: 'right', path: deck.path });
        expect(await index.turn(notes)).toBeUndefined();
        expect(api.listTurnChanges).toHaveBeenCalledOnce();
        expect(await index.turn(other)).toBeUndefined();
        expect(api.listTurnChanges).toHaveBeenCalledTimes(2);
    });
});
