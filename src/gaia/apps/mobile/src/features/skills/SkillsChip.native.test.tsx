// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { router } from 'expo-router';
import { Platform } from 'react-native';

import { createFakeClient } from '@/api/fake';
import { translator } from '@/i18n/useT';
import { addedSkill, mountWith } from '@/test-support/skills';

import { SkillNotDone } from './SkillNotDone';
import { SkillsChip } from './SkillsChip';

jest.mock('expo-router', () => ({ router: { push: jest.fn() } }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');

describeNative('SkillsChip', () => {
    it('is hidden with no added skills', async () => {
        await mountWith(createFakeClient(), <SkillsChip sessionId="c1" />);
        await act(async () => undefined);
        expect(screen.queryByTestId('skills-chip')).toBeNull();
    });

    it('lowers one skill for this chat, and back to its own level with null', async () => {
        const setChatLevel = jest.fn(async (_id: string, skill: string, level: string | null) => ({ session_id: 'c1', skill_levels: level ? { [skill]: level } : {} }) as never);
        const client = createFakeClient({
            skills: {
                listAdded: async () => ({ agent: 'gaiacpp', skills: [addedSkill({ level: 'read-only' }), addedSkill({ name: 'acme-notes', status: 'needs_setup' })] }),
                getChatLevels: async () => ({ session_id: 'c1', skill_levels: {} }),
                setChatLevel,
            },
        });
        await mountWith(client, <SkillsChip sessionId="c1" />);
        const chip = await screen.findByTestId('skills-chip');
        expect(screen.getByText('2/2')).toBeTruthy();
        await fireEvent.press(chip);

        await screen.findByLabelText(t('skill.level.off'));
        expect(screen.queryByText(t('skill.needsNative'))).toBeNull();
        expect(screen.queryByLabelText(t('skill.level.readWrite'))).toBeNull();
        await fireEvent.press(screen.getByLabelText(t('skill.level.off')));
        await waitFor(() => expect(setChatLevel).toHaveBeenLastCalledWith('c1', 'acme-tracker', 'off'));
        await waitFor(() => expect(screen.getByText('1/2', { includeHiddenElements: true })).toBeTruthy());
        await fireEvent.press(screen.getByLabelText(t('skill.level.readOnly')));
        await waitFor(() => expect(setChatLevel).toHaveBeenLastCalledWith('c1', 'acme-tracker', null));

        await fireEvent.press(screen.getByTestId('chip-setup-acme-notes'));
        expect(router.push).toHaveBeenCalledWith({ pathname: '/settings/skill/[name]', params: { name: 'acme-notes', setup: '1' } });
    });

    it('says levels need the native agent, and locks them, when chats run on the other one', async () => {
        const setChatLevel = jest.fn();
        const client = createFakeClient({
            skills: {
                listAdded: async () => ({ agent: 'gaiapy', skills: [addedSkill()] }),
                getChatLevels: async () => ({ session_id: 'c1', skill_levels: {} }),
                setChatLevel,
            },
        });
        await mountWith(client, <SkillsChip sessionId="c1" />);
        await fireEvent.press(await screen.findByTestId('skills-chip'));
        expect(await screen.findByText(t('skill.needsNative'))).toBeTruthy();
        const off = screen.getByLabelText(t('skill.level.off'));
        expect(off).toBeDisabled();
        await fireEvent.press(off);
        expect(setChatLevel).not.toHaveBeenCalled();
    });
});

describeNative('SkillNotDone', () => {
    it('says what wasn’t done and opens the skill', async () => {
        await mountWith(createFakeClient(), <SkillNotDone skill={{ name: 'acme-tracker', sentence: 'Add a comment to AT-1', why: 'level' }} />);
        expect(screen.getByText(/Not done: .*Add a comment to AT-1/)).toBeTruthy();
        await fireEvent.press(screen.getByText(t('skill.openSettings')));
        expect(router.push).toHaveBeenLastCalledWith({ pathname: '/settings/skill/[name]', params: { name: 'acme-tracker' } });
    });
});
