// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { visibleName } from '../utils/calendarApproval.core';
import { useMemo, useRef, useState } from 'react';
import { Archive, ArchiveRestore, ArrowUpRight, CalendarClock, Check, ChevronDown, ChevronRight, Files, FolderPlus, ListPlus, Pencil, Plus, Trash2, X } from 'lucide-react';
import { MoreMenu } from '../components/MoreMenu';
import { useT } from '../i18n/useT';
import type { WorkLink, WorkProject } from '../types/api.gen';
import { useDesk, type Page } from './deskContext';
import { counts, proposedGroups, shelvedProjects, sourceChoices } from './groups';
import { Forward, LinkedRow, SourceInfo, Titled, WatchButton, WorkList, matches, useKeptFocus, when } from './WorkParts';
import { Tasks, TaskProgress } from './Tasks';
import { captureTask, newTask, tasksByProject } from './taskModel';
import { isHidden, notSaved, useQuickLine } from './quickLine';
import { WorkPrint } from './WorkPrint';
import { Blank, Pocket, ProjectStart } from './ProjectStart';
import { chatFileLabel, chatTag, editProject, linkKey, sameProject, searchableProject, titleOf, tone, topic, watchState, withProject, withWatch } from './workModel';
import { Creations } from './Creations';
import { ChooseAnswer, useCollectedAnswers } from './Exchanges';

function ProjectSummary({ project }: { project: WorkProject }) {
    const t = useT();
    const { files, chats } = counts(project);
    return <>{[chats && t.plural('work.chatCount', chats), files && t.plural('work.fileCount', files)].filter(Boolean).join(' · ')
        || when(project.updated, t)}</>;
}

export function Projects({ archived = false }: { archived?: boolean }) {
    const t = useT();
    const { desk, index, navigate, query, learn, now } = useDesk();
    const grouped = useMemo(() => tasksByProject(desk.tasks), [desk.tasks]);
    const away = shelvedProjects(desk, index, now);
    const projects = desk.projects.filter((p) => p.archived === archived && !away.has(p.id) &&
        (!query || searchableProject(p, index)) &&
        (matches(query, p.name, p.next_step, p.notes) || p.links.some((l) => matches(query, titleOf(l, index)))));
    const groups = useMemo(() => !archived && learn && desk.mode === 'personal'
        ? proposedGroups(desk, index, now) : [], [archived, learn, desk, index, now]);
    const proposal = groups.find((g) => matches(query, index.docs.get(g.id)?.filename));
    if (!archived && !query && !projects.length && !away.size && !proposal) return <ProjectStart />;
    return <>
        <div className="work-row work-section">
            <h2>{t(archived ? 'work.tab.archive' : 'work.tab.projects')}</h2>
            {!archived && <button className="work-primary" onClick={() => navigate({ view: 'edit' })}>
                <FolderPlus size={16} />{t('work.newProject')}
            </button>}
        </div>
        {proposal && <button className="work-proposal" onClick={() => navigate({ view: 'edit', group: proposal.id })}>
            <span className="work-mini-print"><WorkPrint name="product" /></span>
            <span className="work-row-text">
                <strong>{t('work.groupTitle')}</strong>
                <small>{t.plural('work.chatCount', proposal.count)} · <bdi>{index.docs.get(proposal.id)?.filename}</bdi></small>
            </span>
            <span className="work-detail-link">{t('work.reviewGroup')}<ChevronRight size={14} /></span>
        </button>}
        {!archived && !!away.size && <Forward title={t('work.away')} detail={t('work.awayHelp')}
            go={() => navigate({ view: 'list', tab: 'watching' })} />}
        <div className="work-folders">
            <WorkList items={projects} rowId={p => 'project:' + p.id} key={query} page={18} empty={query ? undefined :
                archived ? <Blank print="collection">{t('work.archiveEmpty')}</Blank> : <>{t('work.projectsEmpty')}</>}>
                {(p) => <button key={p.id} className="work-folder" data-tone={tone(p.id)}
                    onClick={() => navigate({ view: 'project', id: p.id })}>
                    <span className="work-insert"><WorkPrint name={topic(p.name)} title={p.name} /></span>
                    <span className="work-cover">
                        <strong><bdi>{p.name}</bdi></strong>
                        <span><bdi>{p.next_step || p.notes}</bdi></span>
                        <small>{grouped.has(p.id) ? <TaskProgress tasks={grouped.get(p.id)!} /> : <ProjectSummary project={p} />}</small>
                    </span>
                </button>}
            </WorkList>
        </div>
    </>;
}

export function ProjectBook({ id }: { id: string }) {
    const t = useT();
    const { index, desk, navigate, now, save, saving, returnTo, notice } = useDesk();
    const p = index.projects.get(id);
    const { excerpts, loaded, error, retry } = useCollectedAnswers(p?.links ?? []);
    const [deleting, setDeleting] = useState(false);
    const [kept, focusKept] = useKeptFocus();
    const [files, setFiles] = useState(!!returnTo?.creation);
    const book = useRef<HTMLDivElement>(null);
    const promoting = useRef(false);
    const source = { kind: 'project', id } as const;
    const watch = desk.watches.find((w) => w.kind === 'project' && w.id === id);
    const state = watch && watchState(watch, index, now);
    if (!p) return <p>{t('work.unavailable')}</p>;
    const wholeChats = p.links.filter((l) => l.kind === 'chat' && !l.message_id).map((l) => l.id);
    const exchanges = p.links.filter((l) => l.kind === 'chat' && l.message_id !== null);
    const archive = async () => {
        if (await save((d) => editProject(d, id, () => ({ archived: !p.archived }), index))) {
            navigate({ view: 'list', tab: p.archived ? 'projects' : 'archive' });
        }
    };
    /** The step moves. Its text leaves the memo only in the save that adds the task. */
    const promote = async () => {
        if (promoting.current) return;
        promoting.current = true;
        const step = p.next_step.trim();
        const hidden = isHidden(id, index);
        const title = Array.from(step).slice(0, 240).join('');
        const task = { ...newTask(title, id, null), notes: title === step ? '' : step };
        const saved = await save(d => {
            const now = d.projects.find(item => item.id === id);
            if (now?.next_step !== p.next_step) throw new Error('Next step changed');
            const next = captureTask(d, task);
            return { ...next, projects: next.projects.map(item => item.id === id ? { ...item, next_step: '' } : item) };
        }, 'task');
        promoting.current = false;
        if (saved) notice(t('work.task.stepAdded'));
        else notSaved({ id: task.id, title, project_id: id, hidden });
        requestAnimationFrame(() => {
            if (document.activeElement === document.body) book.current?.querySelector<HTMLElement>('.work-quick input')?.focus({ preventScroll: true });
        });
    };
    const remove = async () => {
        if (await save((d) => withWatch({
            ...d, projects: d.projects.filter((item) => item.id !== id),
            tasks: d.tasks?.filter(item => item.project_id !== id),
        }, source))) {
            // Its tasks are gone, and so is any that never saved.
            useQuickLine.setState(({ unsaved }) => ({ unsaved: unsaved.filter(item => item.project_id !== id) }));
            navigate({ view: 'list', tab: 'archive' });
        }
    };
    return <>
        <div ref={book} className="work-book" data-tone={tone(id)}>
            <div className="work-jacket">
                <div className="work-book-print"><WorkPrint name={topic(p.name)} title={p.name} /></div>
            </div>
            <section>
                <div className="work-caption"><ProjectSummary project={p} /></div>
                <h2><bdi>{p.name}</bdi></h2>
                <div className="work-actions">
                    {p.archived ? (
                        <button type="button" className="work-primary" onClick={archive} disabled={saving}>
                            <ArchiveRestore size={15} />{t('work.restore')}
                        </button>
                    ) : <>
                        <button type="button" className="work-primary" disabled={saving} onClick={() => navigate({ view: 'brief', project: id })}>
                            <ArrowUpRight size={15} />{t('work.projectStart')}
                        </button>
                        <WatchButton source={source} />
                        <MoreMenu shown label={t('work.projectMenu')}>{(close) => <>
                            <button type="button" className="popover-item" onClick={() => {
                                close();
                                navigate({ view: 'edit', id });
                            }}><Pencil size={15} />{t('work.editProject')}</button>
                            {!watch?.shelved && <button type="button" className="popover-item" onClick={() => {
                                close();
                                navigate({ view: 'watch', source, shelve: true });
                            }}><CalendarClock size={15} />{t('work.shelve')}</button>}
                            <button type="button" className="popover-item" onClick={() => {
                                close();
                                void archive();
                            }} disabled={saving}><Archive size={15} />{t('work.archive')}</button>
                        </>}</MoreMenu>
                    </>}
                </div>
            </section>
        </div>
        {watch && state && (state === 'due' || state === 'changed' || watch.shelved) && (
            <div className="work-return">
                <div>
                    <strong>{t(`work.state.${state}`)}</strong>
                    {watch.note && <p dir="auto">{watch.note}</p>}
                </div>
                <button type="button" className="work-secondary" disabled={saving}
                    onClick={() => navigate({ view: 'watch', source })}>{t('work.manageWatch')}</button>
            </div>
        )}
        {p.next_step && <div className="work-memo">
            <h3>{t('work.nextStep')}</h3>
            <p className="work-note"><bdi>{p.next_step}</bdi></p>
            {!p.archived && <button type="button" className="work-memo-task" disabled={saving} onClick={() => void promote()}>
                <ListPlus size={15} />{t('work.task.fromStep')}
            </button>}
        </div>}
        <Tasks project={p} />
        <div className="work-spread work-pages-open">
            <section>
                {p.notes && <>
                    <h3>{t('work.notes')}</h3>
                    <p className="work-note"><bdi>{p.notes}</bdi></p>
                </>}
                <div className="work-signature">
                    <small>{t('work.updated')} · {when(p.updated, t)}</small>
                    {!p.archived && <button type="button" onClick={() => navigate({ view: 'edit', id })}>
                        <Pencil size={14} />{t('work.editProject')}
                    </button>}
                </div>
            </section>
            <section>
                <h3>{t('work.sources')}</h3>
                {error && <button className="work-secondary" onClick={retry}>{t('work.reload')}</button>}
                {loaded && excerpts.size < exchanges.length && <p role="status">{t('work.missingAnswers')}</p>}
                <WorkList items={p.links} rowId={linkKey} page={12} empty={t('work.noLinks')}>
                    {(l) => <LinkedRow key={linkKey(l)} link={l} watch={!p.archived} detail={excerpts.get(linkKey(l))} />}
                </WorkList>
                {(wholeChats.length > 0 || exchanges.length > 0) &&
                    <button type="button" className="work-proofs" aria-expanded={files} onClick={() => setFiles(!files)}>
                        <Files size={16} />{t('work.projectFiles')}<ChevronDown size={15} />
                    </button>}
            </section>
        </div>
        {files && <Creations scope={{ id, wholeChats, exchanges }} />}
        {p.archived && <div className="work-actions">
            {!deleting ? <button ref={focusKept} className="work-secondary" onClick={() => setDeleting(true)}>
                <Trash2 size={15} />{t('work.deleteProject')}
            </button> : <>
                <p role="alert">{t('work.deleteExplain')}</p>
                <button className="work-secondary" autoFocus onClick={() => { kept.current = true; setDeleting(false); }}>{t('work.cancel')}</button>
                <button className="work-secondary" onClick={remove} disabled={saving}>{t('work.deleteProject')}</button>
            </>}
        </div>}
    </>;
}

export function ChooseProject({ link }: { link: WorkLink }) {
    const { desk, index, navigate, saving, save } = useDesk();
    const t = useT();
    if (!titleOf(link, index)) return <p>{t('work.unavailable')}</p>;
    const verifying = link.kind === 'document' && index.library !== 'ready';
    const linked = (p: WorkProject) => p.links.some((l) => linkKey(l) === linkKey(link));
    const choose = async (p: WorkProject) => {
        if (verifying && !linked(p)) return;
        if (linked(p) ||
            await save((d) => editProject(d, p.id, now => linked(now) ? {} : { links: [...now.links, link] }, index))) {
            navigate({ view: 'project', id: p.id }, true);
        }
    };
    return <section className="work-sheet">
        <h2>{t('work.add')}</h2>
        <div className="work-main"><SourceInfo link={link} /></div>
        {verifying && index.library === 'checking' && <p role="status">{t('work.state.checking')}</p>}
        <button className="work-primary" disabled={saving || verifying} onClick={() => navigate({ view: 'edit', add: link })}>
            <FolderPlus size={16} />{t('work.newProject')}
        </button>
        <WorkList items={desk.projects.filter((p) => !p.archived)} empty={t('work.projectsEmpty')}>
            {(p) => <button key={p.id} className="work-main work-forward"
                disabled={saving || (verifying && !linked(p))} onClick={() => void choose(p)}>
                <span className="work-row-text"><bdi>{p.name}</bdi><small><ProjectSummary project={p} /></small></span>
                {linked(p) ? <Check size={16} /> : <Plus size={16} />}
            </button>}
        </WorkList>
    </section>;
}
export function ProjectEditor({ page }: { page: Extract<Page, { view: 'edit' }> }) {
    const t = useT();
    const { index, desk, navigate, cancel, dirty, save, saving, learn, now } = useDesk();
    const existing = page.id ? index.projects.get(page.id) : undefined;
    const [proposal] = useState(() => page.group && learn ? proposedGroups(desk, index, now)
        .find((g) => g.id === page.group) : undefined);
    const [start] = useState(() => {
        const document = proposal && index.docs.get(proposal.id);
        return existing ?? {
            id: crypto.randomUUID(),
            name: document ? visibleName(document.filename.replace(/\.[^.]+$/, '')).slice(0, 120) : '',
            notes: '', next_step: '', updated: 0, archived: false,
            links: proposal ? [{ kind: 'document' as const, id: proposal.id, message_id: null }, ...proposal.links]
                : page.add ? [page.add] : [],
        };
    });
    const [form, setForm] = useState<WorkProject>(start);
    const [picker, setPicker] = useState<string>();
    const { excerpts, error, retry } = useCollectedAnswers(form.links);
    const [query, setQuery] = useState('');
    const [confirmed, setConfirmed] = useState<WorkProject>();
    const stale = existing && !sameProject(existing, start) && !(confirmed && sameProject(existing, confirmed));
    const sources = useMemo(() => sourceChoices(index, form.links), [index, form.links]);
    // Preserve existing links so an unavailable item never prevents editing
    // the notes. A newly selected file must still exist when first linked.
    const newFiles = useMemo(() => {
        const linked = new Set(existing?.links.filter(l => l.kind === 'document').map(l => l.id));
        return form.links.filter(l => l.kind === 'document' && !linked.has(l.id));
    }, [existing, form.links]);
    const missing = newFiles.some(link => !index.docs.has(link.id));
    const blocked = missing || (newFiles.length > 0 && index.library !== 'ready');
    const choices = useMemo(() => sources.filter((l) =>
        l.kind === 'document' ? matches(query.trim(), titleOf(l, index), index.docs.get(l.id)?.filepath) :
            matches(query.trim(), titleOf(l, index), chatFileLabel(l.id, index), chatTag(l.id, index))),
        [index, sources, query]);
    const patch = (next: Partial<WorkProject>) => {
        dirty(true);
        setForm((p) => ({ ...p, ...next }));
    };
    // MyWork presents the permission check. Keep this component mounted
    // through rechecks so the user's edits survive an interrupted request.
    if (page.group && !learn) return null;
    if (page.group && !start.links.length) return <p role="alert">{t('work.unavailable')}</p>;
    if (page.id && (!existing || existing.archived)) return <p>{t('work.unavailable')}</p>;
    const submit = async () => {
        if (!form.name.trim() || saving || stale || blocked) return;
        const saved = { ...form, name: form.name.trim(), updated: Date.now() };
        if (await save((d) => {
            const now = d.projects.find((p) => p.id === saved.id);
            if (existing && (!now || !sameProject(now, existing))) throw new Error('Project changed');
            return withProject(d, saved, index);
        })) navigate({ view: 'project', id: form.id }, true);
    };
    return <form onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <div className="work-editor-head">
            <div className="work-editor-name">
                <Pocket link={form.links[form.links.length - 1]} />
                <h2>{t(page.id ? 'work.editProject' : page.group ? 'work.reviewGroup' : 'work.newProject')}</h2>
            </div>
            <div className="work-actions">
                <button type="button" className="work-secondary" disabled={saving} onClick={cancel}>{t('work.cancel')}</button>
                <button type="submit" className="work-primary" disabled={!form.name.trim() || saving || !!stale || blocked}>
                    {t('work.saveProject')}
                </button>
            </div>
        </div>
        {stale && <div role="alert" className="work-status">
            <div><strong>{t('work.newVersion')}</strong><p>{existing.name} · {existing.next_step}</p>
                <p className="work-note">{existing.notes}</p></div>
            <button type="button" className="work-secondary" onClick={() => setConfirmed(existing)}>
                {t('work.useEdits')}
            </button>
        </div>}
        {blocked && index.library !== 'failed' && <p className="work-status" role="status">
            {index.library === 'checking' ? t('work.state.checking') : t('work.removeBeforeSave')}
        </p>}
        {proposal && <p className="work-hint">{t('work.why.group')} {proposal.count > 499 && t('work.onlyThese')}</p>}
        <fieldset className="work-spread work-fields" disabled={saving}>
            <section>
                <label className="work-field">{t('work.name')}
                    <input data-focus value={form.name} required maxLength={120} dir="auto"
                        onChange={(e) => patch({ name: e.target.value })} />
                </label>
                <label className="work-field">{t('work.nextStep')}
                    <input value={form.next_step} maxLength={500} dir="auto"
                        onChange={(e) => patch({ next_step: e.target.value })} />
                </label>
                <label className="work-field">{t('work.notes')}
                    <textarea rows={5} value={form.notes} maxLength={8000} dir="auto"
                        onChange={(e) => patch({ notes: e.target.value })} />
                </label>
            </section>
            <section>
                <Titled level="h3" help={t('work.linksHelp')}>{t('work.sources')} · {form.links.length}</Titled>
                {form.links.length >= 500 && <p className="work-hint">{t('work.limitLinks')}</p>}
                {error && <button className="work-secondary" type="button" onClick={retry}>{t('work.reload')}</button>}
                <div className="work-selection">
                    <WorkList items={form.links} empty={t('work.noLinks')} page={12}>
                        {(link) => {
                            const answer = excerpts.get(linkKey(link));
                            const one = link.kind === 'chat' && !link.message_id && index.chats.has(link.id);
                            const picking = one && picker === link.id;
                            const gone = link.kind === 'document' && !index.docs.has(link.id);
                            return <div key={linkKey(link)}>
                                <div className="work-row">
                                    <span className="work-main">
                                        <SourceInfo link={link} detail={answer} />
                                    </span>
                                    {one && <button type="button" className="work-secondary work-one" aria-expanded={picking}
                                        onClick={() => setPicker(picking ? undefined : link.id)}>
                                        {t.bare('work.oneAnswer')}
                                    </button>}
                                    <button className={gone ? "work-secondary work-picked" : "btn-icon work-picked"} type="button"
                                        onClick={() => {
                                            setPicker(undefined);
                                            patch({ links: form.links.filter((l) => l !== link) });
                                        }}
                                        aria-label={gone ? t('work.removeMissing') :
                                            t('work.removeLink', { name: titleOf(link, index) ?? t('work.unavailable') })}>
                                        {gone ? t('work.removeFile') : <X size={16} />}
                                    </button>
                                </div>
                                {picking && <ChooseAnswer chat={link.id} choose={(selected) => {
                                    setPicker(undefined);
                                    patch({ links: form.links.filter((l) => linkKey(l) !== linkKey(selected))
                                        .map((l) => l === link ? selected : l) });
                                }} />}
                            </div>;
                        }}
                    </WorkList>
                </div>
                {(sources.length > 0 || query) && <>
                    <label className="work-field">{t('work.findSource')}
                        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault(); }} />
                    </label>
                    <WorkList items={choices} key={query} page={12} empty={t('work.noSourceMatch')}>
                        {(link) => <button className="work-main work-forward" key={linkKey(link)} disabled={form.links.length >= 500}
                            type="button" onClick={() => {
                                if (choices.length === 1) setQuery('');
                                patch({ links: [...form.links, link] });
                            }}>
                            <SourceInfo link={link} /><Plus size={16} />
                        </button>}
                    </WorkList>
                </>}
            </section>
        </fieldset>
    </form>;
}
