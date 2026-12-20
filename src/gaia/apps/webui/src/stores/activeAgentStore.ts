// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

/** Native capability gates must apply before any settings request, including offline. */
export const useActiveAgentStore = create<{ current: string | null }>(() => ({
    current: 'gaiacpp',
}));
