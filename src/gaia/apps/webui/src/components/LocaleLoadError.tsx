// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext, useState, type PropsWithChildren, type RefCallback } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { getLocaleMeta, localeOptionLabel } from '../i18n/registry';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';

const NoticeTarget = createContext<RefCallback<HTMLDivElement> | null>(null);

/** Keep Dismiss in the focus trap only while Settings is actually mounted. */
export function SettingsLocaleTarget() {
    return <div ref={useContext(NoticeTarget)} />;
}

export function LocaleNotices({ children }: PropsWithChildren) {
    const [target, setTarget] = useState<HTMLDivElement | null>(null);
    return (
        <NoticeTarget.Provider value={setTarget}>
            {children}
            {target ? createPortal(<LocaleLoadError />, target) : <LocaleLoadError />}
        </NoticeTarget.Provider>
    );
}

/** Says that a language couldn't be loaded, at startup or from any language picker. */
export function LocaleLoadError() {
    const t = useT();
    const failed = useChatStore((s) => s.failedLocale);
    const setFailed = useChatStore((s) => s.setFailedLocale);
    useEscapeToClose(!!failed, () => setFailed(null));
    if (!failed) return null;
    return (
        <div className="toast toast-dismissible" role="alert">
            <span>{t('settings.language.loadFailed', { language: localeOptionLabel(getLocaleMeta(failed)) })}</span>
            <button type="button" className="toast-dismiss" onClick={() => setFailed(null)} aria-label={t('banner.dismiss')}>
                <X size={14} aria-hidden="true" />
            </button>
        </div>
    );
}
