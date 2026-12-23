// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Dimensions } from 'react-native';

import { setHardwareKeyboardSource, type HardwareKey, type HardwareKeyboardNative, type SoftKeyboardEvents } from '@/platform/hardwareKeyboard';

type SoftEvent = Parameters<Parameters<SoftKeyboardEvents['addListener']>[1]>[0];

/**
 * The hardware keyboard module and the on-screen keyboard's events in memory. Like the real module, any physical key press marks the
 * keyboard in use, and the named keys arrive only while JavaScript captures them. `inUse` starts as if a key had already been pressed.
 */
export function fakeHardwareKeyboard({ inUse = false }: { inUse?: boolean } = {}) {
    let pressed = inUse;
    let capturing = false;
    const listeners = { onUse: new Set<() => void>(), onChange: new Set<(e: { attached: boolean }) => void>(), onKey: new Set<(e: { key: HardwareKey }) => void>() };
    const softListeners = { keyboardDidShow: new Set<(e: SoftEvent) => void>(), keyboardDidHide: new Set<(e: SoftEvent) => void>() };
    const subscribe = <T>(set: Set<T>, listener: T) => {
        set.add(listener);
        return { remove: () => void set.delete(listener) };
    };
    const native = {
        keyPressed: () => pressed,
        forget: () => {
            pressed = false;
        },
        setCapturing: (on: boolean) => {
            capturing = on;
        },
        addListener: (event: keyof typeof listeners, listener: never) => subscribe(listeners[event] as Set<unknown>, listener),
    } as HardwareKeyboardNative;
    const soft: SoftKeyboardEvents = {
        addListener: (event, listener) => subscribe(softListeners[event], listener),
    };
    setHardwareKeyboardSource(native, soft);
    const keyDown = () => {
        if (pressed) return;
        pressed = true;
        listeners.onUse.forEach((l) => l());
    };
    const softEvent = (event: keyof typeof softListeners, height: number, onScreen = height) => {
        const screenY = Dimensions.get('screen').height - onScreen;
        softListeners[event].forEach((l) => l({ endCoordinates: { screenY, height } }));
    };
    const connection = (attached: boolean) => listeners.onChange.forEach((l) => l({ attached }));
    return {
        /** A keyboard connects; on its own that isn't use. */
        attach: () => connection(true),
        /** The last keyboard goes. */
        detach: () => connection(false),
        /** A physical key that isn't a navigation key, such as a letter. */
        type: keyDown,
        /** Presses a navigation key; false when nothing captured it, as the platform would then give it to the views. */
        press(key: HardwareKey): boolean {
            keyDown();
            if (!capturing) return false;
            listeners.onKey.forEach((l) => l({ key }));
            return true;
        },
        /** The keyboard frame shows, `height` tall with `onScreen` of it on screen (iOS can report a full frame with only its bar showing). */
        showSoftKeyboard: (height = 336, onScreen = height) => softEvent('keyboardDidShow', height, onScreen),
        hideSoftKeyboard: () => softEvent('keyboardDidHide', 0),
        get capturing() {
            return capturing;
        },
        restore: () => setHardwareKeyboardSource(null),
    };
}
