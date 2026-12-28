// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo, type ReactNode } from 'react';
import { useT } from '../i18n/useT';
import { useDesk } from './deskContext';
import { CreationRows, useCreationResults } from './Creations';
import { useChatResults } from './WorkChats';
import { Forward, LinkedRow, WorkList, matchTerms, when } from './WorkParts';
import { distinguish, readyFile, sourceKey, titleOf } from './workModel';

function Results({ title, children }: { title: string; children: ReactNode }) {
    return <section className="work-found" aria-label={title}>
        <h2>{title}</h2>
        <div>{children}</div>
    </section>;
}

/** Search current work without asking the user which tab a result lives in.
 * Archived projects stay in Archive. The parent remounts on a new query, so
 * late answers and expanded file previews cannot cross search boundaries. */
export function WorkSearch() {
    const t = useT();
    const { desk, query, index, navigate } = useDesk();
    const chats = useChatResults();
    const files = useCreationResults(query);
    const { projects, documents, watches } = useMemo(() => {
        const matches = matchTerms(query);
        const visible = new Set<string>();
        const projects = desk.projects.filter((project) => {
            if (project.archived || !project.links.every(link => link.kind === 'chat'
                ? index.chats.has(link.id) : index.publicFiles.has(link.id))) return false;
            visible.add(project.id);
            return matches(project.name, project.next_step, project.notes) ||
                project.links.some(link => matches(titleOf(link, index)));
        });
        const documents = [...index.docs.values()].filter(doc =>
            index.publicFiles.has(doc.id) && readyFile(doc) && matches(doc.filename, doc.filepath));
        const watches = desk.watches.filter(item => {
            if (item.kind === 'document' && !index.publicFiles.has(item.id)) return false;
            if (item.kind === 'project' && !visible.has(item.id)) return false;
            const title = titleOf(item, index);
            return !!title && matches(title, item.note, distinguish(item, index));
        });
        return { projects, documents, watches };
    }, [desk.projects, desk.watches, index, query]);
    const haveFiles = files.rows.length > 0 || !!files.next || files.error || files.bad > 0;
    const checking = chats.loading || (files.loading && !haveFiles) || index.library === 'checking';
    const any = projects.length || documents.length || chats.rows.length || watches.length || haveFiles;

    const matches = matchTerms(query);
    return <>
        {projects.length > 0 && <Results title={t.bare('work.tab.projects')}>
            <WorkList items={projects} page={4}>
                {p => {
                    const related = matches(p.name) ? undefined :
                        [p.next_step, p.notes, ...p.links.map(l => titleOf(l, index))].find(text => matches(text));
                    return <Forward key={p.id} title={p.name} query={query} detail={related || p.next_step || p.notes}
                        go={() => navigate({ view: 'project', id: p.id })} />;
                }}
            </WorkList>
        </Results>}
        {documents.length > 0 && <Results title={t.bare('work.libraryHits')}>
            <WorkList items={documents} page={4}>
                {file => <LinkedRow key={file.id} query={query} link={{ kind: 'document', id: file.id, message_id: null }} canAdd />}
            </WorkList>
        </Results>}
        {watches.length > 0 && <Results title={t.bare('work.tab.watching')}>
            <WorkList items={watches} page={4}>
                {w => <Forward key={sourceKey(w)} query={query} title={titleOf(w, index)!}
                    detail={[distinguish(w, index), w.note, when(w.due, t)].filter(Boolean).join(' · ')}
                    go={() => navigate({ view: 'watch', source: w })} />}
            </WorkList>
        </Results>}
        {chats.rows.length > 0 && <Results title={t.bare('work.tab.chats')}>
            <WorkList items={chats.rows} page={4}>
                {({ chat, detail, jumpTo }) => <LinkedRow key={chat.id} query={query} jumpTo={jumpTo}
                    link={{ kind: 'chat', id: chat.id, message_id: null }}
                    detail={detail || when(chat.updated_at, t)} canAdd />}
            </WorkList>
        </Results>}
        {chats.failed && <p role="alert">{t('work.searchFailed')}</p>}
        {chats.truncated && <p className="work-hint">{t('work.narrow')}</p>}
        {haveFiles && <Results title={t.bare('work.tab.creations')}>
            <CreationRows results={files} query={query} compact />
        </Results>}
        {checking && <p role="status" className="work-empty">{t('work.loading')}</p>}
        {!checking && !any && !chats.failed && index.library === 'ready' &&
            <p role="status" className="work-empty">{t('work.noActiveMatch')}</p>}
    </>;
}
