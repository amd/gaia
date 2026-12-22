// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import type { UsageCounts } from '../types/usageCounts';

/** The usage counts question on screen; answering in Settings takes it down too. */
export const useUsageCountsStore = create<{ asking: UsageCounts | null }>(() => ({ asking: null }));
