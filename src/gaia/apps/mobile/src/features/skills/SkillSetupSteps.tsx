// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import * as Clipboard from 'expo-clipboard';
import { useState } from 'react';

import type { SkillSetup, SkillSetupRequest, SkillSetupStep } from '@webui/types/api.gen';

import type { SkillAct } from '@/data';
import { useT } from '@/i18n/useT';
import { isLoopbackLink } from '@/platform/linkPolicy';
import { openLinkFromPress } from '@/platform/openLink';
import { Button, Icon, Notice, Row, Spinner, Stack, Text, TextField } from '@/ui';
import { Check, Circle, CircleAlert, Minus } from '@/ui/icons';

import { Commands } from './parts';
import { isSignIn, PHASE, stepTitle } from './skillText';

type StepAct = (action: SkillSetupRequest['action'], more?: Partial<SkillSetupRequest>) => Promise<boolean>;

const settled = (step: SkillSetupStep) => step.state === 'done' || step.state === 'skipped';

function SignIn({ step, act }: { step: SkillSetupStep; act: StepAct }) {
    const t = useT();
    const live = step.live;
    if (!live) {
        return <Button label={t(step.state === 'done' ? 'skill.setup.signInAgain' : 'skill.setup.signIn')} full wrap onPress={() => void act('sign_in')} testID="step-sign-in" />;
    }
    const open = () => {
        if (live.code) Clipboard.setStringAsync(live.code).catch((err: unknown) => console.error('Copying the sign-in code failed', err));
        openLinkFromPress(live.link);
    };
    return (
        <Stack gap="sm">
            {live.note ? (
                <Text role="label" tone="secondary" dir="auto">
                    {live.note}
                </Text>
            ) : null}
            {live.code ? (
                <Text role="title" weight="semibold" mono dir="ltr" selectable testID="step-code">
                    {live.code}
                </Text>
            ) : null}
            {live.link ? (
                <>
                    {isLoopbackLink(live.link) ? (
                        <Notice tone="info" role="note" message={t('mem.toast.pcOnly')} testID="step-on-pc" />
                    ) : (
                        <Button label={t(live.code ? 'skill.setup.openAndCopy' : 'skill.setup.openLink')} full wrap onPress={open} testID="step-open-link" />
                    )}
                    <Commands lines={[live.link]} />
                </>
            ) : null}
            {live.ask_when_done ? <Button label={t('skill.setup.finished')} variant="secondary" full wrap onPress={() => void act('finished')} testID="step-finished" /> : null}
            <Button label={t('settings.skills.link.cancel')} variant="ghost" onPress={() => void act('cancel')} testID="step-cancel" />
        </Stack>
    );
}

function Install({ step, act }: { step: SkillSetupStep; act: StepAct }) {
    const t = useT();
    const [byHand, setByHand] = useState(false);
    const [path, setPath] = useState('');
    if (step.live) return null;
    const offer = step.kind === 'program' && step.can_run;
    const where = { name: step.program };
    return (
        <Stack gap="sm">
            {step.commands.length > 0 ? (
                <>
                    <Text role="label" tone="secondary">
                        {t(offer ? 'skill.setup.runsThese' : 'skill.setup.runYourself')}
                    </Text>
                    <Commands lines={step.commands} testID="step-commands" />
                </>
            ) : null}
            {offer ? <Button label={t('skill.setup.install')} full wrap onPress={() => void act('install', { approval: step.approval })} testID="step-install" /> : null}
            <Button
                label={t('skill.setup.installedMyself')}
                variant="secondary"
                full
                wrap
                onPress={() => void act('installed').then((ok) => setByHand(!ok))}
                testID="step-installed"
            />
            {byHand && step.kind === 'program' && step.program ? (
                <>
                    <TextField
                        value={path}
                        onChangeText={setPath}
                        placeholder={t.bare('skill.setup.where', where)}
                        accessibilityLabel={t('skill.setup.where', where)}
                        url
                        testID="step-path"
                    />
                    <Button label={t('skill.setup.useThis')} variant="secondary" disabled={!path.trim()} onPress={() => void act('installed', { path })} testID="step-use-path" />
                </>
            ) : null}
        </Stack>
    );
}

function Token({ step, act }: { step: SkillSetupStep; act: StepAct }) {
    const t = useT();
    const [token, setToken] = useState('');
    const [again, setAgain] = useState(false);
    if (step.live) return null;
    if (step.state === 'done' && !again) {
        return <Button label={t('skill.setup.replaceToken')} variant="secondary" full wrap onPress={() => setAgain(true)} testID="step-replace-token" />;
    }
    const save = () => {
        const value = token;
        if (!value.trim()) return;
        setToken('');
        void act('token', { token: value }).then(() => setAgain(false));
    };
    return (
        <Stack gap="sm">
            {step.url ? <Button label={t('skill.setup.tokenPage')} variant="secondary" full wrap onPress={() => openLinkFromPress(step.url)} testID="step-token-page" /> : null}
            <TextField
                value={token}
                onChangeText={setToken}
                secureTextEntry
                placeholder={t.bare('skill.setup.pasteToken')}
                accessibilityLabel={t('skill.setup.pasteToken')}
                hint={t('skill.setup.tokenKept')}
                onSubmitEditing={save}
                testID="step-token"
            />
            <Button label={t('skill.setup.save')} full disabled={!token.trim()} onPress={save} testID="step-save-token" />
        </Stack>
    );
}

function StepMark({ step }: { step: SkillSetupStep }) {
    if (step.live) return <Spinner size="sm" />;
    if (step.state === 'done') return <Icon icon={Check} size="sm" tone="success" />;
    if (step.state === 'failed') return <Icon icon={CircleAlert} size="sm" tone="danger" />;
    return <Icon icon={step.state === 'skipped' ? Minus : Circle} size="sm" tone="muted" />;
}

function Step({ step, open, skippable, act, onOpenSkill }: { step: SkillSetupStep; open: boolean; skippable: boolean; act: StepAct; onOpenSkill(name: string): void }) {
    const t = useT();
    const live = step.live;
    const note = step.state === 'skipped' ? 'skill.setup.skipped' : step.state === 'done' && step.read_only ? 'skill.setup.readOnlySignIn' : null;
    return (
        <Row gap="sm" align="start">
            <StepMark step={step} />
            <Stack flex={1} gap="sm" testID={`step-${step.id}`}>
                <Text role="ui" weight={open || live ? 'semibold' : 'medium'} dir="auto">
                    {note ? `${stepTitle(step, t)} · ${t(note)}` : stepTitle(step, t)}
                </Text>
                {live ? (
                    <Text role="label" tone="secondary">
                        {t(PHASE[live.phase] ?? 'skill.setup.checking')}
                    </Text>
                ) : step.detail ? (
                    step.state === 'failed' ? (
                        <Notice tone="danger" message={step.detail} />
                    ) : (
                        <Text role="label" tone="secondary" dir="auto">
                            {step.detail}
                        </Text>
                    )
                ) : null}
                {open && step.shared_with.length > 0 ? (
                    <Text role="label" tone="secondary">
                        {t('skill.setup.sharedWith', { names: step.shared_with.join(', ') })}
                    </Text>
                ) : null}
                {open || live ? (
                    <>
                        {step.kind === 'sign_in' ? <SignIn step={step} act={act} /> : null}
                        {step.kind === 'program' || step.kind === 'runtime' ? <Install step={step} act={act} /> : null}
                        {step.kind === 'token' ? <Token step={step} act={act} /> : null}
                        {step.kind === 'test' && !live && step.state === 'failed' ? (
                            <Button label={t('skill.setup.tryAgain')} variant="secondary" full wrap onPress={() => void act('test')} testID="step-test-again" />
                        ) : null}
                        {step.kind === 'skill' ? (
                            step.skill_added ? (
                                <Button label={t('skill.setup.setUpNamed', { name: step.skill })} variant="secondary" full wrap onPress={() => onOpenSkill(step.skill)} testID="step-other-skill" />
                            ) : (
                                <Text role="label" tone="secondary">
                                    {t('skill.setup.addSkill', { name: step.skill })}
                                </Text>
                            )
                        ) : null}
                        {skippable && !settled(step) && !live && step.kind !== 'test' ? (
                            <Button label={t('skill.setup.skip')} variant="ghost" size="sm" onPress={() => void act('skip')} testID="step-skip" />
                        ) : null}
                    </>
                ) : null}
            </Stack>
        </Row>
    );
}

/** The checklist: the first open step shows its controls, and it moves on by itself. */
export function SkillSetupSteps({ setup, act, onOpenSkill, only }: {
    setup: SkillSetup;
    act: SkillAct;
    onOpenSkill(name: string): void;
    /** Show just these steps, open even when they are done. */
    only?: (step: SkillSetupStep) => boolean;
}) {
    const t = useT();
    const [chosen, setChosen] = useState<string | null>(null);
    const steps = only ? setup.steps.filter(only) : setup.steps;
    const next = steps.find((s) => !s.live && !settled(s))?.id;
    const redo = only
        ? []
        : steps.filter((s) => s.id !== chosen && s.id !== next && !s.live && (s.state === 'skipped' || (s.state === 'done' && isSignIn(s))));
    return (
        <Stack gap="md">
            {steps.map((s) => (
                <Step
                    key={s.id}
                    step={s}
                    open={!!only || s.id === next || s.id === chosen}
                    skippable={!only}
                    onOpenSkill={onOpenSkill}
                    act={async (action, more) => {
                        const ok = await act(action, s.id, more);
                        if (ok) setChosen(null);
                        return ok;
                    }}
                />
            ))}
            {redo.map((s) => (
                <Button key={s.id} label={t('skill.setup.redo', { step: stepTitle(s, t) })} variant="ghost" size="sm" wrap onPress={() => setChosen(s.id)} testID={`redo-${s.id}`} />
            ))}
        </Stack>
    );
}
