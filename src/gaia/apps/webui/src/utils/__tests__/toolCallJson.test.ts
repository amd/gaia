// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The cases live in tests/fixtures/webui/tool_call_json_filter.json, which
 * tests/unit/test_webui_constant_drift.py runs against the backend's pattern.
 */

import { describe, expect, it } from 'vitest';
import fixture from '../../../../../../../tests/fixtures/webui/tool_call_json_filter.json';
import { cleanToolCallContent } from '../../components/MessageBubble';
import { stripToolCallJson } from '../toolCallJson';

const byName = new Map(fixture.cases.map((c) => [c.name, c]));

function shared(name: string) {
    const found = byName.get(name);
    if (!found) throw new Error(`no fixture case named "${name}"`);
    return found;
}

describe('stripToolCallJson', () => {
    it.each(fixture.cases)('$name', ({ input, expected }) => {
        expect(stripToolCallJson(input)).toBe(expected);
    });

    it.each([
        'flat arguments',
        'arguments nested two levels',
        'arguments nested three levels',
    ])('strips a call with %s', (name) => {
        const { input, expected } = shared(name);
        expect(expected).not.toContain('tool_args');
        expect(stripToolCallJson(input)).toBe(expected);
    });

    it('keeps a JSON object that is not a tool call', () => {
        const { input } = shared('a JSON object that is not a tool call');
        expect(stripToolCallJson(input)).toBe(input);
    });

    it('gives the same answer on a second pass over the same text', () => {
        const { input, expected } = shared('arguments nested two levels');
        expect(stripToolCallJson(input)).toBe(expected);
        expect(stripToolCallJson(input)).toBe(expected);
    });

    it.each([
        ['one long unclosed argument', `{"tool": "t", "tool_args": {${'a'.repeat(200_000)}`],
        ['braces that never close', `{"tool": "t", "tool_args": {${'{"a": '.repeat(50_000)}`],
        ['unclosed objects two deep, repeated', `{"tool": "t", "tool_args": {${'{"a": {"b": 1} '.repeat(50_000)}`],
        ['many unclosed calls', '{"tool": "t", "tool_args": {"a": {'.repeat(20_000)],
    ])('finishes fast on %s', (_label, input) => {
        const started = performance.now();
        expect(stripToolCallJson(input)).toBe(input);
        expect(performance.now() - started).toBeLessThan(1000);
    });
});

describe('a rendered message', () => {
    it('shows no leftover brace from a call with nested arguments', () => {
        const { input } = shared('arguments nested three levels');
        expect(cleanToolCallContent(input)).toBe('Before after');
    });
});
