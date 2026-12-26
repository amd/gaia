// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The cards of one answer's files, and the menu a right click opens over one. */

import { useCallback, useState } from 'react';
import { ExternalLink, FolderOpen, PanelRight } from 'lucide-react';
import * as api from '../../services/api';
import { useArtifactStore } from '../../stores/artifactStore';
import { requestErrorParam } from '../../utils/requestErrors';
import type { Param } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { FloatingMenu } from '../FloatingMenu';
import { DocumentCard, type ShownDocument } from './DocumentCard';

export function DocumentGrid({ chat, docs, quiet = false }: { chat: string; docs: readonly ShownDocument[]; quiet?: boolean }) {
    const [menu, setMenu] = useState<{ path: string; card: HTMLElement } | null>(null);
    /** Read afresh: whether its app may open it can arrive after the menu does. */
    const menuDoc = docs.find((d) => d.path === menu?.path);
    const closeMenu = useCallback(() => setMenu(null), []);
    return (
        <div className="doc-group-grid">
            {docs.map((d) => (
                <DocumentCard key={d.path} chat={chat} doc={d} quiet={quiet} onMenu={(doc, card) => setMenu({ path: doc.path, card })} />
            ))}
            {menu && menuDoc && <FileMenu key={menu.path} chat={chat} doc={menuDoc} card={menu.card} onClose={closeMenu} />}
        </div>
    );
}

/** What the app can do with a file; a refusal is said in the menu itself. */
function FileMenu({ chat, doc, card, onClose }: { chat: string; doc: ShownDocument; card: HTMLElement; onClose: () => void }) {
    const t = useT();
    const [error, setError] = useState<Param | null>(null);
    const [where] = useState(() => {
        const box = card.getBoundingClientRect();
        return { x: getComputedStyle(card).direction === 'rtl' ? box.right : box.left, y: box.bottom + 4 };
    });
    const run = (action: Promise<unknown>) => {
        setError(null);
        action.then(
            () => { onClose(); card.focus({ preventScroll: true }); },
            (err) => setError(requestErrorParam(err)),
        );
    };
    return (
        <FloatingMenu x={where.x} y={where.y} label={t('fileCard.actions', { name: doc.name })} returnFocusTo={card} onClose={onClose}>
            <button type="button" role="menuitem" className="popover-item" onClick={() => { onClose(); useArtifactStore.getState().show(chat, doc.path); }}>
                <PanelRight size={14} aria-hidden="true" /> <span>{t('docPane.openHere')}</span>
            </button>
            {doc.openable && (
                <button type="button" role="menuitem" className="popover-item" onClick={() => run(api.openFileInApp(doc.path, chat))}>
                    <ExternalLink size={14} aria-hidden="true" /> <span>{t('sp.open')}</span>
                </button>
            )}
            <button type="button" role="menuitem" className="popover-item" onClick={() => run(api.openFileOrFolder(doc.path, true, chat))}>
                <FolderOpen size={14} aria-hidden="true" /> <span>{t('sp.showInFolder')}</span>
            </button>
            {error && <p className="popover-message is-error" role="alert">{t('sp.couldntOpen', { name: doc.name, error })}</p>}
        </FloatingMenu>
    );
}
