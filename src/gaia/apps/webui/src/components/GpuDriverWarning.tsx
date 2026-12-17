// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertTriangle, ChevronDown, ExternalLink, Info, Loader2 } from 'lucide-react';
import { useState } from 'react';
import { useT } from '../i18n/useT';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import './GpuDriverWarning.css';

type Variant = 'chat' | 'setup';

/**
 * A GPU driver GAIA knows breaks local models: offers safe GPU mode when GAIA runs
 * the model server, else asks for a driver update. Setup also notes a workaround in effect.
 */
export function GpuDriverWarning({ variant, onChanged }: {
    variant: Variant;
    /** Re-reads system status once safe GPU mode is on. */
    onChanged?: () => void | Promise<void>;
}) {
    const t = useT();
    const status = useChatStore((s) => s.systemStatus?.gpu_driver ?? null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    // Safe mode is on as soon as the save succeeds, before the next status poll says so.
    const [applied, setApplied] = useState(false);

    const problem = status?.problem;
    if (!status || !problem) return null;

    const driver = status.gpu?.driver_version ?? null;
    const gpu = status.gpu?.name ?? null;
    const link = (
        <a className="gpu-driver__link" href={problem.download_url} target="_blank" rel="noopener noreferrer">
            {t('gpuDriver.download')}
            <ExternalLink size={12} aria-hidden="true" />
        </a>
    );

    if (status.workaround_in_effect || applied) {
        if (variant !== 'setup') return null;
        return (
            <div className="gpu-driver gpu-driver--note" role="note" dir="auto">
                <Info size={14} aria-hidden="true" className="gpu-driver__icon" />
                <span className="gpu-driver__headline">{t('gpuDriver.workaround')}</span>
                {link}
            </div>
        );
    }

    const canFix = status.gaia_server && problem.coopmat_workaround;
    const turnOnSafeMode = async () => {
        setBusy(true);
        setError(null);
        try {
            await api.setVulkanCoopmat('auto');
            setApplied(true);
            await onChanged?.();
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className={`gpu-driver gpu-driver--warning gpu-driver--${variant}`} role="alert" dir="auto">
            <div className="gpu-driver__row">
                <AlertTriangle size={16} aria-hidden="true" className="gpu-driver__icon" />
                <span className="gpu-driver__headline">
                    {driver ? t('gpuDriver.headline', { driver }) : t('gpuDriver.headlineNoVersion')}
                </span>
                {canFix && (
                    <button type="button" className="gpu-driver__action" onClick={() => void turnOnSafeMode()} disabled={busy}>
                        {busy && <Loader2 size={14} className="gpu-driver__spinner" aria-hidden="true" />}
                        {busy ? t('gpuDriver.applying') : t('gpuDriver.useSafeMode')}
                    </button>
                )}
            </div>
            {!status.gaia_server && <p className="gpu-driver__line">{t('gpuDriver.ownServer', { version: problem.known_good_driver })}</p>}
            {error && <p className="gpu-driver__error" role="status">{t('gpuDriver.failed', { error })}</p>}
            <details className="gpu-driver__details">
                <summary>
                    <ChevronDown size={14} aria-hidden="true" className="gpu-driver__chevron" />
                    {t('gpuDriver.details')}
                </summary>
                <div className="gpu-driver__body">
                    <p>{t('gpuDriver.symptom')}</p>
                    {gpu && driver && <p>{t('gpuDriver.gpuLine', { gpu, driver })}</p>}
                    <p>{t('gpuDriver.fixedIn', { version: problem.known_good_driver })}</p>
                    {canFix && <p>{t('gpuDriver.safeModeExplain')}</p>}
                    {!status.gaia_server && <p>{t('gpuDriver.ownServerWhy')}</p>}
                </div>
            </details>
            {link}
        </div>
    );
}
