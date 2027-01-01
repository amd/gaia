// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { ChevronRight, Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';

const reason = (err: unknown) =>
    err instanceof api.ApiError ? err.detail || err.message : err instanceof Error ? err.message : String(err);

/** The folder GAIA's own server keeps models in: an empty one on another drive, or one another Lemonade filled. */
export function ModelsFolderForm({ folder, missing, onChanged }: { folder: string | null; missing?: boolean; onChanged: () => void }) {
    const t = useT();
    const [open, setOpen] = useState(!!folder);
    const [path, setPath] = useState('');
    const [busy, setBusy] = useState<'use' | 'reset' | null>(null);
    const [error, setError] = useState<string | null>(null);
    const native = window.gaiaAPI?.dialog;

    const use = async (chosen: string | null) => {
        setBusy(chosen === null ? 'reset' : 'use');
        setError(null);
        try {
            await api.chooseSetupModelsFolder(chosen);
            onChanged();
            // Left in the box after going back, so the same folder is easy to choose again.
            setPath(chosen === null ? folder ?? '' : '');
        } catch (err) {
            setError(reason(err));
        } finally {
            setBusy(null);
        }
    };
    const browse = () => {
        native?.pickFolder().then(
            (picked) => { if (picked) void use(picked); },
            (err: unknown) => setError(reason(err)),
        );
    };

    return (
        <div className="setup-other-server">
            <button type="button" className="setup-log-toggle" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls="setup-models-folder">
                <ChevronRight size={13} className={open ? 'is-open' : ''} aria-hidden="true" /> {t('setup.modelsFolder.title')}
            </button>
            {open && (
                <form id="setup-models-folder" className="setup-lemonade" aria-label={t.bare('setup.modelsFolder.title')} onSubmit={(e) => { e.preventDefault(); if (path.trim()) void use(path.trim()); }}>
                    {folder && (
                        <div className="model-input-row">
                            <p className="setup-choice-note">
                                {t('setup.modelsFolder.using')} <bdi dir="ltr">{folder}</bdi>
                            </p>
                            <button type="button" className="btn-secondary" disabled={!!busy} onClick={() => void use(null)}>
                                {busy === 'reset' && <Loader2 size={13} className="spin" />} {t('setup.modelsFolder.reset')}
                            </button>
                        </div>
                    )}
                    {folder && missing && <p className="setup-error" role="alert">{t('setup.modelsFolder.missing')}</p>}
                    <p className="setup-choice-note">{t('setup.modelsFolder.note')}</p>
                    <div className="model-input-row">
                        <input
                            type="text"
                            className="model-input"
                            dir="ltr"
                            placeholder={t.bare('setup.modelsFolder.example')}
                            value={path}
                            onChange={(e) => { setPath(e.target.value); setError(null); }}
                            disabled={!!busy}
                            spellCheck={false}
                            autoCapitalize="off"
                            autoCorrect="off"
                            aria-label={t.bare('setup.modelsFolder.path')}
                        />
                        {native && (
                            <button type="button" className="btn-secondary" disabled={!!busy} onClick={browse}>
                                {t('setup.modelsFolder.browse')}
                            </button>
                        )}
                        <button type="submit" className="btn-primary" disabled={!!busy || !path.trim()}>
                            {busy === 'use' && <Loader2 size={13} className="spin" />} {t('setup.modelsFolder.use')}
                        </button>
                    </div>
                    <p className="setup-choice-note">{t('setup.modelsFolder.stays')}</p>
                    {error && <p className="setup-error" role="alert">{error}</p>}
                </form>
            )}
        </div>
    );
}
