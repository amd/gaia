// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useWindowDimensions } from 'react-native';

/** Windows shorter than this (an iPhone SE) get compact layouts. */
export const COMPACT_HEIGHT = 700;

export function useCompactHeight(): boolean {
    return useWindowDimensions().height < COMPACT_HEIGHT;
}
