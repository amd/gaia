// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MessageBubble, escapeBareNumberLines } from '../MessageBubble';
import { AgentActivity, formatArgsDisplay, formatToolLatency } from '../AgentActivity';
import activityCss from '../AgentActivity.css?raw';
import { isEchoOfFailedTool } from '../../utils/chatStream';
import { PermissionPrompt } from '../PermissionPrompt';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import type { AgentStep, Message } from '../../types';

vi.mock('../../services/api');

const baseMessage: Message = {
    id: 1, session_id: 's', role: 'assistant', content: '',
    created_at: '2026-07-16T00:00:00.000Z', rag_sources: null,
};
const renderContent = (content: string) =>
    render(<MessageBubble message={{ ...baseMessage, content }} />);

describe('a bare number answer', () => {
    it('shows "391." instead of an empty list marker', () => {
        const { container } = renderContent('391.');
        expect(container.querySelector('ol')).toBeNull();
        expect(container.textContent).toContain('391.');
    });

    it('keeps the start of a real ordered list', () => {
        const { container } = renderContent('391. first\n392. second');
        expect(container.querySelector('ol')?.getAttribute('start')).toBe('391');
    });

    it('leaves fenced code alone', () => {
        expect(escapeBareNumberLines('```\n1.\n```')).toBe('```\n1.\n```');
        expect(escapeBareNumberLines('42.')).toBe('42\\.');
    });
});

describe('path chips', () => {
    it('covers a folder path whose last segment has no extension', () => {
        const { container } = renderContent('In C:\\Users\\Kalin\\gaia-ux-sandbox\\notes find it.');
        expect(container.querySelector('.file-path-link')?.textContent).toBe('C:\\Users\\Kalin\\gaia-ux-sandbox\\notes');
    });

    it('still covers a file path and leaves the full stop outside', () => {
        const { container } = renderContent('Saved to C:\\a\\b.txt.');
        expect(container.querySelector('.file-path-link')?.textContent).toBe('C:\\a\\b.txt');
        expect(container.querySelector('.md-p')?.textContent).toBe('Saved to C:\\a\\b.txt.');
    });
});

describe('tool arguments', () => {
    it('does not read a drive letter as a key', () => {
        render(<>{formatArgsDisplay('file_path: C:\\Users\\x.pdf\nsummary_type: detailed')}</>);
        expect(screen.getByText('file_path')).toBeInTheDocument();
        expect(screen.getByText('C:\\Users\\x.pdf')).toBeInTheDocument();
        expect(screen.queryByText('C')).toBeNull();
    });

    it('keeps a multi-line value whole, with its indentation, under its own key', () => {
        const { container } = render(<>{formatArgsDisplay('file_path: fruit.py\ncontent: for i in range(1, 6):\n      print(i)\nmode: w')}</>);
        const rows = [...container.querySelectorAll('.arg-row')];
        expect(rows).toHaveLength(3);
        expect(rows[1].querySelector('.arg-key')?.textContent).toBe('content');
        expect(rows[1].querySelector('.arg-value')?.textContent).toBe('for i in range(1, 6):\n    print(i)');
        expect(rows[2].querySelector('.arg-key')?.textContent).toBe('mode');
    });

    it('shows a key with a multi-line value as a row, not a loose line', () => {
        const { container } = render(<>{formatArgsDisplay('content: a\n    b')}</>);
        expect(container.querySelectorAll('.arg-row')).toHaveLength(1);
        expect(container.querySelector('.arg-value')?.textContent).toBe('a\n  b');
    });

    it('keeps a docker-compose.yml value whole under its own key', () => {
        const { container } = render(<>{formatArgsDisplay(
            "file_path: docker-compose.yml\ncontent: version: '3'\n  services:\n    web:\n      image: x\nmode: w",
        )}</>);
        const rows = [...container.querySelectorAll('.arg-row')];
        expect(rows).toHaveLength(3);
        expect(rows[1].querySelector('.arg-key')?.textContent).toBe('content');
        expect(rows[1].querySelector('.arg-value')?.textContent).toBe("version: '3'\nservices:\n  web:\n    image: x");
        expect(rows[2].querySelector('.arg-key')?.textContent).toBe('mode');
    });

    it('keeps a Python value with else: at column 0 whole under its own key', () => {
        const { container } = render(<>{formatArgsDisplay(
            'file_path: a.py\ncontent: if a:\n      x = 1\n  else:\n      x = 2\nmode: w',
        )}</>);
        const rows = [...container.querySelectorAll('.arg-row')];
        expect(rows).toHaveLength(3);
        expect(rows[1].querySelector('.arg-value')?.textContent).toBe('if a:\n    x = 1\nelse:\n    x = 2');
    });

    it('draws a value with its line breaks and indentation', () => {
        expect(activityCss).toMatch(/\.arg-value\s*{[^}]*white-space:\s*pre-wrap/);
    });

    it('keeps a bare path as one value', () => {
        render(<>{formatArgsDisplay('C:\\a\\b.txt\nC:\\c')}</>);
        expect(screen.getByText('C:\\a\\b.txt')).toBeInTheDocument();
    });
});

describe('tool latency', () => {
    it.each([[47031, '47.0s'], [312.4, '312ms'], [0.2, '<1ms'], [561000, '9m 21s'], [60000, '1m 00s']])('%s ms -> %s', (ms, text) => {
        expect(formatToolLatency(ms)).toBe(text);
    });
});

describe('progress-status rows', () => {
    it('leave a finished turn, which does not save them', () => {
        const steps: AgentStep[] = [
            { id: 1, type: 'tool', label: 'x', tool: 'read_file', active: false, success: true, timestamp: 1 },
            { id: 2, type: 'status', label: 'Model is processing', active: false, timestamp: 2 },
            { id: 3, type: 'tool', label: 'x', tool: 'read_file', active: false, success: true, timestamp: 3 },
        ];
        render(<AgentActivity steps={steps} isActive={false} />);
        expect(screen.queryByText('Model is processing')).toBeNull();
        expect(screen.getByLabelText('2 identical calls')).toBeInTheDocument();
    });
});

describe('a running tool', () => {
    afterEach(() => useChatStore.getState().resetStreaming());

    it('stays running when a status arrives before its result', () => {
        const { addAgentStep } = useChatStore.getState();
        addAgentStep({ id: 1, type: 'tool', label: 'x', tool: 'summarize_document', active: true, timestamp: 1 });
        addAgentStep({ id: 2, type: 'status', label: 'Model is processing', active: true, timestamp: 2 });
        expect(useChatStore.getState().agentSteps[0].active).toBe(true);
    });
});

describe('a recoverable tool error', () => {
    const failed: AgentStep = { id: 1, type: 'tool', label: 'x', tool: 'run_shell_command', active: false, success: false, result: 'boom', timestamp: 1 };

    it('is not shown a second time under the failed tool', () => {
        expect(isEchoOfFailedTool({ type: 'agent_error', content: 'boom', recoverable: true }, [failed])).toBe(true);
    });

    it('still shows a turn-ending error', () => {
        expect(isEchoOfFailedTool({ type: 'agent_error', content: 'boom' }, [failed])).toBe(false);
    });

    it('is not shown twice when the tool raised, before its result lands', () => {
        const running: AgentStep = { id: 1, type: 'tool', label: 'x', tool: 'run_shell_command', active: true, timestamp: 1 };
        expect(isEchoOfFailedTool({ type: 'agent_error', content: 'boom', recoverable: true }, [running])).toBe(true);
    });
});

describe('a run that fails before answering', () => {
    const error = 'Failed to start the query run: Not enough free memory to load Gemma-4-E4B-it-GGUF with a '
        + '32,768-token window: needs about 7.8 GB and only 6.0 GB is free. Close apps that use a lot of memory, '
        + 'then try again. See https://amd-gaia.ai/docs/reference/troubleshooting';
    const errorStep: AgentStep = { id: 1, type: 'error', label: 'Error', detail: error, active: false, success: false, timestamp: 1 };
    const occurrences = (container: HTMLElement) => container.textContent!.split('Not enough free memory').length - 1;

    it('shows its error once, as the answer with its link, marked as an error', () => {
        const { container } = render(<MessageBubble message={{ ...baseMessage, content: error }} agentSteps={[errorStep]} />);
        expect(occurrences(container)).toBe(1);
        expect(container.querySelector('.flow-error')).toBeNull();
        expect(screen.getByRole('link', { name: /amd-gaia\.ai/ })).toBeInTheDocument();
        expect(container.querySelector('.msg-error')).not.toBeNull();
        expect(screen.getByText('Something went wrong')).toBeInTheDocument();
    });

    it('keeps an error the answer does not repeat in the steps', () => {
        const other: AgentStep = { ...errorStep, detail: 'The search tool timed out.' };
        const { container } = render(<MessageBubble message={{ ...baseMessage, content: 'Here is what I found.' }} agentSteps={[other]} />);
        expect(container.querySelector('.flow-error')?.textContent).toContain('The search tool timed out.');
    });

    it('keeps a recoverable error the answer only quotes, and does not mark the answer failed', () => {
        const toolError: AgentStep = { ...errorStep, detail: 'File not found: report.pdf' };
        const content = 'File not found: report.pdf, so I used summary.pdf instead. Here is the summary.';
        const { container } = render(<MessageBubble message={{ ...baseMessage, content }} agentSteps={[toolError]} />);
        expect(container.querySelector('.flow-error')?.textContent).toContain('File not found: report.pdf');
        expect(container.querySelector('.msg-error')).toBeNull();
    });

    it('shows the error in the steps while the turn is still streaming', () => {
        const { container } = render(<MessageBubble message={{ ...baseMessage, id: -1 }} isStreaming agentSteps={[errorStep]} />);
        expect(container.querySelector('.flow-error')?.textContent).toContain('Not enough free memory');
    });
});

describe('the live status while GAIA waits on the user', () => {
    const streaming = (props: { liveStatus?: string | null; awaitingUser?: boolean }) =>
        render(<MessageBubble message={{ ...baseMessage, id: -1 }} isStreaming agentStepsActive {...props} />);

    // The label types out one timer per character, so step the clock rather than jump it.
    const wait = (ms: number) => {
        for (let t = 0; t < ms; t += 100) act(() => { vi.advanceTimersByTime(100); });
    };

    afterEach(() => vi.useRealTimers());

    it('says it is waiting for you and does not time the model', () => {
        vi.useFakeTimers();
        const { container } = streaming({ liveStatus: 'Reading your request', awaitingUser: true });
        wait(10_000);
        const indicator = container.querySelector('.thinking-indicator');
        expect(indicator?.textContent).toContain('Waiting for you');
        expect(indicator?.textContent).not.toContain('Reading your request');
        expect(container.querySelector('.thinking-indicator-elapsed')).toBeNull();
    });

    it('counts seconds while the model works', () => {
        vi.useFakeTimers();
        const { container } = streaming({ liveStatus: 'Reading your request' });
        wait(5_000);
        expect(container.querySelector('.thinking-indicator-elapsed')?.textContent).toMatch(/\d+s/);
    });
});

describe('path access prompt', () => {
    afterEach(() => useNotificationStore.setState({ notifications: [] }));

    it('offers to allow for this chat, matching the question', () => {
        useNotificationStore.getState().addNotification({
            id: 'p', type: 'permission_request', agentId: 'c', sessionId: 'c', agentName: 'GAIA',
            title: 'Let GAIA use this file?', message: 'Allow it for this chat?', timestamp: 1,
            read: false, dismissed: false, priority: 'high', tool: 'allow_path_access',
            toolArgs: { path: 'C:\\a.pdf', kind: 'file' },
        });
        render(<PermissionPrompt sessionId="c" />);
        expect(screen.getByRole('button', { name: 'Allow for this chat' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Allow once' })).toBeNull();
    });
});
