// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act } from 'react';
import { createRoot } from 'test-renderer';

import type { GaiaNotification } from '@webui/types/agent';
import { CHAT_ONLY_ANSWERS, chatOnlyScope, type ChatOnlyKind } from '@webui/utils/permissionPrompts.core';

import { PermissionPrompt } from './PermissionPrompt';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const buttons: Record<string, { onPress: () => void; variant?: string }> = {};

jest.mock('react-native-reanimated', () => {
    const { View } = jest.requireActual('react-native');
    return {
        __esModule: true,
        default: { View },
        FadeIn: undefined,
        FadeInDown: undefined,
        FadeOut: undefined,
        FadeOutDown: undefined,
        useReducedMotion: () => true,
    };
});
jest.mock('@/ui', () => {
    const { Text: RNText } = jest.requireActual('react-native');
    const Pass = ({ children }: { children?: unknown }) => children ?? null;
    return {
        Button: (p: { label: string; onPress: () => void }) => {
            buttons[p.label] = p;
            return null;
        },
        Disclosure: ({ open, children }: { open: boolean; children?: unknown }) => open ? children : null,
        HScroll: Pass,
        Icon: () => null,
        Notice: ({ message }: { message: string }) => <RNText>{message}</RNText>,
        Pressable: Pass,
        Row: Pass,
        ScrollBox: Pass,
        Stack: Pass,
        Surface: Pass,
        Text: RNText,
    };
});
jest.mock('@/ui/icons', () => ({ ShieldQuestion: () => null }));

function prompt(fields: Partial<GaiaNotification>): GaiaNotification {
    return {
        id: 'p1',
        type: 'permission_request',
        agentId: 'gaia',
        agentName: 'GAIA',
        title: '',
        message: '',
        timestamp: 0,
        read: false,
        dismissed: false,
        priority: 'high',
        tool: 'write_file',
        toolLabel: 'writing file',
        alwaysScope: 'write_file on notes.txt',
        timeoutSeconds: 30,
        ...fields,
    };
}

async function mount(p: GaiaNotification, repeats = 0) {
    const onAnswer = jest.fn();
    const onExpired = jest.fn();
    for (const k of Object.keys(buttons)) delete buttons[k];
    const r = createRoot({ textComponentTypes: ['Text', 'RCTText'] });
    await act(async () => {
        r.render(<PermissionPrompt prompt={p} repeats={repeats} onAnswer={onAnswer} onExpired={onExpired} />);
    });
    return { onAnswer, onExpired, shown: () => JSON.stringify(r.container.toJSON()) };
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

describe('PermissionPrompt', () => {
    it('answers once or deny, and offers Always only when the call may be remembered', async () => {
        const { onAnswer } = await mount(prompt({}));
        act(() => buttons['Allow once'].onPress());
        act(() => buttons.Deny.onPress());
        expect(onAnswer.mock.calls).toEqual([['once'], ['deny']]);
        expect(Object.keys(buttons).some((label) => label.startsWith('Always allow'))).toBe(true);
        act(() => buttons[Object.keys(buttons).find((label) => label.startsWith('Always allow'))!].onPress());
        expect(onAnswer).toHaveBeenLastCalledWith('always');

        await mount(prompt({ tool: 'allow_path_access', toolArgs: { path: '/x', kind: 'folder' } }));
        expect(Object.keys(buttons).some((label) => label.startsWith('Always allow'))).toBe(false);
        expect(buttons['Allow for this chat']).toBeDefined();
    });

    it('lists the command’s places and keeps a one-time answer primary even after repeats', async () => {
        const places = ['/Old Stuff', '/Third Place'];
        const note = "This command reaches outside this chat's folders: `/Old Stuff`, `/Third Place`. It goes online.";
        const { shown, onAnswer } = await mount(prompt({
            tool: 'run_shell_command',
            alwaysScope: 'these places',
            toolArgs: { command: 'cp a b', _places: places, _risk_note: note },
        }), 3);
        const lasting = 'Allow these places for this chat';
        expect(Object.keys(buttons)).toEqual(['Allow once', lasting, 'Deny']);
        expect(buttons['Allow once'].variant).toBe('primary');
        expect(buttons[lasting].variant).toBe('secondary');
        expect(shown()).toContain("It reaches these places outside the chat's folders:");
        for (const place of places) expect(shown()).toContain(place);
        expect(shown()).not.toContain('This command reaches outside');
        expect(shown()).toContain('It goes online.');
        act(() => buttons[lasting].onPress());
        expect(onAnswer.mock.calls).toEqual([['always']]);
    });

    it('shows the places even when the command has no lasting answer', async () => {
        const { shown } = await mount(prompt({
            tool: 'run_shell_command',
            alwaysScope: undefined,
            toolArgs: { command: 'ls a', _places: ['/Private'] },
        }), 2);
        expect(shown()).toContain("It reaches these places outside the chat's folders:");
        expect(shown()).toContain('/Private');
        expect(Object.keys(buttons)).toEqual(['Allow once', 'Deny']);
    });

    it('offers no lasting answer when an older relay did not send the places', async () => {
        await mount(prompt({
            tool: 'run_shell_command',
            alwaysScope: 'these places',
            toolArgs: { command: 'ls a' },
        }), 2);
        expect(Object.keys(buttons)).toEqual(['Allow once', 'Deny']);
    });

    it('keeps the working folder and shows hidden characters in a command’s places', async () => {
        const path = '/outside\u200B';
        const { shown } = await mount(prompt({
            tool: 'run_shell_command',
            alwaysScope: 'these places',
            toolArgs: {
                command: 'ls ../outside',
                working_directory: '/work',
                _places: [path],
                _risk_note: "This command reaches outside this chat's folders: `" + path + "`.",
            },
        }));
        expect(shown()).toContain('/work');
        expect(shown()).toContain('/outside[U+200B]');
        expect(shown()).not.toContain('This command reaches outside');
    });

    // A Record, so a new kind doesn't compile until it has a scope here.
    const SCOPES: Record<ChatOnlyKind, string> = {
        new: 'new files in /home/me/Tabs',
        reading: 'reading files in /home/me/Tabs',
        places: 'these places',
    };
    it.each(Object.entries(SCOPES) as [ChatOnlyKind, string][])('words the lasting answer of kind %s', async (kind, scope) => {
        expect(chatOnlyScope(scope)?.kind).toBe(kind);
        await mount(prompt({ alwaysScope: scope, toolArgs: { command: 'ls', _places: ['/other'] } }), 3);
        const [once, label, deny] = Object.keys(buttons);
        expect([once, deny]).toEqual(['Allow once', 'Deny']);
        expect(label.replace(/[\u2066-\u2069]/g, '')).toBe(
            { new: 'Allow new files in Tabs for this chat', reading: 'Allow reading files in Tabs for this chat', places: 'Allow these places for this chat' }[kind],
        );
        expect(buttons[label].variant).toBe(CHAT_ONLY_ANSWERS[kind].suggest ? 'primary' : 'secondary');
    });

    it('hides the buttons at the deadline and reports it once', async () => {
        const { onExpired, shown } = await mount(prompt({ timeoutSeconds: 3 }));
        expect(shown()).toContain('3s');
        await act(async () => {
            jest.advanceTimersByTime(5000);
        });
        expect(shown()).toContain('Timed out with no answer');
        expect(onExpired).toHaveBeenCalledTimes(1);
        await act(async () => {
            jest.advanceTimersByTime(5000);
        });
        expect(onExpired).toHaveBeenCalledTimes(1);
    });

    it('picks the preview by tool: a saved file, a changed file, a calendar event', async () => {
        const write = await mount(prompt({ toolArgs: { file_path: 'a.txt', content: 'hello' } }));
        expect(write.shown()).toContain('What will be saved');
        expect(write.shown()).toContain('hello');

        const edit = await mount(prompt({ toolArgs: { file_path: 'a.txt', old_content: 'one\n', new_content: 'two\n' } }));
        expect(edit.shown()).toContain('What will change');
        expect(edit.shown()).toContain('-one');
        expect(edit.shown()).toContain('+two');

        const append = await mount(prompt({ toolArgs: { file_path: 'a.txt', append: true, content: 'more' } }));
        expect(append.shown()).toContain('What will be added to the end');
        expect(append.shown()).not.toContain('What will be saved');
        expect(append.shown()).toContain('more');

        const event = await mount(
            prompt({
                tool: 'calendar/create_calendar_event',
                toolArgs: { title: 'Lunch', start: '2026-11-20', end: '2026-11-20', notify_attendees: [] },
            }),
        );
        expect(event.shown()).toContain('Lunch');
        expect(event.shown()).toContain('Nobody is notified');
        expect(event.shown()).not.toContain('What will be saved');
    });
});
