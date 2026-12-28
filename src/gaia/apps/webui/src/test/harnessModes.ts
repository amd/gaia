// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import spec from '../../../../harness_modes.json' with { type: 'json' };
import type { HarnessModeId, HarnessParts, HarnessView } from '../types/harness';

/** Keep the notice, Settings and browser fixtures on the agent's actual part list. */
export function harnessParts(mode: HarnessModeId, overrides: Partial<HarnessParts> = {}) {
    return {
        mode,
        overrides,
        harness: 'gaiacpp' as const,
        embedder_mb: spec.embedder_mb,
        base: spec.modes[mode],
        model_off: [],
        unreliable: {},
        measured: true,
        parts: { ...spec.modes[mode], ...overrides },
        modes: spec.modes,
        part_ids: spec.parts.map(({ id }) => id) as HarnessView['part_ids'],
        applies_to: Object.fromEntries(spec.parts.map(({ id, applies_to }) => [id, applies_to])) as HarnessView['applies_to'],
    };
}
