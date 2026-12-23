// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// tests/unit/chat/ui/test_action_requests.py checks that the server accepts these same requests.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import expected from '../../../../../../../tests/fixtures/webui/action_requests.json';
import { setSpendingLimit, undoTurn } from '../api';
import { authorizeConnector } from '../connectorsApi';
import * as git from '../gitApi';
import * as schedules from '../scheduleApi';
import { undoAllChanges } from '../sessionPanelApi';
import { startSetup } from '../setupApi';

const ACTIONS: Record<string, () => Promise<unknown>> = {
    'undo a turn': () => undoTurn('s-1', 't-1', true),
    'undo the whole chat': () => undoAllChanges('s-1', true),
    'turn on Auto-fix': () => git.turnAutoFixOn('s-1', '/repo', { repo: 'acme/widgets', number: 42 }),
    'turn off Auto-fix': () => git.turnAutoFixOff('s-1', '/repo'),
    'send review comments to GAIA': () => git.claimAutoFix('s-1', '/repo', ['c-1']),
    'reopen handled comments': () => git.releaseAutoFix('s-1', '/repo', ['c-1']),
    'discard a block of changes': () => git.discardHunk('s-1', '/repo', 'a.py', 0, '-x'),
    'trust a repository': () => git.trustRepo('s-1', '/repo'),
    'remove a worktree': () => git.removeWorktree('s-1', '/repo', ['.env']),
    'set the monthly limit': () => setSpendingLimit(20),
    'remove the monthly limit': () => setSpendingLimit(null),
    'start setup': () => startSetup(false, true, {
        acknowledgeLowDisk: true, keepTrying: true, extraModels: ['m-1'], serverOnly: true, upgradeEmbedded: true,
    }),
    'sign in to a connector': () => authorizeConnector('google', ['mail'], ['builtin:gaia'], { addAccount: true }),
    'sign in to a stored account again': () => authorizeConnector('google', ['mail'], [], { account: 'sam@example.com' }),
    'edit a schedule': () => schedules.editSchedule('Morning brief', 'every day at 8am', 'Brief me'),
    'pause a schedule': () => schedules.updateSchedule('Morning brief', 'paused'),
    'run a schedule now': () => schedules.runScheduleNow('Morning brief'),
};

describe('requests behind the actions people click', () => {
    beforeEach(() => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { headers: { 'content-type': 'application/json' } })));
        const options = Intl.DateTimeFormat().resolvedOptions();
        vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...options, timeZone: 'Europe/Berlin' });
    });
    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it('covers every request the server test checks', () => {
        expect(Object.keys(ACTIONS)).toEqual(expected.map((r) => r.action));
    });

    it.each(expected)('$action', async ({ action, method, path, body }) => {
        await ACTIONS[action]();
        const calls = vi.mocked(fetch).mock.calls;
        expect(calls).toHaveLength(1);
        const [url, init] = calls[0];
        expect(init?.method).toBe(method);
        expect(String(url).replace(/^.*?\/api\//, '/api/')).toBe(path);
        expect(init?.body ? JSON.parse(String(init.body)) : null).toEqual(body);
    });
});
