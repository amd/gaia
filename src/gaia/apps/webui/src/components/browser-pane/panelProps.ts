// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { RefObject } from 'react';

/** A panel the pane's More menu opens in its own place. */
export interface PanelProps {
    open: boolean;
    onClose: () => void;
    anchor: RefObject<HTMLElement | null>;
}
