// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpRight, Eye, FilePenLine, FolderPlus, Search } from 'lucide-react';
import { useT } from '../i18n/useT';
import { findWorkChats } from '../stores/workStore';
import type { WorkChatHits } from '../types/api.gen';
import { chatDraftKey } from '../utils/savedDraft';
import { useDesk } from './deskContext';
import { SourceInfo, WorkList, matchTerms, when } from './WorkParts';
import { chatRevision, stamp, type Sources } from './workModel';

function matchRevision(index: Sources, hit: WorkChatHits['results'][number]) {
    const revision = chatRevision(index, hit.session_id);
    // Renaming an existing chat intentionally leaves its timestamp alone.
    return hit.field === 'title' ? revision + '/' + index.chats.get(hit.session_id)?.title : revision;
}

export function useChatResults(filter = 'all') {
    const { active, query, index, returnTo, finishReturn } = useDesk();
    const [page, setPage] = useState<{ data: WorkChatHits; revisions: string[] }>();
    const [failed, setFailed] = useState(false);
    const current = useRef(index);
    current.current = index;
    // Hide a stale excerpt and its jump target on the same render. Only
    // changes to a returned chat warrant another transcript search.
    const hits = page?.data.query === query && page.data.results.every((hit, i) =>
        matchRevision(index, hit) === page.revisions[i]) ? page.data : undefined;
    // Recheck each page even if it was stale before it arrived.
    useEffect(() => {
        setFailed(false);
        if (page && page.data.query !== query) {
            setPage(undefined);
            return;
        }
        if (!query || hits) return;
        const abort = new AbortController();
        const timer = window.setTimeout(() => {
            const before = current.current;
            findWorkChats(query, abort.signal).then((data) => {
                if (abort.signal.aborted) return;
                if (data.query !== query) return setFailed(true);
                setPage({ data, revisions: data.results.map(hit => matchRevision(before, hit)) });
            }).catch(() => { if (!abort.signal.aborted) setFailed(true); });
        }, 200);
        return () => { window.clearTimeout(timer); abort.abort(); };
    }, [query, page, hits]);

    const drafts = active.drafts;
    const rows = useMemo(() => {
        const matches = matchTerms(query);
        const found = new Map((hits?.results ?? []).map((r) => [r.session_id, r]));
        return [...index.chats.values()].flatMap((chat) => {
            const draft = drafts.has(chatDraftKey(chat.id));
            const input = !!active.awaiting[chat.id];
            const hit = found.get(chat.id);
            if ((filter === 'drafts' && !draft) || (filter === 'unread' && !chat.unread) ||
                (filter === 'input' && !input) || (!hit && !matches(chat.title, index.repeatedTitles.has(chat.id) ? '#' + chat.id.slice(-6) : undefined))) return [];
            const snippet = hit?.field === 'message' ? hit.snippet : null;
            const jumpTo = hit?.message_id && snippet ? { message_id: hit.message_id, match: snippet.match } : undefined;
            return [{ chat, draft, input, jumpTo, at: stamp(chat.updated_at),
                detail: snippet && [snippet.before, snippet.match, snippet.after].join('') }];
        }).sort((a, b) => Number(b.input) - Number(a.input) || b.at - a.at);
    }, [index.chats, index.repeatedTitles, active.awaiting, hits, query, drafts, filter]);

    const loading = !!query && !hits && !failed;
    // A title match can change pages when matching messages arrive.
    useLayoutEffect(() => {
        if (returnTo?.id.startsWith('chat:') && !loading) finishReturn();
    }, [returnTo, loading, finishReturn]);
    return { rows, failed, loading, truncated: hits?.truncated };
}

export function WorkChats() {
    const t = useT();
    const { query, index, navigate, openChat, returnFilter } = useDesk();
    const [filter, setFilter] = useState(returnFilter ?? 'all');
    const { rows, failed, loading, truncated } = useChatResults(filter);

    return <>
        <div className="work-editor-head">
            <h2>{t('work.tab.chats')}</h2>
            <div className="work-actions">
                {(['all', 'drafts', 'input', 'unread'] as const).map((key) =>
                    <button key={key} type="button" className="work-secondary" aria-pressed={key === filter}
                        onClick={() => setFilter(key)}>{t(`work.filter.${key}`)}</button>)}
            </div>
        </div>
        <p className="work-hint">{t('work.chatHelp')}</p>
        {failed && <p role="alert">{t('work.searchFailed')}</p>}
        {loading && <p role="status" className="work-caption"><Search size={14} />{t('work.loading')}</p>}
        {truncated && <p className="work-hint">{t('work.narrow')}</p>}
        {(!loading || rows.length > 0) && <WorkList items={rows} pending={loading}
            rowId={r => 'chat:' + r.chat.id} filter={filter} key={query + filter} empty={!query && !index.chats.size ? t('work.noChats') : undefined}>
            {({ chat, input, draft, detail, jumpTo }) => {
                const link = { id: chat.id, kind: 'chat', message_id: null } as const;
                return <div key={chat.id} className="work-row">
                    <button className="work-main" title={chat.title} onClick={() => openChat({ ...link, ...jumpTo })}>
                        <SourceInfo link={link} detail={detail || when(chat.updated_at, t)} query={query} />
                        {input ? <span className="work-changed">{t('work.reason.input')}</span>
                            : draft ? <FilePenLine size={16} aria-label={t('work.reason.draft')} />
                                : chat.unread && <span className="work-dot" role="img" aria-label={t('work.filter.unread')} />}
                        <ArrowUpRight size={15} />
                    </button>
                    <button type="button" className="btn-icon" data-work-action="add" title={t('work.add')} aria-label={t('work.add') + ' · ' + chat.title}
                        onClick={() => navigate({ view: 'choose', link })}><FolderPlus size={17} /></button>
                    <button type="button" className="btn-icon" data-work-action="watch" title={t('work.watch')} aria-label={t('work.watch') + ' · ' + chat.title}
                        onClick={() => navigate({ view: 'watch', source: link })}><Eye size={17} /></button>
                </div>;
            }}
        </WorkList>}
    </>;
}
