// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, CircleAlert, Loader2, Minus } from 'lucide-react';
import type { SkillSetup, SkillSetupRequest, SkillSetupStep } from '../../types/api.gen';
import { ApiError } from '../../services/apiErrors';
import * as api from '../../services/skillsApi';
import type { MessageKey } from '../../i18n/registry';
import { useT, type Translate } from '../../i18n/useT';
import { openAuthUrl } from '../../utils/openAuthUrl';
import { requestErrorText } from '../../utils/requestErrors';
import { CLAIMS_ESCAPE } from '../../hooks/useEscapeToClose';

const LIVE_MS = 1000;
const IDLE_MS = 5000;

const PHASE: Record<string, MessageKey> = {
    installing: 'skill.setup.installing',
    starting: 'skill.setup.starting',
    waiting: 'skill.setup.waiting',
    checking: 'skill.setup.checking',
};

function stepTitle(step: SkillSetupStep, t: Translate): string {
    switch (step.kind) {
        case 'runtime':
        case 'program': return step.program ? t('skill.setup.installNamed', { name: step.program }) : step.text;
        case 'skill': return t('skill.setup.needsSkill', { name: step.skill });
        case 'test': return t('skill.setup.test');
        case 'sign_in': return step.text || t('skill.setup.signIn');
        case 'token': return step.text || t('skill.setup.token');
    }
}

type Act = (action: SkillSetupRequest['action'], more?: Partial<SkillSetupRequest>) => Promise<boolean>;

function SignIn({ step, act }: { step: SkillSetupStep; act: Act }) {
    const t = useT();
    const live = step.live;
    if (!live) {
        return (
            <button type="button" className="btn-primary" onClick={() => void act('sign_in')}>
                {t(step.state === 'done' ? 'skill.setup.signInAgain' : 'skill.setup.signIn')}
            </button>
        );
    }
    const open = () => {
        if (live.code) void navigator.clipboard?.writeText(live.code);
        openAuthUrl(live.link);
    };
    return (
        <div className="skill-signin">
            {live.note && <p className="settings-hint"><bdi>{live.note}</bdi></p>}
            {live.code && <code className="skill-code" dir="ltr">{live.code}</code>}
            {live.link && (
                <>
                    <button type="button" className="btn-primary" onClick={open}>{t(live.code ? 'skill.setup.openAndCopy' : 'skill.setup.openLink')}</button>
                    <code className="skill-link" dir="ltr">{live.link}</code>
                </>
            )}
            {live.ask_when_done && <button type="button" className="btn-secondary" onClick={() => void act('finished')}>{t('skill.setup.finished')}</button>}
            <button type="button" className="link-btn" onClick={() => void act('cancel')}>{t('settings.skills.link.cancel')}</button>
        </div>
    );
}

function Install({ step, act }: { step: SkillSetupStep; act: Act }) {
    const t = useT();
    const [byHand, setByHand] = useState(false);
    const [path, setPath] = useState('');
    if (step.live) return null;
    const offer = step.kind === 'program' && step.can_run;
    return (
        <>
            {step.commands.length > 0 && (
                <>
                    <p className="settings-hint">{t(offer ? 'skill.setup.runsThese' : 'skill.setup.runYourself')}</p>
                    <pre dir="ltr" className="skill-pre">{step.commands.join('\n')}</pre>
                </>
            )}
            <div className="skill-step-actions">
                {offer && <button type="button" className="btn-primary" onClick={() => void act('install', { approval: step.approval })}>{t('skill.setup.install')}</button>}
                <button type="button" className="btn-secondary" onClick={() => { void act('installed').then((ok) => { if (!ok) setByHand(true); }); }}>
                    {t('skill.setup.installedMyself')}
                </button>
            </div>
            {byHand && step.kind === 'program' && step.program && (
                <form className="skill-step-form" onSubmit={(e) => { e.preventDefault(); void act('installed', { path }); }}>
                    <input
                        className="settings-input" dir="ltr" value={path} onChange={(e) => setPath(e.target.value)}
                        aria-label={t('skill.setup.where', { name: step.program })} placeholder={t.bare('skill.setup.where', { name: step.program })}
                    />
                    <button type="submit" className="btn-secondary" disabled={!path.trim()}>{t('skill.setup.useThis')}</button>
                </form>
            )}
        </>
    );
}

function Token({ step, act }: { step: SkillSetupStep; act: Act }) {
    const t = useT();
    const [token, setToken] = useState('');
    const [again, setAgain] = useState(false);
    if (step.live) return null;
    if (step.state === 'done' && !again) {
        return <button type="button" className="btn-secondary" onClick={() => setAgain(true)}>{t('skill.setup.replaceToken')}</button>;
    }
    const save = () => {
        const value = token;
        setToken('');
        void act('token', { token: value }).then(() => setAgain(false));
    };
    return (
        <>
            {step.url && <button type="button" className="btn-secondary" onClick={() => openAuthUrl(step.url)}>{t('skill.setup.tokenPage')}</button>}
            <form className="skill-step-form" onSubmit={(e) => { e.preventDefault(); save(); }}>
                <input
                    className="settings-input" type="password" dir="ltr" autoComplete="off" spellCheck={false}
                    value={token} onChange={(e) => setToken(e.target.value)} {...CLAIMS_ESCAPE}
                    aria-label={t('skill.setup.pasteToken')} placeholder={t.bare('skill.setup.pasteToken')}
                />
                <button type="submit" className="btn-primary" disabled={!token.trim()}>{t('skill.setup.save')}</button>
            </form>
            <p className="settings-hint">{t('skill.setup.tokenKept')}</p>
        </>
    );
}

function Step({ step, open, skippable, act, onOpenSkill }: { step: SkillSetupStep; open: boolean; skippable: boolean; act: Act; onOpenSkill: (name: string) => void }) {
    const t = useT();
    const live = step.live;
    const Icon = live ? Loader2 : step.state === 'done' ? Check : step.state === 'failed' ? CircleAlert : step.state === 'skipped' ? Minus : null;
    const settled = step.state === 'done' || step.state === 'skipped';
    return (
        <li className={`skill-step is-${live ? 'live' : step.state || 'open'}`} aria-current={open ? 'step' : undefined}>
            <span className="skill-step-mark">{Icon && <Icon size={14} className={live ? 'spin' : undefined} aria-hidden="true" />}</span>
            <div className="skill-step-body">
                <h4>
                    <bdi>{stepTitle(step, t)}</bdi>
                    {step.state === 'skipped' && <span className="skill-step-note"> · {t('skill.setup.skipped')}</span>}
                    {step.state === 'done' && step.read_only && <span className="skill-step-note"> · {t('skill.setup.readOnlySignIn')}</span>}
                </h4>
                {live && <p className="settings-hint" role="status">{t(PHASE[live.phase] ?? 'skill.setup.checking')}</p>}
                {!live && step.detail && <p className={step.state === 'failed' ? 'settings-error' : 'settings-hint'} role={step.state === 'failed' ? 'alert' : undefined}><bdi>{step.detail}</bdi></p>}
                {step.shared_with.length > 0 && open && <p className="settings-hint">{t('skill.setup.sharedWith', { names: step.shared_with.join(', ') })}</p>}
                {(open || live) && (
                    <>
                        {step.kind === 'sign_in' && <SignIn step={step} act={act} />}
                        {(step.kind === 'program' || step.kind === 'runtime') && <Install step={step} act={act} />}
                        {step.kind === 'token' && <Token step={step} act={act} />}
                        {step.kind === 'test' && !live && step.state === 'failed' && (
                            <button type="button" className="btn-secondary" onClick={() => void act('test')}>{t('skill.setup.tryAgain')}</button>
                        )}
                        {step.kind === 'skill' && (step.skill_added
                            ? <button type="button" className="btn-secondary" onClick={() => onOpenSkill(step.skill)}>{t('skill.setup.setUpNamed', { name: step.skill })}</button>
                            : <p className="settings-hint">{t('skill.setup.addSkill', { name: step.skill })}</p>)}
                        {skippable && !settled && !live && step.kind !== 'test' && (
                            <button type="button" className="link-btn" onClick={() => void act('skip')}>{t('skill.setup.skip')}</button>
                        )}
                    </>
                )}
            </div>
        </li>
    );
}

/** An added skill's checklist and health, read again while anything is under way. */
export function useSkillSetup(name: string): {
    setup: SkillSetup | null;
    error: string | null;
    act: (action: SkillSetupRequest['action'], step?: string, more?: Partial<SkillSetupRequest>) => Promise<boolean>;
} {
    const t = useT();
    const [setup, setSetup] = useState<SkillSetup | null>(null);
    const [error, setError] = useState<string | null>(null);
    /** Removed somewhere else: stop asking until the window is used again. */
    const [removed, setRemoved] = useState(false);
    const asked = useRef(0);

    const land = useCallback(async (request: Promise<SkillSetup>) => {
        const mine = ++asked.current;
        try {
            const next = await request;
            // An answer that left before a later click would bring the old state back.
            if (mine === asked.current) { setSetup(next); setError(null); setRemoved(false); }
            return true;
        } catch (err) {
            if (mine === asked.current) setError(requestErrorText(err, t));
            return false;
        }
    }, [t]);

    const act = useCallback(
        (action: SkillSetupRequest['action'], step = '', more: Partial<SkillSetupRequest> = {}) =>
            land(api.runSkillSetup(name, { action, step, ...more })),
        [land, name],
    );

    // Whatever is already on this PC is ticked off before the list shows.
    useEffect(() => { void act('look'); }, [act]);
    useEffect(() => {
        const look = () => { void act('look'); };
        window.addEventListener('focus', look);
        return () => window.removeEventListener('focus', look);
    }, [act]);

    const live = setup?.steps.some((s) => s.live) ?? false;
    useEffect(() => {
        if (removed) return undefined;
        const look = () => api.getSkillSetup(name).catch((err) => {
            if (err instanceof ApiError && err.httpStatus === 404) setRemoved(true);
            throw err;
        });
        const timer = setInterval(() => { void land(look()); }, live ? LIVE_MS : IDLE_MS);
        return () => { clearInterval(timer); };
    }, [land, live, name, removed]);
    useEffect(() => () => { asked.current++; }, []);
    return { setup, error, act };
}

/** The checklist: the first open step shows its controls, and it moves on by itself. */
export function SkillSetupSteps({ setup, act, onOpenSkill, only }: {
    setup: SkillSetup;
    act: ReturnType<typeof useSkillSetup>['act'];
    onOpenSkill: (name: string) => void;
    /** Show just these steps, open even when they are done. */
    only?: (kind: SkillSetupStep['kind']) => boolean;
}) {
    const [chosen, setChosen] = useState<string | null>(null);
    const steps = only ? setup.steps.filter((s) => only(s.kind)) : setup.steps;
    const next = steps.find((s) => !s.live && (s.state === '' || s.state === 'failed'))?.id;
    const t = useT();
    return (
        <ol className="skill-steps">
            {steps.map((s) => {
                const open = !!only || s.id === next || s.id === chosen;
                return (
                    <Step
                        key={s.id} step={s} open={open} skippable={!only} onOpenSkill={onOpenSkill}
                        act={async (action, more) => { const ok = await act(action, s.id, more); if (ok) setChosen(null); return ok; }}
                    />
                );
            })}
            {!only && steps.some((s) => s.state === 'skipped' || (s.state === 'done' && (s.kind === 'token' || s.kind === 'sign_in'))) && (
                <li className="skill-steps-redo">
                    {steps.filter((s) => s.id !== chosen && s.id !== next && !s.live && (s.state === 'skipped' || (s.state === 'done' && (s.kind === 'token' || s.kind === 'sign_in')))).map((s) => (
                        <button key={s.id} type="button" className="link-btn" onClick={() => setChosen(s.id)}>
                            {t('skill.setup.redo', { step: stepTitle(s, t) })}
                        </button>
                    ))}
                </li>
            )}
        </ol>
    );
}
