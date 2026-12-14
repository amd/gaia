// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ChevronDown } from 'lucide-react';
import { useT } from '../../i18n/useT';
import { useChatStore } from '../../stores/chatStore';
import { isServerDown } from '../../utils/serverDown';
import { needsLocalSetup } from '../../utils/startHint.core';

export { isServerDown };
export { namesSetupCommand, needsLocalSetup, startHintText, startInstructionText } from '../../utils/startHint.core';

/** Reopens setup on local models, with a way back. */
export function SetUpLocalButton({ className = 'btn-secondary' }: { className?: string }) {
    const t = useT();
    return (
        <button type="button" className={className} onClick={() => window.dispatchEvent(new CustomEvent('gaia:set-up-local'))}>
            {t('settings.errors.setUpLocal')}
        </button>
    );
}

/** An error in plain words; a server failure keeps its raw text one click away. */
export function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
    const t = useT();
    const setupNeeded = useChatStore((s) => needsLocalSetup(s.systemStatus));
    if (!isServerDown(message)) return <p className="settings-error" role="alert">{message}</p>;
    return (
        <div className="settings-notice" role="alert">
            <strong>{t(setupNeeded ? 'settings.errors.notInstalledTitle' : 'settings.errors.serverDownTitle')}</strong>
            <p>{t(setupNeeded ? 'settings.errors.notInstalled' : 'settings.errors.serverDown')}</p>
            {setupNeeded && <SetUpLocalButton className="btn-primary" />}
            {onRetry && (
                <button type="button" className="btn-secondary" onClick={onRetry}>{t('settings.key.checkAgain')}</button>
            )}
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.errors.details')}</summary>
                <bdi dir="ltr" className="settings-notice-raw">{message}</bdi>
            </details>
        </div>
    );
}
