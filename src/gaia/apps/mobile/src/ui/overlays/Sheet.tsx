// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useContext, useEffect, useId, useRef, type ReactNode } from 'react';
import { NavigationContext } from 'expo-router/build/react-navigation/native/index';
import { useParentSheet, useSheetScope } from './SheetHost';
import { sheetStore } from './sheetStore';

/** 'blur' when the sheet's screen lost focus; unset when the user closed it (handle, scrim, back, a button). */
export type SheetCloseReason = 'blur';

export interface SheetProps {
    open: boolean;
    onClose: (reason?: SheetCloseReason) => void;
    title?: string;
    children?: ReactNode;
    footer?: ReactNode;
    /** Whether the handle, the scrim, Android back and the escape gesture close it. Default true. */
    dismissible?: boolean;
    scrollTestID?: string;
    scrollToEnd?: boolean;
    /** Caps how far the title grows with the system text size. */
    maxScale?: number;
}

// Renders nothing in place: the content shows in the SheetHost, one sheet at a time, except that a sheet opened from inside another shows over it.
export function Sheet({ open, onClose, title, children, footer, dismissible = true, scrollTestID, scrollToEnd, maxScale }: SheetProps) {
    const id = useId();
    const scope = useSheetScope();
    const parent = useParentSheet();
    useEffect(() => {
        if (open) sheetStore.present({ id, open: true, onClose, title, children, footer, dismissible, scrollTestID, scrollToEnd, maxScale, scope, parent });
        else sheetStore.release(id);
    });
    useEffect(() => () => sheetStore.release(id), [id]);
    // Outside a navigator (tests) there is no context and nothing to follow.
    const navigation = useContext(NavigationContext);
    const latest = useRef({ open, onClose });
    useEffect(() => {
        latest.current = { open, onClose };
    });
    // A sheet belongs to its screen: leaving the screen dismisses it, even a non-dismissible one, so it never covers another screen.
    useEffect(() => navigation?.addListener('blur', () => latest.current.open && latest.current.onClose('blur')), [navigation]);
    return null;
}
