// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import type { AddedSkill } from '@webui/types/api.gen';

import type { SkillLevel } from '@/api/skills';
import { skillKeys, useAddedSkills, useChatSkillLevels, useSkillsClient } from '@/data';
import { describeError, useT } from '@/i18n/useT';
import { Button, Notice, Row, SegmentedControl, Sheet, SmallButton, Stack, Text } from '@/ui';
import { Sparkles } from '@/ui/icons';

import { openSkill } from './openSkill';
import { SkillStatusMark } from './parts';
import { chatLevel, levelOptions, levelsUpTo, ownLevel, wantsSetup } from './skillText';
import { useWork } from './useWork';

/** This chat's added skills: whether each works, and a lower level for this chat alone. */
export function SkillsChip({ sessionId }: { sessionId: string }) {
    const t = useT();
    const queryClient = useQueryClient();
    const skills = useSkillsClient();
    const added = useAddedSkills();
    const list = added.data?.skills ?? [];
    const chat = useChatSkillLevels(sessionId, list.length > 0);
    const [open, setOpen] = useState(false);
    const { error, run } = useWork();
    if (list.length === 0) return null;

    const levels = chat.data ?? {};
    const count = { on: list.filter((s) => chatLevel(s, levels) !== 'off').length, all: list.length };
    const native = added.data?.agent === 'gaiacpp';
    const shownError = error ?? (chat.error ? describeError(chat.error, t) : null);

    const show = () => {
        setOpen(true);
        void queryClient.invalidateQueries({ queryKey: skillKeys.added });
        void queryClient.invalidateQueries({ queryKey: skillKeys.chat(sessionId) });
    };
    const go = (skill: AddedSkill, setup: boolean) => {
        setOpen(false);
        openSkill(skill.name, setup);
    };
    const set = (skill: AddedSkill, level: SkillLevel) =>
        run(async () => {
            const next = await skills().setChatLevel(sessionId, skill.name, level === ownLevel(skill) ? null : level);
            await queryClient.cancelQueries({ queryKey: skillKeys.chat(sessionId) });
            queryClient.setQueryData(skillKeys.chat(sessionId), next.skill_levels);
        });

    return (
        <>
            <SmallButton icon={Sparkles} label={`${count.on}/${count.all}`} accessibilityLabel={t('skill.chip.label', count)} onPress={show} testID="skills-chip" />
            <Sheet open={open} onClose={() => setOpen(false)} title={t('skill.chip.title')}>
                <Stack gap="lg">
                    {!native ? <Notice tone="info" role="status" message={t('skill.needsNative')} testID="chip-needs-native" /> : null}
                    {list.map((s) => (
                        <Stack key={s.name} gap="sm">
                            <Row gap="md" justify="between">
                                <Stack flex={1}>
                                    <Button label={s.name} variant="ghost" onPress={() => go(s, false)} testID={`chip-open-${s.name}`} />
                                </Stack>
                                <SkillStatusMark status={s.status} />
                            </Row>
                            {wantsSetup(s.status) ? (
                                <Button label={t('skill.continueSetup')} variant="secondary" full wrap onPress={() => go(s, true)} testID={`chip-setup-${s.name}`} />
                            ) : ownLevel(s) !== 'off' ? (
                                <SegmentedControl
                                    options={levelOptions(levelsUpTo(ownLevel(s)), t)}
                                    value={chatLevel(s, levels)}
                                    onChange={(level) => void set(s, level as SkillLevel)}
                                    accessibilityLabel={t('skill.chip.levelAria', { name: s.name })}
                                    disabled={!native}
                                    testID={`chip-level-${s.name}`}
                                />
                            ) : null}
                        </Stack>
                    ))}
                    <Text role="caption" tone="muted">
                        {t('skill.chip.note')}
                    </Text>
                    {shownError ? <Notice tone="danger" message={shownError} testID="chip-error" /> : null}
                </Stack>
            </Sheet>
        </>
    );
}
