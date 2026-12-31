// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState, type FormEvent } from 'react';
import { ChevronDown } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { SamplingValues } from '../../types';

const FIELDS: Record<keyof SamplingValues, number | undefined> = {
    temperature: 2,
    top_p: 1,
    top_k: 2147483647,
    min_p: 1,
    repeat_penalty: undefined,
};
const keys = Object.keys(FIELDS) as (keyof SamplingValues)[];

interface Props {
    values?: SamplingValues;
    defaults?: SamplingValues;
    busy: boolean;
    hasThinkingChoice: boolean;
    onSave: (values: SamplingValues | null) => Promise<boolean>;
    onEdit: () => void;
}

/** Keep incomplete input local until the entire form passes native number validation. */
export function ModelSampling({ values, defaults, busy, hasThinkingChoice, onSave, onEdit }: Props) {
    const t = useT();
    const [draft, setDraft] = useState<Partial<Record<keyof SamplingValues, string>>>({});
    const edited = Object.keys(draft).length > 0;
    // A server restart can temporarily remove support. Keep only unsaved
    // inputs while waiting for fresh settings and hide an empty form.
    if (!values && !edited) return null;
    const save = async (changes: SamplingValues | null) => {
        if (await onSave(changes)) setDraft({});
    };
    const submit = (event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const changes: SamplingValues = {};
        for (const key of keys) {
            const raw = form.get(key);
            if (typeof raw === 'string' && raw !== '') changes[key] = Number(raw);
        }
        void save(changes);
    };

    return (
        <form className="model-sampling" onSubmit={submit} aria-labelledby="sampling-title">
            <strong id="sampling-title" className="settings-label">{t('settings.sampling.title')}</strong>
            <span className="settings-hint" id="sampling-hint">{t('settings.sampling.hint')}</span>
            <div className="model-sampling-grid">
                {keys.map((key) => (
                    <label className="settings-field" key={key}>
                        <span className="settings-label">{t(`settings.sampling.${key}`)}</span>
                        <input
                            className="settings-input" type="number" dir="ltr"
                            id={`sampling-${key}`} name={key} aria-describedby="sampling-hint"
                            min={0} max={FIELDS[key]} step={key === 'top_k' ? 1 : 'any'}
                            placeholder={String(defaults?.[key] ?? t.bare('settings.sampling.auto'))}
                            value={draft[key] ?? values?.[key] ?? ''}
                            disabled={busy}
                            onChange={(e) => {
                                setDraft({ ...draft, [key]: e.target.value });
                                onEdit();
                            }}
                        />
                    </label>
                ))}
            </div>
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.sampling.about')}</summary>
                <span className="settings-hint">{t('settings.sampling.explain')}</span>
            </details>
            <div className="model-in-use-actions">
                <button type="submit" className="btn-primary" disabled={busy || !edited}>{t('settings.sampling.save')}</button>
                <button
                    type="button" className="btn-secondary" onClick={() => void save(null)}
                    title={t('settings.sampling.resetHint')}
                    disabled={busy || (!edited && !hasThinkingChoice && !Object.keys(values ?? {}).length)}
                >
                    {t('runMode.settings.reset')}
                </button>
            </div>
        </form>
    );
}
