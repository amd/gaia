// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { Platform } from 'react-native';

import type { GaiaNotification } from '@webui/types/agent';

import { createFakeClient } from '@/api/fake';
import type { StreamEvent } from '@/api/client.types';
import { translator } from '@/i18n/useT';
import { IDLE_TURN, useChatStreamStore } from '@/state/chatStreams';
import { mountWith, skillSetup, skillStep } from '@/test-support/skills';

import { PermissionPrompt } from './PermissionPrompt';
import { SkillSignInPrompt } from './SkillSignInPrompt';
import { usePermissionPrompt } from './usePermissionPrompt';

jest.mock('expo-router', () => ({ router: { push: jest.fn() } }));
jest.mock('expo-clipboard', () => ({ setStringAsync: jest.fn() }));

let mockTyping = false;
jest.mock('react-native-keyboard-controller', () => ({
    ...jest.requireActual('react-native-keyboard-controller/jest'),
    useKeyboardState: (pick: (state: { isVisible: boolean }) => unknown) => pick({ isVisible: mockTyping }),
}));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const NAME = 'acme-tracker';
const COMMAND = 'acme comment add AT-1';

function Card() {
    const permission = usePermissionPrompt('c1');
    return permission ? <PermissionPrompt {...permission} /> : null;
}

async function ask(over: Record<string, unknown> = {}) {
    const event = {
        type: 'permission_request', confirm_id: 'p1', tool: 'bash_execute', args: { command: COMMAND }, always_scope: 'skill:acme-tracker:add', changes_scope: 'skill:acme-tracker:*',
        in_words: { text: 'Add a comment to AT-1', by: 'review', show_command: false },
        skill: { name: NAME, kind: 'change', label: 'Add a comment', action: 'add' }, ...over,
    } as unknown as StreamEvent;
    useChatStreamStore.setState({ turns: { c1: { ...IDLE_TURN, pendingPermission: event as never } }, resolved: {} });
    const client = createFakeClient();
    await mountWith(client, <Card />);
    return client;
}

describeNative('an added skill’s approval card', () => {
    it('asks in plain words, with the command one tap away', async () => {
        await ask();
        expect(screen.getByText(t('skill.ask.change', { name: NAME }))).toBeTruthy();
        expect(screen.getByText('Add a comment to AT-1')).toBeTruthy();
        expect(screen.queryByText(COMMAND)).toBeNull();
        await fireEvent.press(screen.getByTestId('perm-show-command'));
        expect(screen.getAllByText(COMMAND).length).toBeGreaterThan(0);
    });

    it('still says what it will do while the keyboard hides the details', async () => {
        mockTyping = true;
        try {
            await ask();
            expect(screen.getByText('Add a comment to AT-1')).toBeTruthy();
            await ask({ in_words: undefined });
            expect(screen.getByText(COMMAND)).toBeTruthy();
        } finally {
            mockTyping = false;
        }
    });

    it('shows the command at once when it can’t be undone, and says so on both buttons', async () => {
        await ask({ skill: { name: NAME, kind: 'irreversible', label: 'Delete it' } });
        expect(screen.getByText(t('skill.ask.irreversible', { name: NAME }))).toBeTruthy();
        expect(screen.getByText(COMMAND)).toBeTruthy();
        expect(screen.queryByTestId('perm-show-command')).toBeNull();
        expect(screen.getByText(t('skill.ask.alwaysIrreversible'))).toBeTruthy();
    });

    it.each([
        ['perm-allow', { approved: true, always: false }],
        ['perm-always', { approved: true, always: true }],
        ['perm-always-changes', { approved: true, always: true, changes: true }],
        ['perm-deny', { approved: false, always: false }],
    ])('%s sends what the desktop sends', async (button, answer) => {
        const client = await ask();
        if (button === 'perm-always-changes') await fireEvent.press(screen.getByText(t('prompt.files.more')));
        await fireEvent.press(screen.getByTestId(button));
        await waitFor(() => expect(client.confirmations).toEqual([{ session_id: 'c1', confirm_id: 'p1', ...answer }]));
    });
});

describeNative('the sign-in card', () => {
    const prompt = { id: 'p1', skill: { name: NAME, sign_in: true } } as GaiaNotification;
    const step = (over: object) => skillSetup({ steps: [skillStep({ id: 'tok', kind: 'token', ...over })] });
    const live = { phase: 'waiting' as const, code: '', link: '', note: '', ask_when_done: false };

    async function show(answers: Record<string, ReturnType<typeof step>>) {
        const onAnswer = jest.fn();
        const runSetup = jest.fn(async (_n: string, r: { action: string }) => answers[r.action]!);
        const last = () => runSetup.mock.results.at(-1)!.value;
        await mountWith(createFakeClient({ skills: { runSetup, getSetup: last } as never }), <SkillSignInPrompt prompt={prompt} onAnswer={onAnswer} />);
        return { onAnswer, runSetup };
    }

    it('does not take the old "done" for a new sign-in, and goes on once a token is saved', async () => {
        const { onAnswer } = await show({ look: step({ state: 'done' }), token: step({ state: 'done' }) });
        const field = await screen.findByTestId('step-token');
        expect(onAnswer).not.toHaveBeenCalled();
        await fireEvent.changeText(field, 'tok-1');
        await fireEvent.press(screen.getByTestId('step-save-token'));
        await waitFor(() => expect(onAnswer.mock.calls).toEqual([['once']]));
    });

    it('does not go on by itself after a cancelled sign-in', async () => {
        const waiting = skillSetup({ steps: [skillStep({ id: 'in', kind: 'sign_in', live })] });
        const before = skillSetup({ steps: [skillStep({ id: 'in', kind: 'sign_in', state: 'done' })] });
        const { onAnswer } = await show({ look: waiting, cancel: before });
        await fireEvent.press(await screen.findByTestId('step-cancel'));
        await act(async () => undefined);
        expect(await screen.findByTestId('step-sign-in')).toBeTruthy();
        expect(onAnswer).not.toHaveBeenCalled();
        await fireEvent.press(screen.getByTestId('sign-in-skip'));
        expect(onAnswer.mock.calls).toEqual([['deny']]);
    });
});
