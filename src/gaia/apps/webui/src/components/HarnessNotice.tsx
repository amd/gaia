// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import * as api from '../services/api';
import { ref } from '../i18n/registry';
import { useT, type Translate } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';
import { syncModelAfterSettingChange, useModelStore } from '../stores/modelStore';
import { harnessSaveErrorText } from '../utils/harnessErrors';
import { isNetworkError, requestErrorText } from '../utils/requestErrors';
import { log } from '../utils/logger';
import type { HarnessPartId, HarnessView } from '../types';
import './HarnessNotice.css';

/** The parts Full would add for the agent in use. */
function offText(view: HarnessView, t: Translate): string | null {
    const off = view.part_ids.filter((part) => part !== 'full_model_server'
        && !view.parts[part]
        && (view.applies_to[part]?.includes(view.harness) ?? false));
    if (off.length === 0) return null;
    return partsText('harnessNotice.off', off, t);
}

function partsText(key: 'harnessNotice.off' | 'harnessNotice.on', parts: HarnessPartId[], t: Translate): string {
    return t.compose((say) => say(key, {
        parts: parts.map((part) => say(`features.part.${part}.name`)).join(say('mem.listSeparator')),
    }));
}

/** One line after a chat model switch that changed what Automatic runs: which size now, and what went on or off. */
export function FeaturesChangedNotice() {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    const active = useModelStore((s) => s.active);
    const changed = useModelStore((s) => s.featuresChanged);
    const dismiss = useModelStore((s) => s.dismissFeaturesChanged);
    if (!changed) return null;
    const told = (parts: HarnessPartId[]) => parts.filter((part) => part !== 'full_model_server');
    const on = told(changed.turned_on);
    const off = told(changed.turned_off);
    if (!on.length && !off.length) return null;
    return (
        <div className="app-notice harness-notice" role="status">
            <span className="harness-notice-text">
                <span className="harness-notice-title">
                    {t('harnessNotice.changed', { model: active?.display_name ?? active?.model ?? '', mode: ref(`features.mode.${changed.mode}.name`) })}
                </span>
                <span className="harness-notice-off">
                    {[on.length && partsText('harnessNotice.on', on, t), off.length && partsText('harnessNotice.off', off, t)].filter(Boolean).join(' ')}
                </span>
            </span>
            <button type="button" className="link-btn harness-notice-settings" onClick={() => openSettings('features')}>
                {t('settings.section.features')}
            </button>
            <button type="button" className="app-notice-close" onClick={dismiss} aria-label={t('banner.dismiss')}>
                <X size={14} aria-hidden="true" />
            </button>
        </div>
    );
}

/**
 * Says once that GAIA picked a lighter mode for this PC by itself, with the way
 * back to everything. Mounted with the chat screen, so never over first-run setup;
 * reads once *ready* (the setup check passed), so a remount after setup reads again.
 */
export function HarnessNotice({ ready }: { ready: boolean }) {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    const settingsOpen = useChatStore((s) => s.settingsSection !== null);
    const [view, setView] = useState<HarnessView | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const inFlight = useRef(false);

    // A failed read is said in the notice, not only logged: the user sees why the
    // mode notice is missing and where to look.
    const load = useCallback(async () => {
        try {
            setView((await api.getHarness()) ?? null);
            setError(null);
        } catch (err) {
            log.ui.warn('Could not read Features for the mode notice', err);
            setView(null);
            setError(isNetworkError(err) ? requestErrorText(err, t) : t('harnessNotice.readFailed'));
        }
    }, [t]);
    // A setup re-check flips `ready` off and on; one read per mount.
    const started = useRef(false);
    useEffect(() => {
        if (!ready || started.current) return;
        started.current = true;
        void load();
    }, [ready, load]);

    // The switch notice describes the new choice. Dismissing it must not bring
    // back the launch offer to keep an earlier model's settings.
    const changed = useModelStore((s) => s.featuresChanged);
    const [superseded, setSuperseded] = useState(false);
    useEffect(() => { if (changed) setSuperseded(true); }, [changed]);
    const shown = !superseded && !changed && view?.notice === true;

    // A change made in Settings clears the notice on the server.
    const settingsWasOpen = useRef(settingsOpen);
    useEffect(() => {
        if (settingsWasOpen.current && !settingsOpen && shown) void load();
        settingsWasOpen.current = settingsOpen;
    }, [settingsOpen, shown, load]);

    const run = async (action: () => Promise<void>) => {
        if (inFlight.current) return;
        inFlight.current = true;
        setSaving(true);
        setError(null);
        try {
            await action();
        } finally {
            inFlight.current = false;
            setSaving(false);
        }
    };

    const switchToFull = () => run(async () => {
        const modelBefore = useModelStore.getState().active?.model ?? null;
        try {
            const next = await api.updateHarness({ mode: 'full', overrides: {} });
            setView(next);
            if (next.chat_model_changed) void syncModelAfterSettingChange(modelBefore);
        } catch (err) {
            log.ui.warn('Could not switch Features to Full from the mode notice', err);
            setError(harnessSaveErrorText(err, t));
            // Saved before the restart failed, so the chat model may have moved.
            if (err instanceof api.ApiError && err.reason === 'features_restart_failed') void syncModelAfterSettingChange(modelBefore);
        }
    });

    const keep = () => run(async () => {
        try {
            setView(await api.postHarnessNotice());
        } catch (err) {
            log.ui.warn('Could not mark the mode notice seen', err);
            setError(isNetworkError(err) ? requestErrorText(err, t) : t('harnessNotice.keepFailed'));
        }
    });

    if (!view) {
        // The read failed: say so, with the way to Features. Nothing to say about a mode.
        if (!error) return null;
        return (
            <div className="app-notice harness-notice" role="status">
                <span className="harness-notice-text">
                    <span className="harness-notice-error" role="alert">{error}</span>
                </span>
                <button type="button" className="link-btn harness-notice-settings" onClick={() => openSettings('features')}>
                    {t('settings.title')}
                </button>
            </div>
        );
    }
    if (!shown) return null;

    const mode = ref(`features.mode.${view.mode}.name`);
    const off = offText(view, t);
    return (
        <div className="app-notice harness-notice" role="status" data-mode={view.mode}>
            <span className="harness-notice-text">
                <span className="harness-notice-title">{view.auto_reason === 'model' ? t('features.auto.why.model', { mode, model: view.chat_model ?? '' }) : t('harnessNotice.title', { mode })}</span>
                {off && <span className="harness-notice-off">{off}</span>}
                {error && <span className="harness-notice-error" role="alert">{error}</span>}
            </span>
            <button type="button" className="link-btn" aria-busy={saving} onClick={() => void switchToFull()}>
                {t('harnessNotice.useAll')}
            </button>
            <button type="button" className="link-btn" aria-busy={saving} onClick={() => void keep()}>
                {t('harnessNotice.keep', { mode })}
            </button>
            <button type="button" className="link-btn harness-notice-settings" onClick={() => openSettings('features')}>
                {t('settings.title')}
            </button>
        </div>
    );
}
