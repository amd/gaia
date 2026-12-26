// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { fontSizes } from './generated';
import { readLeading, typeScale } from './type';

describe('answer type follows the web', () => {
    const css = readFileSync(resolve(__dirname, '../../../../webui/src/styles/index.css'), 'utf8');

    it('reads prose one point over the web size, at the --read-leading line height', () => {
        expect(typeScale.prose).toBe(fontSizes.prose + 1);
        expect(String(readLeading)).toBe(/--read-leading:\s*([\d.]+)/.exec(css)?.[1]);
    });
});
