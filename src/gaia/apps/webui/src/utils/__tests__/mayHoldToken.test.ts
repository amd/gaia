// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it } from 'vitest';
import { mayHoldToken } from '../mayHoldToken';
import { readSavedDraft, writeSavedDraft } from '../savedDraft';

describe('mayHoldToken', () => {
    it.each([
        'here: Zq81LmPx77RtYv02KdHs94Wb',
        'token: abc123def456',
        'my token is fake044notreal6example4made249gzt',
        'ATATT3xFfGF0a9Zk2-Lm_8QwErT6yUiOp4AsDf=A1B2C3D4',
        'it is QwErTyUiOpAsDfGhJkLzXcVbNm',
        'my token is \u201cZq81LmPx77RtYv02KdHs94Wb\u201d',
        'https://acme.example/cb?access_token=a1b2c3d4e5f6g7h8i9j0k1l2',
        '/acme-tracker ab12cd34ef56gh78',
        'use ab12cd34ef56gh78 for the tracker',
    ])('holds back %s', (text) => expect(mayHoldToken(text)).toBe(true));

    it.each([
        'use Qwen4-35B-A3B-GGUF for this',
        'open https://example.com/a1b2c3d4e5f6',
        '/tmp/build-2026/out1.log',
        'what is new in 2026?',
        'error at 2026-12-25T10:00:00Z in the log',
        'open INC0012345678',
        'see docs/plan-2026-q3-of-the-team.md',
        'src/main_v2_of_the_app.py:120',
        'runs on Windows11-24H2',
        'the Qwen3.5-4B-Q4_K_M build is slow',
        'rebased v0.28.3-rc12-win11 today',
        'call 555-010-1234-5678 at noon',
    ])('saves %s', (text) => expect(mayHoldToken(text)).toBe(false));
});

it('still holds back a short token once other text is joined to it', () => {
    expect(mayHoldToken('ab12cd34ef56gh78')).toBe(true);
    expect(mayHoldToken(['look at this', 'ab12cd34ef56gh78', 'thanks'].join('\n\n'))).toBe(true);
});

describe('a draft', () => {
    beforeEach(() => localStorage.clear());

    it('with a token is never on disk, nor what was typed before it', () => {
        writeSavedDraft('chat:a', 'my token is');
        expect(readSavedDraft('chat:a')).toBe('my token is');
        writeSavedDraft('chat:a', 'my token is Zq81LmPx77RtYv02KdHs94Wb');
        expect(JSON.stringify(localStorage)).not.toContain('Zq81');
        // Another chat and back: still there, from memory.
        expect(readSavedDraft('chat:a')).toBe('my token is Zq81LmPx77RtYv02KdHs94Wb');
        writeSavedDraft('chat:a', '');
        expect(readSavedDraft('chat:a')).toBe('');
    });
});
