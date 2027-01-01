// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { translator } from '../../i18n/useT';
import { serverMessageText } from '../failedTurn';

const en = translator('en');
const ar = translator('ar');
const ENGINE = en('server.engineStartFailed');
const HINT = en('server.serverDownHint');
const OTHER_HINT = en('server.otherServerDownHint');
const SERVER_DOWN = en('server.serverDown');

describe("the backend's model-server outage sentences in chat", () => {
    it('read in Arabic when the UI is Arabic', () => {
        expect(serverMessageText(ar, ENGINE)).toBe(ar('server.engineStartFailed'));
        expect(serverMessageText(ar, `  ${HINT}\n`)).toBe(ar('server.serverDownHint'));
    });

    it('translate each sentence when the text is several of them', () => {
        expect(serverMessageText(ar, `${ENGINE} ${OTHER_HINT}`))
            .toBe(`${ar('server.engineStartFailed')} ${ar('server.otherServerDownHint')}`);
    });

    it('translate the refused-connection outage the relay sends', () => {
        expect(serverMessageText(ar, `${SERVER_DOWN} ${OTHER_HINT}`))
            .toBe(`${ar('server.serverDown')} ${ar('server.otherServerDownHint')}`);
    });

    it('translate the reply stopped for unrelated words, with the report it saved', () => {
        const id = 'GF-20261231-233616-a753';
        const note = `A problem report for this was saved on this PC as ${id}; nothing was sent anywhere.`;
        expect(serverMessageText(ar, en('server.incoherent'))).toBe(ar('server.incoherent'));
        expect(serverMessageText(ar, `${en('server.incoherent')}\n\n${note}`))
            .toBe(`${ar('server.incoherent')}\n\n${ar('chatError.savedReport', { id })}`);
        expect(serverMessageText(ar, note)).toBe(note);
        const work = 'Before it stopped, this turn had already:\n- Run 1 command: `make`';
        expect(serverMessageText(ar, `${en('server.incoherent')}\n\n${work}\n\n${note}`))
            .toBe(`${ar('server.incoherent')}\n\n${work}\n\n${ar('chatError.savedReport', { id })}`);
    });

    it('stay as written when any part is not one of them', () => {
        const raw = `HTTPConnectionPool(host='localhost'): Connection refused. ${HINT}`;
        expect(serverMessageText(ar, raw)).toBe(raw);
        expect(serverMessageText(ar, `${HINT} Also something else.`)).toBe(`${HINT} Also something else.`);
        expect(serverMessageText(ar, '')).toBe('');
    });

    it('are unchanged in English', () => {
        expect(serverMessageText(en, `${ENGINE} ${HINT}`)).toBe(`${ENGINE} ${HINT}`);
    });
});
