// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useSyncExternalStore } from 'react';
import { Dimensions, Keyboard, Platform, TextInput, type EventSubscription } from 'react-native';

import { hardwareKeyboard, type HardwareKey, type HardwareKeyboardNative } from '../../modules/gaia-hardware-keyboard';

export type { HardwareKey, HardwareKeyboardNative };

/** The on-screen keyboard's show and hide events: React Native's Keyboard, or a fake. */
export interface SoftKeyboardEvents {
    addListener(
        event: 'keyboardDidShow' | 'keyboardDidHide',
        listener: (event: { endCoordinates: { screenY: number; height: number } }) => void,
    ): { remove(): void };
}

// Taller than the bar iOS and Gboard show over a hardware keyboard (about 55-100), shorter than any on-screen keyboard (160 and up).
export const SOFT_KEYBOARD_MIN_HEIGHT = 120;

// iOS may give the full keyboard's frame with only its top bar on screen while a hardware keyboard is in use, so only the part on screen counts.
function heightOnScreen({ screenY, height }: { screenY: number; height: number }): number {
    if (Platform.OS !== 'ios') return height;
    return Math.max(0, Math.min(height, Dimensions.get('screen').height - screenY));
}

let source: HardwareKeyboardNative | null = hardwareKeyboard();
let soft: SoftKeyboardEvents = Keyboard;
let inUse = false;
let softUp = false;
let subscriptions: { remove(): void }[] = [];
let keys: EventSubscription | null = null;
const watchers = new Set<() => void>();
const keyListeners = new Set<(key: HardwareKey) => void>();

function textFieldFocused(): boolean {
    // react-native-web names it currentlyFocusedField.
    const state = TextInput.State as { currentlyFocusedInput?: () => unknown; currentlyFocusedField?: () => unknown };
    if (state.currentlyFocusedInput) return state.currentlyFocusedInput() != null;
    return state.currentlyFocusedField?.() != null;
}

function setInUse(now: boolean) {
    if (now === inUse) return;
    inUse = now;
    watchers.forEach((w) => w());
}

function forget(from: HardwareKeyboardNative) {
    from.forget();
    setInUse(false);
}

function watch() {
    const from = source;
    if (subscriptions.length > 0 || !from) return;
    inUse = from.keyPressed();
    subscriptions = [
        from.addListener('onUse', () => {
            // A key while the on-screen keyboard is up is that keyboard's (or a test driver's), not a keyboard in use.
            if (softUp) from.forget();
            else setInUse(true);
        }),
        from.addListener('onChange', (e) => {
            if (!e.attached) forget(from);
        }),
        soft.addListener('keyboardDidShow', (e) => {
            softUp = heightOnScreen(e.endCoordinates) >= SOFT_KEYBOARD_MIN_HEIGHT;
            if (softUp) forget(from);
        }),
        soft.addListener('keyboardDidHide', () => {
            softUp = false;
        }),
    ];
}

function subscribe(watcher: () => void) {
    watch();
    watchers.add(watcher);
    return () => {
        watchers.delete(watcher);
    };
}

/**
 * A hardware keyboard is in use: a physical key was pressed since launch, and since the on-screen keyboard last showed or a keyboard went.
 * A connected keyboard alone doesn't count. False on the web and in builds without the module.
 */
export function hardwareKeyboardInUse(): boolean {
    watch();
    return inUse;
}

/** Whether a hardware keyboard is in use (see hardwareKeyboardInUse), kept current. */
export function useHardwareKeyboard(): boolean {
    return useSyncExternalStore(subscribe, hardwareKeyboardInUse, () => false);
}

/**
 * Hears the navigation keys of a hardware keyboard until the returned function is called; the keys are captured only while something listens.
 * A key pressed while a text field has focus belongs to the field and never arrives.
 */
export function onHardwareKey(listener: (key: HardwareKey) => void): () => void {
    const from = source;
    if (!from) return () => undefined;
    keyListeners.add(listener);
    if (!keys) {
        keys = from.addListener('onKey', (e) => {
            if (textFieldFocused()) return;
            [...keyListeners].forEach((l) => l(e.key));
        });
        from.setCapturing(true);
    }
    return () => {
        if (!keyListeners.delete(listener) || keyListeners.size > 0 || source !== from) return;
        from.setCapturing(false);
        keys?.remove();
        keys = null;
    };
}

/** Swaps the native module and the on-screen keyboard's events, for tests; drops every listener of the ones before. */
export function setHardwareKeyboardSource(next: HardwareKeyboardNative | null, nextSoft: SoftKeyboardEvents = Keyboard): void {
    if (keys) source?.setCapturing(false);
    subscriptions.forEach((s) => s.remove());
    keys?.remove();
    subscriptions = [];
    keys = null;
    keyListeners.clear();
    source = next;
    soft = nextSoft;
    inUse = false;
    softUp = false;
    watch();
    watchers.forEach((w) => w());
}
