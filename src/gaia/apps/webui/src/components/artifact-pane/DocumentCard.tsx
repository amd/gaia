// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * One document an answer wrote, as a small page showing its first lines over its
 * name. Selecting it opens the document in the pane beside the chat.
 */

import { memo, useEffect, useId, useMemo, useState, type RefObject } from 'react';
import { FileText } from 'lucide-react';
import { documentName, samePath, useArtifactStore, type TurnDocument } from '../../stores/artifactStore';
import { useDocumentGroupStore } from '../../stores/documentGroupStore';
import { useUndoEvents } from '../../utils/undoEvents';
import { previewBlocks } from '../../utils/documentPreview';
import { visibleName } from '../CalendarApproval';
import { useT } from '../../i18n/useT';

/** A burst of finished files is read once. */
const LOAD_DELAY_MS = 250;
/** As much of a draft as a page can show; past it, more text redraws nothing. */
const DRAFT_CHARS = 1500;

export type DocumentStatus = TurnDocument['status'] | 'gone';

export interface ShownDocument {
    path: string;
    name: string;
    status: DocumentStatus;
    /** The pane is showing it. */
    current: boolean;
    /** Its first lines; null while unread, undefined when they can't be shown. */
    text: string | null | undefined;
}

const META = {
    writing: 'docPane.card.writing',
    ready: 'docPane.card.ready',
    stopped: 'docPane.card.stopped',
    declined: 'docPane.card.declined',
    gone: 'docPane.card.gone',
} as const;

export const Page = memo(function Page({ path, text }: { path: string; text: string | null | undefined }) {
    const blocks = useMemo(() => (text ? previewBlocks(text, !/\.txt$/i.test(path)) : []), [path, text]);
    return (
        <span className="doc-page" aria-hidden="true">
            {blocks.length > 0 ? (
                <span className="doc-page-body">
                    {blocks.map((block, i) => <span key={i} className={`doc-page-${block.kind}`} dir="auto">{block.text}</span>)}
                </span>
            ) : text !== null && <FileText className="doc-page-icon" />}
        </span>
    );
});

/** Whether *ref* is near enough to the screen to be worth reading files for. */
function useNearScreen(ref: RefObject<HTMLElement | null>): boolean {
    const [near, setNear] = useState(typeof IntersectionObserver === 'undefined');
    useEffect(() => {
        if (!ref.current || typeof IntersectionObserver === 'undefined') return;
        const observer = new IntersectionObserver((entries) => setNear(entries[entries.length - 1].isIntersecting), { rootMargin: '200px' });
        observer.observe(ref.current);
        return () => observer.disconnect();
    }, [ref]);
    return near;
}

/** The documents with their first lines and whether they are still on disk, read once the group is near the screen. */
export function useShownDocuments(chat: string, cards: readonly TurnDocument[], shown: string | null, ref: RefObject<HTMLElement | null>): ShownDocument[] {
    const near = useNearScreen(ref);
    const previews = useDocumentGroupStore((s) => (s.chat === chat ? s.previews : null));
    const draft = useArtifactStore((s) => s.live[chat]);
    const refresh = useArtifactStore((s) => s.refresh);
    const [undone, setUndone] = useState(0);
    useUndoEvents(chat, () => setUndone((n) => n + 1));
    const ready = cards.filter((c) => c.status === 'ready').map((c) => c.path).join('\n');
    useEffect(() => {
        if (!near || !ready) return;
        const load = () => void useDocumentGroupStore.getState().load(chat, ready.split('\n'));
        const timer = window.setTimeout(load, LOAD_DELAY_MS);
        window.addEventListener('focus', load);
        return () => {
            window.clearTimeout(timer);
            window.removeEventListener('focus', load);
        };
    }, [chat, near, ready, refresh, undone]);

    return cards.map(({ path, status }) => {
        const preview = previews?.[path];
        const drafted = status !== 'ready' && draft && samePath(draft.path, path) ? draft.text.slice(0, DRAFT_CHARS) : null;
        return {
            path,
            name: visibleName(documentName(path)),
            status: status === 'ready' && preview?.status === 'gone' ? 'gone' : status,
            current: shown !== null && samePath(shown, path),
            text: drafted ?? (preview ? (preview.status === 'ok' ? preview.text : undefined) : null),
        };
    });
}

/** *quiet* drops the line that only says it is a document to open: a group's header says that once for all. */
export function DocumentCard({ chat, doc, quiet = false }: { chat: string; doc: ShownDocument; quiet?: boolean }) {
    const t = useT();
    const metaId = useId();
    const shown = doc.current && doc.status === 'ready';
    const meta = !quiet || shown || doc.status !== 'ready';
    return (
        <button
            type="button"
            className={`doc-card is-${doc.status}`}
            // A draft that never reached the disk has nothing to open.
            disabled={doc.status === 'stopped' || doc.status === 'declined'}
            aria-current={doc.current ? 'true' : undefined}
            aria-label={t('docPane.card.open', { name: doc.name })}
            aria-describedby={meta ? metaId : undefined}
            title={visibleName(doc.path)}
            onClick={() => useArtifactStore.getState().show(chat, doc.path)}
        >
            <Page path={doc.path} text={doc.text} />
            <span className="doc-card-label">
                <span className="doc-card-name" dir="ltr">{doc.name}</span>
                {meta && <span id={metaId} className="doc-card-meta">{t(shown ? 'docPane.card.shown' : META[doc.status])}</span>}
            </span>
        </button>
    );
}
