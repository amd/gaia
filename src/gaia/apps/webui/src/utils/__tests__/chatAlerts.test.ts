// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import {
    alertText,
    attentionCount,
    batteryAllowsKeepAwake,
    chatAlertEvents,
    chatIsInView,
    chatPhases,
    ordinal,
} from '../chatAlerts';
import { translator } from '../../i18n/translator';
import { DEFAULT_ALERT_SETTINGS } from '../../stores/notificationStore';
import { stripIsolates, translate, type MessageKey } from '../../i18n/registry';
import type { ChatAlertEvent } from '../alertSettings.core';
import type { Session } from '../../types';

function chat(id: string, extra: Partial<Session> = {}): Session {
    return {
        id, title: `Chat ${id}`, created_at: '', updated_at: '', model: '', system_prompt: null,
        message_count: 0, document_ids: [], kind: 'chat', ...extra,
    };
}

describe('chatPhases', () => {
    it('puts a pause on the user over plain running', () => {
        expect(chatPhases(['a', 'b', 'c'], { b: 'question' }, ['c'])).toEqual({
            a: 'running', b: 'question', c: 'permission',
        });
    });
});

describe('chatAlertEvents', () => {
    it('fires once when a chat starts waiting on the user, and once when its turn ends', () => {
        expect(chatAlertEvents({}, { a: 'running' })).toEqual([]);
        expect(chatAlertEvents({ a: 'running' }, { a: 'permission' }))
            .toEqual([{ sessionId: 'a', event: 'needs_approval' }]);
        expect(chatAlertEvents({ a: 'permission' }, { a: 'permission' })).toEqual([]);
        expect(chatAlertEvents({ a: 'running' }, { a: 'question' }))
            .toEqual([{ sessionId: 'a', event: 'question' }]);
        expect(chatAlertEvents({ a: 'question' }, {})).toEqual([{ sessionId: 'a', event: 'finished' }]);
    });
});

describe('alertText', () => {
    const t = translator('en');

    it('names the chat and says when it failed', () => {
        expect(alertText('needs_approval', chat('a'), t)).toEqual({ title: 'GAIA needs your approval', body: 'Chat a' });
        expect(alertText('finished', chat('a', { last_run_status: 'failed' }), t).title).toBe('GAIA hit a problem');
        expect(alertText('finished', undefined, t).body).toBe('A chat');
        expect(alertText('finished', chat('a', { last_run_status: 'done' }), t).title).toBe('GAIA finished');
        expect(alertText('finished', chat('a', { last_run_status: 'stopped' }), t).title).toBe('GAIA stopped');
        // Unknown outcome: no claim that it worked.
        expect(alertText('finished', chat('a'), t).title).toBe('A chat stopped running');
    });

    it('says all of it in the interface language, not English', () => {
        const ar = translator('ar');
        const said = (key: MessageKey) => stripIsolates(translate('ar', key));
        const title = (event: ChatAlertEvent, session?: Session) => stripIsolates(alertText(event, session, ar).title);
        expect(title('needs_approval', chat('a'))).toBe(said('alerts.needsApproval'));
        expect(title('question', chat('a'))).toBe(said('alerts.question'));
        expect(title('finished', chat('a', { last_run_status: 'done' }))).toBe(said('alerts.finished'));
        expect(title('finished', chat('a', { last_run_status: 'failed' }))).toBe(said('alerts.failed'));
        expect(title('finished', chat('a', { last_run_status: 'stopped' }))).toBe(said('alerts.stopped'));
        expect(title('finished', chat('a'))).toBe(said('alerts.stoppedUnknown'));
        // A chat with no title yet is named in that language too.
        expect(stripIsolates(alertText('needs_approval', undefined, ar).body)).toBe(said('alerts.untitledChat'));
        // No Latin-only title can reach a screen that is otherwise Arabic.
        expect(stripIsolates(alertText('needs_approval', undefined, ar).title)).toMatch(/^[\u0600-\u06FF]/);
    });
});

describe('chatIsInView', () => {
    it('is in view only when focused on that chat', () => {
        expect(chatIsInView('a', 'a', true)).toBe(true);
        expect(chatIsInView('a', 'a', false)).toBe(false);
        expect(chatIsInView('a', 'b', true)).toBe(false);
    });
});

describe('attentionCount', () => {
    const sessions = [
        chat('a'), chat('b'), chat('c', { unread: true }), chat('d', { unread: true }),
        chat('e', { unread: true, kind: 'eval' }),
    ];
    const phases = { a: 'permission', b: 'question' } as const;

    it('counts chats paused on you and unread finished chats, skipping the open one and automated runs', () => {
        expect(attentionCount(sessions, phases, DEFAULT_ALERT_SETTINGS.modes, 'd')).toBe(3);
    });

    it('leaves out each event that is turned off', () => {
        const modes = { needs_approval: 'off', question: 'badge', finished: 'off', automation: 'off' } as const;
        expect(attentionCount(sessions, phases, modes, null)).toBe(1);
    });

    it('counts what automations delivered by their own setting', () => {
        const news = { chats: ['c'], notifications: 2 };
        const on = DEFAULT_ALERT_SETTINGS.modes;
        expect(attentionCount(sessions, phases, on, 'd', news)).toBe(5);
        expect(attentionCount(sessions, phases, { ...on, automation: 'off' }, 'd', news)).toBe(2);
        expect(attentionCount(sessions, phases, { ...on, finished: 'off' }, 'd', news)).toBe(5);
    });
});

describe('batteryAllowsKeepAwake', () => {
    it('lets the PC sleep only on battery below the floor', () => {
        expect(batteryAllowsKeepAwake(null, 20)).toBe(true);
        expect(batteryAllowsKeepAwake({ charging: true, level: 0.05 }, 20)).toBe(true);
        expect(batteryAllowsKeepAwake({ charging: false, level: 0.5 }, 20)).toBe(true);
        expect(batteryAllowsKeepAwake({ charging: false, level: 0.19 }, 20)).toBe(false);
        expect(batteryAllowsKeepAwake({ charging: false, level: 0.01 }, 0)).toBe(true);
    });
});

describe('ordinal', () => {
    it.each([[1, '1st'], [2, '2nd'], [3, '3rd'], [4, '4th'], [11, '11th'], [12, '12th'], [21, '21st'], [113, '113th']])(
        '%i → %s', (n, s) => expect(ordinal(n)).toBe(s),
    );
});
