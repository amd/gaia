// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import * as api from '../services/api';
import { RadioGroup } from './RadioGroup';
import { ref, type MessageKey } from '../i18n/registry';
import { useT, type Translate } from '../i18n/useT';
import { isNetworkError, requestErrorText } from '../utils/requestErrors';
import { log } from '../utils/logger';
import type { ComputerUseLevel, ComputerUseUnavailable, ComputerUseView } from '../types';
import './ComputerUseControl.css';

const LEVELS: ComputerUseLevel[] = ['off', 'system', 'apps'];

/** While a chat answers, how often to ask whether it has finished. */
export const COMPUTER_USE_POLL_MS = 2000;

/** The variable that locks computer use off; a name, so it is never translated. */
const LOCK_NAME = 'GAIA_COMPUTER_USE';

// Private-use, so no message can contain it.
const SLOT = '\uE000';
// An rtl translation wraps string params in a first-strong isolate.
const SLOT_RE = /\u2068?\uE000\u2069?/;

const SAVE_ERRORS: Record<string, MessageKey> = {
    computer_use_chat_busy: 'computerUse.error.chatBusy',
    computer_use_restart_failed: 'computerUse.error.restartFailed',
    computer_use_save_failed: 'computerUse.error.saveFailed',
    // What the desktop app says when it would not ask.
    busy: 'computerUse.error.chatBusy',
    save_failed: 'computerUse.error.saveFailed',
};

function errorText(err: unknown, t: Translate): string {
    if (err instanceof api.ApiError) {
        // The store distinguishes an unavailable credential manager from an invalid saved value.
        if (err.reason === 'computer_use_unreadable' && err.detail.trim()) return err.detail;
        return t(SAVE_ERRORS[err.reason ?? ''] ?? 'computerUse.error.failed');
    }
    return isNetworkError(err) ? requestErrorText(err, t) : t('computerUse.error.failed');
}

/** Why it can't be turned on here, in the UI's words. */
function unavailableText(why: ComputerUseUnavailable, view: ComputerUseView, t: Translate): ReactNode {
    if (why === 'locked') {
        const [before, after = ''] = t.bare('computerUse.unavailable.locked', { name: SLOT }).split(SLOT_RE);
        return <>{before}<code dir="ltr">{LOCK_NAME}</code>{after}</>;
    }
    if (why === 'agent') return t('computerUse.unavailable.agent', { agent: ref('setup.agent.gaiacpp') });
    if (why === 'compact_model' && view.chat_model) return t('computerUse.unavailable.compactModel', { model: view.chat_model });
    if (why === 'compact_model') return t('computerUse.unavailable.compactModelAny');
    return t('computerUse.unavailable.unsupported');
}

interface Props {
    /** The id of the heading that names this control. */
    labelledBy: string;
    /** Told each state the control reads or saves, e.g. so setup can hide the step. */
    onView?: (view: ComputerUseView) => void;
    /** Told when the state could not be read; the control shows the reason itself. */
    onLoadError?: () => void;
}

/**
 * Off, System settings or Apps too. Turning it on or raising it is asked by the
 * desktop app in its own dialog; turning it off or lowering it is one click anywhere.
 */
export function ComputerUseControl({ labelledBy, onView, onLoadError }: Props) {
    const t = useT();
    const [view, setView] = useState<ComputerUseView | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [pending, setPending] = useState<ComputerUseLevel | 'chat' | null>(null);
    const inFlight = useRef(false);
    const readGeneration = useRef(0);
    const told = useRef({ onView, onLoadError });
    told.current = { onView, onLoadError };

    const show = useCallback((next: ComputerUseView) => {
        setView(next);
        told.current.onView?.(next);
    }, []);

    const load = useCallback(async () => {
        const generation = ++readGeneration.current;
        setLoadError(null);
        try {
            const next = await api.getComputerUse();
            if (generation === readGeneration.current) show(next);
        } catch (err) {
            if (generation !== readGeneration.current) return;
            setLoadError(requestErrorText(err));
            told.current.onLoadError?.();
        }
    }, [show]);
    useEffect(() => {
        void load();
        return () => { ++readGeneration.current; };
    }, [load]);

    // Busy and a pending restart are true only as of the last read.
    const waiting = view?.busy === true || view?.restart_pending === true;
    useEffect(() => {
        if (!waiting) return undefined;
        let polling = false;
        const timer = setInterval(async () => {
            if (inFlight.current || polling) return;
            polling = true;
            const generation = ++readGeneration.current;
            try {
                const next = await api.getComputerUse();
                if (generation === readGeneration.current) show(next);
            } catch (err) {
                log.ui.warn('Could not re-read computer use while a chat answers', err);
            } finally {
                polling = false;
            }
        }, COMPUTER_USE_POLL_MS);
        return () => clearInterval(timer);
    }, [waiting, show]);

    const run = async (shown: ComputerUseLevel | 'chat', change: () => Promise<ComputerUseView | null>) => {
        if (inFlight.current) return;
        inFlight.current = true;
        ++readGeneration.current;
        setPending(shown);
        setError(null);
        try {
            const next = await change();
            if (next) show(next);
        } catch (err) {
            setError(errorText(err, t));
            // A refused change may still have been saved in part: show what the server has.
            await load();
        } finally {
            inFlight.current = false;
            setPending(null);
        }
    };

    if (loadError) {
        return (
            <div className="computer-use">
                <p className="settings-error" role="alert">{t('computerUse.loadFailed', { reason: loadError })}</p>
                <button type="button" className="btn-secondary" onClick={() => void load()}>{t('features.retry')}</button>
            </div>
        );
    }
    if (!view) {
        return <p className="settings-hint"><Loader2 size={13} className="spin" aria-hidden="true" /> {t('settings.loading')}</p>;
    }

    const bridge = window.gaiaAPI?.computerUse;
    const at = LEVELS.indexOf(view.level);
    const canRaise = !!bridge && !view.unavailable && !view.busy;

    const choose = (level: ComputerUseLevel) => {
        const to = LEVELS.indexOf(level);
        if (to === at) return;
        if (to < at) {
            void run(level, () => api.lowerComputerUse(level));
            return;
        }
        if (!bridge || level === 'off') return;
        void run(level, async () => {
            const answer = await bridge.raise(level);
            if (answer.saved) return api.syncComputerUse();
            if (answer.refused) {
                const key = SAVE_ERRORS[answer.refused];
                setError(key ? t(key) : answer.message?.trim() || t('computerUse.error.failed'));
            }
            // Declined in the dialog, or refused: show what is saved.
            return api.getComputerUse();
        });
    };

    const note: ReactNode = view.unavailable ? unavailableText(view.unavailable, view, t)
        : !bridge ? t('computerUse.desktopOnly')
        : view.busy ? t('computerUse.busy')
        : null;
    const spinner = <Loader2 size={13} className="spin" aria-hidden="true" />;

    return (
        <div className="computer-use" data-level={view.level}>
            {/* Manual: a choice asks in a dialog or restarts the agent, so arrows must not pick. */}
            <RadioGroup className="computer-use-levels" aria-labelledby={labelledBy} manual>
                {LEVELS.map((level, i) => (
                    <button
                        key={level}
                        type="button"
                        role="radio"
                        aria-checked={view.level === level}
                        className={`computer-use-level${view.level === level ? ' is-active' : ''}`}
                        data-level={level}
                        disabled={i > at && !canRaise}
                        aria-busy={pending === level}
                        onClick={() => choose(level)}
                    >
                        <span className="computer-use-level-name">
                            {t(`computerUse.level.${level}.name`)}
                            {pending === level && spinner}
                        </span>
                        <span className="computer-use-level-what">{t(`computerUse.level.${level}.what`)}</span>
                    </button>
                ))}
            </RadioGroup>

            {note && <p className="computer-use-note">{note}</p>}

            {view.level !== 'off' && !view.in_chat && !view.unavailable && (
                <div className="computer-use-pending" role="status">
                    <span>{t('computerUse.notInChat')}</span>
                    <button type="button" className="btn-secondary" disabled={view.busy} onClick={() => void run('chat', () => api.syncComputerUse())}>
                        {pending === 'chat' && spinner} {t('computerUse.useInChat')}
                    </button>
                </div>
            )}
            {view.restart_pending && <p className="computer-use-note" role="status">{t('computerUse.restartPending')}</p>}
            {error && <p className="settings-error" role="alert">{error}</p>}

            <details className="settings-more computer-use-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.model.howItWorks')}</summary>
                <p className="settings-hint">{t('computerUse.more.person')}</p>
                <p className="settings-hint">{t('computerUse.more.asks')}</p>
                <p className="settings-hint">{t('computerUse.more.apps')}</p>
                <p className="settings-hint">{t('computerUse.more.undo')}</p>
            </details>
        </div>
    );
}
