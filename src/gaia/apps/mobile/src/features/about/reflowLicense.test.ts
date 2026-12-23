// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import npmNotices from './notices.gen.json';
import { reflowLicense } from './reflowLicense';

const mit = npmNotices.find((n) => n.name === 'zustand')?.licenseText ?? '';

describe('reflowLicense', () => {
    it('keeps every word of a bundled license text, only moving whitespace', () => {
        expect(mit).toContain('Permission is hereby granted');
        const out = reflowLicense(mit);
        expect(out.replace(/\s+/g, '')).toBe(mit.replace(/\s+/g, ''));
        expect(out.length).toBeLessThanOrEqual(mit.length);
    });

    it('joins a hard-wrapped paragraph into one line and drops its indentation', () => {
        expect(reflowLicense('   "License" shall mean the terms\n      and conditions for use.\n\nSecond paragraph\nhere.')).toBe('"License" shall mean the terms and conditions for use.\n\nSecond paragraph here.');
    });

    it('keeps each list item on its own line, with its continuation joined to it', () => {
        expect(reflowLicense('You must:\n(a) give a copy of\n    this License; and\n(b) keep notices.\n1. Definitions.\n- dash item')).toBe('You must:\n(a) give a copy of this License; and\n(b) keep notices.\n1. Definitions.\n- dash item');
    });

    it('keeps an all-caps heading on its own line, joining its own wrapped lines', () => {
        expect(reflowLicense('Intro text\nthat wraps.\nTERMS AND CONDITIONS FOR USE,\nREPRODUCTION, AND DISTRIBUTION\nBody starts\nhere.')).toBe('Intro text that wraps.\nTERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION\nBody starts here.');
    });
});
