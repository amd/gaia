// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// cmdReading is cmd.exe's reading of a line, so it describes the Windows
// shell, not where GAIA runs: the same text comes back on every host OS.

import { describe, expect, it } from 'vitest';
import { cmdReading } from '../shownText';

describe('cmdReading', () => {
    it('drops carets outside double quotes, as cmd.exe does', () => {
        expect(cmdReading('de^l plain.txt')).toBe('del plain.txt');
        expect(cmdReading('echo a ^& b')).toBe('echo a & b');
        expect(cmdReading('^"quoted^"')).toBe('"quoted"');
    });

    it('keeps carets inside double quotes', () => {
        expect(cmdReading('echo "a ^& b"')).toBe('echo "a ^& b"');
    });

    it('drops a trailing caret, which escapes nothing left on the line', () => {
        expect(cmdReading('echo done^')).toBe('echo done');
    });

    it('reads every line of a multi-line command', () => {
        expect(cmdReading('echo ok\r\nde^l x')).toBe('echo ok\r\ndel x');
    });

    it('leaves an ordinary command alone', () => {
        expect(cmdReading('git status')).toBe('git status');
    });

    it('unescapes a caret that escapes a caret', () => {
        expect(cmdReading('echo ^^')).toBe('echo ^');
    });
});
