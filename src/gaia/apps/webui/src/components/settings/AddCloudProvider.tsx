// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { ChevronDown, Loader2 } from 'lucide-react';
import * as providersApi from '../../services/providersApi';
import { useT } from '../../i18n/useT';
import { ErrorNotice } from './ErrorNotice';

/** Providers offered by name: only ones GAIA has run its agent benchmark on. */
export const PROVIDER_PRESETS = [
    { id: 'venice', name: 'Venice', baseUrl: 'https://api.venice.ai/api/v1' },
] as const;

const OTHER = 'other';

// Examples of what each field takes; the same in every language.
const EXAMPLE_URL = 'https://api.example.com/v1';
const DEFAULT_HEADER = 'Authorization';
const DEFAULT_PREFIX = 'Bearer ';

/**
 * Add a cloud provider: pick one GAIA knows, or any other OpenAI-compatible API
 * by name and address. It is kept only once its key lists models.
 */
export function AddCloudProvider({ taken, onAdded }: { taken: readonly string[]; onAdded: (id: string, name: string) => void }) {
    const t = useT();
    const presets = PROVIDER_PRESETS.filter((p) => !taken.includes(p.id));
    const [choice, setChoice] = useState<string>(presets[0]?.id ?? OTHER);
    const preset = presets.find((p) => p.id === choice) ?? null;
    const [name, setName] = useState('');
    const [baseUrl, setBaseUrl] = useState('');
    const [key, setKey] = useState('');
    const [headerName, setHeaderName] = useState('');
    const [headerPrefix, setHeaderPrefix] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const add = useCallback(async () => {
        setBusy(true);
        setError(null);
        try {
            const r = await providersApi.addProvider({
                name: preset ? preset.name : name.trim(),
                base_url: preset ? preset.baseUrl : baseUrl.trim(),
                api_key: key.trim(),
                // A custom header sends its prefix as typed, so an empty one means the bare key.
                ...(preset ? {} : headerName.trim()
                    ? { auth_header_name: headerName.trim(), auth_header_prefix: headerPrefix }
                    : headerPrefix ? { auth_header_prefix: headerPrefix } : {}),
            });
            setKey('');
            onAdded(r.id, r.name);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    }, [baseUrl, headerName, headerPrefix, key, name, onAdded, preset]);

    const ready = !!key.trim() && (!!preset || (!!name.trim() && !!baseUrl.trim()));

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
                <option value={OTHER}>{t.bare('settings.providers.other')}</option>
            </select>
            {preset ? (
                <p className="settings-hint">
                    {t('settings.providers.address')}: <bdi dir="ltr">{preset.baseUrl}</bdi>
                </p>
            ) : (
                <>
                    <label className="settings-label" htmlFor="add-provider-name">{t('settings.providers.name')}</label>
                    <input
                        id="add-provider-name"
                        className="settings-input"
                        autoComplete="off"
                        spellCheck={false}
                        maxLength={40}
                        value={name}
                        readOnly={busy}
                        onChange={(e) => setName(e.target.value)}
                    />
                    <label className="settings-label" htmlFor="add-provider-url">{t('settings.providers.baseUrl')}</label>
                    <input
                        id="add-provider-url"
                        className="settings-input"
                        type="url"
                        inputMode="url"
                        dir="ltr"
                        autoComplete="off"
                        spellCheck={false}
                        value={baseUrl}
                        readOnly={busy}
                        onChange={(e) => setBaseUrl(e.target.value)}
                        placeholder={EXAMPLE_URL}
                    />
                </>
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
            />
            {!preset && (
                <details className="settings-more">
                    <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.providers.advanced')}</summary>
                    <p className="settings-hint">{t('settings.providers.advancedHint')}</p>
                    <div className="settings-grid">
                        <input
                            className="settings-input"
                            dir="ltr"
                            autoComplete="off"
                            spellCheck={false}
                            value={headerName}
                            readOnly={busy}
                            onChange={(e) => setHeaderName(e.target.value)}
                            placeholder={DEFAULT_HEADER}
                            aria-label={t('settings.providers.headerName')}
                        />
                        <input
                            className="settings-input"
                            dir="ltr"
                            autoComplete="off"
                            spellCheck={false}
                            value={headerPrefix}
                            readOnly={busy}
                            onChange={(e) => setHeaderPrefix(e.target.value)}
                            placeholder={DEFAULT_PREFIX}
                            aria-label={t('settings.providers.headerPrefix')}
                        />
                    </div>
                </details>
            )}
            <div className="settings-row">
                <button type="submit" className="btn-primary" disabled={busy || !ready}>
                    {busy ? <Loader2 size={13} className="spin" /> : null} {t('settings.providers.connect')}
                </button>
            </div>
            {error && <ErrorNotice message={error} />}
        </form>
    );
}
