// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { describeFailedTurn } from '../failedTurn';

describe('the Settings page a failed reply names', () => {
    it.each([
        ['Pick another in Settings › Models › Model provider.', ['model']],
        ['Press Run setup again in Settings > Models > Setup.', ['setup']],
        ['Turn it on in Settings › Abilities.', ['features']],
        ['Change this in Settings › Safety and privacy.', ['permissions']],
        ['Turn off Local only in Settings › Safety and privacy.', ['privacy']],
        // Saved before the pages were renamed.
        ['Pick another in Settings › Agent & model.', ['model']],
        ['Change this in Settings › Permissions.', ['permissions']],
    ])('%s', (text, sections) => {
        expect(describeFailedTurn(text).sections).toEqual(sections);
    });
});
