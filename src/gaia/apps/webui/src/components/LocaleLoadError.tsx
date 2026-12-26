// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { X } from 'lucide-react';
import { getLocaleMeta, localeOptionLabel } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';

/** Says that a language couldn't be loaded, at startup or from any language picker. */
export function LocaleLoadError() {
    const t = useT();
    const failed = useChatStore((s) => s.failedLocale);
    const setFailed = useChatStore((s) => s.setFailedLocale);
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
