// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { requireOptionalNativeModule, type EventSubscription } from 'expo';
import { Platform } from 'react-native';

/** A navigation key from a hardware keyboard. iOS also sends Command-Up and Command-Down as home and end. */
export type HardwareKey = 'up' | 'down' | 'home' | 'end' | 'enter' | 'space';

/**
 * A connected keyboard alone proves nothing (the simulator always has the Mac's, an emulator reports one by default), so the module
 * also says whether a physical key was pressed. It never keeps or sends which key, except the named keys while JS captures.
 */
export interface HardwareKeyboardNative {
    /** A physical key was pressed since launch or the last `forget`. */
    keyPressed(): boolean;
    /** Clears `keyPressed`; the next physical key press sends `onUse` again. */
    forget(): void;
    /** While on, the named keys go to `onKey`; on Android they are also kept from the views, unless a text field has focus. */
    setCapturing(on: boolean): void;
    /** The first physical key press since launch or the last `forget`; it carries nothing about the key. */
    addListener(event: 'onUse', listener: () => void): EventSubscription;
    /** A keyboard connected or went; `attached` stays true while any is left. */
    addListener(event: 'onChange', listener: (event: { attached: boolean }) => void): EventSubscription;
    addListener(event: 'onKey', listener: (event: { key: HardwareKey }) => void): EventSubscription;
}

const native = Platform.OS === 'ios' || Platform.OS === 'android' ? requireOptionalNativeModule<HardwareKeyboardNative>('GaiaHardwareKeyboard') : null;

/** The hardware keyboard; null on the web and in builds made before the module, which act as if none were in use. */
export function hardwareKeyboard(): HardwareKeyboardNative | null {
    return native;
}
