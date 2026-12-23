// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * One file an answer wrote, over its name: a document as a small page with its
 * first lines, a picture as itself, anything else as an icon for its type. A
 * document opens in the pane beside the chat; the grid opens the rest.
 */

import { memo, useEffect, useId, useMemo, useState, type RefObject } from 'react';
import {
    FileArchive, FileAudio, FileBraces, FileCode, FileImage, FileSpreadsheet, FileText, FileType, FileVideo, File as FileIcon, Presentation,
    type LucideIcon,
} from 'lucide-react';
import { documentName, isDocumentPath, samePath, useArtifactStore, type TurnDocument } from '../../stores/artifactStore';
import { useDocumentGroupStore } from '../../stores/documentGroupStore';
import { useUndoEvents } from '../../utils/undoEvents';
import { previewBlocks } from '../../utils/documentPreview';
import { fileKind, type FileKind } from '../../utils/fileKind';
import { formatSize } from '../../utils/format';
import { documentImageUrl } from '../../services/artifactApi';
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
    kind: FileKind;
    /** Bytes on disk, once read. */
    size?: number;
    /** Where the page loads it from, for a picture small enough to show. */
    picture?: string;
    /** Its own app may open it. */
    openable: boolean;
}

export const KIND_ICON: Record<FileKind, LucideIcon> = {
    text: FileText,
    image: FileImage,
    sheet: FileSpreadsheet,
    slides: Presentation,
    word: FileText,
    pdf: FileType,
    code: FileCode,
    data: FileBraces,
    audio: FileAudio,
    video: FileVideo,
    archive: FileArchive,
    file: FileIcon,
};

/** Five families in the place hues (status.css); an unknown type stays neutral. The card's words say the type. */
const KIND_HUE: Partial<Record<FileKind, string>> = {
    sheet: 'teal', data: 'teal',
    text: 'coral', word: 'coral', pdf: 'coral',
    slides: 'violet',
    code: 'sky',
    image: 'moss', audio: 'moss', video: 'moss', archive: 'moss',
};

const META = {
    writing: 'docPane.card.writing',
    ready: 'docPane.card.ready',
    stopped: 'docPane.card.stopped',
    declined: 'docPane.card.declined',
    gone: 'docPane.card.gone',
} as const;

interface PageProps {
    path: string;
    text: string | null | undefined;
    picture?: string;
    /** The picture could not be drawn. */
    onBroken?: (picture: string) => void;
}

export const Page = memo(function Page({ path, text, picture, onBroken }: PageProps) {
    const blocks = useMemo(() => (text ? previewBlocks(text, !/\.txt$/i.test(path)) : []), [path, text]);
    const [broken, setBroken] = useState<string | null>(null);
    const kind = fileKind(path);
    const Icon = KIND_ICON[kind];
    return (
        <span className={`doc-page is-${kind}`} aria-hidden="true">
            {/* Only ever an <img>: an SVG drawn this way runs no script and loads nothing. */}
            {picture && broken !== picture ? (
                <img
                    className="doc-page-picture"
                    src={picture}
                    alt=""
                    loading="lazy"
                    decoding="async"
                    draggable={false}
                    onError={() => { setBroken(picture); onBroken?.(picture); }}
                />
            ) : blocks.length > 0 ? (
                <span className="doc-page-body">
                    {blocks.map((block, i) => <span key={i} className={`doc-page-${block.kind}`} dir="auto">{block.text}</span>)}
                </span>
            ) : text !== null && <Icon className={`doc-page-icon${KIND_HUE[kind] ? ' duo' : ''}`} data-hue={KIND_HUE[kind]} />}
        </span>
    );
});

/** Whether *ref* is near enough to the screen to be worth reading files for. */
function useNearScreen(ref: RefObject<HTMLElement | null>): boolean {
    const [near, setNear] = useState(typeof IntersectionObserver === 'undefined');
    useEffect(() => {
        if (!ref.current || typeof IntersectionObserver === 'undefined') return;
        const observer = new IntersectionObserver(([entry]) => setNear(entry.isIntersecting), { rootMargin: '200px' });
        observer.observe(ref.current);
        return () => observer.disconnect();
    }, [ref]);
    return near;
}

/** The files with what their cards show and whether they are still on disk, read once the group is near the screen. */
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
        const document = isDocumentPath(path);
        const kind = fileKind(path);
        const read = status === 'ready' && preview?.status === 'ok' ? preview : undefined;
        const drafted = document && status !== 'ready' && draft && samePath(draft.path, path) ? draft.text.slice(0, DRAFT_CHARS) : null;
        return {
            path,
            name: visibleName(documentName(path)),
            status: status === 'ready' && preview?.status === 'gone' ? 'gone' : status,
            current: shown !== null && samePath(shown, path),
            // Only a picture waits blank for its preview; any other type is known from its name.
            text: drafted ?? (preview ? (preview.status === 'ok' && document ? preview.text : undefined) : document || (kind === 'image' && status === 'ready') ? null : undefined),
            kind,
            size: read?.size ?? undefined,
            picture: read?.picture ? documentImageUrl(chat, path, `${read.modified ?? ''}-${read.size ?? ''}`) : undefined,
            openable: read?.openable === true,
        };
    });
}

interface DocumentCardProps {
    chat: string;
    doc: ShownDocument;
    /** In a group, whose header already says these are documents to open. */
    quiet?: boolean;
    /** Open a file the pane doesn't show: its picture full size, or its menu. */
    onOpen: (doc: ShownDocument, card: HTMLElement) => void;
    onBroken: (picture: string) => void;
    /** Its picture opens full size. */
    viewable: boolean;
    /** Its menu is open. */
    menuOpen: boolean;
}

export function DocumentCard({ chat, doc, quiet = false, onOpen, onBroken, viewable, menuOpen }: DocumentCardProps) {
    const t = useT();
    const metaId = useId();
    const document = isDocumentPath(doc.path);
    const shown = doc.current && doc.status === 'ready';
    const facts = !document && doc.status === 'ready';
    const meta = facts || !quiet || shown || doc.status !== 'ready';
    const menu = !document && !viewable;
    return (
        <button
            type="button"
            className={`doc-card is-${doc.status}`}
            // A draft that never reached the disk has nothing to open; the pane still says what became of a document.
            disabled={doc.status === 'stopped' || doc.status === 'declined' || (!document && doc.status !== 'ready')}
            aria-current={doc.current ? 'true' : undefined}
            aria-haspopup={menu ? 'menu' : undefined}
            aria-expanded={menu ? menuOpen : undefined}
            aria-label={menu ? doc.name : t('docPane.card.open', { name: doc.name })}
            aria-describedby={meta ? metaId : undefined}
            title={visibleName(doc.path)}
            onClick={(e) => (document ? useArtifactStore.getState().show(chat, doc.path) : onOpen(doc, e.currentTarget))}
        >
            <Page path={doc.path} text={doc.text} picture={doc.picture} onBroken={onBroken} />
            <span className="doc-card-label">
                <span className="doc-card-name" dir="ltr">{doc.name}</span>
                {meta && (
                    <span id={metaId} className="doc-card-meta">
                        {facts ? (
                            <>
                                {t(`fileKind.${doc.kind}`)}
                                {doc.size !== undefined && <> · <bdi dir="ltr">{formatSize(doc.size)}</bdi></>}
                            </>
                        ) : t(shown ? 'docPane.card.shown' : META[doc.status])}
                    </span>
                )}
            </span>
        </button>
    );
}
