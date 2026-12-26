// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The cards of one answer's files, and what opens over them: a picture full
 * size, stepping through the answer's others, or the actions for a file GAIA
 * doesn't show itself.
 */

import { useCallback, useRef, useState } from 'react';
import { ExternalLink, FolderOpen } from 'lucide-react';
import * as api from '../../services/api';
import { requestErrorParam } from '../../utils/requestErrors';
import type { Param } from '../../i18n/registry';
import { useT } from '../../i18n/useT';
import { FloatingMenu } from '../FloatingMenu';
import { ImageViewer } from '../ImageViewer';
import { DocumentCard, type ShownDocument } from './DocumentCard';

export function DocumentGrid({ chat, docs, quiet = false }: { chat: string; docs: readonly ShownDocument[]; quiet?: boolean }) {
    const grid = useRef<HTMLDivElement>(null);
    /** The picture open full size, by path: more files may arrive while it is open. */
    const [viewing, setViewing] = useState<string | null>(null);
    const [menu, setMenu] = useState<{ path: string; card: HTMLElement } | null>(null);
    /** The menu a press on its own card just closed, so the same press doesn't open it again. */
    const pressed = useRef<string | null>(null);
    const [broken, setBroken] = useState<readonly string[]>([]);
    const viewable = (d: ShownDocument) => d.status === 'ready' && !!d.picture && !broken.includes(d.picture);
    const pictures = docs.filter(viewable);
    const at = pictures.findIndex((d) => d.path === viewing);

    /** Read afresh: whether its app may open it can arrive after the menu does. */
    const menuDoc = docs.find((d) => d.path === menu?.path);

    const closeMenu = useCallback(() => setMenu(null), []);
    const onBroken = useCallback((picture: string) => setBroken((all) => (all.includes(picture) ? all : [...all, picture])), []);
    const onOpen = (doc: ShownDocument, card: HTMLElement) => {
        if (viewable(doc)) setViewing(doc.path);
        else if (pressed.current !== doc.path) setMenu({ path: doc.path, card });
        pressed.current = null;
    };
    const closeViewer = () => {
        // The viewer may have stepped on: focus goes to the card of the picture now shown.
        const index = docs.findIndex((d) => d.path === viewing);
        setViewing(null);
        requestAnimationFrame(() => grid.current?.querySelectorAll<HTMLElement>('.doc-card')[index]?.focus());
    };

    return (
        <div ref={grid} className="doc-group-grid" onPointerDownCapture={() => { pressed.current = menu?.path ?? null; }}>
            {docs.map((d) => (
                <DocumentCard
                    key={d.path}
                    chat={chat}
                    doc={d}
                    quiet={quiet}
                    onOpen={onOpen}
                    onBroken={onBroken}
                    viewable={viewable(d)}
                    menuOpen={menu?.path === d.path}
                />
            ))}
            {at >= 0 && (
                <ImageViewer
                    images={pictures.map((d) => ({ src: d.picture!, name: d.name, drawing: /\.svg$/i.test(d.path) }))}
                    index={at}
                    onIndex={(i) => setViewing(pictures[i].path)}
                    onClose={closeViewer}
                />
            )}
            {menu && menuDoc && <FileMenu key={menu.path} chat={chat} doc={menuDoc} card={menu.card} onClose={closeMenu} />}
        </div>
    );
}

/** What the app can do with a file it doesn't show; a refusal is said in the menu itself. */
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
