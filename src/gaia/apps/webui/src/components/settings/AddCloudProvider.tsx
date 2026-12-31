// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as providersApi from '../../services/providersApi';
import { ApiError } from '../../services/apiErrors';
import { useT } from '../../i18n/useT';
import { ErrorNotice } from './ErrorNotice';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { CustomProviderFields, NO_CUSTOM_FIELDS, PROVIDER_PRESETS, addProviderBody, customReady, type CustomFields } from '../providers/customProvider';

const OTHER = 'other';

/**
 * Add a cloud provider: pick one GAIA knows, or any other OpenAI-compatible API
 * by name and address. It is kept only once its key lists models. `startOn` names
 * the provider to begin with.
 */
export function AddCloudProvider({ taken, onAdded, startOn }: {
    taken: readonly string[];
    onAdded: (id: string, name: string) => void;
    startOn?: string;
}) {
    const t = useT();
    const presets = PROVIDER_PRESETS.filter((p) => !taken.includes(p.id));
    const [choice, setChoice] = useState<string>(() => (startOn ? presets.find((p) => p.name.toLowerCase() === startOn.toLowerCase()) : presets[0])?.id ?? OTHER);
    const preset = presets.find((p) => p.id === choice) ?? null;
    const [fields, setFields] = useState<CustomFields>(() => {
        const listed = presets.some((p) => p.id === choice);
        return startOn && !listed ? { ...NO_CUSTOM_FIELDS, name: startOn } : NO_CUSTOM_FIELDS;
    });
    const [key, setKey] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    // The question before GAIA adds the provider to the user's own Lemonade Server.
    const [serverAsk, setServerAsk] = useState<string | null>(null);

    const add = useCallback(async (allowServerChange = false) => {
        setBusy(true);
        setError(null);
        setServerAsk(null);
        try {
            const r = await providersApi.addProvider(addProviderBody(preset, fields, key, allowServerChange));
            setKey('');
            onAdded(r.id, r.name);
        } catch (err) {
            if (err instanceof ApiError && err.reason === 'users_server_ask' && !allowServerChange) setServerAsk(err.detail);
            else setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    }, [fields, key, onAdded, preset]);

    const ready = customReady(preset, fields);
    const name = preset ? preset.name : fields.name.trim();

    return (
        <form
            className="settings-field add-cloud-provider"
            data-settings-target="add-provider"
            onSubmit={(e) => { e.preventDefault(); if (ready) void add(); }}
        >
            <span className="settings-label">{t('settings.providers.addTitle')}</span>
            <p className="settings-hint">{t('settings.providers.addHint')}</p>
            <label className="settings-label" htmlFor="add-provider-choice">{t('settings.providers.choose')}</label>
            <select
                id="add-provider-choice"
                className="settings-input"
                value={choice}
                disabled={busy}
                onChange={(e) => { setChoice(e.target.value); setError(null); }}
            >
                {presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                <option value={OTHER}>{t('settings.providers.other')}</option>
            </select>
            {preset ? (
                <p className="settings-hint">
                    {t('settings.providers.address')}: <bdi dir="ltr">{preset.baseUrl}</bdi>
                </p>
            ) : (
                <CustomProviderFields fields={fields} onChange={setFields} busy={busy} idPrefix="add-provider" />
            )}
            <label className="settings-label" htmlFor="add-provider-key">{t('settings.providers.key')}</label>
            <input
                id="add-provider-key"
                className="settings-input"
                type="password"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                value={key}
                readOnly={busy}
                onChange={(e) => setKey(e.target.value)}
                placeholder={t('settings.key.paste')}
                aria-describedby="add-provider-key-hint"
            />
            <p className="settings-hint" id="add-provider-key-hint">{t('settings.providers.keyBlank')}</p>
            <div className="settings-row">
                <button type="submit" className="btn-primary" disabled={busy || !ready}>
                    {busy ? <Loader2 size={13} className="spin" /> : null} {t('settings.providers.connect')}
                </button>
            </div>
            {error && <ErrorNotice message={error} />}
            {serverAsk && (
                <ConfirmSheet
                    title={t('settings.key.serverAskTitle', { name })}
                    confirmLabel={t('settings.key.serverAskConfirm')}
                    cancelLabel={t('settings.key.cancel')}
                    onConfirm={() => void add(true)}
                    onCancel={() => setServerAsk(null)}
                >
                    <p><bdi>{serverAsk}</bdi></p>
                </ConfirmSheet>
            )}
        </form>
    );
}
