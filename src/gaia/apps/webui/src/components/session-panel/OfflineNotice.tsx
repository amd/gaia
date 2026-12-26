// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { WifiOff } from 'lucide-react';
import * as api from '../../services/api';
import { useSessionEnvironment } from '../../hooks/useSessionEnvironment';
import { useT } from '../../i18n/useT';
import { Presence } from '../motion';
import './SessionPanel.css';

/** Above the composer while the chat's internet is off (#4608), with a way back on. */
export function OfflineNotice({ sessionId }: { sessionId: string }) {
    const t = useT();
    const { env, change } = useSessionEnvironment(sessionId);
    const [error, setError] = useState<string | null>(null);
    const shown = !!env && !env.internet;
    const turnOn = () => {
        setError(null);
        change(() => api.setInternet(sessionId, true)).catch((err: unknown) => {
            setError(err instanceof api.ApiError ? err.detail || err.message : String(err));
        });
    };
    return (
        <Presence show={shown} kind="height">
        <div className="offline-notice" role="status">
            <WifiOff size={13} aria-hidden="true" />
            <span>
                {t('offline.text')}
                {error && <span className="offline-notice-error"> {t('offline.error', { error })}</span>}
            </span>
            <button type="button" className="link-btn" onClick={turnOn}>{t('offline.turnOn')}</button>
        </div>
        </Presence>
    );
}
