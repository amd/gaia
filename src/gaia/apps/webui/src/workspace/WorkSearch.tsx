// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useMemo, type ReactNode } from 'react';
import { useT } from '../i18n/useT';
import { taskDay } from './taskModel';
import { useDesk } from './deskContext';
import { CreationRows, useCreationResults } from './Creations';
import { useChatResults } from './WorkChats';
import { FileStack, Forward, LinkedRow, WorkList, matchTerms, when } from './WorkParts';
import { chatTag, distinguish, fileGroup, readyFile, searchableProject, searchableWatch, sourceKey, titleOf } from './workModel';

function Results({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
    return <section className="work-found" aria-label={title}>
        <div><h2>{title}</h2>{note}</div>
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
    const { projects, documents, tasks, watches, group } = useMemo(() => {
        const matches = matchTerms(query);
        const projects = desk.projects.filter((project) => {
            if (project.archived || !searchableProject(project, index)) return false;
            return matches(project.name, project.next_step, project.notes) ||
                project.links.some(link => matches(titleOf(link, index)));
        });
        const documents = [...index.docs.values()].filter(doc =>
            index.publicFiles.has(doc.id) && readyFile(doc) && matches(doc.filename, doc.filepath));
        const watches = desk.watches.filter(item => {
            if (!searchableWatch(item, index)) return false;
            const title = titleOf(item, index);
            return !!title && matches(title, item.note, distinguish(item, index), item.kind === 'chat' ? chatTag(item.id, index) : undefined);
        });
        const allowed = new Set(desk.projects.filter(p => !p.archived && searchableProject(p, index)).map(p => p.id));
        const tasks = (desk.tasks ?? []).filter(task => allowed.has(task.project_id)
            && matches(task.title, task.notes, task.owner, taskDay(task) ?? '', task.planned_date ?? ''));
        return { projects, documents, tasks, watches, group: fileGroup(documents, index.folders) };
    }, [desk.projects, desk.tasks, desk.watches, index, query]);
    const filePage = group ? 8 : 4;
    const haveFiles = files.rows.length > 0 || !!files.next || files.error || files.bad > 0;
    const checking = chats.loading || (files.loading && !haveFiles) || index.library === 'checking';
    const any = projects.length || tasks.length || documents.length || chats.rows.length || watches.length || haveFiles;

    const matches = matchTerms(query);
    return <>
        {projects.length > 0 && <Results title={t.bare('work.tab.projects')}>
            <WorkList items={projects} rowId={p => 'project:' + p.id} page={4}>
                {p => {
                    const related = matches(p.name) ? undefined :
                        [p.next_step, p.notes, ...p.links.map(l => titleOf(l, index))].find(text => matches(text));
                    return <Forward key={p.id} title={p.name} query={query} detail={related || p.next_step || p.notes}
                        go={() => navigate({ view: 'project', id: p.id })} />;
                }}
            </WorkList>
        </Results>}
        {tasks.length > 0 && <Results title={t.bare('work.tab.tasks')}>
            <WorkList items={tasks} rowId={task => 'task:' + task.id} page={4}>
                {task => <Forward key={task.id} title={task.title} query={query}
                    detail={[index.projects.get(task.project_id)?.name, task.owner, t(`work.task.${task.status}`)].filter(Boolean).join(' · ')}
                    go={() => navigate({ view: 'task', id: task.id, project: task.project_id })} />}
            </WorkList>
        </Results>}
        {documents.length > 0 && <Results title={t.bare('work.libraryHits')} note={group && (
            <FileStack group={group} count={documents.length} tip={documents.length > filePage} />
        )}>
            <WorkList items={documents} rowId={d => 'document:' + d.id} page={filePage}>
                {file => <LinkedRow key={file.id} query={query} byFolder={!!group}
                    link={{ kind: 'document', id: file.id, message_id: null }} canAdd />}
            </WorkList>
        </Results>}
        {watches.length > 0 && <Results title={t.bare('work.tab.watching')}>
            <WorkList items={watches} rowId={w => 'watch:' + sourceKey(w)} page={4}>
                {w => <Forward key={sourceKey(w)} query={query} title={titleOf(w, index)!}
                    detail={[distinguish(w, index), w.note, when(w.due, t)].filter(Boolean).join(' · ')}
                    go={() => navigate({ view: 'watch', source: w })} />}
            </WorkList>
        </Results>}
        {chats.rows.length > 0 && <Results title={t.bare('work.tab.chats')}>
            <WorkList items={chats.rows} pending={chats.loading} rowId={r => 'chat:' + r.chat.id} page={4}>
                {({ chat, detail, jumpTo }) => <LinkedRow key={chat.id} query={query} jumpTo={jumpTo}
                    link={{ kind: 'chat', id: chat.id, message_id: null }}
                    detail={detail || when(chat.updated_at, t, index.repeatedTitles.has(chat.id))} canAdd />}
            </WorkList>
        </Results>}
        {chats.failed && <p role="alert">{t('work.searchFailed')}</p>}
        {chats.truncated && <p className="work-hint">{t('work.narrow')}</p>}
        {haveFiles && <Results title={t.bare('work.tab.creations')} note={files.stack}>
            <CreationRows results={files} query={query} compact />
        </Results>}
        {checking && <p role="status" className="work-empty">
            {files.earlier && !haveFiles ? t('work.searchEarlier') : t('work.loading')}
        </p>}
        {!checking && !any && !chats.failed && index.library === 'ready' &&
            <p role="status" className="work-empty">{t('work.noActiveMatch')}</p>}
    </>;
}
