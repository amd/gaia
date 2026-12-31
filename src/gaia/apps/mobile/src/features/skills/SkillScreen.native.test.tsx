// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen, waitFor } from '@testing-library/react-native';
import * as Clipboard from 'expo-clipboard';
import { router } from 'expo-router';
import { Platform } from 'react-native';

import { GaiaApiError } from '@/api/errors';
import { createFakeClient } from '@/api/fake';
import type { SkillsClient } from '@/api/skills';
import { translator } from '@/i18n/useT';
import { openLinkFromPress } from '@/platform/openLink';
import { useNewChatPromptStore } from '@/state/newChatPrompt';
import { mountWith, skillAccess, skillSetup, skillStep } from '@/test-support/skills';

import { SkillScreen } from './SkillScreen';

jest.mock('expo-clipboard', () => ({ setStringAsync: jest.fn(() => Promise.resolve(true)) }));
jest.mock('expo-router', () => ({ router: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/platform/openLink', () => ({ openLinkFromPress: jest.fn() }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const NAME = 'acme-tracker';
const TOKEN = 'tok-secret-123';

async function open(over: { [K in keyof SkillsClient]?: jest.Mock } = {}, setup = skillSetup(), access = skillAccess()) {
    const calls = {
        runSetup: jest.fn(async () => setup),
        getSetup: jest.fn(async () => setup),
        getAccess: jest.fn(async () => access),
        getActivity: jest.fn(async () => ({ name: NAME, lines: [] })),
        setLevel: jest.fn(async () => skillAccess({ level: 'read-write' })),
        ...over,
    };
    const onClose = jest.fn();
    const queryClient = await mountWith(createFakeClient({ skills: calls }), <SkillScreen name={NAME} setupFirst={false} onClose={onClose} />);
    await screen.findByText(t('skill.level.title'));
    return { calls, onClose, queryClient };
}

describeNative('SkillScreen', () => {
    it('asks before raising to read and write, and lowers at once', async () => {
        const { calls } = await open();
        await fireEvent.press(screen.getByLabelText(t('skill.level.readWrite')));
        expect(await screen.findByText(t('skill.confirm.writeBody'))).toBeTruthy();
        expect(calls.setLevel).not.toHaveBeenCalled();
        await fireEvent.press(screen.getByTestId('confirm-no'));
        expect(calls.setLevel).not.toHaveBeenCalled();

        // The sheet slides away first, and hides the screen from readers until it has.
        await fireEvent.press(await screen.findByLabelText(t('skill.level.readWrite')));
        await fireEvent.press(await screen.findByTestId('confirm-yes'));
        await waitFor(() => expect(calls.setLevel).toHaveBeenCalledWith(NAME, 'read-write', true));

        await waitFor(() => expect(screen.getByText(t('skill.level.readWriteNote'))).toBeTruthy());
        await fireEvent.press(await screen.findByLabelText(t('skill.level.off')));
        await waitFor(() => expect(calls.setLevel).toHaveBeenLastCalledWith(NAME, 'off'));
    });

    it('shows the exact install commands and sends back the approval they came with', async () => {
        const step = skillStep({ id: 'cli', program: 'acme', can_run: true, commands: ['pip install acme-cli'], approval: 'approve-1' });
        const { calls } = await open({}, skillSetup({ status: 'needs_setup', steps: [step] }));
        expect(screen.getByText('pip install acme-cli')).toBeTruthy();
        await fireEvent.press(screen.getByTestId('step-install'));
        expect(calls.runSetup).toHaveBeenLastCalledWith(NAME, { action: 'install', step: 'cli', approval: 'approve-1' });
    });

    it('sends the token once, and keeps it nowhere: not the field, the cache or the error', async () => {
        const setup = skillSetup({ status: 'needs_setup', steps: [skillStep({ id: 'tok', kind: 'token' })] });
        const runSetup = jest.fn(async (_name: string, request: { action: string }) => {
            if (request.action === 'token') throw new GaiaApiError(400, `The service refused ${TOKEN}`);
            return setup;
        });
        const { queryClient } = await open({ runSetup }, setup);
        const field = screen.getByTestId('step-token');
        expect(field.props.secureTextEntry).toBe(true);
        await fireEvent.changeText(field, TOKEN);
        await fireEvent.press(screen.getByTestId('step-save-token'));

        expect(runSetup).toHaveBeenLastCalledWith(NAME, { action: 'token', step: 'tok', token: TOKEN });
        expect(await screen.findByText(/The service refused/)).toBeTruthy();
        expect(screen.getByTestId('step-token').props.value).toBe('');
        expect(JSON.stringify(screen.toJSON())).not.toContain(TOKEN);
        const cached = [...queryClient.getQueryCache().getAll(), ...queryClient.getMutationCache().getAll()].map((e) => [e.state, 'queryKey' in e ? e.queryKey : null]);
        expect(JSON.stringify(cached)).not.toContain(TOKEN);
    });

    it('shows a sign-in’s code, copies it, and opens the page on this phone', async () => {
        const live = { phase: 'waiting' as const, code: 'ABCD-1234', link: 'https://acme.example/device', note: '', ask_when_done: true };
        const { calls } = await open({}, skillSetup({ status: 'signed_out', steps: [skillStep({ id: 'in', kind: 'sign_in', live })] }));
        expect(screen.getByTestId('step-code').props.children).toBe('ABCD-1234');
        await fireEvent.press(screen.getByTestId('step-open-link'));
        expect(Clipboard.setStringAsync).toHaveBeenCalledWith('ABCD-1234');
        expect(openLinkFromPress).toHaveBeenCalledWith('https://acme.example/device');
        await fireEvent.press(screen.getByTestId('step-finished'));
        expect(calls.runSetup).toHaveBeenLastCalledWith(NAME, { action: 'finished', step: 'in' });
    });

    it('says a sign-in page on the PC is finished there, with no button to open it', async () => {
        const live = { phase: 'waiting' as const, code: '', link: 'http://127.0.0.1:8123/start', note: '', ask_when_done: true };
        await open({}, skillSetup({ status: 'signed_out', steps: [skillStep({ id: 'in', kind: 'sign_in', live })] }));
        expect(screen.getByText(t('mem.toast.pcOnly'))).toBeTruthy();
        expect(screen.queryByTestId('step-open-link')).toBeNull();
        expect(screen.getByTestId('step-finished')).toBeTruthy();
    });

    it('tries the skill in a new chat, once it is set up and not off', async () => {
        await open();
        await fireEvent.press(screen.getByTestId('skill-try'));
        expect(useNewChatPromptStore.getState().prompt).toBe(t.bare('settings.skills.tryPrompt', { name: NAME }));
        expect(router.replace).toHaveBeenCalledWith('/new');
    });

    it.each([
        ['off', skillSetup(), skillAccess({ level: 'off' })],
        ['not set up', skillSetup({ status: 'needs_setup' }), skillAccess()],
    ])('can’t try a skill that is %s', async (_why, setup, access) => {
        await open({}, setup, access);
        expect(screen.getByTestId('skill-try')).toBeDisabled();
    });

    it('asks before calling a command a read, and marks a change at once', async () => {
        const command = (id: string, kind: 'read' | 'change') => ({ id, kind, label: id, command: `acme ${id}`, sorted_by_person: false, template: '' });
        const access = skillAccess({ commands: [command('list', 'read'), command('add', 'change')] });
        const sortCommand = jest.fn(async () => access);
        await open({ sortCommand }, undefined, access);
        await fireEvent.press(screen.getByTestId('skill-commands'));
        await fireEvent.press(screen.getByTestId('sort-list'));
        await waitFor(() => expect(sortCommand).toHaveBeenLastCalledWith(NAME, 'list', 'change'));
        await fireEvent.press(screen.getByTestId('sort-add'));
        expect(sortCommand).toHaveBeenCalledTimes(1);
        await fireEvent.press(await screen.findByTestId('confirm-yes'));
        await waitFor(() => expect(sortCommand).toHaveBeenLastCalledWith(NAME, 'add', 'read', true));
    });

    it('drops a kept Always run, and turns use-instead on', async () => {
        const access = skillAccess({ always_run: [{ action: 'add', all_changes: false, label: 'Add a comment', granted_at: '', via: '' }], overlaps: ['notes'] });
        const dropAlwaysRun = jest.fn(async () => access);
        const useInstead = jest.fn(async () => access);
        await open({ dropAlwaysRun, useInstead }, undefined, access);
        await fireEvent.press(screen.getByTestId('ask-again-add'));
        await waitFor(() => expect(dropAlwaysRun).toHaveBeenCalledWith(NAME, 'add', false));
        await waitFor(() => expect(screen.getByTestId('skill-use-instead').props.accessibilityState?.disabled).toBeFalsy());
        await fireEvent.press(screen.getByTestId('skill-use-instead'));
        await waitFor(() => expect(useInstead).toHaveBeenCalledWith(NAME, true));
    });

    it('says why scripts stay off after checking them', async () => {
        const trustCode = jest.fn(async () => ({ name: NAME, trusted: false, reason: 'It reaches the network.', findings: [], verdict: 'REVIEW' }));
        await open({ trustCode }, undefined, skillAccess({ code_on: false }));
        await fireEvent.press(screen.getByTestId('skill-check-scripts'));
        expect(await screen.findByText('It reaches the network.')).toBeTruthy();
    });

    it('waits for a check that is under way instead of calling it a refusal', async () => {
        const off = (why: string) => skillAccess({ code_on: false, safety: { ...skillAccess().safety, result: 'review', why } });
        const getAccess = jest.fn(async () => off('running')).mockResolvedValueOnce(off('unproven_model'));
        const trustCode = jest.fn(async () => ({ name: NAME, trusted: false, reason: 'Still running.', findings: [], verdict: 'CHECKING' }));
        await open({ trustCode, getAccess }, undefined, off('unproven_model'));
        await fireEvent.press(screen.getByTestId('skill-check-scripts'));
        await waitFor(() => expect(screen.getByText(new RegExp(t('skill.why.running')))).toBeTruthy());
        expect(screen.queryByTestId('skill-error')).toBeNull();
        expect(screen.getByTestId('skill-check-scripts')).toBeDisabled();
        getAccess.mockResolvedValue(skillAccess());
        await waitFor(() => expect(screen.queryByTestId('skill-check-scripts')).toBeNull(), { timeout: 5000 });
    });

    it('stops asking once the skill was removed somewhere else during a check', async () => {
        let removed = false;
        const answer = <T,>(value: T) => jest.fn(async () => {
            if (removed) throw new GaiaApiError(404, 'It is not there.');
            return value;
        });
        const running = skillAccess({ code_on: false, safety: { ...skillAccess().safety, result: 'review', why: 'running' } });
        const getAccess = answer(running);
        const getSetup = answer(skillSetup());
        await open({ getAccess, getSetup });
        await waitFor(() => expect(getSetup).toHaveBeenCalled());
        removed = true;
        const before = [getAccess.mock.calls.length, getSetup.mock.calls.length];
        await waitFor(() => {
            expect(getAccess.mock.calls.length).toBeGreaterThan(before[0]);
            expect(getSetup.mock.calls.length).toBeGreaterThan(before[1]);
        }, { timeout: 8000 });
        expect(await screen.findByTestId('skill-error')).toBeTruthy();
        const asked = [getAccess.mock.calls.length, getSetup.mock.calls.length];
        await new Promise((done) => setTimeout(done, 5500));
        expect([getAccess.mock.calls.length, getSetup.mock.calls.length]).toEqual(asked);
    }, 30000);

    it('removes only after asking, then leaves', async () => {
        const remove = jest.fn(async () => undefined);
        const { onClose } = await open({ remove });
        await fireEvent.press(screen.getByTestId('skill-remove'));
        expect(remove).not.toHaveBeenCalled();
        await fireEvent.press(await screen.findByTestId('confirm-yes'));
        await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
        expect(remove).toHaveBeenCalledWith(NAME);
    });

    it('checks again and signs out', async () => {
        const { calls } = await open({}, skillSetup({ steps: [skillStep({ id: 'in', kind: 'sign_in', state: 'done' })] }));
        await fireEvent.press(screen.getByTestId('skill-check-again'));
        expect(calls.runSetup).toHaveBeenLastCalledWith(NAME, { action: 'test', step: '' });
        await fireEvent.press(screen.getByTestId('skill-sign-out'));
        expect(calls.runSetup).toHaveBeenLastCalledWith(NAME, { action: 'disconnect', step: '' });
    });
});
