// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import type { AgentStep, Message } from '../../types';
import { automaticSpeech, readsAloudWhenDone } from '../autoReadAloud';

const reply = (over: Partial<Message> = {}): Message => ({
    id: 7,
    session_id: 's',
    role: 'assistant',
    content: 'Here is a short answer. It has two sentences.',
    created_at: '2026-11-05T00:00:00Z',
    rag_sources: null,
    ...over,
});

const errorStep = (detail: string): AgentStep => ({
    id: 1, type: 'error', label: 'Error', detail, active: false, timestamp: 0,
} as AgentStep);

describe('automaticSpeech', () => {
    const controls: AgentStep = {
        id: 1, type: 'tool', label: 'Tool', active: false, timestamp: 0, tool: 'pc_app',
        success: true, detail: JSON.stringify({ operation: 'controls', app: 'Paint' }),
    };
    const request = 'Which shapes are visible in Paint?';
    const labels = '- Line, Curve\n- Oval, Rectangle, Rounded rectangle, Polygon\n- Right arrow, Up arrow, Heart, Lightning';
    const content = '**Shapes group** (10 shapes)\n' + labels + '\n\nSelected: Rectangle.';
    const speak = (text: string) => automaticSpeech(text, [controls], request);

    it('keeps the selection and tells the listener where to find the full inventory', () => {
        expect(speak(content).trimEnd()).toMatch(/^The chat lists 10 shapes, including Line, Curve and Oval\.\s+Selected: Rectangle\.$/);
        expect(speak(content.replace('group** (10 shapes)', '** (read without clicking)\n')))
            .toContain('read without clicking. The chat lists 10 shapes');
    });

    it('preserves short, ambiguous, annotated or mismatched groups', () => {
        for (const raw of [content.replace('10 shapes', '12 shapes'), content.replace('Lightning', 'Lightning selected'),
            content.replace('Heart', 'Heart (disabled)'), content.replace('Shapes', 'Prices'),
            content.replace('10 shapes', '9 shapes').replace(', Lightning', ''), '~~~\n' + content + '\n~~~']) {
            expect(speak(raw)).toBe(raw);
        }
    });

    it('keeps full readings for explicit requests, reattachments and non-inspection turns', () => {
        for (const text of ['', 'Tell me every shape', 'Read the full list', 'Name them all']) {
            expect(automaticSpeech(content, [controls], text)).toBe(content);
        }
        for (const steps of [[], [controls, { ...controls, detail: 'operation: click' }],
            [{ ...controls, success: false }], [{ ...controls, tool: 'read_file' }]]) {
            expect(automaticSpeech(content, steps, request)).toBe(content);
        }
    });
});

describe('readsAloudWhenDone', () => {
    it('reads a finished answer', () => {
        expect(readsAloudWhenDone(reply())).toBe(true);
    });

    it('skips an empty or stopped answer', () => {
        expect(readsAloudWhenDone(reply({ content: '  ' }))).toBe(false);
        expect(readsAloudWhenDone(reply({ stopState: 'stopped' }))).toBe(false);
    });

    it('skips an answer that is only code', () => {
        expect(readsAloudWhenDone(reply({ content: '```python\nprint("hello")\n```' }))).toBe(false);
    });

    it('skips a turn that failed', () => {
        expect(readsAloudWhenDone(reply({ failure: 'model_server_down' }))).toBe(false);
        expect(readsAloudWhenDone(reply({ failed: true }))).toBe(false);
    });

    it('skips an answer that is only the agent error', () => {
        const text = "Agent error: Requested device 'gpu' is not available on this host (detected: []).";
        expect(readsAloudWhenDone(reply({ content: text, agentSteps: [errorStep(text)] }))).toBe(false);
    });

    it('skips an answer that reads as an error', () => {
        expect(readsAloudWhenDone(reply({ content: 'Error: connection refused' }))).toBe(false);
    });

    it('reads an answer that only quotes a tool error', () => {
        const steps = [errorStep('File not found: notes.txt')];
        expect(readsAloudWhenDone(reply({ content: 'I could not find notes.txt, so I searched instead.', agentSteps: steps }))).toBe(true);
    });
});
