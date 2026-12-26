// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A stopped answer reloaded from the server still says it was stopped (#6537). */

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { fromApiMessages } from '../chatStream';
import { MessageBubble } from '../../components/MessageBubble';

const row = (extra: Record<string, unknown> = {}) => ({
    id: 7, session_id: 's', role: 'assistant', content: 'Fold it twice, then sand it by hand. G',
    created_at: '2026-11-03T00:00:00Z', rag_sources: null, ...extra,
});

describe('fromApiMessages', () => {
    it('marks a reply the server saved as stopped', () => {
        expect(fromApiMessages([row({ stopped: true })])[0].stopState).toBe('stopped');
    });

    it('keeps the named cause of a failed reply reloaded from the server', () => {
        const [message] = fromApiMessages([row({
            failed: true, failure: 'model_server_down',
            content: "The local model server at 127.0.0.1:13305 isn't answering. Start the model server, then send the message again.",
        })]);
        expect(message.failed).toBe(true);
        expect(message.failure).toBe('model_server_down');
        expect(message.content).toContain('127.0.0.1:13305');
    });

    it('keeps whether a failed reply can be retried', () => {
        expect(fromApiMessages([row({ failed: true, retryable: false })])[0].retryable).toBe(false);
        expect(fromApiMessages([row({ failed: true, retryable: true })])[0].retryable).toBe(true);
        expect(fromApiMessages([row({ failed: true })])[0].retryable).toBeUndefined();
    });

    it('leaves a finished reply unmarked', () => {
        expect(fromApiMessages([row({ stopped: false })])[0].stopState).toBeUndefined();
        expect(fromApiMessages([row()])[0].stopState).toBeUndefined();
    });

    it('shows the Stopped chip and footer after a reload, not "Answered in"', () => {
        const [message] = fromApiMessages([row({ stopped: true })]);
        render(<MessageBubble message={message} latencyMs={8_000} />);
        expect(screen.getByRole('note')).toHaveTextContent('Stopped');
        expect(screen.getByRole('button', { name: 'Stopped after 8 s' })).toBeInTheDocument();
        expect(document.body).not.toHaveTextContent('Answered in');
    });

    it("reads a saved command's whole text, output and exit code back under the view's names", () => {
        const command = `cd /work && ${'python3 -m pytest tests/test_x.py -x && '.repeat(8)}echo done`;
        const [message] = fromApiMessages([row({ agent_steps: [{
            id: 1, type: 'tool', label: 'Using run_shell_command', tool: 'run_shell_command',
            detail: `command: ${command.slice(0, 150)}...`, result: 'line 0', success: true,
            commandOutput: {
                command, stdout: 'line 0\nline 1\n', stderr: '', return_code: 0, cwd: '/work',
                duration_seconds: 1.5, truncated: false,
            },
        }] })]);
        expect(message.agentSteps?.[0].commandOutput).toEqual({
            command, stdout: 'line 0\nline 1\n', stderr: '', returnCode: 0, cwd: '/work',
            durationSeconds: 1.5, truncated: false, expectedExit: undefined,
        });
    });

    it('keeps a structured warning key and params on saved steps', () => {
        const [message] = fromApiMessages([row({ agent_steps: [{
            id: 1, type: 'status', label: 'Memory is unavailable this session', success: false,
            key: 'chat.memoryNotPulledRetry',
            params: { model: 'embed-model', detailSuffix: '', url: 'https://amd-gaia.ai/docs/reference/troubleshooting' },
        }] })]);
        expect(message.agentSteps?.[0].key).toBe('chat.memoryNotPulledRetry');
        expect(message.agentSteps?.[0].params).toEqual({
            model: 'embed-model', detailSuffix: '',
            url: 'https://amd-gaia.ai/docs/reference/troubleshooting',
        });
    });

    it("keeps a saved step's timestamps and latency so a reopened chat can time it", () => {
        const [message] = fromApiMessages([row({ agent_steps: [
            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Looking it up.', timestamp: 10_000 },
            { id: 2, type: 'tool', label: 'Using slow_lookup', tool: 'slow_lookup', timestamp: 12_500, latencyMs: 355 },
        ] })]);
        expect(message.agentSteps?.map((s) => [s.timestamp, s.latencyMs])).toEqual([
            [10_000, undefined],
            [12_500, 355],
        ]);
    });

    it('leaves a command step that is already under those names alone', () => {
        const commandOutput = { command: 'ls', stdout: 'a\n', stderr: '', returnCode: 2 };
        const [message] = fromApiMessages([row({ agentSteps: [{ id: 1, type: 'tool', label: 'x', commandOutput }] })]);
        expect(message.agentSteps?.[0].commandOutput).toEqual(commandOutput);
    });
});
