// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, useState } from 'react';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import type { ModelServerInfo } from '../types/api.gen';
import { ConfirmSheet } from './setup/ConfirmSheet';
import { ErrorNotice } from './settings/ErrorNotice';

interface Props {
    enabled: boolean;
    /** The model server as it reads after the change. */
    onChanged: (info: ModelServerInfo) => void;
    disabled?: boolean;
}

/**
 * Offer Lemonade backends GAIA hasn't tested, and their models. Turning it on
 * asks first; turning it off doesn't, since a backend or model already chosen
 * keeps working.
 */
export function ExperimentalBackendsSwitch({ enabled, onChanged, disabled = false }: Props) {
    const t = useT();
    const titleId = useId();
    const hintId = useId();
    const [asking, setAsking] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const save = async (next: boolean) => {
        setSaving(true);
        setError(null);
        try {
            onChanged(await api.setExperimentalBackends(next));
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
            setAsking(false);
        }
    };

    return (
        <div className="settings-field experimental-backends">
            <label className="setting-row">
                <span className="settings-label" id={titleId}>{t('settings.server.experimental')}</span>
                <span className="toggle-switch">
                    <input
                        type="checkbox"
                        role="switch"
                        checked={enabled}
                        aria-labelledby={titleId}
                        aria-describedby={hintId}
                        aria-busy={saving}
                        disabled={disabled || saving}
                        onChange={() => (enabled ? void save(false) : setAsking(true))}
                    />
                    <span className="toggle-track" />
                </span>
            </label>
            <p className="settings-hint" id={hintId}>{t('settings.server.experimentalHint')}</p>
            {error && <ErrorNotice message={error} />}
            {asking && (
                <ConfirmSheet
                    title={t('settings.server.experimentalConfirmTitle')}
                    confirmLabel={t('settings.server.experimentalConfirm')}
                    cancelLabel={t('modelMenu.cancel')}
                    onConfirm={() => void save(true)}
                    onCancel={() => setAsking(false)}
                    busy={saving}
                >
                    <p>{t('settings.server.experimentalConfirmBody')}</p>
                </ConfirmSheet>
            )}
        </div>
    );
}
