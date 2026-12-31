// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AgentStep } from '@webui/types';

import { useT } from '@/i18n/useT';
import { Notice } from '@/ui';

import { openSkill } from './openSkill';

/** A change the skill's level stopped: said where the person looks, asking nothing. */
export function SkillNotDone({ skill }: { skill: NonNullable<AgentStep['skillNotDone']> }) {
    const t = useT();
    const what = skill.sentence ? `${t('skill.activity.notDone')}: \u2068${skill.sentence}\u2069. ` : '';
    return (
        <Notice
            tone="info"
            role="note"
            message={what + t('skill.notAllowed', { name: skill.name })}
            action={{ label: t('skill.openSettings'), onPress: () => openSkill(skill.name) }}
            testID="skill-not-done"
        />
    );
}
