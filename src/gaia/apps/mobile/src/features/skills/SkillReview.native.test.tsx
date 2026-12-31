// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { Platform } from 'react-native';

import type { SkillLinkEntry } from '@webui/types/api.gen';

import { createFakeClient } from '@/api/fake';
import type { SkillsClient } from '@/api/skills';
import { translator } from '@/i18n/useT';
import { mountWith, reviewEntry, skillSafety } from '@/test-support/skills';

import { CHECK_POLL_MS, SkillReview } from './SkillReview';

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const FILE = { uri: 'file:///cache/skill.zip', name: 'acme-tracker.zip' };

async function review(skills: SkillLinkEntry[], over: Partial<SkillsClient> = {}) {
    const calls = {
        preview: jest.fn(async () => ({ link: '', pin: 'pin-1', source: '', warning: '', skills })),
        add: jest.fn(async () => ({ added: [{ name: 'acme-tracker' }], failed: {} }) as never),
        ...over,
    };
    const onAdded = jest.fn();
    await mountWith(createFakeClient({ skills: calls }), <SkillReview file={FILE} onAdded={onAdded} onCancel={jest.fn()} />);
    return { calls, onAdded };
}

describeNative('SkillReview', () => {
    it('adds with the preview’s pin, and names what it replaces', async () => {
        const { calls, onAdded } = await review([reviewEntry({ installed: true, installed_from: 'a folder' })]);
        const add = await screen.findByTestId('skill-review-add');
        expect(screen.getByText(t('skill.review.replace'))).toBeTruthy();
        await fireEvent.press(add);
        await waitFor(() => expect(onAdded).toHaveBeenCalledTimes(1));
        expect(calls.add).toHaveBeenCalledWith(FILE, 'pin-1', ['acme-tracker'], ['acme-tracker']);
        expect(calls.preview).toHaveBeenCalledTimes(1);
    });

    it('offers no add for a blocked skill', async () => {
        await review([reviewEntry({ safety: skillSafety({ result: 'blocked', why: 'review_harmful' }) })]);
        expect(await screen.findByText(t('skill.why.harmful'))).toBeTruthy();
        expect(screen.queryByTestId('skill-review-add')).toBeNull();
        expect(screen.getByText(t('skill.close'))).toBeTruthy();
    });

    it('keeps the details behind a tap: commands, what was noticed, and which model read it', async () => {
        await review([reviewEntry({
            safety: skillSafety({
                hosted: true,
                commands: [{ id: 'add', kind: 'change', label: 'Add a comment', command: 'acme comment add', template: '', flagged: '' }],
                concerns: [{ check: 'c', file: 'run.py', line: 3, result: 'concern', why: 'It writes files' }],
            }),
        })]);
        const details = await screen.findByTestId('skill-review-details');
        expect(screen.queryByText('acme comment add')).toBeNull();
        await fireEvent.press(details);
        expect(screen.getByText('acme comment add')).toBeTruthy();
        expect(screen.getByText(/It writes files/)).toBeTruthy();
        expect(screen.getByText(t('skill.review.readByHosted', { model: 'Test-Model' }))).toBeTruthy();
    });

    it('waits for the running check, then says how it ended', async () => {
        const safety = skillSafety({ result: 'review', why: 'running' });
        const getCheck = jest.fn(async () => ({ check_id: 'c1', done: true, safety: skillSafety() }));
        await review([reviewEntry({ has_code: true, check_id: 'c1', safety })], { getCheck });
        expect(await screen.findByText(t('skill.review.addWithoutScripts'))).toBeTruthy();
        await waitFor(() => expect(screen.getByText(t('skill.safety.passed'))).toBeTruthy(), { timeout: CHECK_POLL_MS * 4 });
        expect(screen.getByText(t('skill.review.add'))).toBeTruthy();
    }, 20_000);

    it('says why nothing was added', async () => {
        const { onAdded } = await review([reviewEntry()], { add: async () => ({ added: [], failed: { 'acme-tracker': 'It changed since you looked.' } }) });
        await fireEvent.press(await screen.findByTestId('skill-review-add'));
        expect(await screen.findByText(/It changed since you looked/)).toBeTruthy();
        expect(onAdded).not.toHaveBeenCalled();
        await act(async () => undefined);
    });
});
