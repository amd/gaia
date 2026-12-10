// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { ApiError } from '../../services/api';
import * as api from '../../services/cloudMediaApi';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';

/** Text inside <option> can't hold <bdi>, so isolate marks keep sizes and prices in order. */
const ltr = (text: string) => `⁦${text}⁩`;

function errorText(err: unknown): string {
    return err instanceof ApiError ? err.detail || err.message : String(err);
}

interface Props {
    feature: api.CloudFeature;
    /** Told whether the feature now runs on a cloud provider. */
    onCloudChange?: (onCloud: boolean) => void;
}

/**
 * Run one feature on this PC or on a cloud model GAIA tested on a provider
 * the user added. Shows nothing until there is something to choose.
 */
export function CloudMediaChoice({ feature, onCloudChange }: Props) {
    const t = useT();
    const openSettings = useChatStore((s) => s.openSettings);
    const [settings, setSettings] = useState<api.CloudMediaSettings | null>(null);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        api.getCloudMediaSettings().then(setSettings).catch((err) => setLoadError(errorText(err)));
    }, []);

    const state = settings?.[feature];
    const chosen = state?.choices.find((c) => c.value === state.value) ?? null;
    useEffect(() => {
        if (state) onCloudChange?.(!!state.value);
    }, [state, onCloudChange]);

    const save = (change: Omit<Parameters<typeof api.updateCloudMediaSettings>[0], 'feature'>) => {
        setSaving(true);
        setSaveError(null);
        api.updateCloudMediaSettings({ feature, ...change })
            .then(setSettings)
            .catch((err) => setSaveError(errorText(err)))
            .finally(() => setSaving(false));
    };

    if (loadError) {
        return <p className="settings-error" role="alert">{t('cloudMedia.loadFailed', { reason: loadError })}</p>;
    }
    if (!settings || !state) return null;
    if (!state.value && state.choices.length === 0) return null;

    const id = `cloud-media-${feature}`;
    return (
        <div className="settings-field">
            <label className="settings-label" htmlFor={id}>{t(`cloudMedia.where.${feature}`)}</label>
            <select
                id={id}
                className="settings-input"
                value={state.value ?? ''}
                disabled={saving}
                onChange={(e) => save({ value: e.target.value })}
            >
                <option value="">{t.bare('cloudMedia.thisPc')}</option>
                {state.value && !chosen && (
                    <option value={state.value} disabled>{t.bare('cloudMedia.unusableOption', { value: ltr(state.value) })}</option>
                )}
                {state.choices.map((c) => (
                    <option key={c.value} value={c.value}>
                        {/* Provider, model and price are all Latin: one isolate keeps their order in Arabic. */}
                        {ltr(t.bare('cloudMedia.option', { provider: c.provider_name, model: c.label, price: c.price }))}
                    </option>
                ))}
            </select>

            {chosen && feature === 'speech' && chosen.voices.length > 0 && (
                <>
                    <label className="settings-label" htmlFor={`${id}-voice`}>{t('cloudMedia.voice')}</label>
                    <select
                        id={`${id}-voice`}
                        className="settings-input"
                        value={state.voice ?? chosen.default_voice ?? ''}
                        disabled={saving}
                        onChange={(e) => save({ voice: e.target.value })}
                    >
                        {chosen.voices.map((v) => <option key={v} value={v} lang="en">{v}</option>)}
                    </select>
                </>
            )}
            {chosen && feature === 'image' && chosen.sizes.length > 0 && (
                <>
                    <label className="settings-label" htmlFor={`${id}-size`}>{t('cloudMedia.size')}</label>
                    <select
                        id={`${id}-size`}
                        className="settings-input"
                        value={state.size ?? chosen.sizes[0]}
                        disabled={saving}
                        onChange={(e) => save({ size: e.target.value })}
                    >
                        {chosen.sizes.map((s) => <option key={s} value={s}>{ltr(s)}</option>)}
                    </select>
                </>
            )}

            {chosen && <span className="settings-hint">{t(`cloudMedia.sends.${feature}`, { provider: chosen.provider_name })}</span>}
            {chosen && !chosen.has_key && (
                <div className="settings-notice" role="status">
                    <p>{t('cloudMedia.noKey', { provider: chosen.provider_name })}</p>
                    <button type="button" className="btn-secondary" onClick={() => openSettings('model')}>
                        {t('cloudMedia.addKey')}
                    </button>
                </div>
            )}
            {state.value && settings.blocked && (
                <p className="settings-error" role="alert">{t('cloudMedia.blocked')}</p>
            )}
            {state.value && !settings.blocked && state.problem && (
                <p className="settings-error" role="alert">{t('cloudMedia.problem', { reason: state.problem })}</p>
            )}
            {saveError && <p className="settings-error" role="alert">{t('cloudMedia.saveFailed', { reason: saveError })}</p>}
        </div>
    );
}
