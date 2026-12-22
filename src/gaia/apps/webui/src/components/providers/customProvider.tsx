// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Adding an OpenAI-compatible provider: the presets and the fields, shared by Settings and setup. */

import { ChevronDown } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { AddProviderBody } from '../../types';

/** Providers offered by name: only ones GAIA has run its agent benchmark on. */
export const PROVIDER_PRESETS = [
    { id: 'venice', name: 'Venice', baseUrl: 'https://api.venice.ai/api/v1' },
] as const;

export type ProviderPreset = (typeof PROVIDER_PRESETS)[number];

/** What a person types for a provider GAIA has no preset for. */
export interface CustomFields {
    name: string;
    baseUrl: string;
    headerName: string;
    headerPrefix: string;
}

export const NO_CUSTOM_FIELDS: CustomFields = { name: '', baseUrl: '', headerName: '', headerPrefix: '' };

// Examples of what each field takes; the same in every language.
const EXAMPLE_URL = 'https://api.example.com/v1';
const DEFAULT_HEADER = 'Authorization';
const DEFAULT_PREFIX = 'Bearer ';

/** The POST /api/providers body for a preset, or for what was typed. */
export function addProviderBody(preset: ProviderPreset | null, fields: CustomFields, key: string, allowServerChange = false): AddProviderBody {
    const { name, baseUrl, headerName, headerPrefix } = fields;
    return {
        name: preset ? preset.name : name.trim(),
        base_url: preset ? preset.baseUrl : baseUrl.trim(),
        api_key: key.trim(),
        // A custom header sends its prefix as typed, so an empty one means the bare key.
        ...(preset ? {} : headerName.trim()
            ? { auth_header_name: headerName.trim(), auth_header_prefix: headerPrefix }
            : headerPrefix ? { auth_header_prefix: headerPrefix } : {}),
        ...(allowServerChange ? { allow_server_change: true } : {}),
    };
}

/** Enough typed to try: a key, and for a custom provider its name and address. */
export function customReady(preset: ProviderPreset | null, fields: CustomFields, key: string): boolean {
    return !!key.trim() && (!!preset || (!!fields.name.trim() && !!fields.baseUrl.trim()));
}

/** Name, address and key header of a provider GAIA has no preset for. */
export function CustomProviderFields({ fields, onChange, busy, idPrefix }: {
    fields: CustomFields;
    onChange: (fields: CustomFields) => void;
    busy: boolean;
    idPrefix: string;
}) {
    const t = useT();
    const set = (part: Partial<CustomFields>) => onChange({ ...fields, ...part });
    return (
        <>
            <label className="settings-label" htmlFor={`${idPrefix}-name`}>{t('settings.providers.name')}</label>
            <input
                id={`${idPrefix}-name`}
                className="settings-input"
                autoComplete="off"
                spellCheck={false}
                maxLength={40}
                value={fields.name}
                readOnly={busy}
                onChange={(e) => set({ name: e.target.value })}
            />
            <label className="settings-label" htmlFor={`${idPrefix}-url`}>{t('settings.providers.baseUrl')}</label>
            <input
                id={`${idPrefix}-url`}
                className="settings-input"
                type="url"
                inputMode="url"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                value={fields.baseUrl}
                readOnly={busy}
                onChange={(e) => set({ baseUrl: e.target.value })}
                placeholder={EXAMPLE_URL}
            />
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.providers.advanced')}</summary>
                <p className="settings-hint">{t('settings.providers.advancedHint')}</p>
                <div className="settings-grid">
                    <input
                        className="settings-input"
                        dir="ltr"
                        autoComplete="off"
                        spellCheck={false}
                        value={fields.headerName}
                        readOnly={busy}
                        onChange={(e) => set({ headerName: e.target.value })}
                        placeholder={DEFAULT_HEADER}
                        aria-label={t('settings.providers.headerName')}
                    />
                    <input
                        className="settings-input"
                        dir="ltr"
                        autoComplete="off"
                        spellCheck={false}
                        value={fields.headerPrefix}
                        readOnly={busy}
                        onChange={(e) => set({ headerPrefix: e.target.value })}
                        placeholder={DEFAULT_PREFIX}
                        aria-label={t('settings.providers.headerPrefix')}
                    />
                </div>
            </details>
        </>
    );
}
