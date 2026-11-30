// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import composerCss from '../Composer.css?raw';

describe('the attachment row', () => {
    it('centers file chips against a picture tile instead of hugging the top', () => {
        const rule = composerCss.match(/\.composer-attachments\s*\{([^}]*)\}/)?.[1] ?? '';
        expect(rule).toMatch(/align-items:\s*center/);
    });
});
