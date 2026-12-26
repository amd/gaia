// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useRef } from 'react';
import { X } from 'lucide-react';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeToClose } from '../hooks/useEscapeToClose';
import { useFocusTrap } from '../hooks/useFocusTrap';
import type { MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { browserPaneApi } from '../stores/browserPaneStore';
import { formatShortcut, isDesktopApp } from '../utils/platform';
import './ShortcutsDialog.css';

export interface ShortcutEntry {
    label: MessageKey;
    keys: string;
    desktopKeys?: string;
    /** Listed only where it works: in the desktop app, or where there is a browser pane. */
    needs?: 'desktop' | 'browserPane';
}

const NEW_CHAT_WEB_KEYS = 'Mod+Shift+O';
const NEW_CHAT_DESKTOP_KEYS = 'Mod+N';

/** Every shortcut the app answers; the one list the sheet and Settings both show. */
export const SHORTCUTS: ReadonlyArray<ShortcutEntry> = [
    // Browsers reserve Mod+N for a new window, so only the desktop app advertises it.
    { label: 'shortcuts.newChat', keys: NEW_CHAT_WEB_KEYS, desktopKeys: NEW_CHAT_DESKTOP_KEYS },
    { label: 'shortcuts.search', keys: 'Mod+K' },
    { label: 'shortcuts.sidebar', keys: 'Mod+B' },
    { label: 'shortcuts.settings', keys: 'Mod+,' },
    { label: 'shortcuts.sheet', keys: 'Mod+/' },
    { label: 'shortcuts.browserPane', keys: 'Mod+Shift+B', needs: 'browserPane' },
    { label: 'shortcuts.zoomIn', keys: 'Mod++', needs: 'desktop' },
    { label: 'shortcuts.zoomOut', keys: 'Mod+-', needs: 'desktop' },
    { label: 'shortcuts.zoomReset', keys: 'Mod+0', needs: 'desktop' },
    { label: 'shortcuts.quit', keys: 'Mod+Q', needs: 'desktop' },
    { label: 'shortcuts.send', keys: 'Enter' },
    { label: 'shortcuts.newLine', keys: 'Shift+Enter' },
    { label: 'shortcuts.editLast', keys: '↑' },
    { label: 'shortcuts.stop', keys: 'Esc' },
];

export function newChatShortcut(desktop: boolean = isDesktopApp()): string {
    return desktop ? NEW_CHAT_DESKTOP_KEYS : NEW_CHAT_WEB_KEYS;
}

export function visibleShortcuts() {
    const desktop = isDesktopApp();
    const has = { desktop, browserPane: !!browserPaneApi() };
    return SHORTCUTS
        .filter((s) => !s.needs || has[s.needs])
        .map((s) => ({ label: s.label, keys: desktop && s.desktopKeys ? s.desktopKeys : s.keys }));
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
