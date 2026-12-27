// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { lazyPage } from '../../utils/lazyPage';

/** Not warmed at startup: a chat that never opens the panel never pays for the terminal library. */
export const TerminalPanelPage = lazyPage(() => import('./TerminalPanel').then((m) => m.default), { warm: false });
