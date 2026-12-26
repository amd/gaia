// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A permission card asks in the user's words: "Run this Python script?", a folder by its name. */

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt, shortScope } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';
import { translator } from '../../i18n/translator';
import type { GaiaNotification } from '../../types/agent';

const originalRespond = useNotificationStore.getState().respondToPermission;

function show(over: Partial<GaiaNotification>) {
    useNotificationStore.getState().addNotification({
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: '', message: '', timestamp: 1, read: false, dismissed: false,
        priority: 'high', tool: 'run_python', toolArgs: { code: 'print(1)' }, ...over,
    });
    render(<PermissionPrompt sessionId="chat-1" />);
}

beforeEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: vi.fn().mockResolvedValue(undefined) });
});
afterEach(() => {
    localStorage.clear();
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('plain permission wording', () => {
    it.each([
        ['run_python', 'running python', 'Run this Python script?'],
        ['execute_python_file', 'running python file', 'Run this Python file?'],
        ['run_shell_command', 'running a shell command', 'Run this command?'],
    ])('asks about %s without the tool name', (tool, toolLabel, heading) => {
        show({ tool, toolLabel, toolArgs: { code: 'x', command: 'x', file_path: 'x.py' } });

        expect(screen.getByRole('heading')).toHaveTextContent(heading);
    });

    it('names a folder grant by the folder, with the full path on hover', () => {
        const label = 'changing files in C:\\gtest\\h18-i2\\Documents\\uxa';
        show({ tool: 'write_file', toolLabel: 'writing file', toolArgs: { file_path: 'a.md', content: 'x' }, alwaysScope: label, alwaysLabel: label });

        const always = screen.getByRole('button', { name: 'Always allow changing files in uxa in this chat' });
        expect(always).toHaveAttribute('title', label);
    });

    it('says "this exact command" for a multi-line one, with the whole command on hover', () => {
        const command = "python3 - <<'EOF'\nprint(1)\nEOF";
        show({
            tool: 'run_shell_command', toolLabel: 'running a shell command', toolArgs: { command },
            alwaysScope: `bash_execute:exact:${command}`,
        });

        const always = screen.getByRole('button', { name: /Always allow running/ });
        expect(always).toHaveTextContent(/^Always allow running this exact command in this chat$/);
        expect(always.getAttribute('title')).toContain('print(1)');
        expect(screen.getByRole('alertdialog')).toHaveTextContent('print(1)');
        for (const name of ['Allow once', 'Deny', 'Details']) expect(screen.getByRole('button', { name })).toBeInTheDocument();
        fireEvent.click(screen.getByTestId('perm-everywhere'));
        expect(always).toHaveTextContent(/^Always allow running this exact command in every chat$/);
    });

    it('never says "this exact command" for a grant that is not the command shown', () => {
        const command = 'cd repo\ngit status';
        show({
            tool: 'run_shell_command', toolLabel: 'running a shell command', toolArgs: { command },
            alwaysScope: 'bash_execute:exact:cd repo\ngit push',
        });
        expect(screen.getByTestId('perm-always')).toHaveTextContent('git push');
        cleanup();
        useNotificationStore.setState({ notifications: [] });
        show({
            tool: 'run_shell_command', toolLabel: 'running a shell command', toolArgs: { command },
            alwaysScope: 'bash_execute:cmd:git',
        });
        expect(screen.getByTestId('perm-always')).toHaveTextContent('Always allow running git commands in this chat');
    });

    it.each([
        ['de', 'In diesem Chat immer erlauben: genau diesen Befehl ausführen'],
        ['es-419', 'Permitir siempre ejecutar exactamente este comando en este chat'],
        ['pt-BR', 'Sempre permitir executar exatamente este comando nesta conversa'],
        ['ar', 'السماح دائمًا بـ تشغيل هذا الأمر بعينه في هذه المحادثة'],
    ] as const)('says it in %s', (locale, label) => {
        const t = translator(locale);
        const said = t.bare('prompt.alwaysAllow', { scope: t.bare('prompt.always.exactCommand') });
        expect(said.replace(/[\u2066-\u2069]/g, '')).toBe(label);
    });

    it('still codes a hidden character inside a command on the always button', () => {
        show({
            tool: 'run_shell_command', toolLabel: 'running a shell command', toolArgs: { command: 'ls' },
            alwaysScope: 'bash_execute:exact:ls\u200Bx',
        });

        expect(screen.getByRole('button', { name: /Always allow running/ }).textContent).toContain('[U+200B]');
    });

    it("keeps the path in the Python agent's command grant", () => {
        show({ tool: 'run_shell_command', toolArgs: { command: 'cat /etc/hosts' }, alwaysScope: 'cat /etc/hosts' });

        expect(screen.getByRole('button', { name: 'Always allow cat /etc/hosts in this chat' })).toBeInTheDocument();
    });
});

describe('shortScope', () => {
    it.each([
        ['changing files in C:\\Users\\me\\OneDrive - AMD\\uxa', 'changing files in uxa'],
        ['changing files in /home/u/notes', 'changing files in notes'],
        ['تغيير الملفات في \u2068C:\\Users\\me\\uxa\u2069', 'تغيير الملفات في \u2068uxa\u2069'],
        ['git status', 'git status'],
        ['pytest (runs the test code it finds)', 'pytest (runs the test code it finds)'],
        ['Python snippets', 'Python snippets'],
    ])('%s -> %s', (scope, short) => {
        expect(shortScope(scope)).toBe(short);
    });

    // A command keeps every word: dropping the middle of one changes what the button offers.
    it.each([
        'Run `mkdir /Users/me/desk/q && rm -rf /Users/me/desk/made3`',
        'Run `mkdir /w/in && touch /w/x.txt`',
        'Run `cp /a/x /b/y`',
        'Run `rm -rf /Users/me/proj/build`',
        'Run `cat /etc/hosts | head -1`',
        'Run `echo hi > /w/out.txt`',
        'Run `C:\\tools\\x.exe /s C:\\data`',
    ])('leaves the command %s whole', (scope) => {
        expect(shortScope(scope)).toBe(scope);
    });

    it('cuts a long command with a visible ellipsis and keeps both ends', () => {
        const scope = 'Run `mkdir /Users/me/a/very/long/path/to/some/folder/made1/q && rm -rf /Users/me/a/very/long/path/made3`';
        const short = shortScope(scope);
        expect(short).toContain(' … ');
        expect(short.startsWith('Run `mkdir /Users/me/')).toBe(true);
        expect(short.endsWith('/path/made3`')).toBe(true);
        expect(short.length).toBeLessThan(scope.length);
    });
});

describe('the Always allow button for a chained command', () => {
    it('names the whole command, never one word of it', () => {
        const command = 'mkdir /Users/me/desk/q && rm -rf /Users/me/desk/made3';
        show({
            tool: 'run_shell_command', toolLabel: 'running a command', toolArgs: { command },
            alwaysScope: `bash_execute:exact:${command}`, alwaysLabel: `Run \`${command}\``,
        });
        const always = screen.getByRole('button', { name: /^Always allow/ });
        expect(always.textContent).toContain('rm -rf /Users/me/desk/made3');
        expect(always.textContent).not.toMatch(/Run `mkdir made3`/);
    });
});
