// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { MemoryStore } from '../services/memoryApi';

/** `GET /api/memory/store` with the Python agent selected. */
export const PYTHON_MEMORY_STORE: MemoryStore = {
    agent: 'gaiapy',
    supports: { goals: true },
};

/** The same answer with gaiacpp selected: the same memory, without background goals. */
export const NATIVE_MEMORY_STORE: MemoryStore = {
    agent: 'gaiacpp',
    supports: { goals: false },
};
