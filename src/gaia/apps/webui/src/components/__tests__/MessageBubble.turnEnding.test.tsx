// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A turn that never finished its answer must not be footed "Answered in". */

import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MessageBubble, splitCutOff, turnEnding } from '../MessageBubble';
import { useChatStore } from '../../stores/chatStore';
import type { Message } from '../../types';

const INTERRUPTED = 'This answer was interrupted when GAIA closed. Send again to retry.';

const base: Message = {
    id: 1,
    session_id: 'sess-1',
    role: 'assistant',
    content: 'Ulaanbaatar.',
    created_at: '2026-07-16T00:00:00.000Z',
    rag_sources: null,
};

describe('turnEnding', () => {
    it('counts only the confirmed browser open when stopped during the next approval', () => {
        const open = { id: 7, type: 'tool' as const, tool: 'browser_open', label: 'Using browser_open',
            active: false, timestamp: 100, detail: 'url: https://example.org' };
        const { container } = render(<MessageBubble message={{ ...base, content: '', stopState: 'stopped' }}
            agentSteps={[{ ...open, success: true }, { ...open, id: 8, timestamp: 200 }]} />);
        expect(container.textContent).toMatch(/opened (?:1 )?page/i);
        expect(container.textContent).not.toMatch(/2 times|2 pages/i);
    });

    it('is stopped for a turn the user stopped', () => {
        expect(turnEnding('partial', 'stopped')).toBe('stopped');
    });

    it('is interrupted for a turn closed with a cut-off notice', () => {
        expect(turnEnding(`The first paragraph.\n\n${INTERRUPTED}`, undefined)).toBe('interrupted');
    });

    it('is undefined for an answer', () => {
        expect(turnEnding('Ulaanbaatar.', undefined)).toBeUndefined();
    });
});

describe('MessageBubble footer', () => {
    it('says a stopped turn stopped after its time', () => {
        render(<MessageBubble message={{ ...base, content: 'Cancelled.' }} latencyMs={16_000} />);
        expect(screen.getByRole('button', { name: 'Stopped after 16 s' })).toBeInTheDocument();
        expect(document.body).not.toHaveTextContent('Answered in');
    });

    it('says a turn cut off when GAIA closed was interrupted', () => {
        render(<MessageBubble message={{ ...base, content: INTERRUPTED }} latencyMs={16_000} />);
        expect(screen.getByRole('button', { name: 'Interrupted after 16 s' })).toBeInTheDocument();
    });

    it('says a failed turn failed after its time (#7364)', () => {
        const failed = { ...base, content: 'fireworks.no-such-model isn\'t available on Fireworks AI (HTTP 404).', failed: true };
        render(<MessageBubble message={failed} latencyMs={2_000} />);
        expect(screen.getByRole('button', { name: 'Failed after 2 s' })).toBeInTheDocument();
        expect(document.body).not.toHaveTextContent('Answered in');
    });

    it('says a saved failure failed when its error is the whole answer', () => {
        const content = 'Error: the model server refused the request.';
        render(<MessageBubble message={{ ...base, content, stats: { place: 'via Fireworks AI' } as Message['stats'] }} latencyMs={2_000} />);
        expect(screen.getByRole('button', { name: 'Failed after 2 s via Fireworks AI' })).toBeInTheDocument();
    });

    it('still says an answered turn answered', () => {
        render(<MessageBubble message={base} latencyMs={16_000} />);
        expect(screen.getByRole('button', { name: 'Answered in 16 s' })).toBeInTheDocument();
    });
});

describe('a cut-off turn that ran commands', () => {
    const COMMANDS = 'Before it stopped, it ran these commands, and what they started may still be running:\n\n'
        + '````text\n$ armada code start .\nStarted run u2sr\n```\n````';
    const TOOLS = 'Before it stopped, it had started these tools: run_shell_command.';
    const content = `Starting the hunt.\n\n${COMMANDS}\n\n${TOOLS}\n\n${INTERRUPTED}`;

    it('keeps the commands record out of the answer: its steps show the commands', () => {
        expect(splitCutOff(content)).toEqual({
            body: 'Starting the hunt.', notice: 'msg.cutOff.interrupted', tools: 'run_shell_command', ranCommands: true,
        });
    });

    it('says what the commands started may still be running, and what each button does', () => {
        render(<MessageBubble message={{ ...base, content }} onTryAgain={vi.fn()} onContinue={vi.fn()} />);
        expect(screen.getByRole('note')).toHaveTextContent(
            'What its commands started may still be running. Continue picks up from what it already did, and Try again starts over.',
        );
        expect(document.body).not.toHaveTextContent('armada code start');
    });

    it('leaves out what the buttons do on an older reply that has none', () => {
        render(<MessageBubble message={{ ...base, content }} />);
        expect(screen.getByRole('note')).not.toHaveTextContent('Continue picks up');
        expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    });

    it('offers Continue beside Try again', () => {
        const onContinue = vi.fn();
        render(<MessageBubble message={{ ...base, content }} onTryAgain={vi.fn()} onContinue={onContinue} />);
        fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
        expect(onContinue).toHaveBeenCalledOnce();
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    });

    it('offers no Continue to a turn cut off before it started a tool', () => {
        render(<MessageBubble message={{ ...base, content: `Partial.\n\n${INTERRUPTED}` }} onTryAgain={vi.fn()} onContinue={vi.fn()} />);
        expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    });
});

describe('the server\'s cut-off notice (#6588)', () => {
    const TOOLS = 'Before it stopped, it had started these tools: web_search, write_file.';

    it('splits off the notice and the tools line above it', () => {
        expect(splitCutOff(`Partial.\n\n${TOOLS}\n\n${INTERRUPTED}`)).toEqual({
            body: 'Partial.', notice: 'msg.cutOff.interrupted', tools: 'web_search, write_file', ranCommands: false,
        });
        expect(splitCutOff('A whole answer.')).toBeNull();
    });

    it('maps internal tool IDs to friendly labels in English instead of leaking raw IDs', () => {
        const shellTools = 'Before it stopped, it had started these tools: run_shell_command.';
        render(<MessageBubble message={{ ...base, content: `${shellTools}\n\n${INTERRUPTED}` }} />);
        const note = document.querySelector('.msg-cut-off')!;
        expect(note).toHaveTextContent('Before it stopped, it had started these tools: running command.');
        expect(note).not.toHaveTextContent('run_shell_command');
    });

    it('humanizes native gaiacpp aliases and unknown snake_case tool names', () => {
        const mixed = 'Before it stopped, it had started these tools: bash_execute, custom_sync_tool.';
        render(<MessageBubble message={{ ...base, content: `${mixed}\n\n${INTERRUPTED}` }} />);
        const note = document.querySelector('.msg-cut-off')!;
        expect(note).toHaveTextContent('running command, using custom sync tool');
        expect(note).not.toHaveTextContent('bash_execute');
        expect(note).not.toHaveTextContent('custom_sync_tool');
    });

    it('is shown in the chosen language, keeping the answer so far', () => {
        useChatStore.setState({ locale: 'ar' });
        try {
            render(<MessageBubble message={{ ...base, content: `Partial.\n\n${TOOLS}\n\n${INTERRUPTED}` }} />);
            const note = document.querySelector('.msg-cut-off')!;
            expect(note).toHaveTextContent('انقطعت هذه الإجابة عندما أُغلق GAIA.');
            expect(note).toHaveTextContent('قبل أن تتوقف، كانت قد بدأت تشغيل هذه الأدوات:');
            expect(note).toHaveTextContent('البحث في الويب, كتابة ملف');
            expect(note).not.toHaveTextContent('web_search');
            expect(note).not.toHaveTextContent('write_file');
            expect(screen.getByText('Partial.')).toBeInTheDocument();
            expect(document.body).not.toHaveTextContent('Send again to retry');
        } finally {
            useChatStore.setState({ locale: 'en' });
        }
    });

    it('offers a labelled Try again when asked to', () => {
        const onTryAgain = vi.fn();
        render(<MessageBubble message={{ ...base, content: INTERRUPTED }} onTryAgain={onTryAgain} />);
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(onTryAgain).toHaveBeenCalledTimes(1);
    });
});

describe('actions on a turn stopped before any text', () => {
    it('offers no Read aloud or Copy on the empty answer', () => {
        render(<MessageBubble message={{ ...base, content: 'Cancelled.' }} />);
        expect(screen.queryByRole('button', { name: 'Copy message' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /read aloud/i })).not.toBeInTheDocument();
    });

    it('keeps Copy on a stopped turn that has partial text', () => {
        render(<MessageBubble message={{ ...base, content: 'Paris is', stopState: 'stopped' }} />);
        expect(screen.getByRole('button', { name: 'Copy message' })).toBeInTheDocument();
    });
});
