// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore, PATH_ACCESS_TOOL, permissionPromptText } from '../../stores/notificationStore';
import { translator } from '../../i18n/useT';
import { enMessages } from '../../i18n/locales/en';
import { useChatStore } from '../../stores/chatStore';
import type { GaiaNotification } from '../../types/agent';
import parity from './fixtures/approval-text-parity.json';

/** The approved email's header, as label and value pairs. */
function facts(): string[][] {
    const items = [...screen.getByTestId('perm-mail-header').children].map((el) => el.textContent ?? '');
    return items.reduce<string[][]>((rows, text, i) => (i % 2 === 0 ? [...rows, [text]] : (rows[rows.length - 1].push(text), rows)), []);
}

const originalRespond = useNotificationStore.getState().respondToPermission;
const respond = vi.fn();

function request(over: Partial<GaiaNotification> = {}): GaiaNotification {
    return {
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: 'Allow run_shell_command?', message: '', timestamp: 1,
        read: false, dismissed: false, priority: 'high', tool: 'run_shell_command',
        toolArgs: { command: 'git status' }, ...over,
    };
}

beforeEach(() => {
    respond.mockReset().mockResolvedValue(undefined);
    useNotificationStore.setState({ notifications: [], respondToPermission: respond });
});
afterEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('PermissionPrompt', () => {
    it('names the site a browser pane read would show the model', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'browser_snapshot', toolLabel: 'running browser snapshot',
            toolArgs: { _site: 'https://example.org' },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog')).toHaveTextContent('https://example.org');
    });

    it.each([
        ['from the args', 'send_now', { _exact_text: 'To: a@b.co\nSubject: Hi\n\nFull body' }, ''],
        ['from a relayed summary', 'send_now', {}, 'To: a@b.co\nSubject: Hi\n\nFull body'],
        ['from the skill, by its args', 'send-email/send_now', { _exact_text: 'To: a@b.co\nSubject: Hi\n\nFull body' }, ''],
        ['from the skill, relayed', 'send-email/send_now', {}, 'To: a@b.co\nSubject: Hi\n\nFull body'],
    ])('shows an email whole, %s, with no way to approve a shortened one', (_name, tool, toolArgs, summary) => {
        useNotificationStore.getState().addNotification(request({ tool, toolArgs, summary }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(facts()).toEqual([['To', 'a@b.co'], ['Subject', 'Hi']]);
        expect(screen.getByTestId('perm-exact-text').textContent).toBe('Full body');
        expect(screen.queryByRole('button', { name: /Show all/ })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /always/i })).not.toBeInTheDocument();
    });

    it('names the sending account on its own row, left to right', () => {
        const text = 'From: jane.work@example.com\nTo: priya@example.com\nCc: sam@example.com\nSubject: Deck\n\nAttached.';
        useNotificationStore.getState().addNotification(request({ tool: 'send_now', toolArgs: { _exact_text: text } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(facts()).toEqual([['From', 'jane.work@example.com'], ['To', 'priya@example.com'], ['Cc', 'sam@example.com'], ['Subject', 'Deck']]);
        const from = screen.getByTestId('perm-mail-header').querySelector('.perm-mail-from bdi');
        expect(from).toHaveAttribute('dir', 'ltr');
        expect(screen.getByTestId('perm-exact-text').textContent).toBe('Attached.');
    });

    it('keeps a note above the header, and shows text it cannot read as a header whole', () => {
        useNotificationStore.getState().addNotification(request({ tool: 'send_now', toolArgs: { _exact_text: 'Hidden characters shown.\n\nTo: a@b.co\nSubject: Hi\n\nBody' } }));
        const { unmount } = render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByText('Hidden characters shown.')).toBeInTheDocument();
        expect(facts()).toEqual([['To', 'a@b.co'], ['Subject', 'Hi']]);
        unmount();
        useNotificationStore.setState({ notifications: [] });
        useNotificationStore.getState().addNotification(request({ tool: 'send_now', toolArgs: { _exact_text: 'To: a@b.co\nX-Odd: 1\n\nBody' } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-mail-header')).not.toBeInTheDocument();
        expect(screen.getByTestId('perm-exact-text').textContent).toBe('To: a@b.co\nX-Odd: 1\n\nBody');
    });

    it('reads the header behind two notes, and keeps both notes', () => {
        const text = 'Hidden characters shown.\n\nAttachments were too large.\n\nFrom: jane@example.com\nTo: a@b.co\nSubject: Hi\n\nBody';
        useNotificationStore.getState().addNotification(request({ tool: 'send_now', toolArgs: { _exact_text: text } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(facts()).toEqual([['From', 'jane@example.com'], ['To', 'a@b.co'], ['Subject', 'Hi']]);
        expect(screen.getByText(/Hidden characters shown\.\s+Attachments were too large\./)).toBeInTheDocument();
        expect(screen.getByTestId('perm-exact-text').textContent).toBe('Body');
    });

    it('shows notes with no header after them whole', () => {
        const text = 'First note.\n\nSecond note.\n\nJust a body, no header.';
        useNotificationStore.getState().addNotification(request({ tool: 'send_now', toolArgs: { _exact_text: text } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-mail-header')).not.toBeInTheDocument();
        expect(screen.getByTestId('perm-exact-text').textContent).toBe(text);
    });

    it.each(['update_draft', 'send-email/update_draft'])('shows a relayed draft edit whole (%s)', (tool) => {
        useNotificationStore.getState().addNotification(request({ tool, toolArgs: {}, summary: 'Save this draft as:\n\nNew words' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-exact-text').textContent).toBe('Save this draft as:\n\nNew words');
    });

    it('shows a folder path with several spaces exactly as written', () => {
        const path = 'C:\\gtest\\docs8\\OneDrive - AMD\\_drafts\\plan.md';
        useNotificationStore.getState().addNotification(request({
            tool: 'allow_path_access', title: 'Let GAIA use this file?',
            message: `GAIA wants to use the file ${path}. Allow it for this chat?`,
            toolArgs: { path },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog').querySelector('.perm-card-detail code')?.textContent).toContain(path);
    });

    it('keeps the double spaces in a path it shows', () => {
        const path = 'C:\\gtest\\run-rc11\\fx\\Team Docs  -  AMD Shared\\budget.txt';
        useNotificationStore.getState().addNotification(request({
            tool: PATH_ACCESS_TOOL, toolArgs: { path, kind: 'file' },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const card = screen.getByRole('alertdialog');
        const shown = [...card.querySelectorAll('code, bdi[dir="ltr"]')].filter((el) => el.textContent === path);
        expect(shown.length).toBeGreaterThan(0);
        for (const el of shown) expect(getComputedStyle(el).whiteSpace).toBe('pre-wrap');
    });

    it('shows short code whole, with no expand control', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'run_python', toolArgs: { code: 'print(1)\nprint(2)' },
            summary: 'print(1)\nprint(2)',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-code').textContent).toBe('print(1)\nprint(2)');
        expect(screen.queryByRole('button', { name: /Show all/ })).not.toBeInTheDocument();
    });

    it.each(['run_python', 'execute_python_file'])('says what a %s card cannot vouch for', (tool) => {
        const toolArgs = tool === 'run_python' ? { code: 'print(1)' } : { file_path: 'C:\\p\\job.py' };
        useNotificationStore.getState().addNotification(request({ tool, toolArgs }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-code-risk')).toHaveTextContent(
            "Can run any code with your permissions. GAIA checks the code's text, not what it does when it runs.",
        );
    });

    it('shows no code note on a shell card, which carries its own', () => {
        useNotificationStore.getState().addNotification(request({ toolArgs: { command: 'git status' } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-code-risk')).not.toBeInTheDocument();
    });

    it('collapses long code and shows every line on "Show all"', () => {
        const code = Array.from({ length: 30 }, (_, i) => `line_${i + 1} = ${i + 1}`).join('\n');
        useNotificationStore.getState().addNotification(request({
            tool: 'run_python', toolArgs: { code },
            // What a relayed agent's summary looks like: the middle elided.
            summary: 'line_1 = 1\n…[18 more lines]…\nline_30 = 30',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const block = screen.getByTestId('perm-code');
        expect(block.textContent).toContain('line_12 = 12');
        expect(block.textContent).not.toContain('line_13 = 13');
        // The code block replaces the shortened summary rather than repeating it.
        expect(screen.getByRole('alertdialog')).not.toHaveTextContent('more lines');
        fireEvent.click(screen.getByRole('button', { name: 'Show all 30 lines' }));
        expect(screen.getByTestId('perm-code').textContent).toBe(code);
        expect(screen.getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true');
    });

    it('splits a relayed command summary with no args into the command and its risk note', () => {
        useNotificationStore.getState().addNotification(request({
            toolArgs: undefined,
            summary: 'powershell -Command "Get-ChildItem"\nCan run any code, with your permissions.',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.querySelector('.perm-card-exact')?.textContent).toBe('powershell -Command "Get-ChildItem"');
        expect(screen.getByRole('note')).toHaveTextContent('Can run any code, with your permissions.');
    });

    it("keeps a relayed command's folder, extras and note apart, as the server sends them", () => {
        useNotificationStore.getState().addNotification(request({
            toolArgs: undefined,
            summary: 'Get-ChildItem\nin C:\\Users\\me\n(timeout=30)\nCan run any code, with your permissions.',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.querySelector('.perm-card-exact')?.textContent).toBe('Get-ChildItem');
        expect(screen.getByRole('note').textContent).toBe('Can run any code, with your permissions.');
        expect(screen.getByText('C:\\Users\\me').tagName).toBe('CODE');
        expect(screen.getByText('(timeout=30)')).toBeInTheDocument();
    });

    it('keeps a multi-line relayed command whole in the code block', () => {
        useNotificationStore.getState().addNotification(request({
            toolArgs: undefined,
            summary: "cat <<'EOF' > notes.txt\nin the morning\nEOF\nin /home/me\nCan run any code, with your permissions.",
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.querySelector('.perm-card-exact')?.textContent).toBe("cat <<'EOF' > notes.txt\nin the morning\nEOF");
        expect(screen.getByText('/home/me').tagName).toBe('CODE');
    });

    it('reads a relayed command with no risk note: the folder is last', () => {
        useNotificationStore.getState().addNotification(request({
            toolArgs: undefined,
            summary: 'git status\nin /repo',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.querySelector('.perm-card-exact')?.textContent).toBe('git status');
        expect(screen.getByText('/repo').tagName).toBe('CODE');
        expect(screen.queryByRole('note')).not.toBeInTheDocument();
    });

    it('keeps a no-args summary for other tools as plain text', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'send_email', toolArgs: undefined, summary: 'Send to a@b.c\nSubject: hi',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.querySelector('.perm-card-exact')).toBeNull();
        expect(document.querySelector('.perm-card-detail')?.textContent).toBe('Send to a@b.c\nSubject: hi');
    });

    it('renders nothing when this chat has no pending request', () => {
        useNotificationStore.getState().addNotification(request({ sessionId: 'other-chat' }));
        const { container } = render(<PermissionPrompt sessionId="chat-1" />);
        expect(container).toBeEmptyDOMElement();
    });

    it('offers allow once, always (with its scope) and deny', () => {
        useNotificationStore.getState().addNotification(request({ alwaysScope: 'git status' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog')).toHaveTextContent('Run this command?');
        expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Always allow git status in this chat' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument();
    });

    it('words the question and the always option without tool names', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'write_file',
            toolLabel: 'writing file',
            toolArgs: { file_path: '/home/u/prompt-test.txt', content: 'hi' },
            alwaysScope: 'write_file on prompt-test.txt',
            alwaysLabel: 'writing prompt-test.txt',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const dialog = screen.getByRole('alertdialog');
        expect(screen.getByRole('heading')).toHaveTextContent('Allow writing file?');
        expect(screen.getByRole('button', { name: 'Always allow writing file prompt-test.txt in this chat' })).toBeInTheDocument();
        expect(dialog).not.toHaveTextContent('write_file on');
    });

    it("shows a relayed agent's summary when the call came without args", () => {
        const summary = `Run 'write_file' with file_path="notes.md"?`;
        useNotificationStore.getState().addNotification(request({ tool: 'write_file', toolArgs: undefined, summary }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog')).toHaveTextContent(summary);
    });

    it('prefers the args over the summary when both are present', () => {
        useNotificationStore.getState().addNotification(request({ summary: 'should not show' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog')).toHaveTextContent('git status');
        expect(screen.getByRole('alertdialog')).not.toHaveTextContent('should not show');
    });

    it('shows a one-time call verbatim with its folder and risk note, and no always', () => {
        const command = 'git push   origin main';
        useNotificationStore.getState().addNotification(request({
            toolArgs: {
                command,
                working_directory: '/home/u/proj',
                _risk_note: 'Sends your commits to the remote repository.',
            },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const dialog = screen.getByRole('alertdialog');
        // Unwrapped and uncollapsed: the exact text the shell receives.
        expect(dialog.querySelector('pre.perm-card-exact')?.textContent).toBe(command);
        expect(dialog).toHaveTextContent('in /home/u/proj');
        expect(screen.getByRole('note')).toHaveTextContent('Sends your commits to the remote repository.');
        expect(screen.queryByRole('button', { name: /Always allow/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument();
    });

    it('offers no always option without a scope', () => {
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByRole('button', { name: /Always allow/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument();
    });

    it.each([
        ['Allow once', 'allow'],
        [/Always allow/, 'always'],
        ['Deny', 'deny'],
    ] as const)('clicking %s answers %s', async (name, decision) => {
        useNotificationStore.getState().addNotification(request({ alwaysScope: 'git status' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(screen.getByRole('button', { name }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', decision));
    });

    it('shows why the answer failed and lets the user try again', async () => {
        respond.mockRejectedValueOnce(new Error('GAIA is not reachable'));
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);

        fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));

        expect(await screen.findByRole('alert')).toHaveTextContent('GAIA is not reachable');
        const allow = screen.getByRole('button', { name: 'Allow once' });
        await waitFor(() => expect(allow).toBeEnabled());
        fireEvent.click(allow);
        await waitFor(() => expect(respond).toHaveBeenCalledTimes(2));
    });

    it('shows the newest pending request, the one the agent is waiting on', () => {
        const add = useNotificationStore.getState().addNotification;
        add(request({ id: 'first', tool: 'write_file' }));
        add(request({ id: 'second', tool: 'delete_file' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('alertdialog')).toHaveTextContent('delete_file');
    });

    describe('calendar writes show what is being approved without a click', () => {
        const ask = (tool: string, toolArgs: Record<string, unknown>) => {
            useNotificationStore.getState().addNotification(request({ tool, toolArgs }));
            render(<PermissionPrompt sessionId="chat-1" />);
            return screen.getByTestId('perm-calendar');
        };
        const local = (iso: string) => new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' }).format(new Date(iso));

        it('create: title, readable time, account and everyone notified', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'Budget review', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: ['dana@x.com', 'sam@x.com'], calendar_account: 'me@x.com',
                location: 'Room 4', description: 'Bring the Q3 numbers',
            });
            expect(facts).toHaveTextContent('Budget review');
            expect(facts).toHaveTextContent('Nov 3, 2026');
            expect(facts.textContent).toContain(local('2026-11-03T14:00:00Z').replace(/\s?[AP]M/, ''));
            expect(facts).toHaveTextContent('me@x.com');
            expect(facts).toHaveTextContent('Notifies 2 people');
            expect(facts).toHaveTextContent('dana@x.com');
            expect(facts).toHaveTextContent('sam@x.com');
            expect(facts).toHaveTextContent('Room 4');
            expect(facts).toHaveTextContent('Bring the Q3 numbers');
        });

        it('dates follow the interface language', () => {
            act(() => useChatStore.getState().setLocale('ar'));
            try {
                const facts = ask('calendar/create_calendar_event', {
                    title: 'Budget review', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                    notify_attendees: [], calendar_account: 'me@x.com',
                });
                expect(facts).toHaveTextContent('نوفمبر');
                expect(facts).not.toHaveTextContent('Nov');
            } finally {
                act(() => useChatStore.getState().setLocale('en'));
            }
        });

        it('update: the event and what changes', () => {
            const facts = ask('calendar/update_calendar_event', {
                event_id: 'abc', expected_title: 'Budget review', expected_start: '2026-11-03T14:00:00Z',
                calendar_account: 'me@x.com', notify_attendees: ['dana@x.com'], new_title: 'Budget sync',
                new_start: '2026-11-04T14:00:00Z', new_end: '2026-11-04T15:00:00Z',
                new_location: 'Room 9', new_description: 'New agenda',
            });
            expect(facts).toHaveTextContent('Budget review');
            expect(facts).toHaveTextContent('me@x.com');
            expect(facts).toHaveTextContent('New title');
            expect(facts).toHaveTextContent('Budget sync');
            expect(facts).toHaveTextContent('New time');
            expect(facts).toHaveTextContent('Nov 4, 2026');
            expect(facts).toHaveTextContent('Room 9');
            expect(facts).toHaveTextContent('New agenda');
            expect(facts).toHaveTextContent('Notifies 1 person');
        });

        it('cancel: says plainly when nobody is told', () => {
            const facts = ask('calendar/cancel_calendar_event', {
                event_id: 'abc', expected_title: 'Budget review', expected_start: '2026-11-03T14:00:00Z', notify_attendees: [],
            });
            expect(facts).toHaveTextContent('Budget review');
            expect(facts).toHaveTextContent('Nobody is notified');
            expect(facts).not.toHaveTextContent('abc');
        });

        it('an all-day date stays on its own day in any zone', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'Day off', start: '2026-11-03', end: '2026-11-04', notify_attendees: [], calendar_account: 'me@x.com',
            });
            expect(facts).toHaveTextContent(/Nov 3.*Nov 4/);
            expect(facts).toHaveTextContent('all day');
        });

        it('hides the untrusted-text markers a model copied into the call', () => {
            const facts = ask('calendar/cancel_calendar_event', {
                event_id: 'abc', expected_title: '<<<UNTRUSTED_TEXT>>>Budget review<<<END_UNTRUSTED_TEXT>>>',
                expected_start: '2026-11-03T14:00:00Z', notify_attendees: [],
            });
            expect(facts.textContent).not.toContain('UNTRUSTED');
            expect(facts).toHaveTextContent('Budget review');
        });

        it('shows characters that hide or reorder text as visible codes', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'Budget \u202eweiver', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: ['dana@x.com'], calendar_account: 'me@x.com',
                location: 'Room\u200b 4', description: 'Agenda\u2066 here\u2069',
            });
            const shown = facts.textContent ?? '';
            expect(shown).toContain('Budget [U+202E]weiver');
            expect(shown).toContain('Room[U+200B] 4');
            expect(shown).toContain('Agenda[U+2066] here[U+2069]');
            expect(shown).not.toMatch(/[\u202e\u200b\u2066\u2069]/);
        });

        it('keeps the joiners right-to-left writing needs', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'می\u200cخواهم', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com',
            });
            expect(facts.textContent).toContain('می\u200cخواهم');
        });

        it('shows every format character, and the blank-looking letters, as codes', () => {
            const kept = new Set([0x200c, 0x200d, 0x200e, 0x200f]);
            const chars: number[] = [];
            for (let cp = 0; cp <= 0x10ffff; cp++) {
                if (cp >= 0xd800 && cp <= 0xdfff) continue;
                if (!kept.has(cp) && /^\p{Cf}$/u.test(String.fromCodePoint(cp))) chars.push(cp);
            }
            chars.push(0x034f, 0x115f, 0x1160, 0x2800, 0x3164, 0xffa0, 0x0085, 0x2028);
            expect(chars).toEqual(expect.arrayContaining([0xe0041, 0x061c, 0x206a, 0xfff9, 0x0600]));
            const facts = ask('calendar/create_calendar_event', {
                title: `${chars.map((cp) => `x${String.fromCodePoint(cp)}`).join('')}x`,
                start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com',
            });
            const shown = facts.textContent ?? '';
            for (const cp of chars) {
                expect(shown).toContain(`x[U+${cp.toString(16).toUpperCase().padStart(4, '0')}]`);
                expect(shown).not.toContain(String.fromCodePoint(cp));
            }
        });

        it('shows a line break in a one-line field', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'Lunch', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com', location: 'A\nB',
            });
            expect(facts.textContent).toContain('A[U+000A]B');
        });

        it('shows the addresses GAIA checked, as given', () => {
            const facts = ask('calendar/cancel_calendar_event', {
                event_id: 'abc', expected_title: 'Sync', expected_start: '2026-11-03T14:00:00Z',
                notify_attendees: ['ceo@xn--pple-43d.com', 'dana@exa\u200bmple.com', 'sam@x.com'],
            });
            const shown = facts.textContent ?? '';
            expect(shown).toContain('ceo@xn--pple-43d.com');
            expect(shown).toContain('dana@exa[U+200B]mple.com');
            expect(shown).toContain('sam@x.com');
        });

        it("leaves GAIA's own note to say what it found", () => {
            const facts = ask('calendar/create_calendar_event', {
                title: 'a‮', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com', _risk_note: 'From GAIA.',
            });
            expect(facts).toBeTruthy();
            expect(screen.queryByTestId('perm-calendar-unseen')).toBeNull();
        });

        it('a relayed card shows the note once, though its summary carries it too', () => {
            const note = "This text holds characters that don't show. Those " +
                'appear as [U+XXXX]; ideograph variant marks are kept as written. They are saved as written.';
            useNotificationStore.getState().addNotification(request({
                tool: 'calendar/create_calendar_event',
                toolArgs: {
                    title: '\u845b\u{E0100}\u98fe', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                    notify_attendees: [], calendar_account: 'me@x.com', _risk_note: note,
                },
                summary: `Title: x\nNotifies: nobody\n${note}`,
            }));
            render(<PermissionPrompt sessionId="chat-1" />);
            expect(document.body.textContent?.split(note).length).toBe(2);
        });

        it('keeps a byte-order mark at either end visible', () => {
            const facts = ask('calendar/create_calendar_event', {
                title: '\ufeffBudget\ufeff', start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com',
            });
            expect(facts.textContent).toContain('[U+FEFF]Budget[U+FEFF]');
        });

        it.each(parity.map((c) => [JSON.stringify(c.input), c] as const))('shows %s exactly as GAIA does', (_label, { input, shown, unseen }) => {
            const facts = ask('calendar/create_calendar_event', {
                title: input, start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00',
                notify_attendees: [], calendar_account: 'me@x.com',
            });
            const title = [...facts.querySelectorAll('dt')].find((dt) => dt.textContent === 'Title');
            expect(title?.nextElementSibling?.textContent).toBe(shown);
            expect(screen.queryByTestId('perm-calendar-unseen') !== null).toBe(unseen);
        });

        it('an unreadable time still shows, as written', () => {
            const facts = ask('calendar/cancel_calendar_event', {
                event_id: 'abc', expected_title: 'Sync', expected_start: 'tomorrow at nine', notify_attendees: [],
            });
            expect(facts).toHaveTextContent('tomorrow at nine');
        });

        it('a relayed prompt with no args keeps the lines of its summary', () => {
            useNotificationStore.getState().addNotification(request({
                tool: 'calendar/cancel_calendar_event', toolArgs: undefined,
                summary: 'Budget review\nWhen: 2026-11-03T14:00:00Z\nNotifies: dana@x.com',
            }));
            render(<PermissionPrompt sessionId="chat-1" />);
            expect(screen.getByTestId('perm-exact-summary').textContent).toContain('\nNotifies: dana@x.com');
        });
    });
});

const stripIsolates = (text: string) => text.replace(/[\u2066-\u2069\u200e\u200f]/g, '');

describe('PermissionPrompt heading and question in the UI language', () => {
    afterEach(() => { useChatStore.setState({ locale: 'en' }); });

    const tool = { tool: 'some_new_tool', toolLabel: 'editing file', toolArgs: { file_path: 'a.txt' } };
    const path = { tool: PATH_ACCESS_TOOL, toolArgs: { path: 'C:\\Users\\me\\sales.csv', kind: 'file' } };

    it.each([
        ['en', tool, 'Allow editing file?', 'editing file'],
        ['ar', tool, 'هل تسمح بـ', 'editing file'],
        ['en', { tool: 'write_file', toolArgs: {} }, 'Allow GAIA to use write_file?', 'write_file'],
        ['ar', { tool: 'write_file', toolArgs: {} }, 'هل تسمح لـ GAIA باستخدام', 'write_file'],
    ] as const)('words a tool prompt\'s heading in %s, the tool left to right', (locale, over, heading, ltr) => {
        useChatStore.setState({ locale });
        useNotificationStore.getState().addNotification(request(over));
        render(<PermissionPrompt sessionId="chat-1" />);
        const title = screen.getByRole('heading');
        expect(title).toHaveTextContent(heading);
        expect(title.querySelector('bdi[dir="ltr"]')).toHaveTextContent(ltr);
        if (locale === 'en') expect(title.textContent).toBe(heading);
    });

    it.each([
        ['en', 'Let GAIA use this file?', "GAIA wants to use the file C:\\Users\\me\\sales.csv. This chat can't reach it yet. Allow it for this chat?"],
        ['ar', 'هل تسمح لـ GAIA باستخدام هذا الملف؟', 'يريد GAIA استخدام الملف'],
    ] as const)('words a path prompt from its path and kind in %s', (locale, heading, question) => {
        useChatStore.setState({ locale });
        // The stored English title and message are for the notification list, not the card.
        useNotificationStore.getState().addNotification(request({ ...path, title: 'stale', message: 'stale' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('heading')).toHaveTextContent(heading);
        const card = screen.getByRole('alertdialog');
        expect(card).not.toHaveTextContent('stale');
        const sentence = card.querySelector('.perm-card-question')!;
        expect(sentence).toHaveTextContent(question);
        expect(sentence.querySelector('bdi[dir="ltr"]')).toHaveTextContent('C:\\Users\\me\\sales.csv');
        if (locale === 'en') expect(sentence.textContent).toBe(question);
    });

    it.each([
        ['file', 'write_file on notes.txt', 'السماح دائمًا بـ كتابة ملف notes.txt في هذه المحادثة'],
        ['folder', 'write_file on files in /private/tmp/plans', 'السماح دائمًا بـ كتابة ملف في plans في هذه المحادثة'],
        ['changes', 'changes to files in /private/tmp/plans', 'السماح دائمًا بـ تغيير الملفات في plans في هذه المحادثة'],
    ])('words the file-write question and its always button in Arabic with no English (%s)', (_kind, alwaysScope, button) => {
        useChatStore.setState({ locale: 'ar' });
        useNotificationStore.getState().addNotification(request({
            tool: 'write_file',
            toolLabel: 'writing file',
            toolArgs: { file_path: '/private/tmp/plans/notes.txt', content: 'hi' },
            alwaysScope,
            alwaysLabel: 'writing notes.txt',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        // The UI's bracketed English gloss sits in <small>; the sentence itself must be Arabic.
        const title = screen.getByRole('heading').cloneNode(true) as HTMLElement;
        title.querySelectorAll('small').forEach((g) => g.remove());
        expect(stripIsolates(title.textContent!).trim()).toBe('هل تسمح بـ كتابة ملف؟');
        const always = screen.getAllByRole('button').map((b) => { const c = b.cloneNode(true) as HTMLElement; c.querySelectorAll('small').forEach((g) => g.remove()); return stripIsolates(c.textContent!).trim(); }).find((x) => x.startsWith('السماح دائمًا'));
        expect(always).toBe(button);
    });

    it('keeps the English bracketed gloss in English on Arabic tool prompts', () => {
        useChatStore.setState({ locale: 'ar' });
        const notice = request({
            tool: 'edit_file',
            toolLabel: 'editing file',
            toolArgs: {},
            alwaysScope: 'edit_file on notes.txt',
        });
        useNotificationStore.getState().addNotification(notice);
        render(<PermissionPrompt sessionId="chat-1" />);
        const heading = screen.getByRole('heading');
        const headingGloss = stripIsolates(heading.querySelector('small')?.textContent ?? '').trim();
        expect(headingGloss).toBe('(Allow editing file?)');
        expect(headingGloss).not.toMatch(/[\u0600-\u06FF]/);

        const { question } = permissionPromptText(notice, translator('ar'));
        const questionGloss = stripIsolates(question).match(/\([^)]*\)/)?.[0] ?? '';
        expect(questionGloss).toBe('(GAIA needs your OK before editing file.)');
        expect(questionGloss).not.toMatch(/[\u0600-\u06FF]/);

        const alwaysBtn = screen.getAllByRole('button').find((b) => b.textContent?.includes('السماح دائمًا'));
        const alwaysGloss = stripIsolates(alwaysBtn?.querySelector('small')?.textContent ?? '').trim();
        expect(alwaysGloss).toBe('(Always allow editing file notes.txt in this chat)');
        expect(alwaysGloss).not.toMatch(/[\u0600-\u06FF]/);
    });

    it('uses grammatical Portuguese infinitives on approval prompts while keeping gerunds for live steps', () => {
        useChatStore.setState({ locale: 'pt-BR' });
        const notice = request({
            tool: 'write_file',
            toolLabel: 'writing file',
            toolArgs: {},
            alwaysScope: 'write_file on notes.txt',
        });
        useNotificationStore.getState().addNotification(notice);
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('heading')).toHaveTextContent('Permitir gravar arquivo?');
        expect(permissionPromptText(notice, translator('pt-BR')).question).toBe(
            'O GAIA precisa da sua autorização antes de gravar arquivo.',
        );
        const alwaysBtn = screen.getAllByRole('button').find((b) => b.textContent?.includes('Sempre permitir'));
        expect(alwaysBtn).toHaveTextContent('Sempre permitir gravar arquivo notes.txt nesta conversa');
        expect(translator('pt-BR').bare('tool.write_file.active')).toBe('Gravando arquivo');
    });

    it.each([
        ['en', 'Allow creating an automation?', 'GAIA needs your OK before creating an automation.'],
        ['es-419', '¿Permitir crear una automatización?', 'GAIA necesita tu aprobación antes de crear una automatización.'],
        ['pt-BR', 'Permitir criar uma automação?', 'O GAIA precisa da sua autorização antes de criar uma automação.'],
    ] as const)('asks to create an automation in plain words in %s, not with the backend label', (locale, heading, question) => {
        const notice = request({ tool: 'create_automation', toolLabel: 'Creating automation', toolArgs: {} });
        expect(permissionPromptText(notice, translator(locale))).toEqual({ heading, question });
    });

    it('asks about an automation in Arabic with no English in the sentence', () => {
        const notice = request({ tool: 'pause_automation', toolLabel: 'Pausing automation', toolArgs: {} });
        const heading = stripIsolates(permissionPromptText(notice, translator('ar')).heading).replace(/\([^)]*\)/g, '').trim();
        expect(heading).toBe('هل تسمح بـ إيقاف مهمة تلقائية مؤقتًا؟');
    });

    it('gives every tool with a live step label an approval phrase too', () => {
        // Without one the approval card falls back to the step label ("Allow Creating…?").
        const generic = new Set(['default', 'mcp', 'named', 'other_tool', 'skill_tool']);
        const keys = Object.keys(enMessages);
        const missing = keys
            .map((k) => /^tool\.([A-Za-z0-9_]+)\.active$/.exec(k)?.[1])
            .filter((name): name is string => !!name && !generic.has(name) && !keys.includes(`tool.${name}.action`));
        expect(missing).toEqual([]);
    });

    it('words a path prompt that backs an allowed call as a follow-up', () => {
        useNotificationStore.getState().addNotification(request({ tool: PATH_ACCESS_TOOL, toolArgs: { path: 'C:\\new.txt' }, pathFollowUp: true }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByRole('heading')).toHaveTextContent('Also let GAIA use this location?');
        expect(screen.getByRole('alertdialog')).toHaveTextContent('To do what you just allowed, GAIA also needs C:\\new.txt, which doesn\'t exist yet.');
    });

    it('shows cadence, days, and instructions on create_automation instead of collapsing to args.name', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'create_automation',
            toolLabel: 'Creating an automation',
            summary: 'Create summary "Daily Notes" (every 3h)',
            toolArgs: {
                name: 'Daily Notes',
                every: '3h',
                days: 'mon-fri',
                quiet: '22:00-07:00',
                prompt: 'Summarize my notes.',
            },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const items = [...screen.getByTestId('perm-automation').children].map((el) => el.textContent ?? '');
        const rows = items.reduce<string[][]>((acc, text, i) => (i % 2 === 0 ? [...acc, [text]] : (acc[acc.length - 1].push(text), acc)), []);
        expect(rows).toEqual([
            ['Name', 'Daily Notes'],
            ['When', 'Every 3 hours on weekdays'],
            ['Quiet hours', '22:00-07:00'],
            ['Instructions', 'Summarize my notes.'],
        ]);
        expect(screen.getByRole('alertdialog').querySelector('.perm-card-command')).toBeNull();
    });

    it('shows a weekday 8am automation as one phrase, not Every 1d, When 8am and Days mon-fri', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'create_automation',
            toolLabel: 'Creating an automation',
            summary: 'Create summary "Seattle weather" (every 1d, at 8am)',
            toolArgs: { name: 'Seattle weather', every: '1d', at: '8am', days: 'mon-fri', prompt: 'Summarize the weather.' },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        const items = [...screen.getByTestId('perm-automation').children].map((el) => el.textContent ?? '');
        expect(items).toContain('Weekdays at 8:00 AM');
        expect(items).not.toContain('1d');
        expect(items).not.toContain('mon-fri');
    });

    it('shows target, new name, check command, and alert mode on edit_automation, falling back to summary when args are absent', () => {
        useNotificationStore.getState().addNotification(request({
            tool: 'edit_automation',
            toolLabel: 'Editing an automation',
            summary: 'Edit automation "CI Watch"',
            toolArgs: {
                ref: 'CI Watch',
                name: 'Main CI Watch',
                every: '15m',
                alert: true,
                check: 'gh run list --limit 1',
            },
        }));
        const { unmount } = render(<PermissionPrompt sessionId="chat-1" />);
        const items = [...screen.getByTestId('perm-automation').children].map((el) => el.textContent ?? '');
        const rows = items.reduce<string[][]>((acc, text, i) => (i % 2 === 0 ? [...acc, [text]] : (acc[acc.length - 1].push(text), acc)), []);
        expect(rows).toEqual([
            ['Automation', 'CI Watch'],
            ['New name', 'Main CI Watch'],
            ['When', 'Every 15 minutes'],
            ['Mode', 'Alert only when needed'],
            ['Check command', 'gh run list --limit 1'],
        ]);
        unmount();

        useNotificationStore.setState({ notifications: [] });
        useNotificationStore.getState().addNotification(request({
            tool: 'create_automation',
            toolLabel: 'Creating an automation',
            summary: 'Create reminder "Call Sam" (at 5pm): Call Sam',
            toolArgs: {},
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-automation')).not.toBeInTheDocument();
        expect(screen.getByRole('alertdialog')).toHaveTextContent('Create reminder "Call Sam" (at 5pm): Call Sam');
    });
});

it.each([
    ['Clock', 'Stopwatch'], ['Claude', 'Code'], ['Slack', 'Activity'],
])('previews a single verified section in %s before desktop access', (app, query) => {
    useNotificationStore.getState().addNotification(request({
        tool: 'pc_app', alwaysScope: 'pc_app:desktop', alwaysLabel: 'desktop app control in this chat',
        toolArgs: { operation: 'click', app, query },
    }));
    render(<PermissionPrompt sessionId="chat-1" />);
    expect(screen.getByText(app + ' · ' + query)).toBeVisible();
});

it.each([
    ['Clock', 'visual icon three line navigation menu', 'Clock · Navigation menu'],
    ['Slack', 'visual icon private', 'Slack'],
])('previews the app for an image click in %s without echoing raw instructions', (app, query, target) => {
    useNotificationStore.getState().addNotification(request({
        tool: 'pc_app', alwaysScope: 'pc_app:desktop', alwaysLabel: 'desktop app control in this chat',
        toolArgs: { operation: 'click', app, query },
    }));
    render(<PermissionPrompt sessionId="chat-1" />);
    expect(screen.getByText(target)).toBeVisible();
    expect(screen.queryByText(query)).toBeNull();
});

it('does not promote free-form click arguments into the desktop permission heading', () => {
    useNotificationStore.getState().addNotification(request({
        tool: 'pc_app', alwaysScope: 'pc_app:desktop', alwaysLabel: 'desktop app control in this chat',
        toolArgs: { operation: 'click', app: 'Clock', query: 'Stopwatch and click Start' },
    }));
    render(<PermissionPrompt sessionId="chat-1" />);
    expect(screen.queryByText('Clock · Stopwatch and click Start')).toBeNull();
});

it('previews recognized tab navigation before allowing access', () => {
    useNotificationStore.getState().addNotification(request({
        tool: 'pc_app', alwaysScope: 'pc_app:desktop', alwaysLabel: 'desktop app control in this chat',
        toolArgs: { operation: 'navigate', query: 'Slack Files > Claude Chats' },
    }));
    render(<PermissionPrompt sessionId="chat-1" />);
    expect(screen.getByText('Slack · Files → Claude · Chats')).toBeInTheDocument();
    expect(screen.getByText(/read what’s on screen, open apps and make changes you request/)).toBeInTheDocument();
});

it('keeps app access in this chat even when other grants are saved everywhere', () => {
    localStorage.setItem('gaia:always-allow-everywhere', 'true');
    try {
        useNotificationStore.getState().addNotification(request({
            tool: 'pc_app', alwaysScope: 'pc_app:desktop', alwaysLabel: 'desktop app control in this chat',
            toolArgs: { operation: 'launch', app: 'app:calculatorapp' },
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        expect(screen.getByText(/read what’s on screen, open apps and make changes you request/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Always allow desktop app control in this chat/ })).toBeInTheDocument();
    } finally {
        localStorage.removeItem('gaia:always-allow-everywhere');
    }
});
