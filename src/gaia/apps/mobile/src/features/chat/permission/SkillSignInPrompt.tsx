// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useEffectEvent, useState } from 'react';
import { AccessibilityInfo, useWindowDimensions } from 'react-native';

import { isolate } from '@webui/i18n/registry';
import { formatCountdown } from '@webui/utils/permissionPrompts.core';

import { useSkillSetup, type SkillAct } from '@/data';
import { openSkill } from '@/features/skills/openSkill';
import { SkillSetupSteps } from '@/features/skills/SkillSetupSteps';
import { isSignIn } from '@/features/skills/skillText';
import { useT } from '@/i18n/useT';
import { Button, Icon, Notice, Row, ScrollBox, Stack, Surface, Text } from '@/ui';
import { KeyRound } from '@/ui/icons';

import type { PermissionPromptProps } from './PermissionPrompt';
import { useDeadline } from './useCountdown';

const BODY_HEIGHT_SHARE = 0.4;

/** A skill's service signed the person out mid-task: sign in here, and the step runs again by itself. */
export function SkillSignInPrompt({ prompt, busy = false, error = null, onAnswer, onExpired }: PermissionPromptProps) {
    const t = useT();
    const { height } = useWindowDimensions();
    const { setup, error: setupError, act } = useSkillSetup(prompt.skill!.name);
    const { left, expired } = useDeadline(prompt, onExpired);
    const [started, setStarted] = useState(false);
    const [stopping, setStopping] = useState(false);
    const steps = setup?.steps.filter(isSignIn) ?? [];
    const live = steps.some((s) => s.live);
    const done = steps.length > 0 && steps.every((s) => s.state === 'done' && !s.live);
    if (live && !started) setStarted(true);

    const heading = t('skill.ask.signIn', { name: prompt.skill!.name });
    useEffect(() => {
        AccessibilityInfo.announceForAccessibility(heading);
    }, [heading]);

    // Only a sign-in started here counts: the step still reads "done" from before it was lost.
    const goOn = useEffectEvent(() => onAnswer('once'));
    const finished = started && done && !stopping && !expired;
    useEffect(() => {
        if (finished) goOn();
    }, [finished]);

    const actHere: SkillAct = async (action, step, more) => {
        // A cancelled sign-in may read "done" again from before; that must not answer the card.
        if (action === 'cancel') setStopping(true);
        const ok = await act(action, step, more);
        if (action === 'cancel') {
            setStopping(false);
            if (ok) setStarted(false);
        }
        // A pasted token is checked within the request, so there may be no live step to see.
        if (ok && action === 'token') setStarted(true);
        return ok;
    };
    const shownError = error ?? setupError;
    return (
        <Surface tone="card" radius="lg" padding="lg" border="accent" role="alertdialog" accessibilityLabel={heading} testID="skill-sign-in-card">
            <Stack gap="md">
                <Row gap="sm" align="start">
                    <Icon icon={KeyRound} size="md" tone="accent" />
                    <Stack flex={1} gap="xs">
                        <Text role="ui" weight="semibold" accessibilityRole="header">
                            {heading}
                        </Text>
                        <Text role="label" tone="secondary">
                            {t(expired ? 'prompt.expired' : 'skill.ask.signInNote')}
                        </Text>
                    </Stack>
                </Row>
                {!expired && setup ? (
                    <ScrollBox maxHeight={Math.round(height * BODY_HEIGHT_SHARE)}>
                        <SkillSetupSteps
                            setup={{ ...setup, steps: setup.steps.map((s) => (isSignIn(s) && s.state === 'done' && !started ? { ...s, state: '' } : s)) }}
                            only={isSignIn}
                            onOpenSkill={(name) => openSkill(name, true)}
                            act={actHere}
                        />
                    </ScrollBox>
                ) : null}
                {shownError ? <Notice tone="danger" message={shownError} testID="skill-sign-in-error" /> : null}
                {expired ? null : (
                    <Stack gap="sm">
                        <Button label={t('skill.ask.signedIn')} variant="secondary" full wrap disabled={busy || live} onPress={() => onAnswer('once')} testID="sign-in-done" />
                        <Button label={t('skill.ask.skip')} variant="secondary" full wrap disabled={busy} onPress={() => onAnswer('deny')} testID="sign-in-skip" />
                        {left !== null ? (
                            <Text role="caption" tone="muted">
                                {isolate(formatCountdown(left), 'ltr')} {'·'} {t('prompt.timer')}
                            </Text>
                        ) : null}
                    </Stack>
                )}
            </Stack>
        </Surface>
    );
}
