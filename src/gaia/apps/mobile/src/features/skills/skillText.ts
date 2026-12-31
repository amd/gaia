// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The web keeps these beside its CSS in components/skills, so the phone can't import them;
// skillText.test.ts fails when either side changes.
import type { MessageKey } from '@webui/i18n/registry';
import type { AddedSkill, SkillActivityLine, SkillLinkEntry, SkillSetupStep } from '@webui/types/api.gen';

import type { SkillLevel } from '@/api/skills';
import type { Translate } from '@/i18n/useT';
import type { StatusTone } from '@/ui';

type Status = AddedSkill['status'];

export const STATUS: Record<Status, { label: MessageKey; tone: StatusTone }> = {
    working: { label: 'skill.status.working', tone: 'success' },
    needs_setup: { label: 'skill.status.needsSetup', tone: 'attention' },
    waiting_for_skill: { label: 'skill.status.waitingForSkill', tone: 'attention' },
    not_checked: { label: 'skill.status.notChecked', tone: 'attention' },
    signed_out: { label: 'skill.status.signedOut', tone: 'error' },
    setup_failed: { label: 'skill.status.setupFailed', tone: 'error' },
    not_working: { label: 'skill.status.notWorking', tone: 'error' },
    scripts_off: { label: 'skill.status.scriptsOff', tone: 'idle' },
    off: { label: 'skill.status.off', tone: 'idle' },
};

export const statusLook = (status: Status) => STATUS[status] ?? STATUS.not_checked;

/** Whether opening the skill should land on its setup steps. */
export const wantsSetup = (status: Status) => status === 'needs_setup' || status === 'setup_failed' || status === 'waiting_for_skill';

export const LEVELS: SkillLevel[] = ['off', 'read-only', 'read-write'];

export const LEVEL_LABEL: Record<SkillLevel, MessageKey> = {
    off: 'skill.level.off',
    'read-only': 'skill.level.readOnly',
    'read-write': 'skill.level.readWrite',
};

export const LEVEL_NOTE: Record<SkillLevel, MessageKey> = {
    off: 'skill.level.offNote',
    'read-only': 'skill.level.readOnlyNote',
    'read-write': 'skill.level.readWriteNote',
};

export const levelOptions = (levels: SkillLevel[], t: Translate) =>
    levels.map((level) => ({ value: level, label: t.bare(LEVEL_LABEL[level]), accessibilityLabel: t(LEVEL_LABEL[level]) }));

export const ownLevel = (skill: AddedSkill): SkillLevel => skill.level || 'read-only';

/** The levels a chat may pick: never above the skill's own. */
export const levelsUpTo = (own: SkillLevel) => LEVELS.slice(0, LEVELS.indexOf(own) + 1);

/** The lower of the skill's own level and this chat's. */
export function chatLevel(skill: AddedSkill, levels: { [name: string]: SkillLevel | undefined }): SkillLevel {
    const own = ownLevel(skill);
    const chat = levels[skill.name];
    return chat && LEVELS.indexOf(chat) < LEVELS.indexOf(own) ? chat : own;
}

export const CHECK_LABEL: Record<string, MessageKey> = {
    files: 'skill.check.files',
    program: 'skill.check.program',
    sign_in: 'skill.check.signIn',
    test: 'skill.check.test',
};

export const OUTCOME: Record<SkillActivityLine['outcome'], MessageKey | null> = {
    ran: null,
    failed: 'skill.activity.failed',
    not_approved: 'skill.activity.notApproved',
    not_done: 'skill.activity.notDone',
};

export const WHY: Record<string, MessageKey> = {
    scripted_blocked: 'skill.why.scriptedBlocked',
    scripted_review: 'skill.why.scriptedReview',
    review_harmful: 'skill.why.harmful',
    review_concern: 'skill.why.concern',
    no_model: 'skill.why.noModel',
    unproven_model: 'skill.why.unproven',
    unreadable_answer: 'skill.why.unreadable',
    too_long: 'skill.why.tooLong',
    model_failed: 'skill.why.failed',
    running: 'skill.why.running',
};

export const whyText = (why: string, detail: string, t: Translate) => (WHY[why] ? t(WHY[why]) : detail);

export const PHASE: Record<string, MessageKey> = {
    installing: 'skill.setup.installing',
    starting: 'skill.setup.starting',
    waiting: 'skill.setup.waiting',
    checking: 'skill.setup.checking',
};

export function stepTitle(step: SkillSetupStep, t: Translate): string {
    switch (step.kind) {
        case 'runtime':
        case 'program':
            return step.program ? t('skill.setup.installNamed', { name: step.program }) : step.text;
        case 'skill':
            return t('skill.setup.needsSkill', { name: step.skill });
        case 'test':
            return t('skill.setup.test');
        case 'sign_in':
            return step.text || t('skill.setup.signIn');
        case 'token':
            return step.text || t('skill.setup.token');
    }
}

export const isSignIn = (step: SkillSetupStep) => step.kind === 'sign_in' || step.kind === 'token';

export const blocked = (s: SkillLinkEntry) => s.safety?.result === 'blocked' || s.verdict === 'BLOCK';
export const addable = (s: SkillLinkEntry) => !s.error && !blocked(s);
/** Installed from somewhere else: adding it replaces that copy, so the person says so. */
export const elsewhere = (s: SkillLinkEntry) => s.installed && !s.update;
export const checking = (s: SkillLinkEntry) => !!s.check_id && s.safety?.why === 'running';

/** The names ticked when the review opens. */
export function firstPicks(skills: SkillLinkEntry[]): string[] {
    const several = skills.length > 1;
    return skills.filter((s) => addable(s) && !(several && elsewhere(s))).map((s) => s.name);
}

/** What the add button says about the skills chosen. */
export function addLabel(skills: SkillLinkEntry[], chosen: SkillLinkEntry[]): MessageKey {
    const one = skills.length === 1 ? skills[0]! : null;
    if (one && elsewhere(one)) return 'skill.review.replace';
    if (one?.update) return 'skill.review.update';
    return chosen.some((s) => s.has_code && s.safety?.result !== 'passed') ? 'skill.review.addWithoutScripts' : 'skill.review.add';
}

/** What the skill can do, in one sentence. */
export function reviewSentence(skill: SkillLinkEntry, t: Translate): string {
    const commands = skill.safety?.commands ?? [];
    const what: MessageKey =
        commands.length === 0
            ? 'skill.review.instructionsOnly'
            : commands.some((c) => c.kind !== 'read')
              ? 'skill.review.readsAndChanges'
              : 'skill.review.readsOnly';
    return skill.update ? t(what) : `${t(what)} ${t('skill.review.startsReadOnly')}`;
}
