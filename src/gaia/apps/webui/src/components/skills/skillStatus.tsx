// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { AddedSkill } from '../../types/api.gen';
import type { MessageKey } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import type { SkillLevel } from '../../services/skillsApi';
import './skills.css';

type Status = AddedSkill['status'];

const STATUS: Record<Status, { label: MessageKey; tone: 'good' | 'wait' | 'bad' | 'off' }> = {
    working: { label: 'skill.status.working', tone: 'good' },
    needs_setup: { label: 'skill.status.needsSetup', tone: 'wait' },
    waiting_for_skill: { label: 'skill.status.waitingForSkill', tone: 'wait' },
    not_checked: { label: 'skill.status.notChecked', tone: 'wait' },
    signed_out: { label: 'skill.status.signedOut', tone: 'bad' },
    setup_failed: { label: 'skill.status.setupFailed', tone: 'bad' },
    not_working: { label: 'skill.status.notWorking', tone: 'bad' },
    scripts_off: { label: 'skill.status.scriptsOff', tone: 'off' },
    off: { label: 'skill.status.off', tone: 'off' },
};

export const LEVELS: SkillLevel[] = ['off', 'read-only', 'read-write'];

export const LEVEL_LABEL: Record<SkillLevel, MessageKey> = {
    off: 'skill.level.off',
    'read-only': 'skill.level.readOnly',
    'read-write': 'skill.level.readWrite',
};

/** Whether opening the skill should land on its setup steps. */
export const wantsSetup = (status: Status) => status === 'needs_setup' || status === 'setup_failed' || status === 'waiting_for_skill';

export function SkillStatusMark({ status, detail }: { status: Status; detail?: string }) {
    const t = useT();
    const { label, tone } = STATUS[status] ?? STATUS.not_checked;
    return (
        <span className={`skill-status is-${tone}`} title={detail || undefined}>
            <span className="skill-status-dot" aria-hidden="true" />
            {t(label)}
        </span>
    );
}
