// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A key built at run time that names no message fails tests, and never crashes a running app. */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { translate, type MessageKey } from '../registry';

afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
});

describe('a message key with no message', () => {
    it('fails loudly under test', () => {
        expect(() => translate('en', 'runMode.nope' as MessageKey)).toThrow(/No UI message "runMode.nope"/);
    });

    it('shows the key and logs, instead of throwing, in a running app', () => {
        vi.stubEnv('NODE_ENV', 'production');
        const logged = vi.spyOn(console, 'error').mockImplementation(() => {});
        expect(translate('de', 'runMode.nope' as MessageKey)).toContain('runMode.nope');
        expect(logged).toHaveBeenCalledWith(expect.stringContaining('runMode.nope'));
    });

    it('renders nothing for a key looked up from a table that lacks the code', () => {
        vi.stubEnv('NODE_ENV', 'production');
        vi.spyOn(console, 'error').mockImplementation(() => {});
        const table: Record<string, MessageKey> = {};
        expect(translate('en', table.unknown_code)).toBe('');
    });

    it('still throws for an object where text belongs, so the error boundary shows broken data', () => {
        vi.stubEnv('NODE_ENV', 'production');
        expect(() => translate('en', 'model.restore.failed', { model: { not: 'text' } as never, reason: 'x' })).toThrow(/not a message reference/);
    });
});
