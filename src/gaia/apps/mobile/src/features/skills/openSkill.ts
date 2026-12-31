// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { router } from 'expo-router';

/** Opens one skill's screen; `setup` lands on its setup steps, as right after adding it. */
export function openSkill(name: string, setup = false): void {
    router.push({ pathname: '/settings/skill/[name]', params: { name, ...(setup ? { setup: '1' } : null) } });
}
