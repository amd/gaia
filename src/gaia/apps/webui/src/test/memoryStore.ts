// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { MemoryStore } from '../services/memoryApi';

/** `GET /api/memory/store` with the legacy agent name. */
export const PYTHON_MEMORY_STORE: MemoryStore = {
    agent: 'gaiapy',
    supports: { goals: true },
};

/** The native agent reports support for memory and goals. */
export const NATIVE_MEMORY_STORE: MemoryStore = {
    agent: 'gaiacpp',
    supports: { goals: true },
};
