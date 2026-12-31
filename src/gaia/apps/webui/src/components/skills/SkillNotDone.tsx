// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AgentStep } from '../../types';
import { useT } from '../../i18n/useT';
import { useSkillDialogStore } from '../../stores/skillDialogStore';

/** A change the skill's level stopped: said where the person looks, asking nothing. */
export function SkillNotDone({ skill }: { skill: NonNullable<AgentStep['skillNotDone']> }) {
    const t = useT();
    return (
        <div className="flow-tool-offer" role="note">
            <span>
                {skill.sentence ? <>{t('skill.activity.notDone')}: <bdi>{skill.sentence}</bdi>. </> : null}
                {t('skill.notAllowed', { name: skill.name })}
            </span>
            <button type="button" className="btn-secondary" onClick={() => useSkillDialogStore.getState().open({ kind: 'skill', name: skill.name })}>
                {t('skill.openSettings')}
            </button>
        </div>
    );
}
