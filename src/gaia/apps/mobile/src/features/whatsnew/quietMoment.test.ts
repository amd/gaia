// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { IDLE_TURN } from '@/state/chatStreams';

import { anyBusyTurn, isChatScreen, isQuietNow, type QuietInputs } from './quietMoment';

const QUIET: QuietInputs = {
    pathname: '/chat/abc',
    composerFocused: false,
    composerHasText: false,
    keyboardUp: false,
    drawerOpen: false,
    sheetUp: false,
    turnsBusy: anyBusyTurn({ abc: IDLE_TURN }),
    voiceOpen: false,
    dictating: false,
    micPrompt: false,
    viewerOpen: false,
    openedFromOutside: false,
};

describe('isQuietNow', () => {
    it('is quiet when nothing is going on in a chat', () => expect(isQuietNow(QUIET)).toBe(true));

    it.each<[string, Partial<QuietInputs>]>([
        ['composer focused', { composerFocused: true }],
        ['unsent text', { composerHasText: true }],
        ['keyboard up', { keyboardUp: true }],
        ['drawer open', { drawerOpen: true }],
        ['voice mode open', { voiceOpen: true }],
        ['dictation running', { dictating: true }],
        ['the mic prompt showing', { micPrompt: true }],
        ['the image viewer open', { viewerOpen: true }],
        ['a sheet up', { sheetUp: true }],
        ['a reply streaming', { turnsBusy: anyBusyTurn({ abc: { ...IDLE_TURN, status: 'streaming' } }) }],
        ['a waiting approval', { turnsBusy: anyBusyTurn({ abc: { ...IDLE_TURN, pendingPermission: {} as never } }) }],
        ['opened from a notification', { openedFromOutside: true }],
        ['pairing', { pathname: '/pair' }],
        ['settings', { pathname: '/settings' }],
    ])('is not quiet with %s', (_name, patch) => expect(isQuietNow({ ...QUIET, ...patch })).toBe(false));
});

describe('isChatScreen', () => {
    it('takes chats and the new-chat home only', () => {
        expect(['/', '/new', '/chat/x'].every(isChatScreen)).toBe(true);
        expect(['/pair', '/settings', '/schedules', '/notifications'].some(isChatScreen)).toBe(false);
    });
});
