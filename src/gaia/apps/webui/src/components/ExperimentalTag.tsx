// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { AlertTriangle } from 'lucide-react';
import { useT } from '../i18n/useT';
import './setup/setup.css';

/** The tag for a model GAIA offers but may crash, such as Qwen4 on Loom. */
export function ExperimentalTag({ show = true }: { show?: boolean }) {
    const t = useT();
    if (!show) return null;
    return <span className="mc-chip is-experimental" title={t('setup.label.experimentalWarning')}>{t('setup.label.experimental')}</span>;
}

/** The line under an experimental model: it may crash, and what to switch to. */
export function ExperimentalWarning({ show = true, className = 'mc-warn' }: { show?: boolean; className?: string }) {
    const t = useT();
    if (!show) return null;
    return <span className={className} role="note"><AlertTriangle size={13} aria-hidden="true" /> {t('setup.label.experimentalWarning')}</span>;
}
