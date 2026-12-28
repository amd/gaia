// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext, useLayoutEffect, useRef } from 'react';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';

/** Keep the panel that owns a portaled dialog mounted across window resizes. */
export const PanelDialogContext = createContext<((open: boolean) => void) | null>(null);

export function usePanelDialog(onClose: () => void, canClose = true) {
    const ref = useRef<HTMLDivElement>(null);
    const setDialogOpen = useContext(PanelDialogContext);
    useLayoutEffect(() => {
        setDialogOpen?.(true);
        return () => setDialogOpen?.(false);
    }, [setDialogOpen]);
    useEscapeToClose(true, onClose, canClose);
    useFocusTrap(ref, true);
    useDialogFocus(ref, true, () => ref.current?.querySelector('input'));
    return ref;
}
