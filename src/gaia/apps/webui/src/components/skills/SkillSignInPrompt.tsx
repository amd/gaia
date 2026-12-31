// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { KeyRound } from 'lucide-react';
import { usePromptAnswer } from '../../hooks/usePromptAnswer';
import { useT } from '../../i18n/useT';
import { useSkillDialogStore } from '../../stores/skillDialogStore';
import type { GaiaNotification } from '../../types/agent';
import { formatCountdown } from '../../utils/permissionPrompts.core';
import { SkillSetupSteps, useSkillSetup } from './SkillSetupSteps';
import './skills.css';

const isSignIn = (kind: string) => kind === 'sign_in' || kind === 'token';

/** A skill's service signed the person out mid-task: sign in here, and the step runs again by itself. */
export function SkillSignInPrompt({ notification }: { notification: GaiaNotification }) {
    const t = useT();
    const name = notification.skill!.name;
    const { cardRef, busy, error, remaining, expired, answer } = usePromptAnswer(notification);
    const { setup, error: setupError, act } = useSkillSetup(name);
    const [started, setStarted] = useState(false);
    const steps = setup?.steps.filter((s) => isSignIn(s.kind)) ?? [];
    const live = steps.some((s) => s.live);
    const done = steps.length > 0 && steps.every((s) => s.state === 'done' && !s.live);

    // Only a sign-in started here counts: the step still reads "done" from before it was lost.
    useEffect(() => {
        if (live) setStarted(true);
        else if (started && done) { setStarted(false); void answer('allow'); }
    }, [live, started, done, answer]);

    return (
        <section ref={cardRef} tabIndex={-1} className="perm-card" role="alertdialog" aria-labelledby={`perm-${notification.id}`}>
            <div className="perm-card-head">
                <KeyRound size={16} className="perm-card-icon" aria-hidden="true" />
                <div className="perm-card-text">
                    <h2 id={`perm-${notification.id}`} className="perm-card-title"><bdi>{t('skill.ask.signIn', { name })}</bdi></h2>
                    <p className="perm-card-detail">{t(expired ? 'prompt.expired' : 'skill.ask.signInNote')}</p>
                    {!expired && setup && (
                        <SkillSetupSteps
                            // The step reads "done" from before the sign-in was lost, so it is shown as open again.
                            setup={{ ...setup, steps: setup.steps.map((s) => (isSignIn(s.kind) && s.state === 'done' && !started ? { ...s, state: '' } : s)) }}
                            only={isSignIn} onOpenSkill={(skill) => useSkillDialogStore.getState().open({ kind: 'setup', name: skill })}
                            act={async (action, step, more) => {
                                const ok = await act(action, step, more);
                                // A pasted token is checked within the request, so there may be no live step to see.
                                if (ok && action === 'token') setStarted(true);
                                return ok;
                            }}
                        />
                    )}
                </div>
                {remaining !== null && !expired && (
                    <span className="perm-card-timer" title={t('prompt.timer')}>{t('prompt.timeLeft', { time: formatCountdown(remaining) })}</span>
                )}
            </div>
            {!expired && (
                <div className="perm-card-actions">
                    <button type="button" className="perm-btn" onClick={() => void answer('allow')} disabled={busy || live}>{t('skill.ask.signedIn')}</button>
                    <button type="button" className="perm-btn" onClick={() => void answer('deny')} disabled={busy}>{t('skill.ask.skip')}</button>
                </div>
            )}
            {(error || setupError) && <p className="perm-card-error" role="alert"><bdi>{error || setupError}</bdi></p>}
        </section>
    );
}
