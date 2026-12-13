// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The documents an answer wrote, as cards under it. A card opens its document
 * in the pane beside the chat; while GAIA is still writing one, its card says so.
 */

import { useMemo } from 'react';
import { FileText } from 'lucide-react';
import { documentName, isDocumentPath, samePath, useArtifactStore, useChatDocuments, type TurnDocument } from '../../stores/artifactStore';
import { useChatStore } from '../../stores/chatStore';
import { visibleName } from '../CalendarApproval';
import { useT } from '../../i18n/useT';
import './ArtifactPane.css';

const NONE: readonly TurnDocument[] = [];

const META = {
    writing: 'docPane.card.writing',
    ready: 'docPane.card.ready',
    stopped: 'docPane.card.stopped',
    declined: 'docPane.card.declined',
} as const;

interface DocumentCardsProps {
    /** Files a finished answer wrote; the ones the pane can show become cards. */
    files?: readonly string[];
    /** The answer is still being written: its cards come from the turn's events. */
    live?: boolean;
}

export function DocumentCards({ files, live = false }: DocumentCardsProps) {
    const t = useT();
    const chat = useChatStore((s) => s.currentSessionId);
    const turn = useArtifactStore((s) => (live && chat ? s.turn[chat] : undefined) ?? NONE);
    const docs = useChatDocuments(chat);
    const overlayOpen = useArtifactStore((s) => s.overlayOpen);
    const cards = useMemo<readonly TurnDocument[]>(
        () => (live ? turn : (files ?? []).filter(isDocumentPath).map((path) => ({ path, status: 'ready' as const }))),
        [files, live, turn],
    );
    if (!chat || cards.length === 0) return null;
    const shown = docs.open || overlayOpen ? docs.active : null;
    return (
        <div className="doc-cards">
            {cards.map(({ path, status }) => {
                const name = visibleName(documentName(path));
                const current = shown !== null && samePath(shown, path);
                return (
                    <button
                        key={path}
                        type="button"
                        className={`doc-card is-${status}`}
                        // A draft that never reached the disk has nothing to open.
                        disabled={status === 'stopped' || status === 'declined'}
                        aria-current={current ? 'true' : undefined}
                        aria-label={t('docPane.card.open', { name })}
                        title={visibleName(path)}
                        onClick={() => useArtifactStore.getState().show(chat, path)}
                    >
                        <span className="doc-card-icon" aria-hidden="true"><FileText size={16} /></span>
                        <span className="doc-card-text">
                            <span className="doc-card-name" dir="ltr">{name}</span>
                            <span className="doc-card-meta">{t(status === 'ready' && /\.html?$/i.test(path) ? (current ? 'docPane.card.shownPage' : 'docPane.card.readyPage') : current && status === 'ready' ? 'docPane.card.shown' : META[status])}</span>
                        </span>
                    </button>
                );
            })}
        </div>
    );
}
