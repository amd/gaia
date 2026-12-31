// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, screen, waitFor } from '@testing-library/react-native';
import { router } from 'expo-router';
import { Platform } from 'react-native';

import { createFakeClient } from '@/api/fake';
import type { SkillsClient } from '@/api/skills';
import { translator } from '@/i18n/useT';
import { pickSkillFile } from '@/platform/pickSkillFile';
import { useNewChatPromptStore } from '@/state/newChatPrompt';
import { addedSkill, mountWith, reviewEntry } from '@/test-support/skills';

import Skills from './Skills';

jest.mock('expo-router', () => ({ router: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/platform/pickSkillFile', () => ({ pickSkillFile: jest.fn() }));
jest.mock('../targets', () => ({ SettingsAnchor: ({ children }: { children: unknown }) => children }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const pick = pickSkillFile as jest.Mock;
const FILE = { uri: 'file:///cache/skill.zip', name: 'acme-tracker.zip' };

const mount = (over: Partial<SkillsClient> = {}) =>
    mountWith(
        createFakeClient({
            skills: {
                listAdded: async () => ({ agent: 'gaiacpp', skills: [addedSkill({ status: 'signed_out' })] }),
                getFiles: async () => ({ enabled: true }),
                getReviewer: async () => ({ model: 'Test-Model', hosted: true }),
                ...over,
            },
        }),
        <Skills />,
    );

describeNative('Skills settings', () => {
    it('lists each skill with its state and level, and says a hosted model reads the files', async () => {
        await mount();
        expect(await screen.findByText('acme-tracker')).toBeTruthy();
        expect(screen.getByText(t('skill.status.signedOut'))).toBeTruthy();
        expect(screen.getByText(t('skill.level.readWrite'))).toBeTruthy();
        expect(await screen.findByText(t('skill.drop.hosted', { model: 'Test-Model' }))).toBeTruthy();
        await fireEvent.press(screen.getByTestId('skill-acme-tracker'));
        expect(router.push).toHaveBeenCalledWith({ pathname: '/settings/skill/[name]', params: { name: 'acme-tracker' } });
        expect(screen.queryByText(t('skill.needsNative'))).toBeNull();
    });

    it('says levels need the native agent when chats run on the other one', async () => {
        await mount({ listAdded: async () => ({ agent: 'gaiapy', skills: [addedSkill()] }) });
        expect(await screen.findByText(t('skill.needsNative'))).toBeTruthy();
    });

    it('tries a skill in a new chat, without opening its screen', async () => {
        (router.push as jest.Mock).mockClear();
        await mount();
        await fireEvent.press(await screen.findByTestId('skill-try-acme-tracker'));
        expect(useNewChatPromptStore.getState().prompt).toBe(t.bare('settings.skills.tryPrompt', { name: 'acme-tracker' }));
        expect(router.replace).toHaveBeenCalledWith('/new');
        expect(router.push).not.toHaveBeenCalled();
    });

    it('shows a file picker that failed', async () => {
        pick.mockRejectedValueOnce(new Error('No file picker on this phone'));
        await mount();
        await fireEvent.press(await screen.findByTestId('skill-add'));
        expect(await screen.findByText(/No file picker on this phone/)).toBeTruthy();
    });

    it('turns adding from a file off, and on again only when a skill is picked', async () => {
        const setFiles = jest.fn(async (enabled: boolean) => ({ enabled }));
        const preview = async () => ({ link: '', pin: 'p', source: '', warning: '', skills: [reviewEntry()] });
        await mount({ setFiles, preview });
        await fireEvent.press(await screen.findByTestId('skill-files'));
        await waitFor(() => expect(setFiles).toHaveBeenLastCalledWith(false));
        pick.mockResolvedValueOnce(null).mockResolvedValueOnce(FILE);
        await fireEvent.press(await screen.findByTestId('skill-add'));
        expect(setFiles).toHaveBeenCalledTimes(1);
        await fireEvent.press(await screen.findByTestId('skill-add'));
        expect(await screen.findByTestId('skill-review-add')).toBeTruthy();
        expect(setFiles).toHaveBeenLastCalledWith(true);
    });

    it('picks a zip, reviews it, adds it and opens its setup', async () => {
        pick.mockResolvedValueOnce(null).mockResolvedValueOnce(FILE);
        const preview = jest.fn(async () => ({ link: '', pin: 'p', source: '', warning: '', skills: [reviewEntry()] }));
        await mount({ preview, add: async () => ({ added: [{ name: 'acme-tracker' }], failed: {} }) as never });
        await fireEvent.press(await screen.findByTestId('skill-add'));
        expect(preview).not.toHaveBeenCalled();
        await fireEvent.press(await screen.findByTestId('skill-add'));
        await fireEvent.press(await screen.findByTestId('skill-review-add'));
        await waitFor(() => expect(router.push).toHaveBeenLastCalledWith({ pathname: '/settings/skill/[name]', params: { name: 'acme-tracker', setup: '1' } }));
        expect(await screen.findByTestId('skill-files')).toBeTruthy();
    });
});
