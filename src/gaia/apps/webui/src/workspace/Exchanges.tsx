// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useMemo, useState } from 'react';
import { Bookmark, ChevronDown } from 'lucide-react';
import { useT } from '../i18n/useT';
import { exchangePage } from '../stores/workStore';
import type { WorkExchange, WorkLink } from '../types/api.gen';
import { chatRevision, linkKey } from './workModel';
import { useDesk } from './deskContext';
import { when } from './WorkParts';

type Request = { chat: string | null; selected: number[]; before: number | null };

function useExchanges(query: Request | null) {
    const [results, setResults] = useState<{ query: Request; items: WorkExchange[]; before: number | null }>();
    const [error, setError] = useState(false);
    const [retry, setRetry] = useState(0);
    useEffect(() => {
        if (!query) return;
        const abort = new AbortController();
        setError(false);
        exchangePage(query, abort.signal).then((page) => {
            if (!abort.signal.aborted) setResults({ query, ...page });
        }).catch(() => { if (!abort.signal.aborted) setError(true); });
        return () => abort.abort();
    }, [query, retry]);
    return { error, retry: () => setRetry((n) => n + 1), page: results?.query === query ? results : null };
}

/** Only fetch the selected answers when their project is opened. */
export function useCollectedAnswers(links: WorkLink[]) {
    const { index } = useDesk();
    const chosen = links.filter((l) => l.kind === 'chat' && l.message_id && index.chats.has(l.id));
    const selection = chosen.map(l => l.message_id).join(',');
    const versions = chosen.map(l => chatRevision(index, l.id)).join(',');
    const request = useMemo(() => selection ? {
        chat: null, selected: selection.split(',').map(Number), before: null,
    } : null, [selection, versions]);
    const { page, error, retry } = useExchanges(request);
    const excerpts = useMemo(() => new Map(page?.items.map((v) => [
        linkKey({ kind: 'chat', id: v.session_id, message_id: v.message_id }), v.excerpt,
    ])), [page]);
    return { excerpts, error: !!request && error, retry, loaded: !!page };
}

/** Filter a proposed whole chat down to one answer without leaving the editor. */
export function ChooseAnswer({ chat, choose }: { chat: string; choose: (link: WorkLink) => void }) {
    const t = useT();
    const { index } = useDesk();
    const [cursors, setCursors] = useState<(number | null)[]>([null]);
    const request = useMemo(() => ({ chat, selected: [], before: cursors[cursors.length - 1] }), [chat, cursors]);
    const { page, error, retry } = useExchanges(request);
    if (!index.chats.has(chat)) return <p role="alert">{t('work.unavailable')}</p>;
    return <div className="work-answers">
        <p className="work-hint">{t('work.justOne')}</p>
        {error ? <button type="button" className="work-secondary" onClick={retry}>{t('work.reload')}</button>
            : !page ? <p role="status">{t('work.loading')}</p>
                : !page.items.length ? <p>{t('work.noAnswers')}</p> : page.items.map((item) =>
                    <button key={item.message_id} type="button" className="work-answer"
                        onClick={() => choose({ kind: 'chat', id: chat, message_id: item.message_id })}>
                        <small><Bookmark size={14} />{when(item.created_at, t, true)}</small>
                        <bdi>{item.excerpt || t('work.exchange', { id: item.message_id })}</bdi>
                    </button>)}
        <div className="work-actions">
            {cursors.length > 1 && <button type="button" className="work-secondary" onClick={() => setCursors(cursors.slice(0, -1))}>
                {t('work.newer')}
            </button>}
            {page?.before && <button type="button" className="work-secondary" onClick={() => setCursors([...cursors, page.before])}>
                {t('work.older')}<ChevronDown size={15} />
            </button>}
        </div>
    </div>;
}
