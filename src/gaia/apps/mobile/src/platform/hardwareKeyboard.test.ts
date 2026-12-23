// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Platform } from 'react-native';

import { fakeHardwareKeyboard } from '@/test-support/fakeHardwareKeyboard';

import { hardwareKeyboardInUse } from './hardwareKeyboard';

describe('SET-NAV-06 CMP-28 a hardware keyboard counts only once one is in use', () => {
    let keyboard: ReturnType<typeof fakeHardwareKeyboard>;
    afterEach(() => keyboard.restore());

    it('is not in use while a keyboard is only connected', () => {
        keyboard = fakeHardwareKeyboard();
        keyboard.attach();
        expect(hardwareKeyboardInUse()).toBe(false);
    });

    it('flips on the first physical key press', () => {
        keyboard = fakeHardwareKeyboard();
        keyboard.type();
        expect(hardwareKeyboardInUse()).toBe(true);
    });

    it('picks up a key pressed before anything asked', () => {
        keyboard = fakeHardwareKeyboard({ inUse: true });
        expect(hardwareKeyboardInUse()).toBe(true);
    });

    it('resets when the on-screen keyboard shows, and again counts the next key press', () => {
        keyboard = fakeHardwareKeyboard({ inUse: true });
        expect(hardwareKeyboardInUse()).toBe(true);
        keyboard.showSoftKeyboard();
        expect(hardwareKeyboardInUse()).toBe(false);
        keyboard.hideSoftKeyboard();
        keyboard.type();
        expect(hardwareKeyboardInUse()).toBe(true);
    });

    it('ignores key presses while the on-screen keyboard is up', () => {
        keyboard = fakeHardwareKeyboard();
        keyboard.showSoftKeyboard();
        keyboard.type();
        keyboard.type();
        expect(hardwareKeyboardInUse()).toBe(false);
    });

    it('keeps it when only the short bar over a hardware keyboard shows', () => {
        keyboard = fakeHardwareKeyboard({ inUse: true });
        keyboard.showSoftKeyboard(60);
        expect(hardwareKeyboardInUse()).toBe(true);
    });

    (Platform.OS === 'ios' ? it : it.skip)('on iOS counts only the part of the frame on screen', () => {
        keyboard = fakeHardwareKeyboard({ inUse: true });
        keyboard.showSoftKeyboard(336, 55);
        expect(hardwareKeyboardInUse()).toBe(true);
    });

    it('resets when the last keyboard goes', () => {
        keyboard = fakeHardwareKeyboard({ inUse: true });
        expect(hardwareKeyboardInUse()).toBe(true);
        keyboard.detach();
        expect(hardwareKeyboardInUse()).toBe(false);
    });
});
