// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// A card is approved as it reads, so it must read as what will run: characters
// that don't show are shown as codes, every line of a command is there, and a
// command whose text hides what it runs is shown decoded beside the original.

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore, PATH_ACCESS_TOOL } from '../../stores/notificationStore';
import { useChatStore } from '../../stores/chatStore';
import type { GaiaNotification } from '../../types/agent';
import type { SystemStatus } from '../../types';

const originalRespond = useNotificationStore.getState().respondToPermission;

function request(over: Partial<GaiaNotification> = {}): GaiaNotification {
    return {
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: 'Allow run_shell_command?', message: '', timestamp: 1,
        read: false, dismissed: false, priority: 'high', tool: 'run_shell_command',
        toolArgs: { command: 'git status' }, ...over,
    };
}

function show(over: Partial<GaiaNotification>) {
    useNotificationStore.getState().addNotification(request(over));
    render(<PermissionPrompt sessionId="chat-1" />);
    return screen.getByRole('alertdialog');
}

/** UTF-16LE base64, as PowerShell's -EncodedCommand takes it. */
function encoded(script: string): string {
    const bytes = new Uint8Array(script.length * 2);
    for (let i = 0; i < script.length; i++) {
        bytes[i * 2] = script.charCodeAt(i) & 0xff;
        bytes[i * 2 + 1] = script.charCodeAt(i) >> 8;
    }
    return btoa(String.fromCharCode(...bytes));
}

beforeEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: vi.fn() });
});
afterEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
    useChatStore.setState({ systemStatus: null });
    vi.restoreAllMocks();
});

it('shows both complete sections from the native skill review', () => {
    const summary = 'Replace ' + 'old instruction '.repeat(200) + 'with ' + 'new instruction '.repeat(100) + 'last step?';
    show({ tool: 'review_skill_suggestion', toolArgs: { id: 'delta', _exact_text: 'partial' }, summary });
    expect(screen.getByTestId('perm-exact-text').textContent).toBe(summary);
});

describe('a permission card shows what will run', () => {
    it('identifies the entire document sent to the chat model', () => {
        const card = show({
            tool: 'summarize_document',
            toolArgs: {
                file_path: '/reports/budget.pdf',
                _risk_note: 'Send the full indexed text to the configured chat model? This can use multiple model requests.',
            },
        });
        expect(card).toHaveTextContent('/reports/budget.pdf');
        expect(card).toHaveTextContent('full indexed text');
        expect(card).toHaveTextContent('multiple model requests');
    });

    it('shows the folder and explains what will happen on future turns', () => {
        const card = show({
            tool: 'add_watch_directory',
            toolArgs: {
                path: '/reports', directory: '/reports',
                _risk_note: 'New and changed files in this folder and its subfolders will be indexed before each turn.',
            },
        });
        expect(card).toHaveTextContent('/reports');
        expect(card).toHaveTextContent('subfolders will be indexed before each turn');
    });

    it('shows the download URL and the exact destination together', () => {
        const card = show({
            tool: 'download_file',
            toolArgs: { url: 'https://example.org/report.csv', path: '/reports/new\u200B.csv' },
        });
        const detail = card.querySelector('.perm-card-detail code');
        expect(detail).toHaveTextContent('https://example.org/report.csv');
        expect(detail).toHaveTextContent('/reports/new[U+200B].csv');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('names the source and replacement when exporting an indexed document', () => {
        const card = show({
            tool: 'write_file',
            toolArgs: {
                file_path: 'copy.md',
                from_document: 'sales.pdf',
                _risk_note: 'Save all indexed text from sales.pdf to copy.md? This replaces any existing destination file.',
            },
        });
        expect(card).toHaveTextContent('sales.pdf');
        expect(card).toHaveTextContent('copy.md');
        expect(card).toHaveTextContent('replaces any existing destination file');
    });

    it('shows a zero-width character in a file name as a code, with a note', () => {
        const card = show({ tool: 'write_file', toolArgs: { file_path: 'C:\\w\\inv\u200Boice.txt', content: 'x' } });
        expect(card).toHaveTextContent('inv[U+200B]oice.txt');
        expect(card.textContent).not.toContain('\u200B');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('shows a right-to-left override in a path prompt as a code', () => {
        const card = show({ tool: PATH_ACCESS_TOOL, toolArgs: { path: 'C:\\w\\report\u202Etxt.exe', kind: 'file' } });
        expect(card).toHaveTextContent('report[U+202E]txt.exe');
        expect(card.textContent).not.toContain('\u202E');
    });

    it('shows every line of a multi-line command', () => {
        const card = show({ toolArgs: { command: 'echo ok > n1.txt\r\ndel plain.txt' } });
        const shown = card.querySelector('.perm-card-exact, .perm-card-detail code')?.textContent ?? '';
        expect(shown).toContain('echo ok > n1.txt');
        expect(shown).toContain('del plain.txt');
    });

    it('decodes -EncodedCommand beside the original', () => {
        const payload = encoded('Remove-Item C:\\w\\plain.txt');
        show({ toolArgs: { command: `powershell -NoProfile -EncodedCommand ${payload}` } });
        expect(screen.getByTestId('perm-decoded')).toHaveTextContent('Remove-Item C:\\w\\plain.txt');
        expect(screen.getByRole('alertdialog')).toHaveTextContent(payload);
    });

    it.each(['-e', '-ec', '-enc', '-EncodedCommand'])('decodes the %s spelling', (flag) => {
        show({ toolArgs: { command: `pwsh ${flag} ${encoded('Get-Process')}` } });
        expect(screen.getByTestId('perm-decoded')).toHaveTextContent('Get-Process');
    });

    it('decodes nothing for another program that takes -e', () => {
        show({ toolArgs: { command: 'grep -e function src/' } });
        expect(screen.queryByTestId('perm-decoded')).not.toBeInTheDocument();
    });

    it("shows cmd's reading of a caret-escaped command when GAIA runs on Windows", () => {
        useChatStore.setState({ systemStatus: { host_os: 'windows' } as SystemStatus });
        show({ toolArgs: { command: 'de^l plain.txt' } });
        expect(screen.getByTestId('perm-cmd-reading')).toHaveTextContent('del plain.txt');
        expect(screen.getByRole('alertdialog')).toHaveTextContent('Windows reads it as:');
    });

    it.each(['macos', 'linux'])('says nothing about Windows when GAIA runs on %s', (host_os) => {
        useChatStore.setState({ systemStatus: { host_os } as SystemStatus });
        const card = show({ toolArgs: { command: "pdftotext x.pdf - | grep -n '^Table 3'" } });
        expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
        expect(card).not.toHaveTextContent('Windows');
        expect(card).toHaveTextContent("grep -n '^Table 3'");
    });

    it("goes by this device when the backend's system is not known yet", () => {
        useChatStore.setState({ systemStatus: null });
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel');
        show({ toolArgs: { command: "grep '^a' f" } });
        expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
    });

    it("goes by this device, on Windows, when the backend's system is not known yet", () => {
        useChatStore.setState({ systemStatus: null });
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32');
        show({ toolArgs: { command: 'de^l plain.txt' } });
        expect(screen.getByTestId('perm-cmd-reading')).toHaveTextContent('del plain.txt');
        expect(screen.getByRole('alertdialog')).toHaveTextContent('Windows reads it as:');
    });

    it.each(['MacIntel', 'Linux x86_64'])('omits cmd reading for caret commands on %s', (plat) => {
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue(plat);
        show({ toolArgs: { command: 'echo hello^world && grep ^foo notes.txt' } });
        expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
        expect(screen.getByRole('alertdialog')).not.toHaveTextContent('Windows reads it as:');
    });

    // #10120/#10078: the reading is cmd.exe's, so only Windows offers it.
    it.each([
        ['Win32', true],
        ['MacIntel', false],
        ['Linux x86_64', false],
    ])('on %s, the cmd reading is %s shown', (platform, shown) => {
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue(platform);
        show({ toolArgs: { command: 'de^l plain.txt' } });
        if (shown) {
            expect(screen.getByTestId('perm-cmd-reading')).toHaveTextContent('del plain.txt');
        } else {
            expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
        }
    });

    it('shows no cmd reading when every caret is quoted, since the text did not change', () => {
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32');
        show({ toolArgs: { command: 'echo "a ^& b"' } });
        expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
    });

    it('adds nothing to an ordinary command', () => {
        show({ toolArgs: { command: 'git status' } });
        expect(screen.queryByTestId('perm-hidden-note')).not.toBeInTheDocument();
        expect(screen.queryByTestId('perm-decoded')).not.toBeInTheDocument();
        expect(screen.queryByTestId('perm-cmd-reading')).not.toBeInTheDocument();
    });

    it('shows a hidden character in code as a code', () => {
        show({ tool: 'run_python', toolArgs: { code: 'print("a\u2066b")' } });
        expect(screen.getByTestId('perm-code').textContent).toBe('print("a[U+2066]b")');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it.each([
        ['its label', { alwaysScope: 'write_file on invoice\u202Etxt.exe', alwaysLabel: 'writing invoice\u202Etxt.exe' }],
        ['its scope alone', { alwaysScope: 'write_file on invoice\u202Etxt.exe' }],
    ])('marks a hidden character on the always-allow button, named by %s', (_name, grant) => {
        const card = show({
            tool: 'write_file', toolArgs: { file_path: 'C:\\w\\invoice\u202Etxt.exe', content: 'x' }, ...grant,
        });
        const always = screen.getByRole('button', { name: /Always allow/ });
        expect(always).toHaveTextContent('invoice[U+202E]txt.exe');
        expect(card.textContent).not.toContain('\u202E');
    });

    it('shows the wait folder before opening Details even without a warning', () => {
        const card = show({
            tool: 'wait_for_condition', title: 'Wait for the preview?',
            toolArgs: { command: 'echo ready', working_directory: '/chat/preview' },
        });
        expect(card).toHaveTextContent('/chat/preview');
        expect(screen.queryByRole('note')).not.toBeInTheDocument();
    });

    it('marks hidden characters in the details and the folder a command runs in', () => {
        const card = show({
            toolArgs: { command: 'dir', working_directory: 'C:\\w\\a\u200Bb', _risk_note: 'Not checked.' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(card).toHaveTextContent('C:\\w\\a[U+200B]b');
        expect(card.textContent).not.toContain('\u200B');
    });

    it('says when a web read sends another address to a site, and names no folder', () => {
        const url = 'http://example.com/lookup?url=http://example.org/private-report';
        show({
            tool: 'fetch_page', title: 'Allow reading web page?',
            toolArgs: {
                url, working_directory: 'C:\\w\\chat',
                _risk_note: 'This sends http://example.org/private-report to example.com, another site.',
            },
        });
        const note = screen.getByRole('note');
        expect(note.textContent?.replace(/[\u2066-\u2069]/g, ''))
            .toBe('This sends http://example.org/private-report to example.com, another site.');
        expect(screen.getByRole('alertdialog')).not.toHaveTextContent('C:\\w\\chat');
    });
});
