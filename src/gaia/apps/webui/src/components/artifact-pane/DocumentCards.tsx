// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The files an answer wrote, as small pages under it. A document's page opens it
 * in the pane beside the chat; while GAIA is still writing one, its card says
 * so. Three or more fold into one group.
 */

import { useMemo, useRef } from 'react';
import { useArtifactStore, useChatDocuments, type TurnDocument } from '../../stores/artifactStore';
import { useChatStore } from '../../stores/chatStore';
import { useShownDocuments } from './DocumentCard';
import { DocumentGrid } from './DocumentGrid';
import { DocumentGroup, GROUP_FROM } from './DocumentGroup';
import './ArtifactPane.css';

const NONE: readonly TurnDocument[] = [];

interface DocumentCardsProps {
    /** Files a finished answer wrote. */
    files?: readonly string[];
    /** The answer is still being written: its cards come from the turn's events. */
    live?: boolean;
    /** The answer's message id. */
    message?: number;
    /** It is the chat's last answer. */
    latest?: boolean;
}

export function DocumentCards({ files, live = false, message, latest = false }: DocumentCardsProps) {
    const chat = useChatStore((s) => s.currentSessionId);
    const turn = useArtifactStore((s) => (live && chat ? s.turn[chat] : undefined) ?? NONE);
    const docs = useChatDocuments(chat);
    const overlayOpen = useArtifactStore((s) => s.overlayOpen);
    const cards = useMemo<readonly TurnDocument[]>(
        () => (live ? turn : (files ?? []).map((path) => ({ path, status: 'ready' as const }))),
        [files, live, turn],
    );
    if (!chat || cards.length === 0) return null;
    const shown = docs.open || overlayOpen ? docs.active : null;
    if (cards.length >= GROUP_FROM) {
        return <DocumentGroup chat={chat} cards={cards} shown={shown} message={live ? null : message ?? null} latest={latest} />;
    }
    return <FewDocuments chat={chat} cards={cards} shown={shown} />;
}

function FewDocuments({ chat, cards, shown }: { chat: string; cards: readonly TurnDocument[]; shown: string | null }) {
    const root = useRef<HTMLDivElement>(null);
    const docs = useShownDocuments(chat, cards, shown, root);
    return (
        <div ref={root} className="doc-cards">
            <DocumentGrid chat={chat} docs={docs} />
        </div>
    );
}
