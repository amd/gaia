// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useT } from '../i18n/useT';
import './setup/setup.css';

/** The orange tag for a model or backend on a Lemonade backend GAIA hasn't tested. */
export function UntestedBackendTag({ show = true }: { show?: boolean }) {
    const t = useT();
    if (!show) return null;
    return <span className="mc-chip is-untested-backend">{t('setup.label.untestedBackend')}</span>;
}
