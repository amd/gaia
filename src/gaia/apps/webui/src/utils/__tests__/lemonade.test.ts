// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { ApiError } from '../../services/apiErrors';
import { lemonadeKeyRejected } from '../lemonade';

describe('lemonadeKeyRejected', () => {
    it('is true for the rejected-key code of the switch', () => {
        const body = { message: 'x', status: 'bad_key', code: 'server_needs_key' };
        expect(lemonadeKeyRejected(new ApiError('x', 422, 'x', 'bad_key', [], body))).toBe(true);
    });

    it('is false for other failures, whatever their status says', () => {
        expect(lemonadeKeyRejected(new ApiError('x', 422, 'x', 'not_lemonade', [], { message: 'x', status: 'not_lemonade' }))).toBe(false);
        expect(lemonadeKeyRejected(new Error('needs the API key'))).toBe(false);
        expect(lemonadeKeyRejected(null)).toBe(false);
    });
});
