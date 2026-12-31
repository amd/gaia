// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import type { SkillLinkAddResponse } from '@webui/types/api.gen';

import type { SkillFile } from '@/api/skills';
import { skillKeys, useAddedSkills, useSkillFiles, useSkillReviewer, useSkillsClient } from '@/data';
import { openSkill } from '@/features/skills/openSkill';
import { SkillStatusMark } from '@/features/skills/parts';
import { SkillReview } from '@/features/skills/SkillReview';
import { LEVEL_LABEL, wantsSetup } from '@/features/skills/skillText';
import { trySkill } from '@/features/skills/trySkill';
import { useWork } from '@/features/skills/useWork';
import { describeError, useT } from '@/i18n/useT';
import { pickSkillFile } from '@/platform/pickSkillFile';
import { Button, Card, ListRow, ListSkeleton, Notice, Stack, Switch, Text, useBackStep } from '@/ui';

import { SettingsAnchor } from '../targets';

/** The added skills, whether each works, and adding one from a .zip on this phone. */
export default function Skills() {
    const t = useT();
    const queryClient = useQueryClient();
    const skills = useSkillsClient();
    const added = useAddedSkills();
    const files = useSkillFiles();
    const filesOn = files.data?.enabled === true;
    const reviewer = useSkillReviewer(files.data !== undefined);
    const [file, setFile] = useState<SkillFile | null>(null);
    const [failed, setFailed] = useState<string | null>(null);
    const { busy, error, run } = useWork();

    useBackStep(() => {
        if (!file) return false;
        setFile(null);
        return true;
    });

    const turnFiles = async (on: boolean) => {
        queryClient.setQueryData(skillKeys.files, await skills().setFiles(on));
    };

    // Adding one turns adding from a file on.
    const pick = () =>
        run(async () => {
            setFailed(null);
            const picked = await pickSkillFile();
            if (!picked) return;
            if (!filesOn) await turnFiles(true);
            setFile(picked);
        });

    const onAdded = (result: SkillLinkAddResponse) => {
        setFile(null);
        void queryClient.invalidateQueries({ queryKey: skillKeys.all });
        const notAdded = Object.entries(result.failed);
        if (notAdded.length > 0) setFailed(notAdded.map(([name, why]) => `${name}: ${why}`).join(' '));
        else if (result.added.length === 1) openSkill(result.added[0]!.name, true);
    };

    if (file) {
        return (
            <Stack gap="lg" padding="lg">
                <Text role="title" weight="semibold" accessibilityRole="header">
                    {t('skill.addTitle')}
                </Text>
                <SkillReview file={file} onAdded={onAdded} onCancel={() => setFile(null)} />
            </Stack>
        );
    }

    const list = added.data?.skills ?? [];
    const readError = added.error ?? files.error;
    const shownError = error ?? failed ?? (readError ? describeError(readError, t) : null);
    return (
        <Stack gap="lg" paddingY="lg">
            <Stack gap="lg" paddingX="lg">
                <Text role="label" tone="secondary">
                    {t('settings.skills.lede')}
                </Text>
                {shownError ? <Notice tone="danger" message={shownError} testID="skills-error" /> : null}
                {list.length > 0 && added.data?.agent !== 'gaiacpp' ? <Notice tone="info" role="status" message={t('skill.needsNative')} testID="skills-needs-native" /> : null}
            </Stack>
            {added.isPending ? <ListSkeleton /> : null}
            {list.map((s) => (
                <ListRow
                    key={s.name}
                    title={s.name}
                    subtitle={s.status !== 'off' && s.level ? t(LEVEL_LABEL[s.level]) : undefined}
                    trailing={
                        <Stack gap="xs" align="end">
                            <SkillStatusMark status={s.status} />
                            <Button
                                label={t('settings.skills.try')}
                                accessibilityLabel={t('settings.skills.useAria', { name: s.name })}
                                variant="secondary"
                                size="sm"
                                onPress={() => trySkill(s.name, t)}
                                testID={`skill-try-${s.name}`}
                            />
                        </Stack>
                    }
                    trailingControls
                    onPress={() => openSkill(s.name, wantsSetup(s.status))}
                    testID={`skill-${s.name}`}
                />
            ))}
            {files.data ? (
                <SettingsAnchor name="files">
                    <Stack paddingX="lg">
                        <Card>
                            <Stack gap="md">
                                <Switch
                                    label={t('skill.files.title')}
                                    value={filesOn}
                                    disabled={busy}
                                    onValueChange={(on) => void run(() => turnFiles(on))}
                                    testID="skill-files"
                                />
                                <Button label={t('skill.addTitle')} full wrap busy={busy} onPress={() => void pick()} testID="skill-add" />
                                {reviewer.data?.hosted ? (
                                    <Text role="caption" tone="muted">
                                        {t('skill.drop.hosted', { model: reviewer.data.model })}
                                    </Text>
                                ) : null}
                                <Text role="caption" tone="muted">
                                    {t('settings.skills.link.trust')}
                                </Text>
                            </Stack>
                        </Card>
                    </Stack>
                </SettingsAnchor>
            ) : null}
        </Stack>
    );
}
