// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { INITIAL_ROUTE } from './navigation';

// Expo Router renders only the screens a layout declares.
export const ROUTES = [INITIAL_ROUTE, 'new', 'schedules', 'goals', 'settings', 'notifications', 'pair', 'pair/manual', 'pair/pcs', 'chat/[id]'];

/** The drawer routes whose content lives on the PC: with no PC connected each shows the pair prompt instead. */
export const PC_ROUTES: readonly string[] = ['schedules', 'goals', 'chat/[id]'];
