// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef } from 'react';
import { X } from 'lucide-react';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import type { MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { useAccountStore } from '../stores/accountStore';
import { browserPaneApi } from '../stores/browserPaneStore';
import { formatShortcut } from '../utils/platform';
import './ShortcutsDialog.css';

/** Every shortcut the app answers; the one list the sheet and Settings both show. */
export const SHORTCUTS: ReadonlyArray<{ label: MessageKey; keys: string; desktopOnly?: boolean; accountsOnly?: boolean }> = [
    { label: 'shortcuts.newChat', keys: 'Mod+Shift+O' },
    { label: 'shortcuts.search', keys: 'Mod+K' },
    { label: 'shortcuts.sidebar', keys: 'Mod+B' },
    { label: 'shortcuts.settings', keys: 'Mod+,' },
    { label: 'shortcuts.sheet', keys: 'Mod+/' },
    { label: 'shortcuts.browserPane', keys: 'Mod+Shift+B', desktopOnly: true },
    { label: 'shortcuts.accounts', keys: 'Mod+Shift+A', accountsOnly: true },
    { label: 'shortcuts.send', keys: 'Enter' },
    { label: 'shortcuts.newLine', keys: 'Shift+Enter' },
    { label: 'shortcuts.editLast', keys: '↑' },
    { label: 'shortcuts.stop', keys: 'Esc' },
];

/** The shortcuts this window answers; the browser pane exists only in the desktop app. */
export function visibleShortcuts() {
    const desktop = !!browserPaneApi();
    // The account switcher answers only on a PC with more than one account.
    const accounts = useAccountStore.getState().accounts.length > 1;
    return SHORTCUTS.filter((s) => (desktop || !s.desktopOnly) && (accounts || !s.accountsOnly));
}

/** The keyboard shortcuts sheet (Ctrl+/ or ⌘/). */
export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
    const t = useT();
    const dialogRef = useRef<HTMLDivElement>(null);
    useEscapeToClose(true, onClose);
    useFocusTrap(dialogRef, true);
    useDialogFocus(dialogRef, true);

    // Rendered at the app's top level, inside #root, so the Arabic letter-spacing reset applies.
    return (
        <div ref={dialogRef} className="modal-overlay" onClick={onClose} role="dialog" aria-modal="true" aria-label={t('shortcuts.title')}>
            <div className="modal-panel shortcuts-dialog" onClick={(e) => e.stopPropagation()}>
                <div className="modal-header">
                    <h3>{t('shortcuts.title')}</h3>
                    <button type="button" className="btn-icon" onClick={onClose} aria-label={t('shortcuts.close')}>
                        <X size={18} aria-hidden="true" />
                    </button>
                </div>
                <dl className="modal-body shortcuts-list">
                    {visibleShortcuts().map(({ label, keys }) => (
                        <div key={label} className="shortcuts-row">
                            <dt>{t(label)}</dt>
                            <dd><kbd dir="ltr">{formatShortcut(keys)}</kbd></dd>
                        </div>
                    ))}
                </dl>
            </div>
        </div>
    );
}
